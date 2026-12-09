"""Bulk upload of leads from Excel / CSV (for example an Apollo export) and download of leads to Excel / CSV.

Every upload and download is recorded in the Activity Log (who, when, what, how many, and the reason for downloads),
and the Admin is notified of downloads.
Uploaded leads start at New. They get no welcome email, no notification each and no automatic task, so a file of
100,000 leads doesn't flood the bell or the task list. Rows whose email is already in the CRM are skipped.
"""
import csv
import io
import logging
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy import and_, case, false, func, insert, or_, select
from sqlalchemy.orm import Session, aliased, selectinload

from app import logs, schemas
from app.constants import (CURRENCIES, DEFAULT_CURRENCY, LEAD_OPEN_STAGES, LEAD_SOURCE_DETAIL_MAX, LEAD_SOURCES,
                           LEAD_STAGES, LEAD_START)
from app.database import get_db
from app.idle_reminders import cutoff_now, idle_condition
from app.models import Account, ActivityLog, Contact, Lead, LeadTransfer, StageHistory, User
from app.security import acting_user, can_view, require, sees_pool_contacts, team_ids, visible
from app.regions import country_name, region_from_location, region_from_text, supported
from app.serializers import lead_out
from app.stage_clock import CATEGORIES, Clock, clock_rows, order_by_clock, stage_clocks
from pydantic_core import PydanticCustomError

from app.text_rules import has_letter, person_name_problem, text_problem
from app.services import (activity_condition, assigned_text, assigned_title, email_matches_website, is_personal_email, log_activity, notify,
                          notify_data_owners, now, website_host)

router = APIRouter(prefix="/api/leads", tags=["Leads: upload and download"])
log = logging.getLogger("crm.files")

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_ROWS = 100_000
CHUNK = 1000

# Column headings we understand (compared without case, spaces or symbols). Apollo's export headings are included.
COLUMNS = {
    "salutation": ("salutation",),
    "first_name": ("firstname", "first"),
    "last_name": ("lastname", "last", "surname"),
    "full_name": ("name", "fullname", "contactname", "leadname"),
    "title": ("title", "jobtitle", "designation", "position"),
    "company": ("company", "companyname", "account", "accountname", "organization", "organisation"),
    # who owns the lead: a name and/or an email column (lead_owners)
    "owner": ("leadowner", "owner", "leadownername", "ownername", "assignedto", "assignto", "salesperson", "salesrep"),
    "owner_email": ("leadowneremail", "owneremail", "assignedtoemail", "salespersonemail", "salesrepemail"),
    "email": ("email", "emailaddress", "workemail", "businessemail"),
    "phone": ("phone", "workdirectphone", "mobilephone", "mobile", "corporatephone", "phonenumber", "directphone",
              "companyphone", "otherphone"),
    "industry": ("industry",),
    "linkedin_url": ("personlinkedinurl", "linkedinurl", "linkedin", "linkedinprofile", "leadlinkedinurl",
                     "profileurl"),
    "company_website": ("website", "companywebsite", "companyurl", "url", "domain"),
    "company_linkedin_url": ("companylinkedinurl", "companylinkedin"),
    "annual_revenue": ("annualrevenue", "revenue", "turnover", "turnoverusd"),
    "currency": ("currency", "currencycode"),
    "employees": ("employees", "noemployees", "employeecount", "noofemployees", "numberofemployees", "headcount", "companysize"),
    "location": ("location",),
    "city": ("city",),
    "state": ("state", "region"),  # a state, province or territory: part of the Location (a "Region" column too)
    "country": ("country",),
    # Region (Country): the country chosen beside the phone (app/regions.py). Its own heading, so it never takes over
    # an older file's "Region" or "State" column (often a state, even a two-letter one like CA or IN): those stay part of
    # the Location exactly as before. Downloads use this heading, so a downloaded file reads back the same.
    "region_country": ("regioncountry", "phonecountry"),
    "source": ("leadsource", "source"),
    "source_detail": ("leadsourcedetails", "leadsourcedetail", "sourcedetails", "sourcedetail", "specifyleadsource"),
}
LOOKUP = {alias: field for field, aliases in COLUMNS.items() for alias in aliases}
LIMITS = {"first_name": 50, "last_name": 50, "company": 200, "title": 100, "industry": 100, "email": 255, "phone": 30}
# Upload rules (confirmed with QA, Phase 2 issue 3). A row with an invalid name, phone or email is skipped and listed
# with its row number and reason; spaces are tidied automatically and listed as Changed.
#   Name   First Name required, 2+ letters, letters only (spaces, hyphens, apostrophes and dots are fine), as on the
#          New Lead form. Last Name is optional; a given one follows the same rule.
#   Phone  optional; a given one is checked like the New Lead form's: valid for the row's Region (Country), India when
#          the row has none (a number starting with + is checked for its own country code). Saved in international format.
#   Email  optional; a given one must be name@domain.tld: no commas or spaces, no ".." and no dot at either end of a part,
#          and a top-level domain of 2+ letters (so "a@b,com", "a@b..com" and "a@b.c" are refused).
#   Spaces leading, trailing and repeated spaces in every cell are removed.
EMAIL_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
                      r"@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24}$")
NAME_MIN_LETTERS = 2
# A file's Lead Source (any case); "LinkedIn" is its own source now (it used to become Social Media)
SOURCE_ALIASES = {s.lower(): s for s in LEAD_SOURCES} | {"web": "Website", "social": "Social Media", "apollo": "Other"}


def key(heading: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (heading or "").lower().replace("#", "no"))


ISSUE_LIMIT = 5000  # rows listed on screen and in the downloaded list


def issue_list(items: list[dict], header: list, rows: list, lookup: dict, kind: str | None = None) -> list[dict]:
    """Each skipped (or changed) row with what identifies it: name, company and email from the file, the type
    (Duplicate / Invalid / Changed) and the reason, so the person can see exactly which records weren't imported."""
    fields = [lookup.get(key(h)) for h in header]
    out = []
    for item in items[:ISSUE_LIMIT]:
        raw = {}
        source = rows[item["row"] - 2] if 0 <= item["row"] - 2 < len(rows) else []
        for field, value in zip(fields, source):
            if field and field not in raw:
                raw[field] = text_of(value)
        name = raw.get("full_name") or raw.get("name") or " ".join(
            x for x in (raw.get("first_name"), raw.get("last_name")) if x)
        out.append({"row": item["row"],
                    "type": kind or ("Duplicate" if item.get("duplicate") else "Invalid"),
                    "reason": item["reason"],
                    "name": (name or "")[:120], "company": (raw.get("company") or "")[:120],
                    "email": (raw.get("email") or "")[:200]})
    return out


def read_rows(upload: UploadFile, content: bytes) -> tuple[list[str], list[list]]:
    name = (upload.filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        try:
            book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except Exception:
            raise HTTPException(status_code=400, detail="This Excel file can't be opened. Save it again as .xlsx or .csv.")
        rows = book.worksheets[0].iter_rows(values_only=True)
        header = next(rows, None) or []
        data = []
        for row in rows:
            if row and any(v not in (None, "") for v in row):
                data.append(list(row))
                if len(data) > MAX_ROWS:
                    break
        return [str(h or "") for h in header], data
    if name.endswith((".csv", ".txt")):
        for encoding in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                text = content.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        reader = csv.reader(io.StringIO(text))
        header = next(reader, None) or []
        data = []
        for row in reader:
            if any(v.strip() for v in row):
                data.append(row)
                if len(data) > MAX_ROWS:
                    break
        return header, data
    if name.endswith(".xls"):
        raise HTTPException(status_code=400, detail="Old .xls files aren't supported. Save it as .xlsx or .csv.")
    raise HTTPException(status_code=400, detail="Upload an Excel (.xlsx) or CSV (.csv) file.")


def text_of(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return " ".join(str(value).split())


def number(value: str) -> Decimal | None:
    """'$5,000,000' / '5M' / '1.2 B' / '250k' -> Decimal. Ranges like '51-200' take the upper number."""
    if not value:
        return None
    value = value.lower().replace(",", "").replace("$", "").replace("usd", "").strip()
    if "-" in value:
        value = value.split("-")[-1].strip()
    match = re.match(r"^(\d+(?:\.\d+)?)\s*([kmb])?\+?$", value)
    if not match:
        raise ValueError("not a number")
    amount = Decimal(match.group(1)) * {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}.get(match.group(2) or "", 1)
    return amount


NAME_MISSING = "First Name is missing"


def name_problem(value: str, label: str) -> str:
    """Upload rule for a First / Last Name: letters only (as the New Lead form) and at least NAME_MIN_LETTERS letters."""
    problem = person_name_problem(value, label)
    if problem:
        return f"{label[0].upper()}{label[1:]} '{value[:40]}' is not valid: use letters only (spaces, hyphens, apostrophes and dots are fine)."
    if sum(ch.isalpha() for ch in value) < NAME_MIN_LETTERS:
        return f"{label[0].upper()}{label[1:]} '{value[:40]}' is too short: use at least {NAME_MIN_LETTERS} letters."
    return ""


def email_problem(email: str) -> str:
    if len(email) > 255 or not EMAIL_RE.match(email):
        return f"Email '{email[:60]}' is not a valid email address (like name@company.com)."
    return ""


def upload_phone(value: str, region: str | None) -> tuple[str | None, str]:
    """(the phone in international format, "") or (None, the reason). Checked like the New Lead form's phone."""
    try:
        return schemas.phone_for_region(value, region), ""
    except PydanticCustomError as error:
        return None, f"Phone '{value[:30]}': {error.message()}"


def tidied(value) -> bool:
    """True when the cell had spaces to remove (leading, trailing, repeated, tabs or line breaks)."""
    return isinstance(value, str) and value != text_of(value) and value.strip() != ""


def parse(header: list[str], rows: list[list]):
    """Turns the sheet into lead dicts. Returns (leads, errors, warnings, mapped headings, ignored headings).
    Required: First Name and Company. A row with an invalid first / last name, company, email or phone is skipped and
    listed with every reason (see the upload rules at EMAIL_RE). Other wrong values (a link, a number, a title with
    markup) don't skip the row: that one value is left blank and listed as a warning. Spaces are tidied (a warning too).
    Email and Phone are optional."""
    fields = [LOOKUP.get(key(h)) for h in header]
    mapped = sorted({h for h, f in zip(header, fields) if f})
    ignored = [h for h, f in zip(header, fields) if not f and h]
    if not {"first_name", "last_name", "full_name"} & set(fields):
        raise HTTPException(status_code=400, detail="The file needs a 'First Name', 'Last Name' or 'Name' column.")
    if "company" not in fields:
        raise HTTPException(status_code=400, detail="The file needs a 'Company' column.")
    leads, errors, warnings = [], [], []
    for number_in_file, row in enumerate(rows, start=2):  # row 1 is the heading
        raw, spaced = {}, []
        for field, value, heading in zip(fields, row, header):
            if field and field not in raw:
                raw[field] = text_of(value)
                if tidied(value):
                    spaced.append(heading)
        if not raw.get("first_name") and not raw.get("last_name") and raw.get("full_name"):
            parts = raw["full_name"].split(" ")  # "Ravi Kumar" -> Ravi / Kumar; a single word is the First Name
            raw["first_name"], raw["last_name"] = (parts[0], "") if len(parts) == 1 else (" ".join(parts[:-1]), parts[-1])
        first, last = raw.get("first_name") or "", raw.get("last_name") or ""
        if not first:
            errors.append({"row": number_in_file, "reason": NAME_MISSING})
            continue
        if not raw.get("company"):
            errors.append({"row": number_in_file, "reason": "Company is missing"})
            continue
        # every problem with the row's name, company, email and phone is listed together, so one fix pass is enough
        problems = [p for p in (name_problem(first, "first name"), last and name_problem(last, "last name"),
                                schemas.company_name_problem(raw["company"])) if p]
        email = (raw.get("email") or "").lower()
        if email and email_problem(email):
            problems.append(email_problem(email))
        region_text = raw.get("region_country") or ""
        region, ambiguous = region_from_text(region_text)  # the saved Region: only from the Region (Country) column
        phone = None
        if raw.get("phone"):
            # the country the phone is read for: the Region (Country) column; else, for a number without its own
            # +code, the row's country from its Country, Location or State column (Texas -> US); India only when
            # nothing in the row says. A number written with its own +code is that country's.
            phone_region = region if region_text else (
                None if raw["phone"].strip().startswith("+") else
                region_from_location(country=raw.get("country"), location=raw.get("location"), state=raw.get("state")))
            phone, phone_issue = upload_phone(raw["phone"], phone_region)
            if phone_issue:
                problems.append(phone_issue)
        if problems:
            errors.append({"row": number_in_file, "reason": " ".join(problems)})
            continue
        lead = {f: raw[f][:limit] or None for f, limit in LIMITS.items() if raw.get(f)}
        lead["first_name"] = lead.get("first_name") or None
        lead["last_name"] = lead.get("last_name") or ""  # every row has the column ("" = no last name)
        blank = []  # values left out of this row because they aren't valid
        for field, label in (("title", "title"), ("industry", "industry")):
            if lead.get(field) and text_problem(lead[field], label):
                blank.append(f"{label} '{lead[field][:60]}' has characters that aren't allowed")
                lead[field] = None
        lead["email"] = email or None
        lead["phone"] = phone
        salutation = raw.get("salutation", "").title().rstrip(".") + "." if raw.get("salutation") else None
        lead["salutation"] = salutation if salutation in ("Mr.", "Ms.", "Mrs.", "Dr.", "Prof.") else None
        currency = (raw.get("currency") or "").strip().upper()
        if currency and currency not in CURRENCIES:
            blank.append(f"currency '{raw.get('currency')[:20]}' is not one of {', '.join(CURRENCIES)} (USD used)")
        lead["currency"] = currency if currency in CURRENCIES else DEFAULT_CURRENCY
        lead["source"] = SOURCE_ALIASES.get((raw.get("source") or "").lower(), "Upload")  # source from the file, or Upload
        # what an "Other" source is, when the file says (kept as given; nothing is made up when it doesn't)
        detail = " ".join((raw.get("source_detail") or "").split())
        lead["source_detail"] = (detail[:LEAD_SOURCE_DETAIL_MAX] or None) if lead["source"] == "Other" else None
        # Region (Country) column: a cell naming one country (IN, India or +91) is saved as the Region; a code several
        # countries share (+1), or a value that isn't a country, is left blank with a note (nothing is guessed). It is
        # separate from the Location, which is built from Location / City, State (or Region) and Country as before.
        lead["phone_country"] = region
        if region_text and not region:
            blank.append(f"Region (Country) '{region_text[:30]}': {ambiguous or 'not a country'}")
        location = raw.get("location") or ", ".join(x for x in (raw.get("city"), raw.get("state"), raw.get("country")) if x)
        lead["location"] = location[:200] or None
        if lead["location"] and text_problem(lead["location"], "location", letter=False):
            blank.append(f"location '{lead['location'][:60]}' has characters that aren't allowed")
            lead["location"] = None
        for field, label, linkedin, limit in (("linkedin_url", "LinkedIn URL", True, 300),
                                              ("company_website", "company website", False, 255),
                                              ("company_linkedin_url", "company LinkedIn URL", True, 300)):
            value = raw.get(field) or None
            try:
                lead[field] = schemas.clean_url(value, linkedin=linkedin) if value else None
                if lead[field] and len(lead[field]) > limit:
                    raise ValueError("too long")
            except ValueError:
                lead[field] = None
                blank.append(f"{label} '{value[:60]}' is not valid")
        for field, label in (("annual_revenue", "turnover"), ("employees", "headcount")):
            try:
                value = number(raw.get(field, ""))
            except (ValueError, InvalidOperation):
                value = None
                blank.append(f"{label} '{raw.get(field)}' is not a number")
            if value is not None and value >= (Decimal("1e14") if field == "annual_revenue" else 10_000_000):
                value = None
            lead[field] = int(value) if field == "employees" and value is not None else value
        if lead["email"] and is_personal_email(lead["email"]) and not email_matches_website(lead["email"], lead.get("company_website")):
            blank.append(f"email '{lead['email']}' isn't on the company's domain ({website_host(lead['company_website'])})")
            lead["email"] = None  # personal mailboxes (gmail.com...) aren't lead emails
        if blank:
            warnings.append({"row": number_in_file, "reason": "Left blank: " + "; ".join(blank)})
        if spaced:
            warnings.append({"row": number_in_file, "reason": "Extra spaces removed: " + ", ".join(spaced)})
        if lead["source"] == "LinkedIn" and not lead.get("linkedin_url"):
            # uploaded as given (rows aren't skipped for a missing value); the profile can be added on the lead later
            warnings.append({"row": number_in_file, "reason": "Check: Lead Source is LinkedIn but the row has no valid "
                                                               "LinkedIn profile URL"})
        if lead["email"] and not email_matches_website(lead["email"], lead.get("company_website")):
            # kept: some companies email from another domain than their website (e.g. srsconsultinginc.com / -us.com)
            warnings.append({"row": number_in_file, "reason": f"Check: email '{lead['email']}' is on another domain "
                                                               f"than the company website ({website_host(lead['company_website'])})"})
        lead["_owner"] = (raw.get("owner") or "").strip()
        lead["_owner_email"] = (raw.get("owner_email") or "").strip()
        lead["_row"] = number_in_file
        leads.append(lead)
    return leads, errors, warnings, mapped, ignored


def drop_duplicates(db: Session, leads: list[dict], errors: list[dict]) -> list[dict]:
    """Skips rows whose email is already in the CRM (any lead or contact: emails are unique), whose LinkedIn profile
    is on an open lead, or that repeat an earlier row of the same file."""
    emails = {l["email"] for l in leads if l.get("email")}
    profiles = {l["linkedin_url"].lower().rstrip("/") for l in leads if l.get("linkedin_url")}
    taken_emails, taken_profiles = set(), set()
    open_leads = Lead.stage.in_(LEAD_OPEN_STAGES)
    # one pass over the leads and contacts (fast even with 100,000s of them), then compare in memory
    if emails:
        taken_emails = emails & (set(db.scalars(select(func.lower(Lead.email)).where(Lead.email.is_not(None))).all())
                                 | set(db.scalars(select(func.lower(Contact.email)).where(Contact.email.is_not(None))).all()))
    if profiles:
        for url in db.scalars(select(Lead.linkedin_url).where(open_leads, Lead.linkedin_url.is_not(None))).all():
            if url.lower().rstrip("/") in profiles:
                taken_profiles.add(url.lower().rstrip("/"))
    keep, seen_emails, seen_profiles = [], set(), set()
    for lead in leads:
        email = lead.get("email")
        profile = (lead.get("linkedin_url") or "").lower().rstrip("/")
        if email and email in taken_emails:
            errors.append({"row": lead["_row"], "reason": f"Email {email} is already in the CRM (duplicate)", "duplicate": True})
        elif profile and profile in taken_profiles:
            errors.append({"row": lead["_row"], "reason": "LinkedIn profile is already on an open lead (duplicate)",
                           "duplicate": True})
        elif email and email in seen_emails or profile and profile in seen_profiles:
            errors.append({"row": lead["_row"], "reason": "Repeated in this file (duplicate)", "duplicate": True})
        else:
            keep.append(lead)
            seen_emails.add(email)
            seen_profiles.add(profile)
    return keep


# An uploaded lead goes to the owner named in the file (Lead Owner / Lead Owner Email), else the Unassigned Pool.
# The uploader is always its Created By.
POOL_NAME = "Unassigned Pool"


def lead_owners(db: Session, me, leads: list[dict]) -> tuple[dict[int, User], list[dict]]:
    """Each row's owner from the file: {row: user}, and a note for each row whose owner can't be used (that row goes
    to the Unassigned Pool). The email is matched first (emails are unique), else the full name; both ignore case and
    extra spaces. Who the uploader may give leads to: the Admin, any active user (Salesperson, Manager or Admin); a
    Manager, themselves and their team; a Salesperson, only themselves."""
    named = [l for l in leads if l.get("_owner") or l.get("_owner_email")]
    if not named:
        return {}, []
    squash = lambda text: " ".join(str(text).split()).lower()
    users = db.scalars(select(User)).all()
    by_email = {squash(u.email): u for u in users}
    by_name: dict[str, list[User]] = {}
    for u in users:
        by_name.setdefault(squash(u.full_name), []).append(u)
    team = team_ids(db, me.id) if me.role == "Manager" else set()
    owners, notes = {}, []
    for lead in named:
        email, name = lead.get("_owner_email"), lead.get("_owner")
        if not email and "@" in name:  # an email in the Lead Owner column
            email = name
        if email:
            found = by_email.get(squash(email))
            reason = None if found else f"no user has the email {email}"
        else:
            matches = by_name.get(squash(name), [])
            found = matches[0] if len(matches) == 1 else None
            reason = (None if found else f"more than one user is called {name}; add their email" if matches
                      else f"no user is called {name}")
        if found and not found.is_active:
            reason = f"{found.full_name} is inactive"
        elif found and not (me.is_admin or found.id == me.id or found.id in team):
            reason = f"you can't assign leads to {found.full_name}"
        if reason:
            notes.append({"row": lead["_row"], "reason": f"Owner not used ({reason}): added to the {POOL_NAME}"})
        else:
            owners[lead["_row"]] = found
    return owners, notes


@router.post("/import")
async def import_leads(
    file: UploadFile = File(...),
    # older screens sent who should own the leads: the owner comes from the file now, so these are not used
    owner_id: int | None = Form(None, description="Not used: the owner comes from the file's Lead Owner columns"),
    assign: str | None = Form(None, description="Not used"),
    owner_ids: list[int] = Form([], description="Not used"),
    counts: list[str] = Form([], description="Not used"),
    dry_run: bool = Form(True),
    db: Session = Depends(get_db),
):
    """Upload leads from Excel / CSV. dry_run=true (default) only checks the file and shows what would happen.

    Owner: a row with a Lead Owner (name) and/or Lead Owner Email goes straight to that user when the uploader may
    give them leads (lead_owners), as if assigned from the Unassigned Pool: the assignment time, Transfer History and
    Activity Log are saved, and each owner (other than the uploader) is told once with a count. Every other row goes
    to the Unassigned Pool; a row whose owner can't be used is listed with the reason. The uploader is Created By."""
    me = require("import_leads")
    content = await file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="The file is larger than 50 MB. Split it into smaller files.")
    header, rows = read_rows(file, content)
    if not rows:
        raise HTTPException(status_code=400, detail="The file has no rows to upload.")
    if len(rows) > MAX_ROWS:
        raise HTTPException(status_code=400, detail=f"Upload up to {MAX_ROWS:,} rows per file. Split the file and upload each part.")
    leads, errors, warnings, mapped, ignored = parse(header, rows)
    # An explicit owner email must name a CRM account. Never silently pool a row with a mistyped address.
    registered = set(db.scalars(select(func.lower(User.email))).all())
    checked = []
    for lead in leads:
        owner_email = lead.get("_owner_email") or (lead.get("_owner") if "@" in (lead.get("_owner") or "") else "")
        if owner_email and owner_email.strip().lower() not in registered:
            errors.append({"row": lead["_row"], "reason": "Owner email not found in the CRM."})
        else:
            checked.append(lead)
    leads = drop_duplicates(db, checked, errors)
    owners, owner_notes = lead_owners(db, me, leads)
    warnings = [*warnings, *owner_notes]
    split: dict[int, dict] = {}  # owner id -> {"id", "name", "count"}
    for lead in leads:
        if (user := owners.get(lead["_row"])) is not None:
            split.setdefault(user.id, {"id": user.id, "name": user.full_name, "count": 0})["count"] += 1
    pooled = len(leads) - sum(o["count"] for o in split.values())
    owner_list = sorted(split.values(), key=lambda o: o["name"]) + (
        [{"id": 0, "name": POOL_NAME, "count": pooled}] if pooled else [])

    kept = {l["_row"] for l in leads}
    warnings = sorted((w for w in warnings if w["row"] in kept), key=lambda w: w["row"])
    errors.sort(key=lambda e: e["row"])
    skipped = sum(1 for e in errors if e.get("duplicate"))
    result = {
        "file": file.filename,
        "rows": len(rows),
        "ready": len(leads),
        "duplicates": skipped,
        "invalid": len(errors) - skipped,
        "owner": POOL_NAME if not split else ", ".join(o["name"] for o in owner_list),
        "owners": owner_list,  # who gets how many (the Unassigned Pool has id 0)
        "pool": not split,
        "pooled": pooled,
        "columns_used": mapped,
        "columns_ignored": ignored,
        "errors": issue_list(errors, header, rows, LOOKUP),
        "with_blanks": len({w["row"] for w in warnings}),  # uploaded, with a note (a wrong value left blank...)
        "warnings": issue_list(warnings, header, rows, LOOKUP, "Changed"),
        "preview": [{k: (float(v) if isinstance(v, Decimal) else v) for k, v in l.items() if not k.startswith("_")}
                    | {"owner_name": owners[l["_row"]].full_name if l["_row"] in owners else POOL_NAME}
                    for l in leads[:5]],
        "created": 0,
    }
    if dry_run or not leads:
        logs.upload_summary(log, "lead_upload", result, dry_run)
        return result
    note = f"Uploaded from {file.filename}"
    assigned_at = now()
    for i in range(0, len(leads), CHUNK):
        chunk = leads[i:i + CHUNK]
        batch = [{k: v for k, v in l.items() if not k.startswith("_")}
                 | {"owner_id": owners[l["_row"]].id if l["_row"] in owners else None,
                    "assigned_at": assigned_at if l["_row"] in owners else None,
                    "created_by_id": me.id, "stage": LEAD_START, "untouched": True,
                    "uploaded_from": (file.filename or "file")[:255]}
                 for l in chunk]
        ids = db.scalars(insert(Lead).returning(Lead.id, sort_by_parameter_order=True), batch).all()
        db.execute(insert(StageHistory), [{"lead_id": lead_id, "from_stage": None, "to_stage": LEAD_START,
                                           "changed_by_id": me.id, "note": note} for lead_id in ids])
        # a lead given an owner from the file: Transfer History shows "Unassigned Pool -> owner"
        handed = [{"lead_id": lead_id, "from_user_id": None, "to_user_id": owners[l["_row"]].id,
                   "transferred_by_id": me.id, "note": note}
                  for lead_id, l in zip(ids, chunk) if l["_row"] in owners]
        if handed:
            db.execute(insert(LeadTransfer), handed)
        result["created"] += len(ids)
    for owner in split.values():  # each owner gets one email with how many leads they got (the upload isn't mentioned)
        if owner["id"] != me.id:
            notify(db, owner["id"], assigned_title(owner["count"]), assigned_text(me.full_name, owner["count"]),
                   link="/leads", category="assignment")
    who = ", ".join(f"{o['name']} ({o['count']:,})" for o in owner_list)
    log_activity(db, me.id, "Leads uploaded", file.filename or "file",
                 f"{result['created']:,} created ({len(warnings):,} with notes) • {skipped:,} duplicates skipped"
                 f" • {result['invalid']:,} invalid rows • Owner: {who}")
    db.commit()
    logs.upload_summary(log, "lead_upload", result, dry_run)
    return result


# ---------- the Leads list, page by page ----------

LIST_VIEWS = {
    "all_open": lambda q, me: q.where(Lead.stage.in_(LEAD_OPEN_STAGES)),
    "my_open": lambda q, me: q.where(Lead.stage.in_(LEAD_OPEN_STAGES), Lead.owner_id == me.id),
    "all": lambda q, me: q,
    "my": lambda q, me: q.where(Lead.owner_id == me.id),
    "converted": lambda q, me: q.where(Lead.stage == "Converted"),
    "lost": lambda q, me: q.where(Lead.stage == "Lost"),
    "unqualified": lambda q, me: q.where(Lead.stage == "Unqualified"),
    # Revisit leads whose date has come (today or earlier)
    "revisit_due": lambda q, me: q.where(Lead.stage == "Revisit",
                                         Lead.revisit_date < datetime.combine(date.today() + timedelta(days=1), time())),
    "uploaded": lambda q, me: q.where(Lead.uploaded_from.is_not(None)),
    "my_uploaded": lambda q, me: q.where(Lead.uploaded_from.is_not(None), Lead.owner_id == me.id),
    # email campaigns: these leads are left out of every campaign
    "invalid_email": lambda q, me: q.where(Lead.email_invalid_at.is_not(None)),
    "unsubscribed": lambda q, me: q.where(Lead.unsubscribed_at.is_not(None)),
    "email_ok": lambda q, me: q.where(Lead.email.is_not(None), Lead.email_invalid_at.is_(None),
                                      Lead.unsubscribed_at.is_(None)),  # can be emailed
    "no_email": lambda q, me: q.where(Lead.email.is_(None)),
    # the Unassigned Pool: leads nobody owns yet (every user can list it; see pool_query)
    "unassigned": lambda q, me: q.where(Lead.owner_id.is_(None)),
    # open leads with no update or activity for 3+ days (the daily No Activity summary links here)
    "idle": lambda q, me: q.where(idle_condition(Lead, cutoff_now())),
}
# The Unassigned Pool is open to every user (contact details hidden from those who can only request a lead). Someone
# who sees only their own leads gets the pool too in these lists (All Open Leads, All Leads, Uploaded Leads and
# Unassigned Leads), never in "My ..." lists or the email-status lists (they would tell a pooled lead's email apart).
# Each list keeps its own filter: Uploaded Leads is still only leads that came from a file (uploaded_from), so a pooled
# lead that wasn't uploaded is never in it; All Open Leads is still only open stages.
POOL_VIEWS = {"all_open", "all", "uploaded", "unassigned"}
CreatedBy = aliased(User)  # the Created By column (a second join to users)
SORTS = {"name": Lead.name, "title": Lead.title, "company": Lead.company, "phone": Lead.phone, "email": Lead.email,
         "stage": Lead.stage, "source": Lead.source, "owner": User.full_name, "created_by": CreatedBy.full_name,
         # Transferred To: by when the lead was last transferred
         "transferred": select(func.max(LeadTransfer.transferred_at)).where(LeadTransfer.lead_id == Lead.id)
         .correlate(Lead).scalar_subquery(),
         "created": Lead.created_at, "modified": Lead.updated_at}
CLOCK_SORT = "in_stage"  # In stage: time at the current Lead Status (app/stage_clock.py), worked out per request


def as_local(value: datetime) -> datetime:
    """Dates from the browser come with their time zone; lead times are stored in the server's local time
    (TZ in docker-compose.yml) without one, so compare in that time."""
    return value.astimezone().replace(tzinfo=None) if value.tzinfo else value


@router.get("/open-counts")
def open_lead_counts(db: Session = Depends(get_db)):
    """Manage Access > People: each user's Open Leads, counted the way their own My Open Leads view counts them: the
    leads they own (owner, not everything they can see) at an open status (LEAD_OPEN_STAGES), uploads nobody has worked
    on yet included. Only owners whose leads the caller may see are counted (the same rule as the lists: with team
    access, everyone; otherwise only the caller's own)."""
    query = (visible(select(Lead.owner_id, func.count()), Lead)
             .where(Lead.stage.in_(LEAD_OPEN_STAGES), Lead.owner_id.is_not(None))  # pooled leads count for nobody
             .group_by(Lead.owner_id))
    return {"counts": {str(owner_id): n for owner_id, n in db.execute(query).all()}}


POOL_OWNER = "unassigned"  # the Owner filter's Unassigned (the Unassigned Pool)


def owner_choices(owner: str | None) -> list[str]:
    """The Owner filter: one or several of user ids, 'me' and 'unassigned', comma-separated (any of them)."""
    choices = [o.strip() for o in (owner or "").split(",") if o.strip()]
    if len(choices) > 50 or any(not (o.isdigit() or o in ("me", POOL_OWNER)) for o in choices):
        raise HTTPException(status_code=400, detail="Unknown owner")
    return choices


def list_query(me, view: str, owner: str | None):
    """The leads a list view shows this user, before its other filters (the List page and every Kanban column use the
    same rules)."""
    pool_only = view == "unassigned" or owner_choices(owner) == [POOL_OWNER]
    pool_here = me.sees_team or view in POOL_VIEWS  # does this list include the Unassigned Pool for this user?
    if pool_only:  # the Unassigned Pool: every user can list it; contact details only for those who may assign it
        start = select(Lead).where(Lead.owner_id.is_(None))
        return LIST_VIEWS[view](start if pool_here else start.where(false()), me)
    if me.sees_team:
        return LIST_VIEWS[view](visible(select(Lead), Lead), me)
    # their own leads, and in the lists above the Unassigned Pool too (List and Kanban alike)
    mine = Lead.owner_id == me.id
    return LIST_VIEWS[view](select(Lead).where(or_(mine, Lead.owner_id.is_(None)) if pool_here else mine), me)


REGION_NONE = "none"  # the Region filter's "Not specified": leads without a Region (older ones, or none chosen)


def region_condition(region: str):
    """The Region filter (the country beside the phone, leads.phone_country; separate from the Location and its
    state): one country from the phone's country list, or Not specified (no Region saved: nothing is guessed for older
    leads). A Region is visible on every lead a user may list, pooled ones included (only a pooled lead's email, phone
    and LinkedIn stay hidden: serializers.POOL_CONTACT_FIELDS), so it filters them all alike."""
    if region.strip().lower() == REGION_NONE:
        return Lead.phone_country.is_(None)
    code = region.strip().upper()
    if not supported(code):
        raise HTTPException(status_code=400, detail="Unknown Region")
    return Lead.phone_country == code


@router.get("/page")
def leads_page(
    view: str = Query("all_open", description=", ".join(LIST_VIEWS)),
    stage: str | None = Query(None, description="Only this Lead Status (e.g. Demo)"),
    source: str | None = Query(None, description="Only this Lead Source (e.g. Upload)"),
    owner: str | None = Query(None, description="Owner: user ids, 'me' and/or 'unassigned' (the Unassigned Pool), "
                                                 "comma-separated: any of them"),
    assigned: bool = Query(False, description="Only leads that have an owner (Kanban stage columns: pooled leads "
                                              "are in the Unassigned column only)"),
    created_from: datetime | None = Query(None, description="Created on or after (ISO date/time)"),
    created_to: datetime | None = Query(None, description="Created before (ISO date/time)"),
    modified_from: datetime | None = Query(None, description="Last modified on or after (ISO date/time)"),
    modified_to: datetime | None = Query(None, description="Last modified before (ISO date/time)"),
    search: str | None = Query(None, description="Name, company, title, email, phone or location"),
    region: str | None = Query(None, max_length=4, description="Region (the country beside the phone): a two-letter "
                                                              "code, or 'none' for leads without one"),
    activity: str | None = Query(None, description="Home's pills: upcoming, past or none (services.activity_condition)"),
    created_days: int | None = Query(None, ge=1, le=3650, description="Created in the last N days (Home: 30)"),
    in_stage: str | None = Query(None, description="In stage: " + ", ".join(CATEGORIES) + " (leads timed at an open "
                                                   "status; Not started, Not recorded and closed leads are in none)"),
    sort: str = Query("created", description=", ".join([*SORTS, CLOCK_SORT])),
    direction: str = Query("desc", pattern="^(asc|desc)$"),
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    with_stalled: bool = Query(False, description="Also count the Stalled leads among all the other filters "
                                                  "(In stage left out): the Stalled toggle's number"),
    db: Session = Depends(get_db),
):
    """The Leads list views, loaded page by page from the database (there can be 100,000s of leads),
    including uploaded ones. Returns the total and one page."""
    me = acting_user()
    if view not in LIST_VIEWS:
        raise HTTPException(status_code=400, detail="Unknown list view")
    if sort not in SORTS and sort != CLOCK_SORT:
        raise HTTPException(status_code=400, detail="Unknown sort column")
    if in_stage and in_stage not in CATEGORIES:
        raise HTTPException(status_code=400, detail="Unknown In stage filter")
    # one reference time for this response (the fixed limits): the filter, the sort, the counts and every lead's In stage
    clock = Clock()
    # pooled leads in this list hide their contact details (and aren't searched or sorted on them) for this user
    limited = not sees_pool_contacts(me)
    query = list_query(me, view, owner)
    if region:  # before paging, so the total and every page are of the whole filtered list (List and Kanban alike)
        query = query.where(region_condition(region))
    if assigned:
        query = query.where(Lead.owner_id.is_not(None))
    if stage:
        query = query.where(Lead.stage == stage)
    if source:
        query = query.where(Lead.source == source)
    owners = owner_choices(owner)
    if owners and owners != [POOL_OWNER]:  # only the pool: already the pool (above)
        # any of the chosen owners; the list view's own rule (above) still decides whose leads, and whether the pool,
        # this user may see, so choosing someone never widens it
        ids = [me.id if o == "me" else int(o) for o in owners if o != POOL_OWNER]
        query = query.where(or_(Lead.owner_id.in_(ids), Lead.owner_id.is_(None)) if POOL_OWNER in owners
                            else Lead.owner_id.in_(ids))
    if activity:
        query = query.where(activity_condition(Lead, activity))
    if created_days:
        query = query.where(Lead.created_at >= now() - timedelta(days=created_days))
    for column, start, end in ((Lead.created_at, created_from, created_to), (Lead.updated_at, modified_from, modified_to)):
        if start:
            query = query.where(column >= as_local(start))
        if end:
            query = query.where(column < as_local(end))
    if search and search.strip():
        like = f"%{search.strip()}%"
        # contact details someone can't see aren't searched or sorted on either (a pooled lead's, for this user)
        contact = or_(Lead.email.ilike(like), Lead.phone.ilike(like))
        query = query.where(or_(Lead.name.ilike(like), Lead.company.ilike(like), Lead.title.ilike(like),
                                Lead.location.ilike(like), and_(Lead.owner_id.is_not(None), contact) if limited else contact))
    # the Unassigned Pool alone (its Kanban column, Unassigned Leads, Owner: Unassigned): a pooled lead's waiting time
    # is never rated, so no In stage choice matches any of them and none is stalled. Answered without working out every
    # lead's clock (that join over the whole pool took minutes with ~50,000 leads).
    pool_only = view == "unassigned" or owners == [POOL_OWNER]
    stalled = None
    if with_stalled:  # every other filter, In stage left out: what the Stalled toggle would show
        if pool_only:
            stalled = 0
        else:
            rated = clock_rows(clock)
            stalled = db.scalar(select(func.count()).select_from(
                query.join(rated, rated.c.id == Lead.id).where(rated.c.category == "stalled").subquery()))
    clocks = None
    if in_stage and pool_only:
        query = query.where(false())
    elif in_stage or sort == CLOCK_SORT:  # In stage is worked out in the database too, so it filters and sorts before paging
        clocks = clock_rows(clock)
        query = query.join(clocks, clocks.c.id == Lead.id)
        if in_stage:
            query = query.where(clocks.c.category == in_stage)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    if sort == CLOCK_SORT and clocks is not None:
        order = order_by_clock(clocks, direction)
    elif sort == CLOCK_SORT:  # nothing to sort (an In stage choice on the pool alone): any order
        order = [Lead.created_at.desc()]
    else:
        order = [order_column(sort, direction, limited)]
    if sort == "owner":  # pooled leads (no owner) are kept, at the end
        query = query.outerjoin(User, User.id == Lead.owner_id)
    elif sort == "created_by":
        query = query.outerjoin(CreatedBy, CreatedBy.id == Lead.created_by_id)
    rows = db.scalars(query.options(selectinload(Lead.owner), selectinload(Lead.opportunity), selectinload(Lead.created_by),
                                    selectinload(Lead.transfers).selectinload(LeadTransfer.to_user))
                      .order_by(*order, Lead.id.desc()).offset(offset).limit(limit)).all()
    in_stages = {lead_id: schemas.StageClockOut(**value)
                 for lead_id, value in stage_clocks(db, clock, [lead.id for lead in rows]).items()}
    return {"total": total, "offset": offset, "limit": limit, **({"stalled": stalled} if with_stalled else {}),
            "items": [lead_out(l).model_copy(update={"in_stage": in_stages.get(l.id)}) for l in rows]}


def order_column(sort: str, direction: str, limited: bool):
    column = SORTS[sort]
    if limited and sort in ("email", "phone"):  # pooled leads sort as if they had none (at the end)
        column = case((Lead.owner_id.is_(None), None), else_=column)
    return column.desc().nulls_last() if direction == "desc" else column.asc().nulls_last()


# ---------- same company already in the CRM (shown while typing the company on a lead) ----------

def owner_label(lead: Lead) -> str | None:
    return lead.owner.full_name if lead.owner else (POOL_NAME if lead.owner_id is None else None)


COMPANY_SUFFIXES = {"inc", "incorporated", "llc", "ltd", "limited", "pvt", "private", "corp", "corporation", "co",
                    "company", "gmbh", "plc", "llp", "lp", "sa", "ag", "bv", "pte", "the"}


def company_key(name: str | None) -> str:
    """'Brightline Logistics, Inc.' -> 'brightline logistics' (case, punctuation and company suffixes ignored)."""
    words = re.sub(r"[^a-z0-9& ]", " ", (name or "").lower()).split()
    return " ".join(w for w in words if w not in COMPANY_SUFFIXES)


@router.get("/company-matches")
def company_matches(
    company: str = Query(..., min_length=2, max_length=200),
    exclude_id: int | None = Query(None, description="The lead being edited"),
    db: Session = Depends(get_db),
):
    """Leads and accounts that already have this company. Records the user can open come with their details and
    a link; others show only the owner and stage, so the salesperson knows whose team to check with."""
    wanted = company_key(company)
    if len(wanted) < 2:
        return {"company": company, "total": 0, "matches": []}
    first_word = wanted.split()[0]
    like = f"%{first_word}%"
    matches = []
    leads = db.scalars(select(Lead).options(selectinload(Lead.owner)).where(Lead.company.ilike(like))
                       .order_by(Lead.updated_at.desc()).limit(5000)).all()
    for lead in leads:
        if lead.id == exclude_id or company_key(lead.company) != wanted:
            continue
        open_lead = lead.stage in LEAD_OPEN_STAGES
        visible_to_me = can_view(lead.owner_id) or lead.owner_id is None  # the Unassigned Pool is listed for everyone
        matches.append({
            "type": "Lead", "id": lead.id if visible_to_me else None, "name": lead.name if visible_to_me else None,
            "company": lead.company, "stage": lead.stage, "open": open_lead, "owner": owner_label(lead),
            "owner_id": lead.owner_id, "mine": lead.owner_id == acting_user().id, "can_open": visible_to_me,
        })
    accounts = db.scalars(select(Account).options(selectinload(Account.owner)).where(Account.name.ilike(like)).limit(200)).all()
    for account in accounts:
        if company_key(account.name) != wanted:
            continue
        visible_to_me = can_view(account.owner_id)
        matches.append({
            "type": "Account", "id": account.id if visible_to_me else None, "name": account.name,
            "company": account.name, "stage": "Customer account", "open": True,
            "owner": account.owner.full_name if account.owner else None, "owner_id": account.owner_id,
            "mine": account.owner_id == acting_user().id, "can_open": visible_to_me,
        })
    # possibly the same company under another name (TCS / Tata Consultancy Services): shown, marked "similar"
    from app.opportunity_matches import acronym_of, initials_of, similar_names
    short = acronym_of(company) or initials_of(company)
    if short:
        starts = or_(Lead.company.ilike(f"{short[0]}%"), Lead.company.ilike(f"the {short[0]}%"))
        for lead in db.scalars(select(Lead).options(selectinload(Lead.owner)).where(starts)
                               .order_by(Lead.updated_at.desc()).limit(5000)).all():
            if lead.id == exclude_id or company_key(lead.company) == wanted or not similar_names(company, lead.company):
                continue
            visible_to_me = can_view(lead.owner_id) or lead.owner_id is None
            matches.append({
                "type": "Lead", "id": lead.id if visible_to_me else None, "name": lead.name if visible_to_me else None,
                "company": lead.company, "stage": lead.stage, "open": lead.stage in LEAD_OPEN_STAGES,
                "owner": owner_label(lead), "owner_id": lead.owner_id,
                "mine": lead.owner_id == acting_user().id, "can_open": visible_to_me, "similar": True,
            })
        from app.opportunity_matches import similar_accounts
        for account in similar_accounts(db, company):
            visible_to_me = can_view(account.owner_id)
            matches.append({
                "type": "Account", "id": account.id if visible_to_me else None, "name": account.name,
                "company": account.name, "stage": "Customer account", "open": True,
                "owner": account.owner.full_name if account.owner else None, "owner_id": account.owner_id,
                "mine": account.owner_id == acting_user().id, "can_open": visible_to_me, "similar": True,
            })
    matches.sort(key=lambda m: (m.get("similar", False), m["type"] != "Account", not m["open"], not m["mine"]))
    owners: dict[str, int] = {}
    for m in matches:
        name = "You" if m["mine"] else (m["owner"] or "Unknown")
        owners[name] = owners.get(name, 0) + 1
    return {"company": company, "total": len(matches), "matches": matches[:10],
            "owners": [{"owner": o, "count": c} for o, c in sorted(owners.items(), key=lambda x: -x[1])]}


# ---------- upload and download history ----------

TRANSFER_ACTIONS = {
    "leads": ("Leads uploaded", "Leads downloaded"),
    "opportunities": ("Opportunities uploaded", "Opportunities downloaded"),
}


@router.get("/transfers")
def transfer_history(
    object: str = Query("leads", pattern="^(leads|opportunities)$"),
    limit: int = Query(200, ge=1, le=1000),
    db: Session = Depends(get_db),
):
    """Who uploaded or downloaded leads / opportunities, when, what and why (newest first).
    The Admin sees everyone's; a Manager sees their own and their team's (never the Admin's); Salespeople can't
    open this history (their Manager sees it)."""
    me = acting_user()
    query = select(ActivityLog).where(ActivityLog.action.in_(TRANSFER_ACTIONS[object]))
    if not me.can("manage_users"):
        if me.role != "Manager":
            raise HTTPException(status_code=403, detail="Upload and download history is kept for your Manager and the Admin")
        query = query.where(ActivityLog.actor_id.in_(team_ids(db, me.id) | {me.id}))
    rows = db.scalars(query.options(selectinload(ActivityLog.actor))
                      .order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc()).limit(limit)).all()
    return [{"id": r.id, "at": r.created_at, "by": r.actor.full_name if r.actor else "System",
             "action": "Upload" if r.action.endswith("uploaded") else "Download", "what": r.target,
             "details": r.details} for r in rows]


# ---------- download ----------

EXPORT_COLUMNS = (
    ("Salutation", "salutation"), ("First Name", "first_name"), ("Last Name", "last_name"), ("Title", "title"),
    # Region (Country): the lead's Region by name; its own heading, so an upload reads it back as the Region, never as
    # a state ("Region" alone is a state in uploads, as before)
    ("Company", "company"), ("Email", "email"), ("Phone", "phone"), ("Region (Country)", "region"),
    ("LinkedIn URL", "linkedin_url"),
    ("Company Website", "company_website"), ("Company LinkedIn URL", "company_linkedin_url"),
    ("Turnover", "annual_revenue"), ("Currency", "currency"), ("Headcount", "employees"), ("Location", "location"),
    ("Industry", "industry"), ("Lead Source", "source"), ("Lead Source Details", "source_detail"),
    ("Status", "stage"), ("Owner", "owner"),
    ("Lost Reason", "lost_reason"), ("Created", "created_at"), ("Converted", "converted_at"),
)
STAGE_FILTERS = {"all": None, "open": LEAD_OPEN_STAGES, **{s.lower(): (s,) for s in LEAD_STAGES}}


@router.get("/export")
def export_leads(
    reason: str = Query(..., min_length=5, max_length=300, description="Why the file is needed (recorded)"),
    format: str = Query("xlsx", pattern="^(xlsx|csv)$"),
    stage: str = Query("all", description="all, open, new, nurturing, demo, converted or lost"),
    mine: bool = Query(False, description="Only my leads"),
    db: Session = Depends(get_db),
):
    """Download the leads you can see to Excel / CSV. The reason, filters and row count go in the Activity Log
    and the Admin is notified."""
    me = require("export_data")
    reason = " ".join(reason.split())
    if len(reason) < 5:
        raise HTTPException(status_code=422, detail="Give a reason for the download (at least 5 characters).")
    stage = stage.lower()
    if stage not in STAGE_FILTERS:
        raise HTTPException(status_code=400, detail="Unknown status filter")
    query = visible(select(Lead), Lead).order_by(Lead.created_at.desc(), Lead.id.desc())
    if STAGE_FILTERS[stage]:
        query = query.where(Lead.stage.in_(STAGE_FILTERS[stage]))
    if mine:
        query = query.where(Lead.owner_id == me.id)
    owners = dict(db.execute(select(User.id, User.full_name)).all())
    leads = db.scalars(query).all()

    def values(lead: Lead) -> list:
        out = []
        for _, attr in EXPORT_COLUMNS:
            if attr == "owner":  # a pooled lead has no owner yet
                value = owners.get(lead.owner_id) if lead.owner_id is not None else "Unassigned"
            elif attr == "region":  # the country by name (an upload reads it back); blank when none was chosen
                value = country_name(lead.phone_country)
            else:
                value = getattr(lead, attr)
            if isinstance(value, Decimal):
                value = float(value)
            if isinstance(value, datetime):
                value = value.strftime("%Y-%m-%d %H:%M")
            out.append(value)
        return out

    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    label = {"all": "All", "open": "Open"}.get(stage, stage.title())
    filename = f"SalesTrack-Leads-{label}{'-Mine' if mine else ''}-{stamp}.{format}"
    headings = [h for h, _ in EXPORT_COLUMNS]
    if format == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(headings)
        writer.writerows(values(l) for l in leads)
        body, media = ("﻿" + buffer.getvalue()).encode(), "text/csv; charset=utf-8"
    else:
        from openpyxl import Workbook
        from openpyxl.styles import Font
        book = Workbook(write_only=True)
        sheet = book.create_sheet("Leads")
        from openpyxl.cell import WriteOnlyCell
        bold = []
        for h in headings:
            cell = WriteOnlyCell(sheet, value=h)
            cell.font = Font(bold=True)
            bold.append(cell)
        sheet.append(bold)
        for lead in leads:
            sheet.append(values(lead))
        out = io.BytesIO()
        book.save(out)
        body, media = out.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    what = f"{len(leads):,} {'lead' if len(leads) == 1 else 'leads'} ({label}{', mine only' if mine else ''})"
    log_activity(db, me.id, "Leads downloaded", what, f"Reason: {reason} • {filename}")
    admins = db.scalars(select(User.id).where(User.effective_role == "Admin", User.is_active.is_(True), User.id != me.id)).all()
    for admin_id in admins:
        notify(db, admin_id, "Leads downloaded", f"{me.full_name} downloaded {what}.\nReason: {reason}",
               link="/activity")
    notify_data_owners(db, me, {lead.owner_id for lead in leads}, "Leads downloaded", what, reason)
    db.commit()
    log.info("lead_download rows=%d mine_only=%s", len(leads), bool(mine))
    return Response(content=body, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"',
                             "Access-Control-Expose-Headers": "Content-Disposition"})
