"""Lead APIs: the first half of the lifecycle.

New -> Nurturing -> Revisit (optional, "not now": come back on a date) -> Demo -> Converted (becomes an Opportunity).
Closed without converting from any open stage: Unqualified (not eligible, with a reason; can be reopened) or Lost.
At each stage the system closes the old follow-up ("Auto-closed") and creates the next one.
"""
import logging
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload
from pydantic_core import PydanticCustomError

from app import schemas
from app.constants import (AUTO_TASKS, DEFAULT_CURRENCY, LEAD_FLOW, LEAD_OPEN_STAGES, LEAD_OPTIONAL_STAGES, LEAD_SOURCES, LEAD_STAGES,
                           LEAD_START, STAGE_PROBABILITY)
from app import audit
from app.database import get_db
from app.security import (acting_user, acting_user_id, can_view, manages_pool, owner_for_new, require_edit,
                          require_transfer, require_view, visible)
from app.models import (Account, Contact, Email, EmailAttachment, Lead, LeadTransfer, LeadTransferRequest, Note,
                        Notification, Opportunity, StageHistory, Task, User)
from app.routers.deleted_leads import keep_copy
from app.phone_matches import check_lead_phone, find_phone_matches, phone_key, phone_message
from app.regions import phone_region_problem
from app.text_rules import person_name_problem, text_problem
from app.serializers import account_out, contact_out, history_out, lead_detail, lead_out, opportunity_out, task_out
from app.opportunity_matches import (default_name, ensure_email_free_for_contact, ensure_no_duplicate, find_account,
                                     find_contact)
from app.services import (
    assigned_text, assigned_title,
    add_stage_task,
    assignment_notice,
    auto_close_open_tasks,
    confirm_skipped,
    create_auto_task,
    email_website_problem,
    lead_details,
    demo_input,
    demo_text,
    future_demo,
    is_personal_email,
    get_for_update,
    lead_created_notices,
    get_or_404,
    log_activity,
    notify,
    now,
    open_system_task,
    reassign_system_tasks,
    handover_lines,
    record_link,
    record_stage_change,
    require_future,
    resolve_user_id,
    schedule_close_date_task,
    schedule_demo_tasks,
    stage_notice,
    stage_task_owner,
    task_line,
)

router = APIRouter(prefix="/api/leads", tags=["Leads"])
log = logging.getLogger(__name__)


def ensure_open(lead: Lead):
    if lead.stage not in LEAD_OPEN_STAGES:
        raise HTTPException(status_code=400, detail=f"Lead {lead.id} is {lead.stage} (closed); it can't change any more")


POOL_DETAIL = ("This lead is in the Unassigned Pool. The Admin or a Manager assigns it to a Salesperson first "
               "(Salespeople can request it).")


def ensure_owned(lead: Lead):
    """A pooled lead (no owner) doesn't change stage, convert, close or get tasks until it is assigned: there is
    nobody to do the follow-ups. Its stage stays where the upload put it."""
    if lead.owner_id is None:
        raise HTTPException(status_code=400, detail=POOL_DETAIL)


def pool_conflict(lead: Lead) -> HTTPException:
    return HTTPException(status_code=409, detail="This lead is no longer in the Unassigned Pool: it was just assigned "
                                                 f"to {lead.owner.full_name if lead.owner else 'someone'}")


# ---------- list, create, view, edit ----------

@router.get("", response_model=list[schemas.LeadOut])
def list_leads(
    stage: str | None = Query(None, description=", ".join(LEAD_STAGES)),
    source: str | None = Query(None),
    owner_id: int | None = Query(None),
    search: str | None = Query(None, description="Name, company or email"),
    include_untouched: bool = Query(False, description="Also uploaded leads nobody has worked on yet"),
    db: Session = Depends(get_db),
):
    """Leads the user can see. Uploaded leads nobody has worked on yet are left out (they can be 100,000s);
    the Leads page lists every lead page by page at /api/leads/page."""
    if stage and stage not in LEAD_STAGES:
        raise HTTPException(status_code=400, detail=f"Unknown stage '{stage}'. Use: {', '.join(LEAD_STAGES)}")
    if source and source not in LEAD_SOURCES:
        raise HTTPException(status_code=400, detail=f"Unknown source '{source}'. Use: {', '.join(LEAD_SOURCES)}")
    query = visible(select(Lead), Lead).options(selectinload(Lead.owner), selectinload(Lead.opportunity))
    if not include_untouched:
        query = query.where(Lead.untouched.is_(False))
    if stage:
        query = query.where(Lead.stage == stage)
    if source:
        query = query.where(Lead.source == source)
    if owner_id is not None:
        query = query.where(Lead.owner_id == owner_id)
    if search:
        like = f"%{search.strip()}%"
        query = query.where(or_(Lead.name.ilike(like), Lead.company.ilike(like), Lead.email.ilike(like)))
    return [lead_out(lead) for lead in db.scalars(query.order_by(Lead.id.desc())).all()]


# ---------- duplicate email check ----------

def find_duplicates(db: Session, email: str | None, exclude_lead_id: int | None = None) -> list[dict]:
    """Leads and contacts that already have this email (any owner, any stage)."""
    email = (email or "").strip().lower()
    if not email:
        return []
    me = acting_user()
    found = []
    query = select(Lead).where(func.lower(Lead.email) == email)
    if exclude_lead_id is not None:
        query = query.where(Lead.id != exclude_lead_id)
    for lead in db.scalars(query.order_by(Lead.id.desc())).all():
        found.append({"type": "Lead", "id": lead.id, "name": lead.name, "company": lead.company, "stage": lead.stage,
                      "open": lead.stage in LEAD_OPEN_STAGES, "owner_name": lead.owner.full_name if lead.owner else None,
                      "owner_id": lead.owner_id,  # someone else's open lead can be asked for (transfer request)
                      "can_open": lead.owner_id == me.id or me.sees_team})
    for contact in db.scalars(select(Contact).where(func.lower(Contact.email) == email)).all():
        found.append({"type": "Contact", "id": contact.id, "name": contact.full_name,
                      "company": contact.account.name if contact.account else None, "stage": None, "open": False,
                      "owner_name": contact.owner.full_name if contact.owner else None,
                      "can_open": contact.owner_id == me.id or me.sees_team})
    return found


@router.get("/duplicates")
def check_duplicates(email: str = Query(..., min_length=3), exclude_lead_id: int | None = Query(None),
                     db: Session = Depends(get_db)):
    """Before saving a lead: is this email already in the CRM? Every email belongs to one lead or contact only."""
    matches = find_duplicates(db, email, exclude_lead_id)
    return {"email": email.strip().lower(), "matches": matches, "has_open_lead": any(m["open"] for m in matches)}


@router.get("/phone-matches")
def check_phone(phone: str = Query(..., min_length=3, max_length=40), first_name: str | None = Query(None, max_length=50),
                last_name: str | None = Query(None, max_length=50), company: str | None = Query(None, max_length=200),
                exclude_lead_id: int | None = Query(None), db: Session = Depends(get_db)):
    """Before saving a lead: is this phone number on other leads or contacts? blocked: the same person already has it
    (a duplicate lead); otherwise the form asks once whether it is a shared business number."""
    matches = find_phone_matches(db, phone, first_name=first_name, last_name=last_name, company=company,
                                 exclude_lead_id=exclude_lead_id)
    blocked, message = phone_message(matches) if matches else (False, "")
    return {"phone": phone, "matches": matches[:10], "total": len(matches), "blocked": blocked, "message": message}


def check_email_free(db: Session, email: str | None, *, exclude_lead_id: int | None = None) -> None:
    """Email is unique: no other lead (any stage) or contact may have it. Records the user can't open are named
    only by their owner."""
    matches = find_duplicates(db, email, exclude_lead_id)
    if matches:
        first = matches[0]
        what = (f'{first["type"].lower()} {first["name"]} ({first["company"]}, {first["stage"] or "contact"})'
                if first["can_open"] else f'a {first["type"].lower()}')
        raise HTTPException(status_code=409, detail=(
            f'This email is already in the CRM: {what}, owner {first["owner_name"]}. '
            "Each email can belong to one lead only: use that record, or ask its owner or a Manager."))


def check_lead_email(db: Session, email: str | None, website: str | None, *, exclude_lead_id: int | None = None,
                     confirmed: bool = False) -> None:
    """A lead's email is unique in the CRM and never a personal mailbox. An email on another company domain than the
    Company Website is asked about once: some companies email from one domain and host the website on another."""
    problem = email_website_problem(email, website)
    if problem and (not confirmed or is_personal_email(email)):  # a personal mailbox can't be confirmed
        raise HTTPException(status_code=400, detail=problem)
    check_email_free(db, email, exclude_lead_id=exclude_lead_id)


def lead_phone(phone: str | None, region: str | None) -> str | None:
    """A lead's phone from the New Lead / Edit Lead form (POST and PUT /api/leads): optional ("" or only spaces ->
    None). A given number is checked for its country like a contact's (the Region, India when none was chosen; a number
    starting with + is checked for its own country code, which must be the Region's when one is chosen) and saved in
    international format. The AI Assistant's leads come through here too; imports don't (a file's phone is kept as given)."""
    try:
        return schemas.phone_for_region(phone, region)
    except PydanticCustomError as error:
        raise HTTPException(status_code=422, detail=error.message()) from None


@router.post("", response_model=schemas.LeadDetail, status_code=status.HTTP_201_CREATED)
def create_lead(data: schemas.LeadCreate, db: Session = Depends(get_db)):
    """Create a lead at stage New (the New Lead form). The system adds a 'Make first contact' task for the owner.
    Admins can create leads too, and choose who owns them. Phone is optional; a given one is checked (lead_phone)."""
    data.phone = lead_phone(data.phone, data.phone_country)
    # the same number on other records: refused for the same person, asked about once otherwise (phone_matches.py);
    # a lead without a phone is never compared with anything
    check_lead_phone(db, data.phone, first_name=data.first_name, last_name=data.last_name, company=data.company,
                     confirmed=data.confirm_shared_phone)
    return add_lead(db, data)


def add_lead(db: Session, data: schemas.LeadCreate):
    """Creates the lead (the New Lead form, after its phone check, and the AI Assistant): stage New, the owner's
    first task, and the creation notifications for the owner and their Manager (sent only once this is saved)."""
    # anyone can assign a new lead to an active teammate (Manager or Salesperson); the owner is told
    owner_id = acting_user_id() if data.owner_id is None else resolve_user_id(db, data.owner_id)
    if owner_id != acting_user_id():
        owner = db.get(User, owner_id)
        if not owner.is_active or owner.role == "Admin":
            raise HTTPException(status_code=400, detail="Leads can only be assigned to active Managers and Salespeople")
    actor_id = acting_user_id()
    check_lead_email(db, data.email, data.company_website, confirmed=data.confirm_email_domain)
    # phone_country is the lead's Region (saved as chosen; None when none was)
    lead = Lead(**data.model_dump(exclude={"owner_id", "created_by_id", "confirm_email_domain", "confirm_shared_phone"}),
                owner_id=owner_id, created_by_id=acting_user_id(), stage=LEAD_START, assigned_at=now())
    db.add(lead)
    db.flush()
    db.refresh(lead)  # loads "name", which the database builds from first + last name
    record_stage_change(db, lead_id=lead.id, from_stage=None, to_stage=LEAD_START, changed_by_id=actor_id)
    task = create_auto_task(db, stage=LEAD_START, owner_id=owner_id, record_name=lead.name, lead_id=lead.id)
    # the owner's notification (as before, one per new lead) and the owner's Manager's
    lead_created_notices(db, lead, actor_id=actor_id, task=task)
    owner = db.get(User, owner_id)
    log_activity(db, actor_id, "Lead created", lead.name,
                 " • ".join(x for x in (lead.company, f"Owner: {owner.full_name if owner else '-'}",
                                        f"Source: {lead.source}" if lead.source else None) if x),
                 record=("lead", lead.id))
    db.commit()
    db.refresh(lead)
    return lead_detail(lead)



@router.get("/{lead_id}", response_model=schemas.LeadDetail)
def get_lead(lead_id: int, db: Session = Depends(get_db)):
    """The lead record page: details, tasks, notes and stage history. A pooled lead (Unassigned Pool) opens for
    everyone, so Salespeople can decide whether to request it; those who can't assign it don't get its contact
    details, tasks or notes (serializers.pool_summary_only)."""
    lead = get_or_404(db, Lead, lead_id, "Lead")
    if lead.owner_id is not None:
        require_view(lead.owner_id, "lead")
    return lead_detail(lead)


def check_new_lead_rules(lead: Lead, changes: dict) -> None:
    """The New Lead rules on an edit (First Name; LinkedIn Profile URL for Lead Source LinkedIn; what the source is for
    Other). Older leads may lack these values, so a rule is enforced only when the edit changes that value or the Lead
    Source: an unrelated edit of an older lead still saves. A source other than Other keeps no description."""
    def changed(field: str) -> bool:  # "" and None (or only spaces) are the same empty value
        return field in changes and schemas.trimmed(changes[field]) != schemas.trimmed(getattr(lead, field))

    if changed("first_name") and not changes["first_name"]:
        raise HTTPException(status_code=400, detail=schemas.FIRST_NAME_REQUIRED)
    # a new company name needs a letter or digit; an older lead's unchanged name (even "..") doesn't block other edits
    if changed("company") and (problem := schemas.company_name_problem(changes["company"])):
        raise HTTPException(status_code=400, detail=problem)
    # the characters each field accepts (app/text_rules.py), for the fields this edit changes
    for field, check in (("first_name", lambda v: person_name_problem(v, "first name")),
                         ("last_name", lambda v: person_name_problem(v, "last name")),
                         ("title", lambda v: text_problem(v, "title")),
                         ("industry", lambda v: text_problem(v, "industry")),
                         ("location", lambda v: text_problem(v, "location", letter=False)),
                         ("source_detail", lambda v: text_problem(v, "lead source", letter=False))):
        if changed(field) and (problem := check(changes[field])):
            raise HTTPException(status_code=400, detail=problem)
    source = changes.get("source") or lead.source
    if source == "Other":
        detail = changes.get("source_detail", lead.source_detail)
        if (changed("source") or changed("source_detail")) and not detail:
            raise HTTPException(status_code=400, detail=schemas.SOURCE_DETAIL_REQUIRED)
    else:
        changes["source_detail"] = None
    if source == "LinkedIn" and (changed("source") or changed("linkedin_url")) \
            and not changes.get("linkedin_url", lead.linkedin_url):
        raise HTTPException(status_code=400, detail=schemas.LINKEDIN_PROFILE_REQUIRED)


@router.put("/{lead_id}", response_model=schemas.LeadOut)
def update_lead(lead_id: int, data: schemas.LeadUpdate, db: Session = Depends(get_db)):
    lead = get_or_404(db, Lead, lead_id, "Lead")
    require_edit(lead.owner_id, "lead")
    lead.untouched = False  # someone is working on it now
    changes = data.model_dump(exclude_unset=True)
    changes.pop("changed_by_id", None)
    if changes.get("currency") is None:
        changes.pop("currency", None)  # left as it is
    domain_confirmed = changes.pop("confirm_email_domain", False)
    phone_confirmed = changes.pop("confirm_shared_phone", False)
    if changes.get("demo_date") is not None:  # IST unless an offset is given; a new demo date must be in the future
        when = demo_input(changes["demo_date"])
        unchanged = lead.demo_date is not None and when.replace(second=0) == lead.demo_date.replace(second=0)
        changes["demo_date"] = lead.demo_date if unchanged else require_future(when)
    actor = acting_user_id()
    new_owner = changes.pop("owner_id", None)  # a new owner is a transfer (same rules and history as Transfer)
    old_demo = lead.demo_date
    if "email" in changes or "company_website" in changes:  # the email stays unique and on the company's domain
        email = changes.get("email", lead.email)
        website = changes.get("company_website", lead.company_website)
        problem = email_website_problem(email, website)
        if problem and (not domain_confirmed or is_personal_email(email)):
            raise HTTPException(status_code=400, detail=problem)
        if email and email.strip().lower() != (lead.email or "").strip().lower():
            check_email_free(db, email, exclude_lead_id=lead.id)
    for field in ("company", "source"):  # required, like Salesforce
        if field in changes and not changes[field]:
            raise HTTPException(status_code=400, detail=f"{field} can't be empty")
    check_new_lead_rules(lead, changes)
    # Last Name is optional, but the lead keeps a name: a first name or a last name (an older lead may have only one)
    if not (schemas.trimmed(changes.get("first_name", lead.first_name)) or
            schemas.trimmed(changes.get("last_name", lead.last_name))):
        raise HTTPException(status_code=400, detail=schemas.NAME_REQUIRED)
    if "last_name" in changes:
        changes["last_name"] = changes["last_name"] or ""  # the column holds "" for "no last name"
    region = changes.get("phone_country", lead.phone_country)
    if "phone" in changes:
        if not (changes["phone"] or "").strip():
            changes["phone"] = None  # cleared (the Region stays)
        elif phone_key(changes["phone"]) != phone_key(lead.phone):  # a new number: checked and in international format
            changes["phone"] = lead_phone(changes["phone"], region)
    if "phone_country" in changes and changes["phone_country"] != lead.phone_country:
        # a new Region for an unchanged number given with its +code: the code must be the Region's
        if problem := phone_region_problem(changes.get("phone", lead.phone), region):
            raise HTTPException(status_code=422, detail=problem)
    if changes.get("phone") and phone_key(changes["phone"]) != phone_key(lead.phone):  # a new number: phone_matches.py
        check_lead_phone(db, changes["phone"], first_name=changes.get("first_name", lead.first_name),
                         last_name=changes.get("last_name", lead.last_name), company=changes.get("company", lead.company),
                         exclude_lead_id=lead.id, confirmed=phone_confirmed)
    changed = audit.changed_fields(lead, changes)
    for field, value in changes.items():
        setattr(lead, field, value)
    if new_owner is not None and new_owner != lead.owner_id:
        if lead.owner_id is None:  # pooled: only Assign gives it an owner (one lead, to a Salesperson)
            raise HTTPException(status_code=400, detail="This lead is in the Unassigned Pool: use Assign to give it "
                                                        "to a Salesperson")
        require_transfer(lead.owner_id)
        transfer_lead(db, lead, new_owner, None, actor)
    if lead.stage == "Demo" and lead.demo_date != old_demo:
        # demo rescheduled: move the demo reminders and tell the owner
        prep = schedule_demo_tasks(db, lead)
        if lead.demo_date is not None:
            was = f" (was {demo_text(old_demo)})" if old_demo else ""
            notify(db, lead.owner_id, "Lead demo rescheduled",
                   "\n".join([f'Demo with "{lead.name}" is now on {demo_text(lead.demo_date, "%d %b %Y at %I:%M %p")}{was}.',
                               *task_line("Prep reminder", prep)]),
                   link=record_link(lead_id=lead.id))
    if changed:
        log_activity(db, actor, "Lead updated", lead.name, "Changed: " + ", ".join(changed), record=("lead", lead.id))
    db.commit()
    db.refresh(lead)
    return lead_out(lead)


# ---------- transfer ----------

def transfer_lead(db: Session, lead: Lead, to_user_id: int, note: str | None, actor_id: int,
                  quiet: bool = False, request_id: int | None = None) -> LeadTransfer:
    """Gives the lead to another user and saves who, when, from and to (and the approved request, if any). Only the
    owner changes. quiet=True (bulk transfer): no notifications here; the caller sends one summary instead.
    A pooled lead never moves this way (Transfer, an edit, bulk transfer, the Assistant): it is assigned (below)."""
    if lead.owner_id is None:
        raise HTTPException(status_code=400, detail="This lead is in the Unassigned Pool: the Admin or a Manager "
                                                    "assigns it with Assign, one lead at a time")
    target = db.get(User, resolve_user_id(db, to_user_id))
    if not target.is_active:
        raise HTTPException(status_code=400, detail=f"{target.full_name} is deactivated. Choose an active user.")
    if target.id == lead.owner_id:
        raise HTTPException(status_code=400, detail=f"This lead already belongs to {target.full_name}")
    previous = lead.owner
    record = LeadTransfer(lead_id=lead.id, from_user_id=lead.owner_id, to_user_id=target.id,
                          transferred_by_id=actor_id, note=(note or "").strip() or None, request_id=request_id)
    db.add(record)
    lead.owner_id, lead.assigned_at = target.id, now()  # the new owner's ownership starts now
    db.flush()
    db.refresh(lead)
    # the lead stays at its stage with its history; its open follow-ups (the previous owner's and the system's,
    # with their due dates and reminders) go to the new owner
    tasks = reassign_system_tasks(db, target.id, lead_id=lead.id, previous_owner_id=previous.id if previous else None)
    if quiet:
        log_activity(db, actor_id, "Lead reassigned", lead.name,
                     f"New owner: {target.full_name} (bulk transfer) • {len(tasks)} open task(s) moved"
                     + (f" • Note: {record.note}" if record.note else ""), record=("lead", lead.id))
        return record
    actor = db.get(User, actor_id)
    if target.id != actor_id:
        lines = [f'{actor.full_name if actor else "Someone"} transferred a lead to you'
                 f'{f" from {previous.full_name}" if previous else ""}.', *lead_details(lead),
                 f'Assigned by: {actor.full_name if actor else "Someone"}', "",
                 *handover_lines(db, stage=lead.stage, tasks=tasks, lead_id=lead.id)]
        if record.note:
            lines.append(f"Transfer note: {record.note}")
        notify(db, target.id, "Lead assigned to you", "\n".join(lines), link=f"/leads/{lead.id}", category="assignment")
    log_activity(db, actor_id, "Lead reassigned", lead.name,
                 f"New owner: {target.full_name} • {len(tasks)} open task(s) moved"
                 + (f" • Note: {record.note}" if record.note else ""), record=("lead", lead.id))
    if previous and previous.id != actor_id:  # e.g. the Admin moved it: tell the previous owner too
        notify(db, previous.id, "Lead transferred", f'Lead "{lead.name}" was transferred to {target.full_name}.',
               link=f"/leads/{lead.id}", category="assignment")
    # every active Manager and Admin hears about it too (bell + email), except whoever was already told above
    told = {actor_id, target.id, previous.id if previous else None}
    message = (f'Lead "{lead.name}" ({lead.company or "no company"}) was transferred from '
               f'{previous.full_name if previous else "no owner"} to {target.full_name}'
               f'{f" by {actor.full_name}" if actor else ""}.' + (f"\nNote: {record.note}" if record.note else ""))
    for user in db.scalars(select(User).where(User.effective_role.in_(("Manager", "Admin")), User.is_active.is_(True))).all():
        if user.id not in told:
            notify(db, user.id, "Lead transferred", message, link=f"/leads/{lead.id}", category="assignment")
    return record


# ---------- bulk: several selected leads at once ----------

def _bulk_leads(db: Session, ids: list[int]) -> list[tuple[int, Lead | None]]:
    seen, out = set(), []
    for lead_id in ids:
        if lead_id not in seen:
            seen.add(lead_id)
            out.append((lead_id, db.get(Lead, lead_id)))
    return out


def _skip(lead_id: int, lead: Lead | None, exc: HTTPException) -> dict:
    """A lead that was left out, and why. Leads the user can't see are not named (and look like they don't exist).
    A pooled lead is listed for everyone, so it is named, with what to do instead."""
    if lead is not None and lead.owner_id is None and exc.status_code in (403, 404):
        return {"id": lead_id, "name": lead.name,
                "reason": "In the Unassigned Pool: only the Admin or a Manager can change it (you can request it)"}
    hidden = lead is None or exc.status_code == 404
    return {"id": lead_id, "name": f"Lead {lead_id}" if hidden else lead.name,
            "reason": "Not found, or you don't have access to it" if hidden else str(exc.detail)}


def _summary_notice(db: Session, title: str, lines: list[str], told: set[int], skip: set[int], *,
                    email: bool = True) -> None:
    for user_id in told - skip:
        notify(db, user_id, title, "\n".join(lines)[:500], link="/leads", category="assignment", email=email)


@router.post("/bulk-transfer")
def bulk_transfer(data: schemas.BulkTransfer, db: Session = Depends(get_db)):
    """Transfer several leads to one user. Each lead follows the same rules as Transfer (Admin and Managers:
    any lead they can see; others: their own leads). Leads that can't be moved are skipped with the reason.
    One summary notification goes to the new owner, the previous owners, and the Managers and Admins."""
    me = acting_user()
    target = db.get(User, data.to_user_id)
    if target is None or not target.is_active:
        raise HTTPException(status_code=400, detail="Choose an active user to transfer the leads to")
    moved, skipped, previous_owners = [], [], {}
    for lead_id, lead in _bulk_leads(db, data.lead_ids):
        try:
            if lead is None:
                raise HTTPException(status_code=404, detail="Not found")
            require_view(lead.owner_id, "lead")
            ensure_open(lead)
            require_transfer(lead.owner_id)
            previous_owners.setdefault(lead.owner_id, []).append(lead.name)
            transfer_lead(db, lead, target.id, data.note, me.id, quiet=True)
            moved.append({"id": lead.id, "name": lead.name})
        except HTTPException as exc:
            skipped.append(_skip(lead_id, lead, exc))
    if moved:
        names = ", ".join(m["name"] for m in moved[:10]) + (f" and {len(moved) - 10} more" if len(moved) > 10 else "")
        note = [f"Note: {data.note.strip()}"] if data.note and data.note.strip() else []
        _summary_notice(db, "Leads assigned to you",
                        [f"{me.full_name} transferred {len(moved)} lead{'s' if len(moved) != 1 else ''} to you: {names}.", *note],
                        {target.id}, {me.id})
        for owner_id, lead_names in previous_owners.items():
            _summary_notice(db, "Leads transferred",
                            [f"{len(lead_names)} of your leads were transferred to {target.full_name} by {me.full_name}: "
                             f"{', '.join(lead_names[:10])}.", *note], {owner_id}, {me.id, target.id})
        managers = set(db.scalars(select(User.id).where(User.effective_role.in_(("Manager", "Admin")), User.is_active.is_(True))).all())
        _summary_notice(db, "Leads transferred",
                        [f"{me.full_name} transferred {len(moved)} lead{'s' if len(moved) != 1 else ''} to {target.full_name}: {names}.",
                         *note], managers, {me.id, target.id, *previous_owners})
    if moved:
        log_activity(db, me.id, "Leads transferred", f"{len(moved)} of {len(moved) + len(skipped)} leads",
                     audit.bulk_details([m["name"] for m in moved], skipped, f"To {target.full_name}"))
    db.commit()
    return {"transferred": len(moved), "to": target.full_name, "moved": moved, "skipped": skipped}


@router.post("/bulk-delete")
def bulk_delete(data: schemas.BulkLeads, db: Session = Depends(get_db)):
    """Delete several leads. Each lead follows the same rules as Delete (its owner, a Manager or the Admin;
    converted leads can't be deleted). Leads that can't be deleted are skipped with the reason.
    One summary notification goes to the Managers and Admins and to owners whose leads someone else deleted."""
    me = acting_user()
    deleted, skipped, by_owner = [], [], {}
    for lead_id, lead in _bulk_leads(db, data.lead_ids):
        try:
            if lead is None:
                raise HTTPException(status_code=404, detail="Not found")
            require_edit(lead.owner_id, "lead")
            name, _, owner_id = delete_one(db, lead, me.id)
            deleted.append({"id": lead_id, "name": name})
            by_owner.setdefault(owner_id, []).append(name)
        except HTTPException as exc:
            skipped.append(_skip(lead_id, lead, exc))
    if deleted:
        names = ", ".join(d["name"] for d in deleted[:10]) + (f" and {len(deleted) - 10} more" if len(deleted) > 10 else "")
        managers = set(db.scalars(select(User.id).where(User.effective_role.in_(("Manager", "Admin")), User.is_active.is_(True))).all())
        # deletions are told on the bell only (no email): the Activity Log and Deleted Leads keep the record
        _summary_notice(db, "Leads deleted", [f"{me.full_name} deleted {len(deleted)} lead{'s' if len(deleted) != 1 else ''}: {names}."],
                        managers, {me.id}, email=False)
        for owner_id, lead_names in by_owner.items():
            if owner_id is None:  # pooled leads: nobody owned them
                continue
            _summary_notice(db, "Leads deleted", [f"{me.full_name} deleted {len(lead_names)} of your leads: {', '.join(lead_names[:10])}."],
                            {owner_id}, {me.id, *managers}, email=False)
    if deleted:
        log_activity(db, me.id, "Leads deleted", f"{len(deleted)} of {len(deleted) + len(skipped)} leads",
                     audit.bulk_details([d["name"] for d in deleted], skipped, "Kept 90 days in Deleted Leads"))
    db.commit()
    return {"deleted": len(deleted), "removed": deleted, "skipped": skipped}


@router.post("/{lead_id}/transfer", response_model=schemas.LeadDetail)
def transfer(lead_id: int, data: schemas.LeadTransfer, db: Session = Depends(get_db)):
    """Give an open lead to another user. The Admin can transfer any lead; a user with the Transfer leads
    permission can transfer their own. No approval needed. The date and time are saved in the transfer history."""
    lead = get_or_404(db, Lead, lead_id, "Lead")
    require_view(lead.owner_id, "lead")
    ensure_open(lead)
    me = require_transfer(lead.owner_id)
    transfer_lead(db, lead, data.to_user_id, data.note, me.id)
    db.commit()
    db.refresh(lead)
    return lead_detail(lead)


# ---------- the Unassigned Pool: one pooled lead to a Salesperson ----------

def pool_recipient(db: Session, user_id: int, approver=None) -> User:
    """Who a pooled lead can go to: an active Salesperson; for a Manager, only one who reports to them."""
    me = approver or acting_user()
    target = db.get(User, user_id)
    if target is None or not target.is_active or target.role != "Salesperson":
        raise HTTPException(status_code=400, detail="Choose an active Salesperson to assign the lead to")
    if not me.is_admin and target.reports_to_id != me.id:
        raise HTTPException(status_code=403, detail="You can assign leads only to Salespeople in your team "
                                                    "(who report to you)")
    return target


def assign_from_pool(db: Session, lead: Lead, target: User, actor_id: int, note: str | None,
                     request: LeadTransferRequest | None = None, quiet: bool = False) -> LeadTransfer:
    """Gives a pooled lead its first owner. The caller locked the lead (get_for_update) and checked who may do it.
    Only the owner changes: the stage, Created By and Created Date stay. The assignment time is saved, and the
    transfer history says who assigned it, to whom, when, and the request behind it. Every other pending request
    for the lead is closed, so a later approval can't overwrite the owner. The new owner is told once; emails follow
    each person's settings and go only after the save."""
    if lead.owner_id is not None:  # someone assigned it first (two Managers at once, or a request approved)
        raise pool_conflict(lead)
    ensure_open(lead)
    record = LeadTransfer(lead_id=lead.id, from_user_id=None, to_user_id=target.id, transferred_by_id=actor_id,
                          note=(note or "").strip() or None, request_id=request.id if request else None)
    db.add(record)
    lead.owner_id, lead.assigned_at = target.id, now()
    db.flush()
    db.refresh(lead)
    # a pooled lead has no follow-ups (none can be added there); any system task left over goes with it
    tasks = reassign_system_tasks(db, target.id, lead_id=lead.id)
    actor = db.get(User, actor_id)
    others = select(LeadTransferRequest).where(LeadTransferRequest.lead_id == lead.id,
                                               LeadTransferRequest.status == "Pending")
    if request is not None:
        others = others.where(LeadTransferRequest.id != request.id)
    for other in db.scalars(others).all():
        other.status, other.decided_by_id, other.decided_at = "Rejected", actor_id, now()
        other.decision_note = f"The lead was assigned to {target.full_name}"
        if other.requested_by_id != target.id:
            notify(db, other.requested_by_id, "Lead request closed",
                   f'Your request for lead "{lead.name}" was closed: it was assigned to {target.full_name}.',
                   link="/transfer-requests", category="assignment")
    # quiet (Assign for several selected leads): the new owner gets one summary from the caller instead of one per lead
    if target.id != actor_id and not quiet:
        # the same wording however the lead came in (upload, pool): who assigned it, or that the request was approved
        who = actor.full_name if actor else "Someone"
        said = (f"{who} approved your request for assignment: the lead is assigned to you." if request
                else f"{who} has assigned a new lead to you.")
        lines = [said, *lead_details(lead),
                 f'Assigned by: {actor.full_name if actor else "Someone"}', "",
                 *handover_lines(db, stage=lead.stage, tasks=tasks, lead_id=lead.id)]
        if record.note:
            lines.append(f"Note: {record.note}")
        notify(db, target.id, "New lead assigned to you", "\n".join(lines), link=f"/leads/{lead.id}",
               category="assignment")
    log_activity(db, actor_id, "Lead assigned", lead.name,
                 f"From the Unassigned Pool to {target.full_name}" + (f" • Request #{request.id}" if request else "")
                 + (f" • Note: {record.note}" if record.note else ""), record=("lead", lead.id))
    return record


@router.post("/{lead_id}/assign", response_model=schemas.LeadDetail)
def assign(lead_id: int, data: schemas.LeadAssign, db: Session = Depends(get_db)):
    """Give one lead from the Unassigned Pool to an active Salesperson: the Admin (anyone), or a Manager with
    Reassign owner (only the Salespeople who report to them). One lead per request: there is no bulk assign or
    claim. The lead is locked while this runs, so when two people assign it at the same moment one succeeds and the
    other gets 409 without changing the owner. Salespeople request a pooled lead instead (transfer requests)."""
    me = acting_user()
    if not manages_pool(me):
        raise HTTPException(status_code=403, detail='Only the Admin or a Manager with "Reassign owner" can assign '
                                                    "leads from the Unassigned Pool."
                                                    + (" You can request this lead instead." if me.role == "Salesperson" else ""))
    lead = get_for_update(db, Lead, lead_id, "Lead")
    if lead.owner_id is not None:
        raise pool_conflict(lead)
    target = pool_recipient(db, data.to_user_id)
    assign_from_pool(db, lead, target, me.id, data.note)
    db.commit()
    db.refresh(lead)
    return lead_detail(lead)


POOL_ASSIGN_ONLY = ('Only the Admin or a Manager with "Reassign owner" can assign leads from the Unassigned Pool.')


@router.post("/bulk-assign")
def bulk_assign(data: schemas.BulkAssign, db: Session = Depends(get_db)):
    """Assign the pooled leads ticked in the Leads list to one Salesperson (direct assignment, not a request): the
    Admin to any active Salesperson, a Manager with Reassign owner only to the active Salespeople who report to them,
    as Assign on one lead. Salespeople request pooled leads instead. Only the ids sent are used (up to 500).

    Each lead goes through the single Assign's own steps (assign_from_pool) under its own lock and its own save: it
    must still be in the pool and open when its turn comes; then it gets its owner, assignment time, Transfer History
    record and Activity Log line, and every pending request for it is closed (each requester told once). A lead that
    was assigned meanwhile is a conflict and keeps its new owner; one that can't be assigned is skipped with the
    reason; an unexpected failure saves nothing for that lead. The new owner gets one summary for the whole batch
    (as a bulk transfer does), not one notice per lead; emails follow each person's settings."""
    me = acting_user()
    if not manages_pool(me):
        raise HTTPException(status_code=403, detail=POOL_ASSIGN_ONLY
                            + (" You can request these leads instead." if me.role == "Salesperson" else ""))
    target = pool_recipient(db, data.to_user_id)  # an active Salesperson, and for a Manager one of their own
    note = (data.note or "").strip() or None
    done, conflicts, skipped, failed = [], [], [], []
    for lead_id in sorted(set(data.lead_ids)):  # one at a time, in id order (each locks only its own lead)
        found = db.get(Lead, lead_id)
        row = {"id": lead_id, "name": found.name if found is not None else f"Lead {lead_id}"}
        try:
            lead = get_for_update(db, Lead, lead_id, "Lead")
            if lead.owner_id is not None:  # owned (assigned meanwhile, or never pooled): its owner stays
                owner = lead.owner.full_name if lead.owner and can_view(lead.owner_id) else "another user"
                raise HTTPException(status_code=409, detail=f"Not in the Unassigned Pool any more: it belongs to {owner}")
            assign_from_pool(db, lead, target, me.id, note, quiet=True)
            db.commit()
        except HTTPException as exc:
            db.rollback()  # nothing of this lead is kept
            (conflicts if exc.status_code == 409 else skipped).append(row | {"reason": str(exc.detail)})
            continue
        except SQLAlchemyError:
            db.rollback()
            log.exception("Bulk assign: lead %s couldn't be saved", lead_id)
            failed.append(row | {"reason": "It couldn't be saved. Try again."})
            continue
        done.append(row)
    if done:
        count = len(done)
        names = ", ".join(d["name"] for d in done[:10]) + (f" and {count - 10} more" if count > 10 else "")
        lines = [assigned_text(me.full_name, count)]
        if note:
            lines.append(f"Note: {note}")
        notify(db, target.id, assigned_title(count), "\n".join(lines)[:500],
               link="/leads" if count != 1 else f"/leads/{done[0]['id']}", category="assignment")
        log_activity(db, me.id, "Leads assigned", f"{count} lead{'s' if count != 1 else ''}",
                     f"From the Unassigned Pool to {target.full_name}: {names}"
                     + (f" • {len(conflicts) + len(skipped) + len(failed)} not assigned" if conflicts or skipped or failed else ""))
        db.commit()
    return {"assigned": count if done else 0, "to": target.full_name, "done": done, "conflicts": conflicts,
            "skipped": skipped, "failed": failed}


# ---------- demo cancellation ----------

@router.post("/{lead_id}/cancel-demo", response_model=schemas.LeadDetail)
def cancel_demo(lead_id: int, data: schemas.CancelDemo, db: Session = Depends(get_db)):
    """Cancel a booked demo, with two choices:
    - reschedule_to: the demo moves to the new date, the lead stays at Demo and the demo reminders move with it
    - no new date: the lead goes back to Revisit and the demo reminders are removed. That is a stage change, so a
      reason (saved in the stage history) and the user's new task (instead of the system's follow-up call) are
      required."""
    lead = get_for_update(db, Lead, lead_id, "Lead")
    require_edit(lead.owner_id, "lead")
    ensure_owned(lead)
    if lead.stage != "Demo":
        raise HTTPException(status_code=400, detail="Only a lead at the Demo stage has a demo to cancel")
    reason = (data.reason or "").strip()
    if data.reschedule_to is None and not reason:
        raise HTTPException(status_code=422, detail=schemas.STAGE_NOTE_REQUIRED)
    if data.reschedule_to is None and data.task is None:
        raise HTTPException(status_code=422, detail=schemas.STAGE_TASK_REQUIRED)
    task_owner = stage_task_owner(db, data.task, lead.owner_id) if data.reschedule_to is None else None
    by = acting_user_id()
    was = lead.demo_date
    if data.reschedule_to is not None:
        new_date = future_demo(data.reschedule_to, "Choose a new demo date and time in the future")
        if was is not None and new_date == was:
            raise HTTPException(status_code=400, detail="The demo is already booked for that date and time")
        lead.demo_date = new_date
        note = f"Demo rescheduled to {demo_text(new_date)}" + (f": {reason}" if reason else "")
        record_stage_change(db, lead_id=lead.id, from_stage="Demo", to_stage="Demo", changed_by_id=by, note=note)
        if open_system_task(db, AUTO_TASKS["Demo"][0], lead_id=lead.id) is None:  # e.g. the demo task was ticked off
            create_auto_task(db, stage="Demo", owner_id=lead.owner_id, record_name=lead.name, lead_id=lead.id,
                             due_date=new_date)
        prep = schedule_demo_tasks(db, lead)  # moves "Conduct demo" and "Prepare for demo"
        lines = [f'Demo with "{lead.name}" is now on {demo_text(new_date, "%d %b %Y at %I:%M %p")}'
                 + (f" (was {demo_text(was)})." if was else "."), *task_line("Prep reminder", prep)]
        if reason:
            lines.append(f"Reason: {reason}")
        notify(db, lead.owner_id, "Lead demo rescheduled", "\n".join(lines), link=record_link(lead_id=lead.id))
        log_activity(db, by, "Demo rescheduled", lead.name,
                     (f"{demo_text(was)} → " if was else "") + demo_text(new_date), record=("lead", lead.id))
        db.commit()
        db.refresh(lead)
        return lead_detail(lead)
    lead.stage, lead.demo_date = "Revisit", None
    lead.revisit_date, lead.revisit_reason = data.task.due_date.replace(tzinfo=None), "Demo cancelled"
    note = "Demo cancelled" + (f": {reason}" if reason else "")
    record_stage_change(db, lead_id=lead.id, from_stage="Demo", to_stage="Revisit", changed_by_id=by, note=note)
    closed = auto_close_open_tasks(db, lead_id=lead.id)  # closes "Conduct demo" and "Prepare for demo"
    log_activity(db, by, "Demo cancelled", lead.name,
                 " • ".join(x for x in (f"Cancelled demo: {demo_text(was)}" if was else None, "Demo → Revisit",
                                        f"{closed} open task(s) closed automatically" if closed else None) if x),
                 record=("lead", lead.id))
    task = add_stage_task(db, data.task, owner_id=task_owner, record_owner_id=lead.owner_id, actor_id=by,
                          lead_id=lead.id)
    details = [f"Cancelled demo: {demo_text(was)}" if was else "No demo date was set"]
    if reason:
        details.append(f"Reason: {reason}")
    stage_notice(db, kind="Lead", stage="Revisit", record_name=lead.name, owner_id=lead.owner_id, actor_id=by,
                 lead_id=lead.id, task=task, details=details, title="Lead demo cancelled")
    db.commit()
    db.refresh(lead)
    return lead_detail(lead)


# ---------- stage change, Lost ----------

@router.put("/{lead_id}/stage", response_model=schemas.LeadDetail)
def change_stage(lead_id: int, data: schemas.LeadStageChange, db: Session = Depends(get_db)):
    """Move to any open stage (New, Nurturing, Revisit, Demo), also to correct a wrong stage. Revisit needs the date to
    come back (the new task is due then) and the reason. A note (saved in the history) and the user's
    new task are required. Old follow-ups are auto-closed; the new task takes the place of the system follow-up for
    the new stage. The demo reminders ("Conduct demo" at the demo and the day-before prep task) are still created
    and kept in step with the demo date when one is given."""
    lead = get_for_update(db, Lead, lead_id, "Lead")
    ensure_open(lead)
    if lead.stage == data.stage:
        raise HTTPException(status_code=400, detail=f"Lead {lead_id} is already at {data.stage}")
    require_edit(lead.owner_id, "lead")
    ensure_owned(lead)
    if data.stage == "Demo" and data.demo_date:  # in server time, and in the future
        data.demo_date = future_demo(data.demo_date)
    task_owner = stage_task_owner(db, data.task, lead.owner_id)
    lead.untouched = False  # someone is working on it now
    by = acting_user_id()

    if data.stage == "Revisit":  # "not now": when to come back and why; the new task is due on that day
        if data.revisit_date is None or data.revisit_reason is None:
            raise HTTPException(status_code=422, detail="Choose when to revisit the lead and why")
        revisit_on = data.revisit_date.replace(tzinfo=None, microsecond=0)
        if revisit_on.date() <= now().date():
            raise HTTPException(status_code=400, detail="Choose a revisit date after today")
        data.task.due_date = revisit_on
        data.task.reminder_at = data.task.reminder_at or revisit_on
    started_at = lead.stage
    if LEAD_FLOW.index(data.stage) > LEAD_FLOW.index(lead.stage):  # forward: no skipping (going back is allowed)
        lead.stage = confirm_skipped(db, flow=LEAD_FLOW, current=lead.stage, target_index=LEAD_FLOW.index(data.stage),
                                     completed=data.completed_stages, note=data.completed_note, by=by,
                                     lead_id=lead.id, what=data.stage, optional=LEAD_OPTIONAL_STAGES)
    old = lead.stage
    lead.stage = data.stage
    if data.stage == "Demo" and data.demo_date:
        lead.demo_date = data.demo_date
    if data.stage == "Revisit":
        lead.revisit_date, lead.revisit_reason = data.task.due_date, data.revisit_reason
    else:
        lead.revisit_date = lead.revisit_reason = None
    record_stage_change(db, lead_id=lead.id, from_stage=old, to_stage=data.stage, changed_by_id=by, note=data.note)
    closed = auto_close_open_tasks(db, lead_id=lead.id)
    task = add_stage_task(db, data.task, owner_id=task_owner, record_owner_id=lead.owner_id, actor_id=by,
                          lead_id=lead.id)
    details = []
    if data.stage == "Revisit":
        details.append(f"Revisit on: {lead.revisit_date:%d %b %Y} ({lead.revisit_reason})")
    if data.stage == "Demo":
        if data.demo_date:  # the demo-time reminder ("Conduct demo", kept in step with the demo date) stays
            create_auto_task(db, stage="Demo", owner_id=lead.owner_id, record_name=lead.name, lead_id=lead.id,
                             due_date=data.demo_date)
        prep = schedule_demo_tasks(db, lead)  # "Conduct demo" reminder + day-before prep task
        if lead.demo_date:
            details.append(f"Demo date: {demo_text(lead.demo_date)}")
        details += task_line("Prep reminder", prep)
    details.append(f"Note: {data.note}")
    stage_notice(db, kind="Lead", stage=data.stage, record_name=lead.name, owner_id=lead.owner_id,
                 actor_id=by, lead_id=lead.id, task=task, details=details)
    log_activity(db, by, "Lead stage changed", lead.name, " • ".join(x for x in (
        f"{started_at} → {data.stage}" + (" (earlier stages confirmed as done)" if old != started_at else ""),
        f"Demo: {demo_text(lead.demo_date)}" if data.stage == "Demo" and lead.demo_date else None,
        f"Revisit on: {lead.revisit_date:%d %b %Y}" if data.stage == "Revisit" and lead.revisit_date else None,
        f"{closed} open task(s) closed automatically" if closed else None) if x), record=("lead", lead.id))
    db.commit()
    db.refresh(lead)
    return lead_detail(lead)


@router.post("/{lead_id}/lost", response_model=schemas.LeadDetail)
def mark_lost(lead_id: int, data: schemas.MarkLost, db: Session = Depends(get_db)):
    """Close the lead as Lost from any open stage. A lost reason and notes are required (no new task)."""
    lead = get_for_update(db, Lead, lead_id, "Lead")
    ensure_open(lead)
    require_edit(lead.owner_id, "lead")
    ensure_owned(lead)
    lead.untouched = False  # someone is working on it now
    by = acting_user_id()
    old = lead.stage
    lead.stage = "Lost"
    lead.revisit_date = lead.revisit_reason = None
    lead.lost_reason = data.lost_reason
    lead.lost_notes = data.lost_notes
    lead.closed_at = now()
    record_stage_change(db, lead_id=lead.id, from_stage=old, to_stage="Lost", changed_by_id=by, note=data.lost_notes)
    closed = auto_close_open_tasks(db, lead_id=lead.id)
    log_activity(db, by, "Lead marked Lost", lead.name,
                 f"{old} → Lost • Reason: {data.lost_reason}" + (f" • {closed} open task(s) closed automatically"
                                                                  if closed else ""), record=("lead", lead.id))
    details = [f"Lost at stage: {old}", f"Reason: {data.lost_reason}", f"Notes: {data.lost_notes}"]
    stage_notice(db, kind="Lead", stage="Lost", record_name=lead.name, owner_id=lead.owner_id,
                 actor_id=by, lead_id=lead.id, details=details)
    db.commit()
    db.refresh(lead)
    return lead_detail(lead)


@router.post("/{lead_id}/unqualified", response_model=schemas.LeadDetail)
def mark_unqualified(lead_id: int, data: schemas.MarkUnqualified, db: Session = Depends(get_db)):
    """Close the lead as Unqualified (not eligible), from any open stage, like Salesforce "Closed - Not Converted".
    A reason and notes are required; open tasks are closed. The lead stays in the CRM (Unqualified Leads list) and can
    be reopened later if things change."""
    lead = get_for_update(db, Lead, lead_id, "Lead")
    ensure_open(lead)
    require_edit(lead.owner_id, "lead")
    ensure_owned(lead)
    lead.untouched = False
    by = acting_user_id()
    old = lead.stage
    lead.stage, lead.closed_at = "Unqualified", now()
    lead.unqualified_reason, lead.unqualified_notes = data.reason, data.notes
    lead.revisit_date = lead.revisit_reason = lead.demo_date = None
    record_stage_change(db, lead_id=lead.id, from_stage=old, to_stage="Unqualified", changed_by_id=by,
                        note=f"{data.reason}: {data.notes}")
    closed = auto_close_open_tasks(db, lead_id=lead.id)
    log_activity(db, by, "Lead marked Unqualified", lead.name,
                 f"{old} → Unqualified • Reason: {data.reason}" + (f" • {closed} open task(s) closed automatically"
                                                                   if closed else ""), record=("lead", lead.id))
    stage_notice(db, kind="Lead", stage="Unqualified", record_name=lead.name, owner_id=lead.owner_id, actor_id=by,
                 lead_id=lead.id, details=[f"Was at: {old}", f"Reason: {data.reason}", f"Notes: {data.notes}"])
    db.commit()
    db.refresh(lead)
    return lead_detail(lead)


@router.post("/{lead_id}/reopen", response_model=schemas.LeadDetail)
def reopen(lead_id: int, data: schemas.ReopenLead, db: Session = Depends(get_db)):
    """Bring an Unqualified lead back to New (Salesforce "recycle": e.g. the budget is there now). A note and the
    user's new task are required."""
    lead = get_for_update(db, Lead, lead_id, "Lead")
    require_view(lead.owner_id, "lead")
    if lead.stage != "Unqualified":
        raise HTTPException(status_code=400, detail="Only an Unqualified lead can be reopened")
    require_edit(lead.owner_id, "lead")
    ensure_owned(lead)
    task_owner = stage_task_owner(db, data.task, lead.owner_id)
    by = acting_user_id()
    lead.stage, lead.closed_at = LEAD_START, None
    lead.unqualified_reason = lead.unqualified_notes = None
    record_stage_change(db, lead_id=lead.id, from_stage="Unqualified", to_stage=LEAD_START, changed_by_id=by,
                        note=f"Reopened: {data.note}")
    task = add_stage_task(db, data.task, owner_id=task_owner, record_owner_id=lead.owner_id, actor_id=by,
                          lead_id=lead.id)
    stage_notice(db, kind="Lead", stage=LEAD_START, record_name=lead.name, owner_id=lead.owner_id, actor_id=by,
                 lead_id=lead.id, task=task, details=[f"Reopened: {data.note}"], title="Lead reopened")
    log_activity(db, by, "Lead reopened", lead.name, f"Unqualified → {LEAD_START}", record=("lead", lead.id))
    db.commit()
    db.refresh(lead)
    return lead_detail(lead)


# ---------- Convert ----------

@router.post("/{lead_id}/convert", response_model=schemas.ConvertResult)
def convert_lead(lead_id: int, data: schemas.ConvertLead, db: Session = Depends(get_db)):
    """Convert an open lead, like Salesforce: creates (or reuses) the Account, creates the Contact
    and the Opportunity. Lead tasks are auto-closed. The note is required (saved in the stage history of the lead and
    of the new opportunity), and so is the user's new task: it is linked to the new opportunity, instead of the
    system's 'Send proposal' task. Managers, Salespeople and the Admin can convert (record access is checked as for
    any edit); the opportunity, account and contact belong to the lead's owner."""
    lead = get_for_update(db, Lead, lead_id, "Lead")
    ensure_open(lead)
    require_edit(lead.owner_id, "lead")
    ensure_owned(lead)
    task_owner = stage_task_owner(db, data.task, lead.owner_id)  # the new opportunity's owner is the lead's
    lead.untouched = False  # someone is working on it now
    # Convert comes after Demo: every required stage up to Demo must be done (or confirmed as done)
    lead.stage = confirm_skipped(db, flow=LEAD_FLOW, current=lead.stage, target_index=len(LEAD_FLOW),
                                 completed=data.completed_stages, note=data.completed_note, by=acting_user_id(),
                                 lead_id=lead.id, what="converting", optional=LEAD_OPTIONAL_STAGES)
    require_edit(lead.owner_id, "lead")
    by = acting_user_id()

    # no duplicates: the company's existing account and the person's existing contact are reused
    if data.account_id is not None:
        account = get_or_404(db, Account, data.account_id, "Account")
    else:
        account = find_account(db, lead.company or lead.name, lead.company_website)  # same name or same website
    reused_account = account is not None
    if account is None:
        account = Account(
            name=lead.company or lead.name, industry=lead.industry, phone=lead.phone, owner_id=lead.owner_id,
            website=lead.company_website, linkedin_url=lead.company_linkedin_url, address=lead.location,
            annual_revenue=lead.annual_revenue, currency=lead.currency, employees=lead.employees,
        )
        db.add(account)
        db.flush()

    contact = find_contact(db, account.id, email=lead.email, first_name=lead.first_name, last_name=lead.last_name)
    reused_contact = contact is not None
    if contact is None:  # a new contact: its email can't already belong to a contact on another account
        ensure_email_free_for_contact(db, lead.email, account)
    opportunity_name = (data.opportunity_name or "").strip() or default_name(account.name)
    # the same person at the same company can't have the same open opportunity twice (one salesperson per deal)
    ensure_no_duplicate(db, account, contact, opportunity_name)
    if contact is None:
        contact = Contact(
            salutation=lead.salutation,
            first_name=lead.first_name,
            last_name=lead.last_name,
            job_title=lead.title,
            email=lead.email,
            phone=lead.phone,
            phone_country=lead.phone_country,  # the lead's Region goes with its phone (empty stays empty)
            linkedin_url=lead.linkedin_url,
            account_id=account.id,
            owner_id=lead.owner_id,
        )
        db.add(contact)
        db.flush()

    opportunity = Opportunity(
        name=opportunity_name,
        stage="Opportunity",
        probability=STAGE_PROBABILITY["Opportunity"],
        expected_value=data.expected_value,
        currency=data.currency or lead.currency or DEFAULT_CURRENCY,
        expected_close_date=data.expected_close_date or (date.today() + timedelta(days=30)),
        account_id=account.id,
        primary_contact_id=contact.id,
        lead_id=lead.id,
        owner_id=lead.owner_id,
    )
    db.add(opportunity)
    db.flush()

    # emails sent to the lead stay visible on the new opportunity, contact and account (like Salesforce)
    db.execute(
        update(Email).where(Email.lead_id == lead.id)
        .values(opportunity_id=opportunity.id, contact_id=contact.id, account_id=account.id)
    )
    closed = auto_close_open_tasks(db, lead_id=lead.id)
    old = lead.stage
    lead.stage = "Converted"
    lead.converted_at = now()
    record_stage_change(db, lead_id=lead.id, from_stage=old, to_stage="Converted", changed_by_id=by, note=data.note)
    record_stage_change(db, opportunity_id=opportunity.id, from_stage=None, to_stage="Opportunity", changed_by_id=by,
                        note=data.note)
    task = add_stage_task(db, data.task, owner_id=task_owner, record_owner_id=opportunity.owner_id, actor_id=by,
                          opportunity_id=opportunity.id)
    details = [f"Converted from lead: {lead.name}",
               f"Account: {account.name}" + (" (existing account)" if reused_account else ""),
               f"Contact: {contact.full_name}" + (" (existing contact)" if reused_contact else "")]
    if opportunity.expected_value is not None:
        details.append(f"Amount: ${opportunity.expected_value:,.2f}")
    details.append(f"Close date: {opportunity.expected_close_date:%d %b %Y}")
    details += task_line("Close date reminder", schedule_close_date_task(db, opportunity))
    details.append(f"Note: {data.note}")
    stage_notice(db, kind="Opportunity", stage="Opportunity", record_name=opportunity.name, owner_id=lead.owner_id,
                 actor_id=by, opportunity_id=opportunity.id, task=task, details=details)
    log_activity(db, by, "Lead converted", lead.name, " • ".join([
        f"Opportunity: {opportunity.name}",
        f"Account: {account.name} ({'existing' if reused_account else 'new'})",
        f"Contact: {contact.full_name} ({'existing' if reused_contact else 'new'})",
        *([f"{closed} open task(s) closed automatically"] if closed else [])]), record=("lead", lead.id))
    db.commit()
    for record in (lead, account, contact, opportunity, task):
        db.refresh(record)
    return {
        "lead": lead_out(lead),
        "account": account_out(account),
        "contact": contact_out(contact),
        "opportunity": opportunity_out(opportunity),
        "tasks_auto_closed": closed,
        "new_task": task_out(task) if task else None,
        "reused": {"account": reused_account, "contact": reused_contact},
    }


# ---------- delete ----------

@router.delete("/{lead_id}")
def delete_lead(lead_id: int, db: Session = Depends(get_db)):
    """Delete a lead that is not converted: its owner, a Manager or the Admin.
    Its tasks, notes, emails and stage history go with it. The Admin and the Managers are told,
    and it is recorded in the Activity Log (name, company, email, owner, stage)."""
    lead = get_or_404(db, Lead, lead_id, "Lead")
    me = require_edit(lead.owner_id, "lead")
    name, summary, owner_id = delete_one(db, lead, me.id)
    # the Admin and Managers, and the owner when someone else deleted it
    told = db.scalars(select(User).where(or_(User.effective_role.in_(("Admin", "Manager")), User.id == owner_id),
                                          User.is_active.is_(True), User.id != me.id)).all()
    for user in told:  # on the bell only (no email); the Assistant's Delete lead comes here too
        notify(db, user.id, "Lead deleted", f'Lead "{name}" was deleted by {me.full_name}.\n{summary}', link="/leads",
               email=False)
    db.commit()
    return {"message": f'Lead "{name}" was deleted.'}


def delete_one(db: Session, lead: Lead, actor_id: int) -> tuple[str, str, int]:
    """Deletes a lead that is not converted, with its tasks, notes, emails and history, and logs it. A copy of the lead
    and its notes is kept in Deleted Leads (app/routers/deleted_leads.py), to restore it to the Unassigned Pool.
    Permission is checked by the caller. Returns (name, summary, owner id) for the notifications."""
    if lead.stage == "Converted" or lead.opportunity is not None:
        raise HTTPException(status_code=400, detail="A converted lead can't be deleted: it has an opportunity.")
    owner = lead.owner.full_name if lead.owner else ("Unassigned Pool" if lead.owner_id is None else "Unknown")
    summary = " • ".join(x for x in (lead.company, lead.email, f"Owner: {owner}", f"Stage: {lead.stage}") if x)
    name = lead.name
    owner_id = lead.owner_id
    keep_copy(db, lead, owner, actor_id)  # Leads > Deleted Leads can restore it
    email_ids = select(Email.id).where(Email.lead_id == lead.id)
    db.execute(delete(EmailAttachment).where(EmailAttachment.email_id.in_(email_ids)))
    db.execute(delete(Email).where(Email.lead_id == lead.id))
    task_ids = select(Task.id).where(Task.lead_id == lead.id)
    db.execute(delete(Notification).where(Notification.task_id.in_(task_ids)))
    db.execute(delete(Notification).where(Notification.link == record_link(lead_id=lead.id)))
    for model in (Task, Note, StageHistory, LeadTransfer):  # transfer history too, or a transferred lead can't be deleted
        db.execute(delete(model).where(model.lead_id == lead.id))
    db.expire(lead)
    db.delete(lead)
    log_activity(db, actor_id, "Lead deleted", name,
                 " • ".join(x for x in summary.split(" • ") if "@" not in x))  # no customer email in the log
    return name, summary, owner_id


@router.get("/{lead_id}/history", response_model=list[schemas.StageHistoryOut])
def lead_history(lead_id: int, db: Session = Depends(get_db)):
    lead = get_or_404(db, Lead, lead_id, "Lead")
    require_view(lead.owner_id, "lead")
    return [history_out(h) for h in sorted(lead.history, key=lambda h: h.id)]
