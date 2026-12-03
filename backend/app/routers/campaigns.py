"""Email campaigns (one email to many leads) and the lead's email status.

Who can do what:
  - Send email campaigns permission (Managers and Salespersons by default): make a campaign for the leads they can see.
    A Salesperson's campaign only reaches their own leads (unless they have team access).
  - The person who made a campaign, a Manager or the Admin can pause, resume or cancel it.
Recipients: leads (Leads > select > Actions > Email Campaign) and/or email addresses typed in on New Campaign, for
people who aren't in the CRM (a typed address that belongs to a lead the user can see is treated as that lead).
Unsubscribed and invalid addresses are always left out (see app/campaigns.py for the sending rules and limits).
The unsubscribe page (/api/public/unsubscribe) needs no login: it's opened from the link in the email.
Open and click tracking (app/tracking.py): the Admin allows it (GET/PUT /api/campaigns/tracking); a campaign asks for
it on New Campaign (track_opens / track_clicks); the campaign's page shows the signals to whoever may see the campaign.
The tracking image and links (/api/public/t/...) need no login and only record a signal: they never change a lead,
a request or an email preference.
"""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app import ai_email, campaigns as engine, tracking
from app.constants import LEAD_OPEN_STAGES, LEAD_STAGES
from app.database import SessionLocal, get_db
from app.models import Campaign, CampaignRecipient, EmailAddress, Lead
from app.security import acting_user, campaign_leads, may_campaign_to, require, require_edit, visible
from app.services import log_activity, notify, now

router = APIRouter(prefix="/api/campaigns", tags=["Email campaigns"])
leads_router = APIRouter(prefix="/api/leads", tags=["Email campaigns"])
public = APIRouter(prefix="/api/public", tags=["Email campaigns"])

MAX_RECIPIENTS = 20_000
MAX_CC = 10  # Cc addresses on a campaign (each email of the campaign is copied to them)


class TypedEmail(BaseModel):
    """An address typed in on New Campaign (name and company are optional: they fill {first_name} and {company})."""
    email: str = Field(max_length=255)
    name: str | None = Field(None, max_length=101)
    company: str | None = Field(None, max_length=200)


class Audience(BaseModel):
    """Who gets it: the leads ticked in the Leads list (lead_ids) and/or typed-in addresses (emails).
    With neither, every lead in `stages` (the stage picker, switched off in the app for now: see NewCampaign)."""
    lead_ids: list[int] = Field(default_factory=list, max_length=MAX_RECIPIENTS)
    emails: list[TypedEmail] = Field(default_factory=list, max_length=MAX_RECIPIENTS)
    stages: list[str] = Field(default_factory=list)   # empty = all open stages
    owner_id: int | None = None                       # only this owner's leads (Managers)

    @field_validator("stages")
    @classmethod
    def _stages(cls, value):
        unknown = [s for s in value if s not in LEAD_STAGES]
        if unknown:
            raise ValueError(f"Unknown stage: {', '.join(unknown)}")
        return value


class CampaignIn(Audience):
    name: str = Field(min_length=2, max_length=150)
    subject: str = Field(min_length=2, max_length=200)
    body: str = Field(min_length=10, max_length=20_000)
    send_at: datetime | None = None  # empty = now
    cc: list[str] = Field(default_factory=list, max_length=MAX_CC)  # copied on every email
    track_opens: bool = False   # open signals (a transparent image): only while the Admin allows tracking
    track_clicks: bool = False  # click signals (the message's links go through a tracking address)

    @field_validator("cc")
    @classmethod
    def _cc(cls, value):
        out = []
        for address in value:
            address = address.strip()
            if not address:
                continue
            if not engine.EMAIL_RE.match(address):
                raise ValueError(f"Check the Cc address: {address}")
            if address.lower() not in {a.lower() for a in out}:
                out.append(address)
        if len(", ".join(out)) > 1000:
            raise ValueError("Too many Cc addresses")
        return out

    @field_validator("name", "subject", "body")
    @classmethod
    def _strip(cls, value):
        value = value.strip()
        if len(value) < 2:
            raise ValueError("is required")
        return value


class EmailStatusIn(BaseModel):
    status: Literal["invalid", "valid", "subscribed"]
    reason: str | None = Field(default=None, max_length=300)


# A campaign reaches only the leads its sender may email (security.campaign_leads): the Admin any lead; Managers who
# see the team's records any assigned lead, and with Reassign owner the Unassigned Pool; everyone else only the
# leads they own (other Salespeople's leads and pooled leads never, even with team access). Typed-in addresses that
# belong to such a lead are left out too, and the sender checks it again just before each email goes.
NOT_YOURS = engine.NOT_YOURS


def audience_query(data: Audience):
    me = acting_user()
    query = select(Lead).where(or_(*campaign_leads(me.id, me.role, me.permissions)))
    if data.lead_ids or data.emails:
        query = query.where(Lead.id.in_(data.lead_ids))  # typed-in addresses are added by targets()
    else:
        query = query.where(Lead.stage.in_(data.stages or LEAD_OPEN_STAGES))
        if data.owner_id:
            query = query.where(Lead.owner_id == data.owner_id)
    return query


def audience_size(db: Session, data: Audience) -> int:
    return (db.scalar(select(func.count()).select_from(audience_query(data).subquery())) or 0) + len(data.emails)


@dataclass
class Target:
    """One person a campaign goes to: a lead, or a typed-in address (lead is None). blocked: why it is left out before
    any other check (a lead the sender may not email; its details are not shown)."""
    lead: Lead | None
    person: engine.Person
    blocked: str | None = None

    @property
    def email(self) -> str | None:
        return self.person.email

    @property
    def name(self) -> str:
        return (self.person.name or self.person.email or "")[:101]


def targets(db: Session, data: Audience) -> list[Target]:
    if audience_size(db, data) > MAX_RECIPIENTS:
        raise HTTPException(status_code=400, detail=f"A campaign can go to up to {MAX_RECIPIENTS:,} people. "
                                                    "Choose fewer leads or emails.")
    me = acting_user()
    out = [Target(lead, engine.Person.of_lead(lead)) for lead in db.scalars(audience_query(data).order_by(Lead.id))]
    found = {t.lead.id for t in out}
    # ticked leads this user may not email (pooled, or someone else's): left out, without their name or email
    for lead_id in dict.fromkeys(data.lead_ids):
        if lead_id not in found:
            out.append(Target(None, engine.Person(None, name="A selected lead"), blocked=NOT_YOURS))
    typed = [e for e in data.emails if e.email.strip()]
    if typed:
        # a typed address that belongs to a lead this user may email is that lead (its name, company and owner); one
        # that belongs only to leads they may not email is left out (typing it in doesn't get round the rule)
        wanted = {e.email.strip().lower() for e in typed}
        mine, theirs = {}, set()
        for lead in db.scalars(select(Lead).where(func.lower(Lead.email).in_(wanted)).order_by(Lead.id)):
            if may_campaign_to(lead, me.id, me.role, me.permissions):
                mine.setdefault(lead.email.lower(), lead)
            else:
                theirs.add(lead.email.lower())
        for e in typed:
            key = e.email.strip().lower()
            lead = mine.get(key)
            if lead is not None:
                out.append(Target(lead, engine.Person.of_lead(lead)))
            else:
                out.append(Target(None, engine.Person.typed(e.email.strip(), e.name, e.company),
                                  blocked=NOT_YOURS if key in theirs else None))
    return out


def split(db: Session, people: list[Target]) -> tuple[list[Target], list[tuple[Target, str]]]:
    ok, left_out, seen = [], [], set()
    for t in people:
        reason = t.blocked or (engine.exclusion(t.lead) if t.lead else None) or engine.address_exclusion(db, t.email)
        if reason is None and t.email.lower() in seen:
            reason = "Same email twice in this campaign"
        if reason:
            left_out.append((t, reason))
        else:
            ok.append(t)
            seen.add(t.email.lower())
    return ok, left_out


def sample_of(t: Target, reason: str | None = None) -> dict:
    p = t.person
    out = {"id": t.lead.id if t.lead else None, "name": t.name, "email": t.email, "company": p.company,
           "first_name": p.first_name, "last_name": p.last_name}
    return out | ({"reason": reason} if reason else {})


def reason_counts(left_out) -> dict:
    counts = {"unsubscribed": 0, "invalid": 0, "no_email": 0, "not_allowed": 0, "other": 0}
    for _, reason in left_out:
        key = ("unsubscribed" if reason == "Unsubscribed" else "invalid" if reason.startswith("Invalid")
               else "no_email" if reason == "No email address" else "not_allowed" if reason == NOT_YOURS
               else "other")
        counts[key] += 1
    return counts


def eta(count: int, start: datetime) -> dict:
    """Roughly when the last email goes (all campaigns share the limits, so this is the earliest)."""
    days, rest = divmod(count, engine.per_day())
    minutes = rest / engine.per_minute()
    return {"minutes": round(count / engine.per_minute()), "days": days,
            "finish_by": (start + timedelta(days=days, minutes=minutes)).isoformat(timespec="minutes")}


def as_local(value: datetime | None) -> datetime:
    if value is None:
        return now()
    return value.astimezone().replace(tzinfo=None) if value.tzinfo else value


def can_manage(campaign: Campaign) -> None:
    me = acting_user()
    if campaign.created_by_id != me.id and me.role not in ("Manager", "Admin"):
        raise HTTPException(status_code=403, detail="Only the person who made this campaign, a Manager or the Admin "
                                                    "can change it")


def get_campaign(db: Session, campaign_id: int) -> Campaign:
    campaign = db.get(Campaign, campaign_id)
    me = acting_user()
    if campaign is None or (campaign.created_by_id != me.id and not me.sees_team and not me.is_admin):
        raise HTTPException(status_code=404, detail="This campaign doesn't exist or you don't have access to it")
    return campaign


def counts_of(db: Session, ids: list[int]) -> dict[int, dict]:
    out = {i: {"total": 0, "Queued": 0, "Sent": 0, "Failed": 0, "Invalid": 0, "Skipped": 0, "Cancelled": 0} for i in ids}
    if ids:
        for campaign_id, status, n in db.execute(
                select(CampaignRecipient.campaign_id, CampaignRecipient.status, func.count())
                .where(CampaignRecipient.campaign_id.in_(ids))
                .group_by(CampaignRecipient.campaign_id, CampaignRecipient.status)).all():
            out[campaign_id][status] = n
            out[campaign_id]["total"] += n
    return out


def campaign_out(c: Campaign, counts: dict) -> dict:
    return {"id": c.id, "name": c.name, "subject": c.subject, "body": c.body, "cc": engine.cc_list(c.cc), "status": c.status,
            "status_note": c.status_note, "send_at": c.send_at, "created_at": c.created_at,
            "started_at": c.started_at, "finished_at": c.finished_at,
            "created_by_id": c.created_by_id, "created_by": c.created_by.full_name if c.created_by else None,
            "counts": counts, "track_opens": c.track_opens, "track_clicks": c.track_clicks}


# ---------- campaigns ----------

@router.get("/settings")
def campaign_settings():
    """The sending limits and where the email goes (no secrets), for the New Campaign screen."""
    from app import mailer
    base = engine.unsubscribe_link(0).split("?")[0]
    # links in the email must open from the recipient's computer: localhost or a private address won't
    reachable = not re.search(r"//(localhost|127\.|0\.0\.0\.0|10\.|192\.168\.|\[::1\])", base)
    return {"limits": engine.limits(), "mail": mailer.mode(), "merge_fields": list(engine.MERGE_FIELDS),
            "unsubscribe_base": base, "links_reachable": reachable}


class TrackingIn(BaseModel):
    enabled: bool


@router.get("/tracking")
def tracking_settings(db: Session = Depends(get_db)):
    """Whether campaigns may track opens and clicks (the Admin's setting), how long signals are kept and where the
    tracking addresses point. Everyone who makes campaigns reads it (New Campaign)."""
    return tracking.settings_out(db)


@router.put("/tracking")
def set_tracking(data: TrackingIn, db: Session = Depends(get_db)):
    """The Admin turns tracking on or off for all campaigns. Off stops new signals and new tracked emails at once;
    links already sent keep working. Campaigns keep their own Track opens / Track clicks choice."""
    me = acting_user()
    if not me.is_admin:
        raise HTTPException(status_code=403, detail="Only the Admin can turn email tracking on or off")
    tracking.set_enabled(db, data.enabled, me.id)
    log_activity(db, me.id, "Email tracking " + ("turned on" if data.enabled else "turned off"), "Email Campaigns",
                 f"Open and click tracking for campaigns that ask for it; signals kept {tracking.retention_days()} days")
    db.commit()
    return tracking.settings_out(db)


@router.post("/preview")
def preview(data: Audience, db: Session = Depends(get_db)):
    """Who would get the email and who is left out (and why), before making the campaign."""
    require("send_campaigns")
    size = audience_size(db, data)
    if size > MAX_RECIPIENTS:  # say so instead of failing, so the screen can ask for a smaller list
        return {"eligible": 0, "left_out": 0, "reasons": reason_counts([]), "sample": [], "left_out_sample": [],
                "too_many": size, "max": MAX_RECIPIENTS, "eta": eta(0, now())}
    ok, left_out = split(db, targets(db, data))
    return {"eligible": len(ok), "left_out": len(left_out), "reasons": reason_counts(left_out),
            "sample": [sample_of(t) for t in ok[:5]],
            "left_out_sample": [sample_of(t, r) for t, r in left_out[:50]],
            "eta": eta(len(ok), now())}


@router.post("/draft")
async def draft_campaign(data: ai_email.CampaignDraftRequest):
    """Draft with AI in New Campaign: writes (or refines) the subject and message with the placeholders {first_name},
    {company} and {sender_name}, filled in for each recipient when it's sent. Nothing is sent or saved."""
    require("send_campaigns")
    draft = await ai_email.generate_campaign_draft(data)
    return draft.model_dump()


@router.post("", status_code=201)
def create_campaign(data: CampaignIn, db: Session = Depends(get_db)):
    me = require("send_campaigns")
    send_at = as_local(data.send_at)
    if send_at < now() - timedelta(minutes=5):
        raise HTTPException(status_code=400, detail="Choose a time in the future, or send now")
    unknown = [f for f in re.findall(r"\{(\w+)\}", data.subject + data.body) if f not in engine.MERGE_FIELDS]
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown merge field {{{unknown[0]}}}. Use: "
                                                    + ", ".join("{" + f + "}" for f in engine.MERGE_FIELDS))
    if not (data.lead_ids or data.emails or data.stages):
        raise HTTPException(status_code=400, detail="Add the email addresses to send to")
    if (data.track_opens or data.track_clicks) and not tracking.enabled(db):
        raise HTTPException(status_code=400, detail="Open and click tracking is turned off. The Admin can turn it on "
                                                    "in Email Campaigns > Tracking settings.")
    ok, left_out = split(db, targets(db, data))
    if not ok:
        raise HTTPException(status_code=400, detail="None of these people can get the email "
                                                    "(no email, unsubscribed or invalid email)")
    due = send_at <= now()
    # due now: it is sending from this moment (not "Scheduled" until the next minute's round), and a round starts at
    # once below, so one email goes out in seconds
    campaign = Campaign(name=data.name, subject=data.subject, body=data.body, cc=", ".join(data.cc) or None,
                        created_by_id=me.id, send_at=send_at, status="Sending" if due else "Scheduled",
                        started_at=now() if due else None, track_opens=data.track_opens,
                        track_clicks=data.track_clicks)
    db.add(campaign)
    db.flush()
    def row(t: Target, **extra) -> CampaignRecipient:
        return CampaignRecipient(campaign_id=campaign.id, lead_id=t.lead.id if t.lead else None, email=t.email,
                                 name=t.name, company=(t.person.company or None) if not t.lead else None,
                                 manual=t.lead is None, **extra)
    db.add_all([row(t) for t in ok])
    # (a ticked lead the sender may not email has no row: its details aren't copied into the campaign)
    db.add_all([row(t, status="Skipped", error=reason[:300]) for t, reason in left_out if t.lead or t.email])
    when = "now" if due else f"at {send_at:%d %b %Y %I:%M %p}"
    tracked = " and ".join(w for w, on in (("opens", data.track_opens), ("clicks", data.track_clicks)) if on)
    log_activity(db, me.id, "Campaign created", campaign.name,
                 f"{len(ok):,} people, sending {when} • {len(left_out):,} left out (unsubscribed, invalid or no email)"
                 + (f" • tracking {tracked}" if tracked else ""), record=("campaign", campaign.id))
    db.commit()
    if due:
        engine.start_soon(SessionLocal)
    return campaign_out(campaign, counts_of(db, [campaign.id])[campaign.id]) | {"eta": eta(len(ok), max(send_at, now()))}


def my_campaign_ids():
    me = acting_user()
    mine = select(Campaign.id)
    return mine if (me.sees_team or me.is_admin) else mine.where(Campaign.created_by_id == me.id)


def unsubscribed_emails():
    """Every address that has unsubscribed (typed in, or on a lead), lower case."""
    return (select(func.lower(EmailAddress.email)).where(EmailAddress.unsubscribed_at.is_not(None))
            .union(select(func.lower(Lead.email)).where(Lead.unsubscribed_at.is_not(None), Lead.email.is_not(None))))


def unsubscribed_rows():
    """The latest email each unsubscribed person got from these campaigns (one row per address)."""
    latest = (select(func.max(CampaignRecipient.id))
              .where(CampaignRecipient.campaign_id.in_(my_campaign_ids()), CampaignRecipient.status == "Sent",
                     func.lower(CampaignRecipient.email).in_(unsubscribed_emails()))
              .group_by(func.lower(CampaignRecipient.email)))
    return CampaignRecipient.id.in_(latest)


@router.get("/summary")
def summary(db: Session = Depends(get_db)):
    """The email dashboard: totals across the campaigns this user can see (sent, not sent, not working, left out)
    and the leads they can see (working emails, invalid emails, unsubscribed)."""
    me = acting_user()
    mine = my_campaign_ids()
    by_status = dict(db.execute(select(CampaignRecipient.status, func.count())
                                .where(CampaignRecipient.campaign_id.in_(mine))
                                .group_by(CampaignRecipient.status)).all())
    leads = visible(select(Lead), Lead).subquery()
    count = lambda *where: db.scalar(select(func.count()).select_from(leads).where(*where)) or 0  # noqa: E731
    invalid = count(leads.c.email_invalid_at.is_not(None))
    unsubscribed = count(leads.c.unsubscribed_at.is_not(None))
    return {
        "campaigns": db.scalar(select(func.count()).select_from(mine.subquery())) or 0,
        "emails": {"sent": by_status.get("Sent", 0), "failed": by_status.get("Failed", 0),
                   "invalid": by_status.get("Invalid", 0), "queued": by_status.get("Queued", 0),
                   "left_out": by_status.get("Skipped", 0),
                   # people who unsubscribed after getting one of these campaigns, and how many people got one
                   "unsubscribed": db.scalar(select(func.count()).select_from(CampaignRecipient)
                                             .where(unsubscribed_rows())) or 0,
                   "people": db.scalar(select(func.count(func.distinct(func.lower(CampaignRecipient.email))))
                                       .where(CampaignRecipient.campaign_id.in_(mine),
                                              CampaignRecipient.status == "Sent")) or 0},
        "leads": {
            "working": count(leads.c.email.is_not(None), leads.c.email_invalid_at.is_(None),
                             leads.c.unsubscribed_at.is_(None)),
            "invalid": invalid, "unsubscribed": unsubscribed,
            "no_email": count(leads.c.email.is_(None)),
        },
        "sent_last_24h": engine.sent_last_24h(db), "limits": engine.limits(),
    }


RECIPIENT_STATUSES = ("Sent", "Failed", "Invalid", "Queued", "Skipped", "Cancelled", "Unsubscribed")


@router.get("/recipients")
def all_recipients(status: Literal[RECIPIENT_STATUSES] = Query(...), offset: int = Query(0, ge=0),
                   limit: int = Query(100, ge=1, le=500), q: str | None = Query(None, max_length=100),
                   db: Session = Depends(get_db)):
    """The email dashboard's tabs: every email with this status, across the campaigns this user can see.
    q searches the recipient's name or email and the campaign name."""
    query = select(CampaignRecipient, Campaign.name).join(Campaign).where(
        unsubscribed_rows() if status == "Unsubscribed" else CampaignRecipient.status == status,
        Campaign.id.in_(my_campaign_ids()))
    if q and q.strip():
        like = f"%{q.strip()}%"
        query = query.where(or_(CampaignRecipient.name.ilike(like), CampaignRecipient.email.ilike(like),
                                Campaign.name.ilike(like)))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.execute(query.order_by(CampaignRecipient.sent_at.desc().nulls_last(), CampaignRecipient.id.desc())
                      .offset(offset).limit(limit)).all()
    return {"total": total, "items": [
        {"id": r.id, "lead_id": r.lead_id, "name": r.name, "email": r.email, "status": r.status,
         "campaign_id": r.campaign_id, "campaign": name, "sent_at": r.sent_at, "attempts": r.attempts,
         "next_attempt_at": r.next_attempt_at, "error": r.error} for r, name in rows]}


@router.get("")
def list_campaigns(db: Session = Depends(get_db)):
    me = acting_user()
    query = select(Campaign).options(selectinload(Campaign.created_by)).order_by(Campaign.id.desc()).limit(200)
    if not (me.sees_team or me.is_admin):
        query = query.where(Campaign.created_by_id == me.id)
    rows = db.scalars(query).all()
    counts = counts_of(db, [c.id for c in rows])
    return {"items": [campaign_out(c, counts[c.id]) for c in rows], "limits": engine.limits(),
            "sent_last_24h": engine.sent_last_24h(db)}


@router.get("/{campaign_id}")
def get_one(campaign_id: int, status: str | None = Query(None),
            engagement: str | None = Query(None, description="Recipients in an engagement group: "
                                                             + ", ".join(tracking.ENGAGEMENT_GROUPS)),
            offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db)):
    campaign = get_campaign(db, campaign_id)
    query = select(CampaignRecipient).where(CampaignRecipient.campaign_id == campaign.id)
    if status:
        query = query.where(CampaignRecipient.status == status)
    if engagement:  # with the Status filter too, before the total and the page
        if engagement not in tracking.ENGAGEMENT_GROUPS:
            raise HTTPException(status_code=400, detail="Unknown engagement group")
        query = query.where(*tracking.ENGAGEMENT_GROUPS[engagement](CampaignRecipient))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.order_by(CampaignRecipient.id).offset(offset).limit(limit)).all()
    counts = counts_of(db, [campaign.id])[campaign.id]
    # engagement (open / click signals), apart from the sending status; only for a campaign that asked for tracking
    tracked = campaign.track_opens or campaign.track_clicks
    links = tracking.recipient_links(db, [r.id for r in rows]) if tracked else {}
    return campaign_out(campaign, counts) | {
        "eta": eta(counts["Queued"], max(now(), campaign.send_at)),
        "tracking": tracking.engagement(db, campaign) if tracked else None,
        "recipients": {"total": total, "items": [
            {"id": r.id, "lead_id": r.lead_id, "name": r.name, "email": r.email, "status": r.status,
             "attempts": r.attempts, "sent_at": r.sent_at, "next_attempt_at": r.next_attempt_at, "error": r.error,
             **({"engagement": tracking.recipient_out(r, links.get(r.id, []))} if tracked else {})}
            for r in rows]}}


@router.post("/{campaign_id}/{action}")
def change(campaign_id: int, action: Literal["pause", "resume", "cancel"], db: Session = Depends(get_db)):
    campaign = get_campaign(db, campaign_id)
    can_manage(campaign)
    me = acting_user()
    allowed = {"pause": ("Scheduled", "Sending"), "resume": ("Paused",), "cancel": ("Scheduled", "Sending", "Paused")}
    if campaign.status not in allowed[action]:
        raise HTTPException(status_code=409, detail=f"A {campaign.status.lower()} campaign can't be {action}d")
    if action == "pause":
        campaign.status, campaign.status_note = "Paused", f"Paused by {me.full_name}"
    elif action == "resume":
        campaign.status = "Sending" if campaign.send_at <= now() else "Scheduled"
        campaign.status_note = None
    else:
        campaign.status, campaign.finished_at = "Cancelled", now()
        campaign.status_note = f"Cancelled by {me.full_name}"
        db.query(CampaignRecipient).filter(CampaignRecipient.campaign_id == campaign.id,
                                           CampaignRecipient.status == "Queued").update(
            {"status": "Cancelled"}, synchronize_session=False)
    log_activity(db, me.id, {"pause": "Campaign paused", "resume": "Campaign resumed", "cancel": "Campaign cancelled"}[action],
                 campaign.name, record=("campaign", campaign.id))
    db.commit()
    return campaign_out(campaign, counts_of(db, [campaign.id])[campaign.id])


# ---------- a lead's email status (Invalid / valid again / subscribed again) ----------

@leads_router.post("/{lead_id}/email-status")
def set_email_status(lead_id: int, data: EmailStatusIn, db: Session = Depends(get_db)):
    """Mark the lead's email invalid (e.g. it bounced in Outlook), valid again (after fixing it), or subscribed again
    (only when the lead asked for it: they can also do it themselves from the link in any campaign email)."""
    lead = db.get(Lead, lead_id)
    if lead is None:
        raise HTTPException(status_code=404, detail="This lead doesn't exist or you don't have access to it")
    me = require_edit(lead.owner_id, "lead")
    if data.status == "invalid":
        if not lead.email:
            raise HTTPException(status_code=400, detail="This lead has no email")
        engine.mark_invalid(db, lead, (data.reason or "Marked invalid").strip() or "Marked invalid", me.id)
    elif data.status == "valid":
        lead.email_invalid_at = lead.email_invalid_reason = None
        if (row := engine.address(db, lead.email or "")) is not None:
            row.invalid_at = row.invalid_reason = None  # the address works for typed-in campaigns too
        log_activity(db, me.id, "Lead email marked valid", lead.name, data.reason)
    else:
        if not (data.reason or "").strip():
            raise HTTPException(status_code=400, detail="Say when the lead asked to get emails again")
        lead.unsubscribed_at = None
        if lead.email:  # the lead asked for emails: subscribed
            row = engine.address(db, lead.email, create=True)
            row.unsubscribed_at, row.subscribed_at = None, now()
        log_activity(db, me.id, "Lead subscribed again", lead.name, data.reason.strip())
    db.commit()
    return {"id": lead.id, "email_status": engine.email_status(lead), "email_invalid_at": lead.email_invalid_at,
            "email_invalid_reason": lead.email_invalid_reason, "unsubscribed_at": lead.unsubscribed_at}


# ---------- the unsubscribe page (opened from the email; no login) ----------

ICONS = {
    "done": ("#e6f4ea", "#2e844a", '<path d="m5 12 5 5 9-10"/>'),
    "ask": ("#d8e6fe", "#0176d3", '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>'),
    "info": ("#f3f3f3", "#5c5c5c", '<circle cx="12" cy="12" r="9"/><path d="M12 8h.01M11 12h1v4h1"/>'),
}
LOGO = Path(__file__).resolve().parent.parent / "static" / "srs-logo.png"  # the SRS Consulting logo


PAGE_CSS = """
:root{--brand:#0176d3;--brand-dark:#014486;--text:#181818;--weak:#5c5c5c;--border:#e5e5e5;--border-strong:#c9c9c9;--bg:#f3f3f3}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;flex-direction:column;background:var(--bg);color:var(--text);
font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;font-size:14px;line-height:1.5}
header{display:flex;align-items:center;justify-content:space-between;gap:12px;height:56px;padding:0 24px;background:#fff;
box-shadow:0 1px 2px rgba(16,24,40,.05)}
.brand{display:block;height:36px;width:auto}
main{flex:1;display:flex;align-items:flex-start;justify-content:center;padding:56px 16px 24px}
.card{width:100%;max-width:480px;overflow:hidden;border:1px solid var(--border);border-radius:20px;background:#fff;
box-shadow:0 2px 2px rgba(0,0,0,.1)}
.card-head{display:flex;align-items:center;gap:14px;padding:20px 24px;border-bottom:1px solid var(--border)}
.badge{display:grid;place-items:center;flex:none;width:40px;height:40px;border-radius:50%}
h1{margin:0;font-size:18px;line-height:1.35}
.card-body{padding:20px 24px 24px}
.card-body p{margin:0;color:#3e3e3c}
.email{font-weight:600;color:var(--text);overflow-wrap:anywhere}
.actions{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:20px 0 0}
.btn{display:inline-flex;align-items:center;justify-content:center;height:32px;padding:0 16px;border:1px solid var(--border-strong);
border-radius:999px;background:#fff;color:var(--brand);font:inherit;font-size:13px;text-decoration:none;cursor:pointer}
.btn:hover{background:var(--bg)}
.btn.brand{border-color:var(--brand);background:var(--brand);color:#fff}
.btn.brand:hover{background:var(--brand-dark)}
.card-foot{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;padding:12px 24px;
border-top:1px solid var(--border);background:#fafaf9;color:var(--weak);font-size:13px}
.card-foot form{margin:0}
.link{padding:0;border:0;background:none;color:var(--brand);font:inherit;font-weight:600;cursor:pointer}
.link:hover{text-decoration:underline}
.spinner{width:20px;height:20px;border:2px solid currentColor;border-right-color:transparent;border-radius:50%;
animation:spin .8s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
.working{display:none}
.js .working{display:block}.js .asking{display:none}
@media (max-width:520px){header{padding:0 16px}main{padding-top:24px}
.card-head,.card-body{padding-left:18px;padding-right:18px}.card-foot{padding:12px 18px}}
"""


def page(title: str, text: str, token: str, show: str | None, ask: bool = False, done: bool = False,
         icon: str | None = None, keep: str = "Cancel", note: str = "", auto: bool = False) -> HTMLResponse:
    """The page opened from the email's button (no login), in the SalesTrack look (header, card, pill buttons).
    ask=True: the question, with the action button and a second button that changes nothing (keep).
    auto=True (with ask): one click from the email is enough. The browser confirms by itself as the page opens, and
      the thank-you follows. Mail scanners that open links without running scripts only see the question, so they
      never change anything.
    done=True: the thank-you, with a check mark; the opposite action is offered as a small link under it."""
    company = escape(engine.mailer.company_name(), quote=False)
    t = escape(token)
    labels = {"unsubscribe": "Unsubscribe", "subscribe": "Subscribe"}
    foot = escape(note, quote=False) if note else ""
    actions = ""
    if show and done:
        undo = "Subscribe again" if show == "subscribe" else "Unsubscribe"
        foot = (f'<form method="post"><span>Changed your mind?</span> <input type="hidden" name="t" value="{t}">'
                f'<input type="hidden" name="action" value="{show}"><button class="link">{undo}</button></form>')
    elif show:
        label = labels[show] if ask else ("Subscribe again" if show == "subscribe" else "Unsubscribe")
        cancel = f'<a class="btn" href="?t={t}&amp;action=cancel">{escape(keep)}</a>' if ask else ""
        style = "btn brand" if ask or show == "subscribe" else "btn"
        actions = (f'<form method="post" class="actions" id="choice"><input type="hidden" name="t" value="{t}">'
                   f'<input type="hidden" name="action" value="{show}"><button class="{style}">{label}</button>'
                   f'{cancel}</form>')
    bg, fg, path = ICONS[icon or ("done" if done else "ask" if ask else "info")]
    badge = (f'<div class="badge" style="background:{bg};color:{fg}" aria-hidden="true"><svg width="22" height="22" '
             f'viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" '
             f'stroke-linejoin="round">{path}</svg></div>')
    card = (f'<div class="card-head">{badge}<h1>{escape(title, quote=False)}</h1></div>'
            f'<div class="card-body"><p>{text}</p>{actions}</div>' + (f'<div class="card-foot">{foot}</div>' if foot else ""))
    script = ""
    if auto and ask and show:
        working = "Subscribing you" if show == "subscribe" else "Unsubscribing you"
        card = (f'<div class="asking">{card}</div><div class="working" role="status"><div class="card-head">'
                f'<div class="badge" style="background:#d8e6fe;color:#0176d3"><span class="spinner"></span></div>'
                f'<h1>{working}…</h1></div><div class="card-body"><p>Updating your email preferences. This takes a '
                f'moment.</p></div></div>')
        script = ('<script>document.documentElement.className="js";addEventListener("DOMContentLoaded",function(){'
                  'document.getElementById("choice").submit()})</script>')
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title, quote=False)} · {company}</title>
<style>{PAGE_CSS}</style>{script}</head>
<body><header><img class="brand" src="/api/public/logo.png" alt="{company}"></header>
<main><section class="card" aria-labelledby="t">{card}</section></main></body></html>"""
    return HTMLResponse(html.replace("<h1>", '<h1 id="t">', 1))


def who_html(email: str) -> str:
    return f'<span class="email">{escape(email, quote=False)}</span>'


@dataclass
class Subscriber:
    """Who an unsubscribe link belongs to: a lead ('<lead id>.<sig>') or a typed-in address ('r<recipient id>.<sig>').
    Either way the change applies to the address: its email_addresses row and every lead with that email."""
    email: str
    lead: Lead | None

    def subscribed(self, db: Session) -> bool:
        return engine.is_subscribed(db, self.email)

    def unsubscribed(self, db: Session) -> bool:
        row = engine.address(db, self.email)
        return bool((row and row.unsubscribed_at) or any(l.unsubscribed_at for l in engine.leads_with(db, self.email)))


def _subscriber(db: Session, token: str) -> Subscriber | None:
    lead_id = engine.lead_from_token(token)
    if lead_id:
        lead = db.get(Lead, lead_id)
        return Subscriber(lead.email, lead) if lead and lead.email else None
    recipient_id = engine.recipient_from_token(token)
    row = db.get(CampaignRecipient, recipient_id) if recipient_id else None
    return Subscriber(row.email, None) if row and row.email else None


def _set_subscribed(db: Session, who: Subscriber, subscribed: bool) -> None:
    """Unsubscribe (or subscribe again) the address everywhere: typed-in, and each lead with it (its owner is told)."""
    row = engine.address(db, who.email, create=True)
    row.unsubscribed_at = None if subscribed else now()
    row.subscribed_at = now() if subscribed else None
    for lead in engine.leads_with(db, who.email):
        if subscribed:
            title = "Lead subscribed again" if lead.unsubscribed_at else "Lead subscribed"
            text = "subscribed to emails again." if lead.unsubscribed_at else "subscribed to campaign emails."
        elif not lead.unsubscribed_at:
            title, text = "Lead unsubscribed", "unsubscribed from campaign emails."
        else:
            continue
        lead.unsubscribed_at = None if subscribed else now()
        log_activity(db, None, title, lead.name, "From the link in a campaign email")
        if lead.owner_id is not None:  # a pooled lead has nobody to tell (the Activity Log has it)
            notify(db, lead.owner_id, title, f"{lead.name} ({lead.email}) {text}", link=f"/leads/{lead.id}")
    if not subscribed:  # anything still queued for this address is left out
        db.query(CampaignRecipient).filter(func.lower(CampaignRecipient.email) == who.email.lower(),
                                           CampaignRecipient.status == "Queued").update(
            {"status": "Skipped", "error": "Unsubscribed"}, synchronize_session=False)
    db.commit()


NOT_VALID = ("This link isn't valid any more. Please use the Subscribe or Unsubscribe button in the latest email "
             "you received from us.")


# ---------- tracking image and links (app/tracking.py): no login; they record a signal and nothing else ----------

@public.api_route("/t/o/{token}.gif", methods=["GET", "HEAD"], include_in_schema=False)
def open_image(token: str, request: Request, db: Session = Depends(get_db)):
    """The transparent image in a tracked email. Always the same image, whatever the token (a wrong token tells
    nothing); a signal is saved only when tracking is on for this email."""
    try:
        tracking.record_open(db, token, request.headers.get("user-agent"), request.method)
    except Exception:  # noqa: BLE001 - the image must load whatever happens
        db.rollback()
        engine.log.exception("Tracking: an open signal couldn't be saved")
    return Response(tracking.PIXEL, media_type="image/gif", headers=tracking.NO_STORE)


@public.api_route("/t/c/{token}/{key}", methods=["GET", "HEAD"], include_in_schema=False)
def tracked_click(token: str, key: str, request: Request, db: Session = Depends(get_db)):
    """A tracked link: saves the click (when tracking is on for this email) and goes on to the link's stored address.
    The address is never taken from the request, so this can't send anyone elsewhere. A link stays usable however
    often it's opened (security scanners open links before people do), also after tracking is turned off."""
    link = tracking.link_by_key(db, key)
    if link is None:
        missing = page("This link doesn't work", "The link is incomplete or no longer exists. Open the email again "
                       "and use its link, or contact the sender.", "", None, icon="info")
        missing.status_code = 404
        return missing
    destination = link.url
    try:
        tracking.record_click(db, token, link, request.headers.get("user-agent"), request.method)
    except Exception:  # noqa: BLE001 - the link must work even if the signal can't be saved
        db.rollback()
        engine.log.exception("Tracking: a click signal couldn't be saved")
    return RedirectResponse(destination, status_code=302, headers=tracking.NO_STORE)


@public.get("/logo.png", include_in_schema=False)
def logo():
    """The SRS Consulting logo at the top of the subscribe / unsubscribe page."""
    return FileResponse(LOGO, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@public.get("/unsubscribe", response_class=HTMLResponse, include_in_schema=False)
def unsubscribe_page(t: str = Query(""), action: str = Query("unsubscribe"), db: Session = Depends(get_db)):
    """One click from the email: the page confirms by itself as it opens (see page(auto=True)), then shows the
    thank-you. Without scripts (mail scanners open links) it only asks, so nobody is unsubscribed by a scanner.
    action=subscribe (the "Subscribe" button) subscribes."""
    who = _subscriber(db, t)
    company = escape(engine.mailer.company_name(), quote=False)
    if who is None:
        return page("This link isn't valid", escape(NOT_VALID, quote=False), t, None, icon="info")
    email = who_html(who.email)
    off = who.unsubscribed(db)
    if action == "cancel":
        state = "unsubscribed from" if off else "still subscribed to"
        return page("No changes made", f"{email} is {state} emails from {company}.", t, None, icon="info")
    if action == "subscribe":
        if off:
            return page(f"Subscribe to {company} emails again?",
                        f"We'll start sending our updates to {email} again. You can unsubscribe at any time.",
                        t, "subscribe", ask=True, keep="Not now", auto=True)
        if who.subscribed(db):
            return page("You're already subscribed", f"{email} receives emails from {company}. Thank you for staying "
                        "in touch.", t, "unsubscribe", icon="done")
        return page(f"Subscribe to {company} emails?",
                    f"Get our latest updates at {email}. You can unsubscribe at any time.", t, "subscribe", ask=True,
                    keep="Not now", auto=True)
    if off:
        return page("You're unsubscribed", f"{email} doesn't receive campaign emails from {company}.", t,
                    "subscribe", icon="info")
    return page(f"Unsubscribe from {company} emails?",
                f"We'll stop sending campaign emails to {email}. You can subscribe again at any time.",
                t, "unsubscribe", ask=True, keep="Keep me subscribed", auto=True)


@public.post("/unsubscribe", response_class=HTMLResponse, include_in_schema=False)
def unsubscribe(t: str = Query(""), form_t: str = Form("", alias="t"), action: str = Form("unsubscribe"),
                db: Session = Depends(get_db)):
    """The button on the page, and Outlook / Gmail one-click unsubscribe (RFC 8058, POST with the token in the URL)."""
    token = form_t or t
    who = _subscriber(db, token)
    company = escape(engine.mailer.company_name(), quote=False)
    if who is None:
        return page("This link isn't valid", escape(NOT_VALID, quote=False), token, None, icon="info")
    email = who_html(who.email)
    if action == "subscribe":
        if not who.subscribed(db):
            _set_subscribed(db, who, True)
        return page("Thank you for subscribing!", f"You're all set. {email} will receive our latest updates from "
                    f"{company}.", token, "unsubscribe", done=True)
    if not who.unsubscribed(db):
        _set_subscribed(db, who, False)
    return page("You've been unsubscribed", f"Thank you for letting us know. {email} won't receive any more campaign "
                f"emails from {company}.", token, "subscribe", done=True)
