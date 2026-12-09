"""The Outreach Agent for CRM records: the email that fits a lead's or opportunity's stage, ready to review and send.

Which email (record_options):
  - a New lead: the agent's cold email (A1);
  - a Nurturing or Revisit lead with an earlier email in the CRM: the agent's follow up (A2) to that email;
  - otherwise, and for every opportunity stage: the four stage emails of email_options (Demo: confirm the demo,
    Proposal: check on the proposal, Won: thank them, ...), written by the drafting model (ai_email).
The user can switch to any other option for the record. Nothing is sent here: the panel shows the draft, the user
edits and ticks it, and POST /api/emails sends it by SMTP and saves it on the record.

Also the Email Campaigns template (campaign_draft): the agent's cold email with {first_name} and {company}, which
campaigns fill for each recipient.
"""
import random
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import ai_email, email_options, mailer
from app.database import get_db
from app.models import Contact, Email, Lead, Opportunity, Task
from app.routers import outreach
from app.security import acting_user, require, require_view
from app.services import get_or_404

router = APIRouter(tags=["AI Outreach"])

COLD, FOLLOW_UP = "cold_email", "follow_up"
AGENT_LABELS = {COLD: "Cold email (A1)", FOLLOW_UP: "Follow up email (A2)"}
FOLLOW_UP_STAGES = ("Nurturing", "Revisit")


class RecordDraft(BaseModel):
    record_field: str = Field(pattern="^(lead_id|opportunity_id)$")
    record_id: int = Field(gt=0)
    option_id: str | None = Field(default=None, max_length=64)  # empty: the stage's own email
    timezone: str = Field(default="UTC", max_length=80)


def last_email(db: Session, field: str, record_id: int) -> Email | None:
    """The last email the CRM sent on this record (what a follow up refers back to)."""
    return db.scalars(select(Email).where(getattr(Email, field) == record_id, Email.status == "Sent")
                      .order_by(Email.sent_at.desc(), Email.id.desc()).limit(1)).first()


def record_options(db: Session, field: str, record) -> list[str]:
    """The emails offered for this record, the stage's own first."""
    stage = record.stage
    options = list(email_options.option_ids(stage))
    if field == "lead_id" and stage == "New":
        return [COLD, *options]
    if field == "lead_id" and stage in FOLLOW_UP_STAGES and last_email(db, field, record.id):
        return [FOLLOW_UP, *options]
    return options


def option_label(option_id: str) -> str:
    return AGENT_LABELS.get(option_id) or email_options.OPTIONS[option_id].label


def recipient(db: Session, field: str, record) -> tuple[str, str]:
    """(email, first name) of who the email goes to: the lead, or the opportunity's primary contact."""
    if field == "lead_id":
        return record.email or "", record.first_name or ""
    contact = db.get(Contact, record.primary_contact_id) if record.primary_contact_id else None
    return (contact.email or "", contact.first_name or "") if contact else ("", "")


async def agent_email(db: Session, lead: Lead, option_id: str, timezone: str) -> dict:
    """The Outreach Agent's cold email or follow up for this lead (outreach.generate, with its rules and checks)."""
    data = outreach.Generate(lead_id=lead.id, command_code="AI1" if option_id == COLD else "AI2", timezone=timezone)
    if option_id == FOLLOW_UP:
        earlier = last_email(db, "lead_id", lead.id)
        data.previous_message = f"Subject: {earlier.subject}\n\n{earlier.body}"[:5000] if earlier else ""
    draft = await outreach.generate(data, db)
    return {"subject": draft["subject"], "body": draft["body"], "notes": draft.get("notes") or []}


async def stage_email(db: Session, field: str, record, option_id: str) -> dict:
    """One of the stage's emails, written by the drafting model (the same drafting as the record's email composer)."""
    request = ai_email.DraftRequest(record_field=field, record_id=record.id, action="stage", option_id=option_id)
    me = acting_user()
    context = {"record_type": "Lead" if field == "lead_id" else "Opportunity", "name": record.name,
               "current_stage": record.stage}
    if field == "lead_id":
        context.update(first_name=record.first_name, last_name=record.last_name or None, company=record.company)
    else:
        contact = db.get(Contact, record.primary_contact_id) if record.primary_contact_id else None
        if contact is not None:
            context.update(first_name=contact.first_name, last_name=contact.last_name or None)
    draft = await ai_email.generate_draft(request, context, me.full_name, me.email)
    return {"subject": draft.subject, "body": draft.body, "notes": []}


@router.post("/api/outreach/record-draft")
async def record_draft(data: RecordDraft, db: Session = Depends(get_db)):
    """The email for one lead or opportunity, chosen by its stage (or the option picked), ready to review.
    A record that can't get a draft (no email address, not assigned, missing details) answers 4xx with the reason."""
    require("send_emails")
    model, label = (Lead, "Lead") if data.record_field == "lead_id" else (Opportunity, "Opportunity")
    record = get_or_404(db, model, data.record_id, label)
    require_view(record.owner_id, label.lower())
    if not record.owner_id:
        raise HTTPException(400, "Assign this lead before emailing it.")
    to, first_name = recipient(db, data.record_field, record)
    if not to:
        raise HTTPException(422, "No email address: add one to the " + (
            "lead" if data.record_field == "lead_id" else "opportunity's primary contact") + " first.")
    options = record_options(db, data.record_field, record)
    option_id = data.option_id or options[0]
    if option_id not in options:
        raise HTTPException(422, "Choose one of the emails offered for this stage.")
    notes: list[str] = []
    if option_id in (COLD, FOLLOW_UP):
        try:
            draft = await agent_email(db, record, option_id, data.timezone)
        except HTTPException as exc:
            # the cold email needs the company website and job title, and an AI model; the stage's own email doesn't
            fallback = next(o for o in options if o not in (COLD, FOLLOW_UP))
            reason = str(exc.detail).strip().rstrip(".")
            notes.append(f"No {option_label(option_id).split(' (')[0].lower()}: {reason[:1].lower()}{reason[1:]}. "
                         f"This is the stage email \"{option_label(fallback)}\" instead.")
            option_id = fallback
            draft = await stage_email(db, data.record_field, record, option_id)
    else:
        draft = await stage_email(db, data.record_field, record, option_id)
    return {
        "record_field": data.record_field, "record_id": record.id, "name": record.name,
        "company": record.company if data.record_field == "lead_id" else (record.account.name if record.account else ""),
        "stage": record.stage, "to": to, "first_name": first_name,
        "option_id": option_id, "label": option_label(option_id),
        "options": [{"option_id": o, "label": option_label(o)} for o in options],
        "subject": draft["subject"], "body": draft["body"], "notes": [*notes, *draft["notes"]],
        "mode": ai_email.mode(),
    }


# ---------- Email Campaigns: the agent's cold email as a template ----------

class CampaignDraft(BaseModel):
    timezone: str = Field(default="UTC", max_length=80)


@router.post("/api/outreach/campaign-draft")
async def campaign_draft(data: CampaignDraft, db: Session = Depends(get_db)):
    """A campaign email in the Outreach Agent's cold email style (an approved angle, a sourced statistic, the five
    service lines and a 30 minute call), with {first_name} and {company} filled in for each recipient when sent."""
    require("send_emails")
    me = acting_user()
    runs = outreach.recent_runs(db)
    last = next((r["angle"] for r in runs if r.get("angle") in outreach.ANGLES), None)
    angle = outreach.ANGLES[(outreach.ANGLES.index(last) + 1) % len(outreach.ANGLES)] if last else random.choice(outreach.ANGLES)
    stat_id = random.randrange(len(outreach.STATS))
    stat = outreach.STATS[stat_id]
    request = outreach.Generate(command_code="AI1", timezone=data.timezone, prospect_first_name="{first_name}",
                                prospect_company="{company}", sender_name=me.full_name,
                                sender_company=mailer.company_name())
    try:
        day = outreach.local_day(data.timezone)
    except Exception:  # noqa: BLE001 - an unknown timezone: today in UTC
        day = outreach.local_day("UTC")
    context = outreach.request_context(None, request, stat, day, angle)
    pieces = outreach.fallback_pieces(context)
    try:  # the model's opening question and value line, when a model is set up and gives usable ones
        found = outreach.model_pieces(await outreach.generate_with_model(context), context)
        pieces.update({k: v for k, v in found.items() if v and k != "subject_topic"})
    except Exception:  # noqa: BLE001 - no model, a timeout or an unusable answer: the agent's own pieces
        pass
    subject, body = outreach.build_message(pieces, context, stat_id, stat)
    return {"subject": subject, "body": body, "angle": angle, "stat_source": stat[0]}


# ---------- the Leads list: each lead's last completed task and next task ----------

def task_summaries(db: Session, lead_ids: list[int]) -> dict[int, dict]:
    """{lead id: {"last_done", "last_done_at", "next", "next_due", "next_overdue", "emails_sent"}} for the list."""
    if not lead_ids:
        return {}
    out = {lead_id: {"last_done": None, "last_done_at": None, "next": None, "next_due": None, "next_overdue": False,
                     "emails_sent": 0} for lead_id in lead_ids}
    done = db.execute(select(Task.lead_id, Task.title, Task.completed_at)
                      .where(Task.lead_id.in_(lead_ids), Task.status == "Done", Task.completed_at.is_not(None))
                      .order_by(Task.lead_id, Task.completed_at.desc())).all()
    for lead_id, title, at in done:
        if out[lead_id]["last_done"] is None:
            out[lead_id].update(last_done=title, last_done_at=at)
    now = datetime.now()
    upcoming = db.execute(select(Task.lead_id, Task.title, Task.due_date)
                          .where(Task.lead_id.in_(lead_ids), Task.status == "Open")
                          .order_by(Task.lead_id, Task.due_date)).all()
    for lead_id, title, due in upcoming:
        if out[lead_id]["next"] is None:
            out[lead_id].update(next=title, next_due=due, next_overdue=bool(due and due < now))
    for lead_id, count in db.execute(select(Email.lead_id, func.count()).where(Email.lead_id.in_(lead_ids),
                                                                                Email.status == "Sent")
                                     .group_by(Email.lead_id)).all():
        out[lead_id]["emails_sent"] = count
    return out
