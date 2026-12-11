"""CRM API - starts the server.

Run:   uvicorn app.main:app --reload          (from the backend folder)
       or: docker compose up --build          (PostgreSQL + API, data loaded from database/*.sql)
Docs:  http://localhost:8000/docs   (Docker: http://localhost:8001/docs)
"""
import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.constants import LEAD_SOURCES, LEAD_STAGES, LEAD_START, OPPORTUNITY_STAGES
from app.database import Base, SessionLocal, engine, get_db
from app import llm_tracing, logs, mailer, scheduler, schemas
from app.security import authenticate, ensure_default_admin, require_admin
from app.routers import (accounts, activity, analytics, assistant, attachments, auth, campaigns, deleted_leads, emails,
                         home, lead_enrichment, lead_files, leads, opportunities, opportunity_files, saved_views,
                         tasks, transfer_requests, user_files, outreach)
from app import campaigns as campaign_sender

logs.configure()  # one format, request IDs and redaction for every log line (app/logs.py, docs/logging.md)
log = logging.getLogger("crm.startup")


def upgrade_database() -> None:
    """Adds columns that newer versions need to a database created by an older schema.sql (safe to repeat)."""
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS grant_admin BOOLEAN NOT NULL DEFAULT FALSE"))
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS grant_manager BOOLEAN NOT NULL DEFAULT FALSE"))
        conn.execute(text("ALTER TABLE notifications ADD COLUMN IF NOT EXISTS kind VARCHAR(10) NOT NULL DEFAULT 'update'"))
        conn.execute(text("""CREATE TABLE IF NOT EXISTS role_permissions (
            role VARCHAR(20) NOT NULL, permission VARCHAR(40) NOT NULL, allowed BOOLEAN NOT NULL,
            updated_by_id INT REFERENCES users(id), updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (role, permission))"""))
        conn.execute(text("""CREATE TABLE IF NOT EXISTS activity_log (
            id SERIAL PRIMARY KEY, actor_id INT REFERENCES users(id), action VARCHAR(60) NOT NULL,
            target VARCHAR(200) NOT NULL, details TEXT, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)"""))
        # Activity Log: the record a line is about (newer lines; older ones keep NULL), and an index for the Managers'
        # view (their own and their team's lines, newest first). Additive and safe to repeat: no existing row changes.
        conn.execute(text("ALTER TABLE activity_log ADD COLUMN IF NOT EXISTS record_type VARCHAR(20)"))
        conn.execute(text("ALTER TABLE activity_log ADD COLUMN IF NOT EXISTS record_id INT"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_activity_log_actor_created ON activity_log (actor_id, created_at DESC)"))
        for column, default in (("email_stage_updates", "FALSE"), ("email_assignments", "TRUE"), ("email_reminders", "TRUE"),
                                ("team_access", "FALSE")):
            conn.execute(text(f"ALTER TABLE users ADD COLUMN IF NOT EXISTS {column} BOOLEAN NOT NULL DEFAULT {default}"))
        # Phase 2: role / access change dates and the lead transfer history
        for column in ("role_changed_at", "access_changed_at"):
            conn.execute(text(f"ALTER TABLE users ADD COLUMN IF NOT EXISTS {column} TIMESTAMP"))
        # a Salesperson's Manager (Manage Access > People > Reports To)
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS reports_to_id INT REFERENCES users(id)"))
        conn.execute(text("""CREATE TABLE IF NOT EXISTS lead_transfers (
            id SERIAL PRIMARY KEY, lead_id INT NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
            from_user_id INT REFERENCES users(id), to_user_id INT NOT NULL REFERENCES users(id),
            transferred_by_id INT NOT NULL REFERENCES users(id), note VARCHAR(300),
            transferred_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)"""))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_lead_transfers_lead ON lead_transfers (lead_id)"))
        # Leads > Deleted Leads: a copy of each deleted lead, to restore it to the Unassigned Pool
        conn.execute(text("""CREATE TABLE IF NOT EXISTS deleted_leads (
            id SERIAL PRIMARY KEY, lead_id INT NOT NULL, name VARCHAR(101) NOT NULL, company VARCHAR(200),
            email VARCHAR(255), stage VARCHAR(20), owner_id INT REFERENCES users(id), owner_name VARCHAR(100),
            deleted_by_id INT REFERENCES users(id), deleted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, data TEXT NOT NULL)"""))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_deleted_leads_deleted_at ON deleted_leads (deleted_at DESC)"))
        # who added each lead (older leads: their first owner) and requests to have someone else's lead transferred
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS created_by_id INT REFERENCES users(id)"))
        # Filling in created_by_id must not change a lead's Last Modified: the leads updated_at trigger is switched off
        # for this one UPDATE only, inside this transaction (a failure rolls both back). Skipped when nothing is missing.
        if conn.execute(text("SELECT EXISTS (SELECT 1 FROM leads WHERE created_by_id IS NULL)")).scalar():
            stamped = conn.execute(text("""SELECT EXISTS (SELECT 1 FROM pg_trigger
                WHERE tgname = 'trg_leads_updated_at' AND tgrelid = 'leads'::regclass)""")).scalar()
            if stamped:
                conn.execute(text("ALTER TABLE leads DISABLE TRIGGER trg_leads_updated_at"))
            conn.execute(text("""UPDATE leads l SET created_by_id = COALESCE((SELECT t.from_user_id FROM lead_transfers t
                WHERE t.lead_id = l.id ORDER BY t.id LIMIT 1), l.owner_id) WHERE l.created_by_id IS NULL"""))
            if stamped:
                conn.execute(text("ALTER TABLE leads ENABLE TRIGGER trg_leads_updated_at"))
        conn.execute(text("""CREATE TABLE IF NOT EXISTS lead_transfer_requests (
            id SERIAL PRIMARY KEY, lead_id INT NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
            requested_by_id INT NOT NULL REFERENCES users(id), owner_id INT NOT NULL REFERENCES users(id),
            reason VARCHAR(300) NOT NULL, status VARCHAR(10) NOT NULL DEFAULT 'Pending'
              CHECK (status IN ('Pending','Approved','Rejected','Cancelled')),
            decided_by_id INT REFERENCES users(id), decision_note VARCHAR(300), decided_at TIMESTAMP,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)"""))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_lead_transfer_requests_lead ON lead_transfer_requests (lead_id)"))
        # Home > Analytics (database/schema.sql)
        conn.execute(text("""CREATE TABLE IF NOT EXISTS analytics_charts (
            id SERIAL PRIMARY KEY, user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title VARCHAR(80) NOT NULL, metric VARCHAR(30) NOT NULL, group_by VARCHAR(20) NOT NULL,
            chart_type VARCHAR(10) NOT NULL, period VARCHAR(15) NOT NULL, start_date DATE, end_date DATE,
            currency VARCHAR(3) NOT NULL DEFAULT 'USD', width VARCHAR(10) NOT NULL DEFAULT 'half',
            position INT NOT NULL DEFAULT 0,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)"""))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_analytics_charts_user ON analytics_charts (user_id)"))
        conn.execute(text("ALTER TABLE analytics_charts ADD COLUMN IF NOT EXISTS width VARCHAR(10) NOT NULL DEFAULT 'half'"))
        conn.execute(text("""CREATE TABLE IF NOT EXISTS analytics_reports (
            id SERIAL PRIMARY KEY, user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title VARCHAR(120) NOT NULL, note TEXT, charts TEXT NOT NULL, sent_to VARCHAR(300),
            reviewed_by_id INT REFERENCES users(id), reviewed_at TIMESTAMP, review_comment VARCHAR(1000),
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)"""))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_analytics_reports_user ON analytics_reports (user_id)"))
        conn.execute(text("ALTER TABLE analytics_reports ADD COLUMN IF NOT EXISTS kind VARCHAR(10) NOT NULL DEFAULT 'board'"))
        conn.execute(text("ALTER TABLE analytics_reports ADD COLUMN IF NOT EXISTS recipient_ids TEXT"))
        # "Send proposal" is a High priority task (it was Normal): open ones are raised too
        conn.execute(text("UPDATE tasks SET priority = 'High' WHERE is_auto AND title = 'Send proposal' "
                          "AND status = 'Open' AND priority <> 'High'"))
        for table, column, kind in (
            ("leads", "linkedin_url", "VARCHAR(300)"), ("leads", "company_website", "VARCHAR(255)"),
            ("leads", "company_linkedin_url", "VARCHAR(300)"), ("leads", "annual_revenue", "NUMERIC(16,2)"),
            ("leads", "employees", "INT"), ("leads", "location", "VARCHAR(200)"),
            ("accounts", "linkedin_url", "VARCHAR(300)"), ("accounts", "annual_revenue", "NUMERIC(16,2)"),
            ("accounts", "employees", "INT"), ("contacts", "linkedin_url", "VARCHAR(300)"),
            ("leads", "untouched", "BOOLEAN NOT NULL DEFAULT FALSE"), ("leads", "uploaded_from", "VARCHAR(255)"),
            # the currency of a lead's turnover and an opportunity's amounts (existing records: USD)
            ("leads", "currency", "VARCHAR(3) NOT NULL DEFAULT 'USD'"), ("accounts", "currency", "VARCHAR(3) NOT NULL DEFAULT 'USD'"),
            ("opportunities", "currency", "VARCHAR(3) NOT NULL DEFAULT 'USD'"),
            # Lead Source Other: what the source is (empty on older leads; nothing is filled in for them)
            ("leads", "source_detail", "VARCHAR(100)"),
            # Region: the country chosen beside the phone. New empty columns only: no row is updated, so nothing is
            # guessed for older records and their Last Modified stays as it is
            ("leads", "phone_country", "VARCHAR(2)"), ("contacts", "phone_country", "VARCHAR(2)"),
        ):
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {kind}"))
        # Lead sources: 'Upload' (bulk upload) and 'LinkedIn'. Only the allowed list grows; no lead's source changes.
        sources = ",".join(f"'{s}'" for s in LEAD_SOURCES)
        conn.execute(text("ALTER TABLE leads DROP CONSTRAINT IF EXISTS leads_source_check"))
        conn.execute(text(f"ALTER TABLE leads ADD CONSTRAINT leads_source_check CHECK (source IN ({sources}))"))
        # leads uploaded before 'uploaded_from' existed: take the file name from their first stage history note
        conn.execute(text("""UPDATE leads l SET uploaded_from = SUBSTRING(h.note FROM 15) FROM stage_history h
            WHERE h.lead_id = l.id AND h.from_stage IS NULL AND h.note LIKE 'Uploaded from %' AND l.uploaded_from IS NULL"""))
        conn.execute(text("UPDATE leads SET source = 'Upload' WHERE uploaded_from IS NOT NULL AND source = 'Other'"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_leads_untouched ON leads (owner_id, created_at DESC) WHERE untouched"))
        conn.execute(text("ALTER TABLE emails DROP CONSTRAINT IF EXISTS emails_status_check"))
        conn.execute(text("ALTER TABLE emails ADD CONSTRAINT emails_status_check "
                          "CHECK (status IN ('Sent','Failed','Gmail','Outlook'))"))
        # Opportunity attachments (same table as database/schema.sql). Only creates what is missing; never changes data.
        conn.execute(text("""CREATE TABLE IF NOT EXISTS opportunity_attachments (
            id INT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            opportunity_id INT NOT NULL,
            stage VARCHAR(20) NOT NULL CHECK (stage IN ('Opportunity','Discovery','Proposal','Won')),
            filename VARCHAR(255) NOT NULL CHECK (btrim(filename) <> ''),
            content_type VARCHAR(100) NOT NULL CHECK (content_type IN ('application/pdf','image/jpeg','image/png',
                'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                'application/vnd.openxmlformats-officedocument.presentationml.presentation',
                'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')),
            size_bytes INT NOT NULL CHECK (size_bytes > 0),
            data BYTEA NOT NULL,
            uploaded_by_id INT NOT NULL,
            uploaded_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            deleted_at TIMESTAMP,
            deleted_by_id INT,
            CONSTRAINT fk_opp_attach_opp FOREIGN KEY (opportunity_id) REFERENCES opportunities(id),
            CONSTRAINT fk_opp_attach_uploader FOREIGN KEY (uploaded_by_id) REFERENCES users(id),
            CONSTRAINT fk_opp_attach_deleter FOREIGN KEY (deleted_by_id) REFERENCES users(id),
            CONSTRAINT ck_opp_attach_deleted CHECK ((deleted_at IS NULL) = (deleted_by_id IS NULL)))"""))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_opp_attachments_opp ON opportunity_attachments "
                          "(opportunity_id, uploaded_at DESC) WHERE deleted_at IS NULL"))
        # PowerPoint (.pptx) and Excel (.xlsx) files next to PDF, Word, JPEG and PNG: only the allowed list grows.
        # Every saved file already has one of the old types, so no row changes. (The stage list below adds Won.)
        types = ",".join(f"'{t}'" for t in sorted(set(attachments.TYPE_OF_EXTENSION.values())))
        conn.execute(text("ALTER TABLE opportunity_attachments DROP CONSTRAINT IF EXISTS "
                          "opportunity_attachments_content_type_check"))
        conn.execute(text("ALTER TABLE opportunity_attachments ADD CONSTRAINT opportunity_attachments_content_type_check "
                          f"CHECK (content_type IN ({types}))"))
        # Stages: Revisit (and Unqualified, a closed outcome) for leads, Discovery for opportunities, Won for files added
        # to a won deal. Existing records keep their stage; only the allowed lists and the default change.
        for table, column, stages in (
            ("leads", "stage", LEAD_STAGES),
            ("opportunities", "stage", OPPORTUNITY_STAGES),
            ("opportunity_attachments", "stage", attachments.UPLOAD_STAGES),
        ):
            allowed = ",".join(f"'{s}'" for s in stages)
            conn.execute(text(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {table}_{column}_check"))
            conn.execute(text(f"ALTER TABLE {table} ADD CONSTRAINT {table}_{column}_check CHECK ({column} IN ({allowed}))"))
        conn.execute(text(f"ALTER TABLE leads ALTER COLUMN stage SET DEFAULT '{LEAD_START}'"))
        # Email campaigns: invalid / unsubscribed leads, the campaigns and who each one goes to
        for column, kind in (("email_invalid_at", "TIMESTAMP"), ("email_invalid_reason", "VARCHAR(300)"),
                             ("unsubscribed_at", "TIMESTAMP")):
            conn.execute(text(f"ALTER TABLE leads ADD COLUMN IF NOT EXISTS {column} {kind}"))
        conn.execute(text("""CREATE TABLE IF NOT EXISTS campaigns (
            id SERIAL PRIMARY KEY, name VARCHAR(150) NOT NULL, subject VARCHAR(200) NOT NULL, body TEXT NOT NULL,
            status VARCHAR(15) NOT NULL DEFAULT 'Scheduled'
              CHECK (status IN ('Scheduled','Sending','Paused','Completed','Cancelled')),
            status_note VARCHAR(300), send_at TIMESTAMP NOT NULL, created_by_id INT NOT NULL REFERENCES users(id),
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, started_at TIMESTAMP, finished_at TIMESTAMP)"""))
        conn.execute(text("""CREATE TABLE IF NOT EXISTS campaign_recipients (
            id SERIAL PRIMARY KEY, campaign_id INT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
            lead_id INT REFERENCES leads(id) ON DELETE SET NULL, email VARCHAR(255), name VARCHAR(101) NOT NULL,
            status VARCHAR(10) NOT NULL DEFAULT 'Queued'
              CHECK (status IN ('Queued','Sent','Failed','Invalid','Skipped','Cancelled')),
            attempts INT NOT NULL DEFAULT 0, next_attempt_at TIMESTAMP, sent_at TIMESTAMP, error VARCHAR(300))"""))
        # typed-in recipients (people not in the CRM) and the unsubscribe / invalid state of any address
        conn.execute(text("ALTER TABLE campaign_recipients ADD COLUMN IF NOT EXISTS company VARCHAR(200)"))
        conn.execute(text("ALTER TABLE campaign_recipients ADD COLUMN IF NOT EXISTS manual BOOLEAN NOT NULL DEFAULT FALSE"))
        conn.execute(text("ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS cc VARCHAR(1000)"))  # Cc on every email
        conn.execute(text("""CREATE TABLE IF NOT EXISTS email_addresses (
            email VARCHAR(255) PRIMARY KEY, unsubscribed_at TIMESTAMP, invalid_at TIMESTAMP,
            invalid_reason VARCHAR(300))"""))
        conn.execute(text("ALTER TABLE email_addresses ADD COLUMN IF NOT EXISTS subscribed_at TIMESTAMP"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_campaign_recipients_email "
                          "ON campaign_recipients (lower(email)) WHERE status = 'Sent'"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_campaign_recipients_campaign "
                          "ON campaign_recipients (campaign_id, status)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_campaign_recipients_sent "
                          "ON campaign_recipients (sent_at) WHERE sent_at IS NOT NULL"))
        # AI Assistant: saved chats (history panel) and files attached in the chat
        conn.execute(text("""CREATE TABLE IF NOT EXISTS assistant_conversations (
            id SERIAL PRIMARY KEY, user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title VARCHAR(120) NOT NULL, messages TEXT NOT NULL DEFAULT '[]', chat TEXT NOT NULL DEFAULT '[]',
            pending TEXT, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)"""))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_assistant_conversations_user "
                          "ON assistant_conversations (user_id, updated_at DESC)"))
        conn.execute(text("""CREATE TABLE IF NOT EXISTS assistant_files (
            id SERIAL PRIMARY KEY, user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            conversation_id INT REFERENCES assistant_conversations(id) ON DELETE SET NULL,
            filename VARCHAR(255) NOT NULL, content_type VARCHAR(100) NOT NULL,
            kind VARCHAR(10) NOT NULL CHECK (kind IN ('text','image')), size_bytes INT NOT NULL, text TEXT, data BYTEA,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)"""))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_assistant_files_user ON assistant_files (user_id)"))
        # Outreach Agent: saved chats, one per prospect (history list, search by person or company)
        conn.execute(text("""CREATE TABLE IF NOT EXISTS outreach_conversations (
            id SERIAL PRIMARY KEY, user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title VARCHAR(120) NOT NULL, prospect_name VARCHAR(200) NOT NULL DEFAULT '',
            company VARCHAR(200) NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT '{}',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)"""))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_outreach_conversations_user "
                          "ON outreach_conversations (user_id, updated_at DESC)"))
        # "Set your password" (new user) and Forgot password links: only a hash of each link's token (app/password_links.py)
        conn.execute(text("""CREATE TABLE IF NOT EXISTS password_tokens (
            id SERIAL PRIMARY KEY, user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            token_hash VARCHAR(64) NOT NULL UNIQUE, purpose VARCHAR(10) NOT NULL CHECK (purpose IN ('setup','reset')),
            expires_at TIMESTAMP NOT NULL, used_at TIMESTAMP, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)"""))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_password_tokens_user ON password_tokens (user_id)"))
        # Login sessions and failed sign-in protection (app/sessions.py, app/login_lockout.py): new tables only, no
        # existing row changes. Login tokens made before have no session, so everyone signs in again once.
        conn.execute(text("""CREATE TABLE IF NOT EXISTS user_sessions (
            id SERIAL PRIMARY KEY, user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            token_hash VARCHAR(64) NOT NULL UNIQUE, created_at TIMESTAMP NOT NULL, last_active_at TIMESTAMP NOT NULL,
            expires_at TIMESTAMP NOT NULL, ended_at TIMESTAMP, end_reason VARCHAR(20))"""))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_user_sessions_user ON user_sessions (user_id)"))
        conn.execute(text("""CREATE TABLE IF NOT EXISTS failed_logins (
            email_hash VARCHAR(64) PRIMARY KEY, failures INT NOT NULL DEFAULT 0, last_failed_at TIMESTAMP NOT NULL,
            locked_until TIMESTAMP)"""))
        # Unqualified is now a closed outcome (not eligible, with a reason); Revisit has a date; Discovery its details
        for table, column, kind in (
            ("leads", "unqualified_reason", "VARCHAR(20)"), ("leads", "unqualified_notes", "TEXT"),
            ("leads", "revisit_date", "TIMESTAMP"), ("leads", "revisit_reason", "VARCHAR(30)"),
            ("opportunities", "discovery_needs", "TEXT"), ("opportunities", "discovery_budget", "VARCHAR(100)"),
            ("opportunities", "discovery_decision_maker", "VARCHAR(150)"),
            ("opportunities", "discovery_timeline", "VARCHAR(100)"),
        ):
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {kind}"))
        # leads that started at Unqualified (when it was the first stage) are open leads: they move to New
        conn.execute(text("UPDATE leads SET stage = 'New' WHERE stage = 'Unqualified' AND unqualified_reason IS NULL"))
        conn.execute(text("ALTER TABLE leads DROP CONSTRAINT IF EXISTS ck_leads_unqualified_reason"))
        conn.execute(text("ALTER TABLE leads ADD CONSTRAINT ck_leads_unqualified_reason "
                          "CHECK (stage <> 'Unqualified' OR unqualified_reason IS NOT NULL)"))
        # the Unassigned Pool: an uploaded lead has no owner until the Admin or a Manager assigns it. Only constraints
        # and new empty columns change: no lead row is updated, so owners and Last Modified stay as they are, and
        # assigned_at stays empty for older leads (their assignment date was never recorded).
        conn.execute(text("ALTER TABLE leads ALTER COLUMN owner_id DROP NOT NULL"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS assigned_at TIMESTAMP"))
        conn.execute(text("ALTER TABLE lead_transfer_requests ALTER COLUMN owner_id DROP NOT NULL"))
        conn.execute(text("ALTER TABLE lead_transfers ADD COLUMN IF NOT EXISTS request_id INT "
                          "REFERENCES lead_transfer_requests(id) ON DELETE SET NULL"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_leads_unassigned ON leads (created_at DESC) "
                          "WHERE owner_id IS NULL"))
        # Campaign open / click tracking (app/tracking.py): new tables and new columns only. Every new column has a
        # default (off / 0 / empty), so no existing row is updated: campaigns made before keep tracking off and no
        # engagement is invented. Times are TIMESTAMPTZ (UTC), unlike the older columns' server time.
        conn.execute(text("""CREATE TABLE IF NOT EXISTS app_settings (
            key VARCHAR(60) PRIMARY KEY, value TEXT, updated_by_id INT REFERENCES users(id), updated_at TIMESTAMPTZ)"""))
        for column, kind in (("track_opens", "BOOLEAN NOT NULL DEFAULT FALSE"),
                             ("track_clicks", "BOOLEAN NOT NULL DEFAULT FALSE")):
            conn.execute(text(f"ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS {column} {kind}"))
        for column, kind in (("tracking_token", "VARCHAR(64)"),
                             ("opens_tracked", "BOOLEAN NOT NULL DEFAULT FALSE"),
                             ("clicks_tracked", "BOOLEAN NOT NULL DEFAULT FALSE"),
                             ("first_open_at", "TIMESTAMPTZ"), ("last_open_at", "TIMESTAMPTZ"),
                             ("open_events", "INT NOT NULL DEFAULT 0"),
                             ("first_click_at", "TIMESTAMPTZ"), ("last_click_at", "TIMESTAMPTZ"),
                             ("click_events", "INT NOT NULL DEFAULT 0")):
            conn.execute(text(f"ALTER TABLE campaign_recipients ADD COLUMN IF NOT EXISTS {column} {kind}"))
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS idx_campaign_recipients_tracking_token "
                          "ON campaign_recipients (tracking_token) WHERE tracking_token IS NOT NULL"))
        conn.execute(text("""CREATE TABLE IF NOT EXISTS campaign_links (
            id SERIAL PRIMARY KEY, campaign_id INT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
            url TEXT NOT NULL, link_key VARCHAR(32) NOT NULL UNIQUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)"""))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_campaign_links_campaign ON campaign_links (campaign_id)"))
        conn.execute(text("""CREATE TABLE IF NOT EXISTS campaign_events (
            id SERIAL PRIMARY KEY, campaign_id INT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
            recipient_id INT NOT NULL REFERENCES campaign_recipients(id) ON DELETE CASCADE,
            kind VARCHAR(5) NOT NULL CHECK (kind IN ('open','click')),
            link_id INT REFERENCES campaign_links(id) ON DELETE SET NULL,
            occurred_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP, automated_hint VARCHAR(60))"""))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_campaign_events_campaign ON campaign_events (campaign_id, kind)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_campaign_events_recipient ON campaign_events (recipient_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_campaign_events_time ON campaign_events (occurred_at)"))
        # Saved list views (Opportunities > Save as View): a new table only; no existing row changes
        conn.execute(text("""CREATE TABLE IF NOT EXISTS saved_views (
            id SERIAL PRIMARY KEY, user_id INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            collection VARCHAR(20) NOT NULL, name VARCHAR(60) NOT NULL, base_view VARCHAR(60) NOT NULL,
            filters TEXT NOT NULL, search VARCHAR(100), sort TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)"""))
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS idx_saved_views_name "
                          "ON saved_views (user_id, collection, lower(name))"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    started = time.monotonic()
    backend = engine.url.get_backend_name()  # never the address or its password
    log.info("startup database=%s log_level=%s", backend, logs.level())
    # With PostgreSQL the tables come from database/schema.sql. Only the local SQLite fallback creates them here.
    step = "create_tables" if backend == "sqlite" else "database_upgrade"
    try:
        if backend == "sqlite":
            Base.metadata.create_all(bind=engine)
        else:
            upgrade_database()
        step = "default_admin"
        with SessionLocal() as db:
            ensure_default_admin(db)  # first start: the Admin who adds everyone else
    except Exception:
        log.exception("startup failed step=%s database=%s", step, backend)
        raise
    # Task reminders (email + bell) and overdue alerts (bell only) (set CHECK_INTERVAL_SECONDS=0 to turn off)
    # and the email campaign sender (both off with CHECK_INTERVAL_SECONDS=0)
    loops = []
    interval = int(os.getenv("CHECK_INTERVAL_SECONDS", "60"))
    if interval > 0:
        loops = [asyncio.create_task(scheduler.loop(SessionLocal)), asyncio.create_task(campaign_sender.loop(SessionLocal))]
    log.info("startup complete duration_ms=%d background_jobs=%s", (time.monotonic() - started) * 1000,
             "reminders,campaigns" if loops else "off")
    yield
    log.info("shutdown")
    llm_tracing.shutdown()  # send the AI traces still waiting (Langfuse, when it is set up)
    for task in loops:
        task.cancel()


app = FastAPI(title="CRM API", version="1.0.0", lifespan=lifespan)

# A request ID and one log line per request, and a safe answer to an unexpected error (app/logs.py). Added first, so
# the CORS layer below also wraps that answer.
app.add_middleware(logs.RequestLogMiddleware)
# Allow the React app to call this API
app.add_middleware(
    CORSMiddleware,
    allow_origins=[os.getenv("FRONTEND_URL", "http://localhost:5173"), "http://localhost:3000", "http://localhost:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)

# Login is open; every other API needs the token from login (see app/security.py)
app.include_router(auth.router)
app.include_router(auth.protected)
# the unsubscribe page is opened from campaign emails, without logging in
app.include_router(campaigns.public)
# lead_files, lead_enrichment and opportunity_files first: their fixed paths (/leads/page, /leads/enrichment...) come before
# /leads/{id}
for router in (user_files.router, emails.router, home.router, lead_files.router, lead_enrichment.router,
               lead_enrichment.contacts_router, campaigns.router, campaigns.leads_router, leads.router, opportunity_files.router,
               opportunities.router, attachments.router, tasks.router, accounts.router, activity.router, assistant.router,
               transfer_requests.router, analytics.router, deleted_leads.router, saved_views.router, outreach.router):
    app.include_router(router, dependencies=[Depends(authenticate)])


@app.get("/api/health/email", tags=["Health"], dependencies=[Depends(authenticate)])
def email_health():
    """Where notification emails go: the Mailpit test inbox or a real mail server (no secrets shown)."""
    return mailer.mode()


@app.post("/api/health/email/test", tags=["Health"], dependencies=[Depends(authenticate)])
def send_test_email(data: schemas.TestEmail):
    """Admin: sends one email right away and reports the mail server's answer. Use it to check SMTP settings."""
    require_admin("send test emails")
    error = mailer.send([data.to], "[SalesTrack] Test Email",
                        "This is a test email from SalesTrack CRM.\n\nIf you can read this, notification emails work.")
    if error:
        raise HTTPException(status_code=502, detail=f"Email not sent: {error}")
    return {"sent": True, "to": data.to, **mailer.mode()}


@app.get("/api/health/db", tags=["Health"])
def db_health(db: Session = Depends(get_db)):
    """Check the database connection."""
    db.execute(text("SELECT 1"))
    return {"database": "connected"}
