"""No activity: open leads and opportunities nobody has touched for IDLE_DAYS days, for the "No Activity (3+ Days)"
list views (Leads: the server's "idle" view, routers/lead_files.py; Opportunities: each row's idle flag).

A record is idle when, for IDLE_DAYS days, nothing happened on it: no change to the record (stage, fields, owner),
no note, no task added, changed or done, and no email sent. Only open records with an owner count (open lead stages,
open opportunity stages; the Unassigned Pool is not anyone's to follow up).

Nothing is sent about it: the daily "No activity for 3+ days" summary (bell and email) was removed. Summaries sent
before stay where they are (notifications are not deleted).
"""
from datetime import datetime, timedelta

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session

from app.constants import LEAD_OPEN_STAGES, OPPORTUNITY_OPEN_STAGES
from app.models import Email, Lead, Note, Opportunity, Task
from app.services import now

IDLE_DAYS = 3
IDLE_VIEW = "No Activity (3+ Days)"  # the list view (Leads and Opportunities)


def idle_condition(model, cutoff: datetime):
    """SQL: an open, owned lead or opportunity with no change, note, task or email since cutoff."""
    lead = model is Lead
    key = Note.lead_id if lead else Note.opportunity_id
    task_key = Task.lead_id if lead else Task.opportunity_id
    email_key = Email.lead_id if lead else Email.opportunity_id
    conditions = [
        model.stage.in_(LEAD_OPEN_STAGES if lead else OPPORTUNITY_OPEN_STAGES),
        model.owner_id.is_not(None),
        model.created_at < cutoff,
        or_(model.updated_at.is_(None), model.updated_at < cutoff),
        ~exists().where(key == model.id, Note.created_at >= cutoff),
        ~exists().where(task_key == model.id, or_(Task.created_at >= cutoff, Task.updated_at >= cutoff,
                                                  Task.completed_at >= cutoff)),
        ~exists().where(email_key == model.id, Email.sent_at >= cutoff),
    ]
    if lead:
        conditions.append(or_(Lead.assigned_at.is_(None), Lead.assigned_at < cutoff))
    return and_(*conditions)


def cutoff_now() -> datetime:
    return now() - timedelta(days=IDLE_DAYS)


def idle_ids(db: Session, model, ids: list[int]) -> set[int]:
    """Which of these records are idle now (for the No Activity (3+ Days) list view)."""
    if not ids:
        return set()
    return set(db.scalars(select(model.id).where(model.id.in_(ids), idle_condition(model, cutoff_now()))).all())
