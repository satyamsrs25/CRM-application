"""The business Activity Log (table activity_log): who did what to which record, and when. It is separate from the
technical server logs (app/logs.py), which are for debugging and never shown in the app.

Writing: services.log_activity(db, actor_id, action, target, details, record=("lead", 12)).
- The line is added to the same database session as the change, so it is saved with it and disappears when the
  change is rolled back: a failed action never shows as done.
- actor_id None means System (an automatic change: a campaign finishing, an unsubscribe link, the clean-up job).
- An action done through the AI Assistant says so in its details (via_ai), and the Assistant then writes no second
  line for it.
- Details are short and safe: field names rather than old and new values, reasons from pick lists, counts. Never
  passwords, tokens, AI prompts, email bodies, attachment contents or customers' email addresses and phone numbers.

Reading (GET /api/activity, the Activity Log page) is for the Admin and Managers only:
- categories come from the action's wording (RULES), the same in Python and in SQL, so entries saved before this
  version are grouped too without being changed;
- times are stored like every other timestamp in the app: the server's local time, without a zone (the API and
  PostgreSQL share TZ). They are sent with the server's UTC offset and shown in the business time zone (IST), and the
  date filters use IST days;
- a record is linked only when it still exists and the viewer may open it.
"""
import os
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo

from sqlalchemy import case, select

CATEGORIES = {
    "leads": "Leads",
    "opportunities": "Opportunities",
    "tasks": "Tasks & Notes",
    "accounts": "Accounts & Contacts",
    "campaigns": "Emails & Campaigns",
    "transfers": "Transfers & Assignments",
    "data": "Uploads & Downloads",
    "access": "Users & Access",
    "ai": "AI Assistant",
    "records": "Other",
}
ACCESS_ACTIONS = ("User added", "User details changed", "User activated", "User deactivated", "Role changed",
                  "Password reset", "Permission changed", "Team access given", "Team access removed", "Manager changed",
                  "Password set", "Password reset by user", "Password reset link sent", "Password setup link sent")
# (category, how the action is matched, text): the first match wins. Kept as plain prefixes / suffixes / names so
# the same rules run in SQL (category_sql) for filtering and counting.
RULES = (
    ("ai", "prefix", "AI Assistant"),
    ("data", "suffix", " uploaded"),
    ("data", "suffix", " downloaded"),
    ("access", "exact", ACCESS_ACTIONS),
    ("transfers", "exact", ("Records transferred",)),
    ("transfers", "suffix", " reassigned"),
    ("transfers", "suffix", " transferred"),
    ("transfers", "suffix", " assigned"),
    ("transfers", "prefix", "Lead transfer"),
    ("transfers", "prefix", "Lead request"),  # "Lead request approved", "Lead requested from the Unassigned Pool"
    ("transfers", "prefix", "Leads requested"),
    ("campaigns", "prefix", "Campaign"),
    ("campaigns", "prefix", "Email"),
    ("campaigns", "prefix", "Lead email"),
    ("campaigns", "prefix", "Lead subscribed"),
    ("campaigns", "prefix", "Lead unsubscribed"),
    ("leads", "prefix", "Lead"),  # also "Leads ..."
    ("leads", "prefix", "Demo"),
    ("leads", "prefix", "Deleted leads"),
    ("opportunities", "prefix", "Opportunit"),
    ("opportunities", "prefix", "Attachment"),
    ("opportunities", "prefix", "Files attached"),
    ("tasks", "prefix", "Task"),
    ("tasks", "prefix", "Note"),
    ("accounts", "prefix", "Account"),
    ("accounts", "prefix", "Contact"),
)
DEFAULT_CATEGORY = "records"


def category_of(action: str) -> str:
    for category, how, text in RULES:
        if (how == "exact" and action in text or how == "prefix" and action.startswith(text)
                or how == "suffix" and action.endswith(text)):
            return category
    return DEFAULT_CATEGORY


def category_sql(column):
    """The same rules as category_of, as a SQL CASE over the action column."""
    whens = []
    for category, how, text in RULES:
        if how == "exact":
            whens.append((column.in_(text), category))
        else:
            whens.append((column.like(f"{text}%" if how == "prefix" else f"%{text}"), category))
    return case(*whens, else_=DEFAULT_CATEGORY)


# ---------- safe details ----------

FIELD_LABELS = {"phone_country": "region", "company_website": "company website", "linkedin_url": "LinkedIn profile",
                "company_linkedin_url": "company LinkedIn", "annual_revenue": "turnover", "employees": "headcount",
                "expected_value": "amount", "expected_close_date": "close date", "primary_contact_id": "contact",
                "due_date": "due date", "reminder_at": "reminder", "demo_date": "demo date", "source_detail": "source"}


def changed_fields(record, changes: dict, skip=("owner_id",)) -> list[str]:
    """The names (never the values) of the fields a save really changes; call it before the changes are applied."""
    return [FIELD_LABELS.get(field, field.replace("_", " ")) for field, value in changes.items()
            if field not in skip and getattr(record, field, None) != value]


def name_list(names: list[str], limit: int = 10) -> str:
    shown = ", ".join(names[:limit])
    return shown + (f" and {len(names) - limit} more" if len(names) > limit else "")


def bulk_details(done_names: list[str], skipped: list, prefix: str | None = None) -> str:
    """One summary line for a bulk action: what was done, and how many were skipped (a partial result says so)."""
    parts = [prefix] if prefix else []
    parts.append(name_list(done_names))
    if skipped:
        parts.append(f"{len(skipped)} skipped (not allowed, not found or already done)")
    return " • ".join(p for p in parts if p)


# ---------- times ----------

def server_zone() -> tzinfo:
    """The zone the server's naive timestamps are in: TZ (set for the API and PostgreSQL alike), else the local one."""
    name = os.getenv("TZ", "").strip()
    if name:
        try:
            return ZoneInfo(name)
        except (KeyError, ValueError):
            pass
    return datetime.now().astimezone().tzinfo


def display_zone() -> tuple[tzinfo, str]:
    from app.services import BUSINESS_TIMEZONE, BUSINESS_TZ_NAME
    return BUSINESS_TIMEZONE, BUSINESS_TZ_NAME


def aware(value: datetime | None) -> datetime | None:
    """A stored timestamp with the server's offset (e.g. 2026-12-03T00:45:34-05:00): one moment, read the same by
    every browser. Whole seconds."""
    if value is None:
        return None
    return value.replace(microsecond=0, tzinfo=server_zone())


def day_start(day: date) -> datetime:
    """Midnight at the start of a display-zone (IST) day, as a naive server-local time to compare with created_at."""
    zone, _ = display_zone()
    return datetime.combine(day, time(), zone).astimezone(server_zone()).replace(tzinfo=None)


def day_range(date_from: date | None, date_to: date | None) -> tuple[datetime | None, datetime | None]:
    """[start, end) for From and To days (both included), in the display zone."""
    return (day_start(date_from) if date_from else None,
            day_start(date_to + timedelta(days=1)) if date_to else None)


# ---------- whose lines a Manager sees ----------

# Automatic (System) lines a Manager sees when the record belongs to their team: a campaign finishing used to be
# written under the person who made the campaign, so the Manager saw it; it is now a System line, shown to that
# Manager the same way (by the campaign's maker). Every other System line stays with the Admin.
TEAM_SYSTEM_ACTIONS = ("Campaign completed",)


def scope_condition(scope: set[int] | None):
    """The lines a viewer may see, as one SQL condition (None: everyone's, no condition). For a Manager (scope = them
    and their team): lines done by one of them, plus the System lines in TEAM_SYSTEM_ACTIONS about a campaign one of
    them made. The same condition limits the rows, the counts, the filters' choices and the search."""
    if scope is None:
        return None
    from sqlalchemy import and_, or_
    from app.models import ActivityLog, Campaign
    team_campaigns = select(Campaign.id).where(Campaign.created_by_id.in_(scope))
    return or_(ActivityLog.actor_id.in_(scope),
               and_(ActivityLog.actor_id.is_(None), ActivityLog.action.in_(TEAM_SYSTEM_ACTIONS),
                    ActivityLog.record_type == "campaign", ActivityLog.record_id.in_(team_campaigns)))


# ---------- record links (only for records that exist and that the viewer may open) ----------

def _record_models():
    from app.models import Account, Campaign, Contact, Lead, Opportunity, Task
    return {"lead": (Lead, "/leads/{}"), "opportunity": (Opportunity, "/opportunities/{}"),
            "account": (Account, "/accounts/{}"), "contact": (Contact, "/contacts/{}"),
            "task": (Task, "/tasks?task={}"), "campaign": (Campaign, "/campaigns/{}")}


def record_links(db, pairs, scope: set[int] | None) -> dict[tuple[str, int], str]:
    """{(type, id): app path} for the records the viewer may open: one query per record type, never one per row.
    Records follow the usual visibility (security.visible). Campaigns: made by someone in the viewer's Activity Log
    scope, and openable by the viewer like on the campaign page (its maker, anyone who sees team records, the Admin).
    Deleted records get no link."""
    from app.security import acting_user, visible
    models = _record_models()
    wanted: dict[str, set[int]] = {}
    for kind, record_id in pairs:
        if kind in models and record_id:
            wanted.setdefault(kind, set()).add(record_id)
    links = {}
    for kind, ids in wanted.items():
        model, path = models[kind]
        query = select(model.id).where(model.id.in_(ids))
        if kind == "campaign":
            if scope is not None:
                query = query.where(model.created_by_id.in_(scope))
            me = acting_user()
            if not (me.is_admin or me.sees_team):
                query = query.where(model.created_by_id == me.id)
        else:
            query = visible(query, model)
        for record_id in db.scalars(query):
            links[(kind, record_id)] = path.format(record_id)
    return links


# ---------- the AI Assistant ----------

_via_ai: ContextVar[list | None] = ContextVar("audit_via_ai", default=None)
VIA_AI = "via AI Assistant"


@contextmanager
def via_ai():
    """While an AI Assistant tool runs: the business entries it writes say "via AI Assistant", and the list it yields
    tells the Assistant whether any were written (so it writes no second, generic line)."""
    written: list = []
    token = _via_ai.set(written)
    try:
        yield written
    finally:
        _via_ai.reset(token)


def mark_ai(details: str | None) -> str | None:
    written = _via_ai.get()
    if written is None:
        return details
    written.append(1)
    return f"{details} • {VIA_AI}" if details else VIA_AI
