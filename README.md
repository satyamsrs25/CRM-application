# SalesTrack CRM

SalesTrack is a web-based Customer Relationship Management (CRM) application for managing the sales cycle from first
enquiry to a won or lost deal. It is modeled on Salesforce Sales Cloud: leads, opportunities, accounts, contacts and
tasks, with role-based access, automated follow-ups, notifications and email.

![Seller Home](frontend/docs/seller-home.png)

## Demo

[Watch the SalesTrack demo video (17 min)](https://srsconsultinc-my.sharepoint.com/personal/nagamani_ch_srsconsultinginc_com/_layouts/15/stream.aspx?id=%2fpersonal%2fnagamani_ch_srsconsultinginc_com%2fDocuments%2fSalesTrack_CRM+application.mov&share=cQqXZCWENaJQT63KiSb3KpnnEgUBgmKLffuHpxHn7NkSH7kzgg) (SRS Consulting sign-in required)

Walkthrough of the Admin, Salesperson and Manager roles: user management and permissions, lead creation, stage flow,
email, tasks and reminders, notifications, lead conversion, closing a deal, and the manager's team view.

## Contents

- [Demo](#demo)
- [Features](#features)
- [Tech stack](#tech-stack)
- [Getting started](#getting-started)
- [Configuration](#configuration)
- [Sales process](#sales-process)
- [Roles and permissions](#roles-and-permissions)
- [Running tests](#running-tests)
- [Project structure](#project-structure)
- [Known limitations and roadmap](#known-limitations-and-roadmap)

## Features

**Sales pipeline**
- Leads and opportunities with list views, search, sorting and an opportunity Kanban board.
- Stage path on every record, with enforced stage order and a full stage history.
- One-step lead conversion into an Account, a Contact and an Opportunity, by the lead's owner, a Manager or the Admin
  (the records stay with the lead's owner; the same comment, task, stage and duplicate rules apply to everyone).
  Start it from the lead page, the Kanban board, or the Leads list: tick one lead and choose
  **Convert to Opportunity** in the selection bar (the same Convert popup; only for one open lead you may convert,
  otherwise the button says why). **Opportunities > Convert a Lead** opens the Leads list.
- New Account needs **Account Name** and **Industry**; **Website** and **Company LinkedIn URL** are optional (checked
  as web addresses when given). There is no Phone on New Account; older accounts keep and show theirs.
- New Contact (Contacts and Account pages) and New Opportunity's **New contact** need **First Name** and **Email** (a
  valid address); **Last Name** is optional. New Contact also needs the account. **Phone** is optional, with a country
  beside it (India, +91, by default; every country is listed with its calling code). A given number is checked against
  that country's numbering rules and saved in international format (e.g. +91 98765 43210); this checks the format only,
  not that the number exists or belongs to the person. The chosen country is shown and saved as the **Region** (see
  below). An optional **LinkedIn Profile URL** (a person's profile) can
  fill the person's details from Apollo; the account is never chosen or changed by it, and another current employer
  is shown as a warning. The same rules apply in the API and the AI Assistant. Choosing an existing contact on New
  Opportunity reuses it as it is. Accounts and contacts made by converting a lead or by an import, and older records,
  may still have fields empty or phones in older formats.
- Automatic follow-up tasks and reminders at each stage.
- One lead per email: an email already on any lead or contact can't be used again (the user is told whose record
  it is).
- Work emails only: a personal mailbox (gmail.com, yahoo.com, outlook.com, hotmail.com and similar) is refused. An
  email on a different company domain than the Company Website (e.g. @srsconsultinginc.com for srsconsultingus.com)
  is asked about once and saved with **Save anyway**.
- Unqualified (with a reason; can be reopened later) and Revisit (a date and reason to come back) for leads that
  aren't ready now.
- Transfer a lead or opportunity (single or bulk, by the owner, a Manager or the Admin): it keeps its stage, and the
  new owner gets the open follow-up tasks, reminders and due dates, plus a notification with the stage, last note
  and open tasks. Every transfer is kept in Transfer History.
- Opportunity attachments: PDF, Word (.docx), PowerPoint (.pptx), Excel (.xlsx), JPG and PNG files (20 MB each), each
  checked by its content, added while the deal is open or once it is Won (labelled Won, with who added it), kept with
  their stage, and viewable after the deal closes (Office files are downloaded, PDF and images open in the browser).
  Files can't be deleted after Won / Lost, and none added after Lost. Older .doc, .ppt and .xls files are refused with
  a request to save them as .docx, .pptx or .xlsx. Files can also be chosen in the Change Stage popup (up to 5); they
  are saved together with the stage change and labelled with the new stage. Files chosen in the Mark as Won popup are
  saved together with the win and labelled Proposal. **Add Files** in the opportunity's Activity tab opens the picker.
- Lead research fields: LinkedIn profile, company website, company LinkedIn page (clickable), turnover, headcount and
  location. The company website and LinkedIn page are optional (checked as web addresses when given).
- A company or account name needs at least one letter or digit in any language ("Société Générale", "3M" and "AT&T" are
  fine; "  " and ".." are not): on New Lead, when a lead's company is changed, on New Account and on New Opportunity's
  new company. An older record's unchanged name doesn't block other edits.
- New Lead needs **First Name**, Company, Email and a **Lead Source** (Website, LinkedIn, Referral, Phone,
  Email, Event, Social Media or Other). **LinkedIn** needs the LinkedIn Profile URL (otherwise it's optional); **Other**
  shows a required **Specify lead source** box (up to 100 characters), saved with the lead and shown beside its source.
  Older leads without these values stay viewable, and an edit that doesn't touch them still saves (the rule applies
  when the user changes that field or the Lead Source). The same rules apply in the API and the AI Assistant.
- **Last Name** is optional on leads and contacts (forms, API, uploads, conversion and the AI Assistant). An absent
  last name is stored as an empty value, so names read "Asha", never "Asha None". A record always keeps a name: New
  Lead and New Contact need the first name; an older lead with only a last name can't have it cleared; an upload row
  needs a first or last name.
- **Phone** is optional on New Lead and Edit Lead, with its country beside it as on New Contact (India +91 first
  chosen; a number starting with + is checked for its own country code; business landlines are fine). A new or
  changed number must be valid and is saved in international format; an older saved number is left as it is until it
  is changed; clearing it saves no phone. Leads without a phone are never matched with each other as duplicates.
  The AI Assistant's leads follow the same checks and duplicate-phone rule; uploads keep a file's phone as given.
  LinkedIn autofill fills it only with a valid number that carries its country code; otherwise it stays blank for the
  user to enter.
- **Region** (leads and contacts) is the country chosen beside the phone, shown by name (India, United States...). It
  is saved when the user picks a country or enters a number for it, and kept when the number is cleared; the default
  India alone, with no number, saves none. Countries that share a calling code (+1: the United States, Canada,
  Jamaica...) are separate choices. With a Region chosen, the number must be valid in that country's own numbering
  plan, typed with or without its +code (Google libphonenumber's per-country rules: a Toronto number is Canadian, a +1
  toll-free number is valid for each +1 country); without one, it is checked as before. Nothing is guessed from a
  number's digits, and older records keep an empty Region. It is copied on conversion, hidden with the phone on pooled
  leads, and in uploads and downloads it has its own **Region (Country)** column (a country name, a code like IN, or a
  calling code only one country uses), separate from Location: a file's **State** or **Region** column is still the
  state in the Location, as before.
- LinkedIn autofill on New Lead: paste a LinkedIn profile URL and the empty fields are filled with the details Apollo
  returns (name, title, a work email Apollo marks verified, direct business phone, and the current employer's
  company name, industry, website and LinkedIn page). These are Apollo's data, not checked by the CRM: review them
  before saving. Nothing is saved until Save; off until `APOLLO_API_KEY` is set.
- Delete a lead (owner, Manager or Admin); the Admin and Managers are notified and it is logged.
- While typing the company on a lead, existing leads and accounts for that company are shown (only owner and stage
  for records the user can't open), so two people don't work the same company.

**Email campaigns** (sent through Outlook)
- Two ways to choose recipients: tick leads in the Leads list and use **Email Campaign** in the selection bar, or
  **Email Campaigns > New Campaign** and type or paste addresses in the **To** field (each becomes a chip; invalid
  ones are marked in red). Recipients don't need to be in the CRM; an address that belongs to one of the user's leads
  is treated as that lead. (Choosing leads by stage is switched off in the app: `STAGE_PICKER` in `CampaignsPage.jsx`.)
- Merge fields in the subject and message: first name, last name, full name, company and the sender's name, with a
  preview before sending. Missing values fill themselves: the company from the email's domain
  (`asha@acme-retail.com` -> "Acme Retail"), the name from the address. Send now or at a set time.
- Paced under Outlook's limits (20 a minute and 1,800 a day by default), with automatic retries (after 5 minutes,
  30 minutes and 2 hours) and a progress page per campaign. If the mailbox settings are wrong, campaigns pause and
  the sender is notified.
- After **Send**, a progress pop-up (Sent / Queued / Failed) follows the campaign while you work. When every email was
  sent it says so and closes by itself after about 10 seconds (not while the pointer or keyboard focus is on it); a
  campaign with failed, bounced, left-out or cancelled emails stays until you close it. Closing never stops sending.
- **Help me write** in New Campaign is the same writing bar as New Email (Polish, Formalize / Friendly / Shorten,
  Undo / Redo) and keeps the merge fields such as `{first_name}`. Campaign drafting uses OpenAI only: with
  `EMAIL_DRAFT_MODE=ollama` (or sample) it says it isn't available, and the campaign is written by hand.
- Campaign emails end with **Unsubscribe** and **Subscribe** links until the person clicks Subscribe; after that
  only with **Unsubscribe** (the lead's owner is told when a lead subscribes or unsubscribes). Outlook's one-click unsubscribe header is on every email. Each link
  opens a page that asks first, with **Cancel**, before anything changes.
- Unsubscribed addresses, leads with no email and invalid emails (no mail server for the domain, or rejected by the
  mail server) are left out of every campaign and listed as "left out" with the reason. One opt-out covers the
  address everywhere: typed in, and on any lead with that email.
- Campaign totals on the Email Campaigns page: **Sent**, **Queued**, **Bounced** (with the bounce rate), **Failed**,
  **Unsubscribed** (people who unsubscribed after a campaign) and **Not sent** (excluded at send time). Every number
  opens its list.
- Leads list views for campaigns: **Working Emails**, **Invalid Emails**, **Unsubscribed Leads** and **No Email**.

**Bulk upload and download**
- Upload up to 100,000 leads at a time from Excel (.xlsx) or CSV. The file is checked
  first (rows ready, duplicates of open leads, invalid rows), then uploaded. No emails are sent to uploaded leads.
- Uploaded leads appear in the normal lead lists with Lead Source **Upload**, and in the **Uploaded Leads** list view.
  A file's Lead Source column is kept (LinkedIn stays LinkedIn; a row without a profile URL gets a "Check" note), and
  a **Lead Source Details** column is kept for Other; downloads include **Lead Source Details**.
  Only a name (First Name or Last Name) and Company are required; a wrong email, link or number is left blank (and listed) instead of
  skipping the row, so the salesperson can fill it in later. A personal email (gmail.com...) is left blank; an email
  on a different company domain than the website is kept with a "Check" note.
- The Leads list loads page by page (100 rows) with server-side search and sorting, so it stays fast with 100,000s of leads.
  The Leads Kanban pages each status column the same way (Previous / Next per column, cards per column, the range and
  the exact total), with the List page's filters (Lead Status, Source, Owner, Created, Last Modified) shown above it.
- Column filters (the arrow in a column header) on Leads, Opportunities, Accounts, Contacts and Tasks: status/stage,
  source, owner, priority, type and date ranges (created, close date, due date).
- Upload opportunities (deals) the same way; the company becomes an account and a contact is added when given.
- Download leads or opportunities to Excel or CSV with a filter (e.g. Won, Lost, Open) and a required reason.
- **History** on the Leads and Opportunities lists shows who uploaded or downloaded, when, what and why.
- Every upload and download is recorded in the Activity Log (who, when, what, how many, reason); the Admin is notified of downloads.

**Access control**
- Role-based access (Salesperson, Manager, Admin) with a configurable **Roles & Permissions** matrix.
- Record-level visibility: salespeople see only their own records unless a Manager grants team access.
- All rules are enforced in the API, not only in the UI.

**Notifications and email**
- In-app notifications (bell and pop-ups) with a 30-day history, plus due-date reminders.
- Per-user email notification preferences.
- New lead: its owner is told ("A new lead has been created and assigned to you.") and so is the owner's active
  Manager (Reports To): "A new lead has been created for your team member." There is no approval step for new leads.
  Each person's email follows their own settings (the owner: assignments when someone else created it, otherwise stage
  updates; the Manager: stage updates); the bell always shows it. A Manager isn't told about a lead they created. An
  upload sends the Manager one summary per team member, never one per row.
- Opportunity Won, Opportunity Lost and Lead Lost: the record's owner is told (bell, and email by their stage-updates
  setting), with the outcome (final amount in the deal's currency, or the lost reason and notes) and a link.
- Write an email from any record (or draft it with **Help me write**), review To, Cc, Subject and Message, then
  **Open in Outlook** opens it in Outlook on the web in a new tab, where attachments are added and it is sent. The CRM
  doesn't send it or log it as sent. A draft too long for an Outlook link is never cut: the composer offers to copy the
  message. (Sending individual emails from the CRM mailbox with CRM attachments is disabled and preserved in
  `frontend/src/Email.jsx` for restoration; the API endpoint is unchanged.)
- Automatic no-reply emails to customers when a lead is created, won or lost (optional per action).

**Administration**
- User management: create users, assign roles, reset passwords, deactivate users and transfer their records.
- Welcome email with a one-time link to set the password (no password is ever emailed); self-service profile and
  password change; **Forgot password?** on the sign-in page emails a one-time reset link (expires in 60 minutes).

## Tech stack

| Layer | Technology |
| --- | --- |
| Frontend | React 19, Vite 6, CSS |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2, Pydantic |
| Database | PostgreSQL 16 |
| Authentication | Token-based login, bcrypt password hashing |
| Email | Microsoft 365 / Outlook (Microsoft Graph) or SMTP; Mailpit for local testing |
| Deployment | Docker Compose, nginx |
| Testing | Pytest (backend), Node test runner (frontend) |

## Getting started

Deploying on a server: see **[DEPLOY.md](DEPLOY.md)** (settings, Outlook email, HTTPS, updates and backups).

### Prerequisites

- Docker Desktop
- Git

### Installation

1. Clone the repository:
   ```
   git clone https://github.com/manic-srs/CRM-application.git
   cd CRM-application
   ```
2. (Optional) Create the environment file and update the values (see [Configuration](#configuration)):
   ```
   cp .env.example .env
   ```
   Without a `.env` file, all outgoing email is captured by the local test inbox.
3. Build and start the services:
   ```
   docker compose up -d --build
   ```

### Services

| Service | URL |
| --- | --- |
| Application | http://localhost:5173 |
| API documentation (Swagger) | http://localhost:8001/docs |
| Test mail inbox (Mailpit) | http://localhost:8026 |
| PostgreSQL | `localhost:5433` (database `crm_db`) |

### First login

1. Sign in with the default Admin account defined by `ADMIN_EMAIL` / `ADMIN_PASSWORD`
   (default `admin@salestrack.local` / `Admin@2026`).
2. Change the default password from the profile menu → **Change Password**.
3. Go to **Users** → **New User** to add Managers and Salespeople.

The database starts empty and is upgraded automatically on startup. Data is persisted in a Docker volume.

### Common commands

| Command | Description |
| --- | --- |
| `docker compose up -d --build` | Build and start (or restart after code changes) |
| `docker compose down` | Stop the services (data is kept) |
| `docker compose down -v` | Stop the services and delete all data |
| `docker compose logs api --tail 50` | View backend logs (including the campaign sender) |

## Configuration

Settings are read from `.env` in the project root. This file is excluded from version control.

| Variable | Description |
| --- | --- |
| `MAIL_PROVIDER` | `smtp` (default) or `graph` |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_TLS`, `SMTP_USER`, `SMTP_PASSWORD` | Outlook SMTP (`smtp.office365.com`, port 587, TLS). Without them, all email goes to the local Mailpit inbox |
| `MS_TENANT_ID`, `MS_CLIENT_ID`, `MS_CLIENT_SECRET` | Outlook through Microsoft Graph (`MAIL_PROVIDER=graph`; an Azure app registration with `Mail.Send`). Recommended for production: Microsoft is turning off basic-auth SMTP |
| `MAIL_FROM` | Sender address for all outgoing email |
| `COMPANY_NAME` | Company name shown in customer emails |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | Default Admin account created on first start |
| `SECRET_KEY` | Secret used to sign login tokens (use a long random value) |
| `SESSION_IDLE_MINUTES`, `SESSION_WARNING_SECONDS` | Automatic sign-out: a warning after 30 minutes without activity, a 60-second countdown with Continue Session, then sign-out; the server ends the session too (`0` minutes = off). `TOKEN_HOURS` (default 12) is the longest a login lasts |
| `APP_URL` | Base URL used in email links (default `http://localhost:5173`) |
| `PUBLIC_URL` | Address of the app that leads can open, used by the Unsubscribe / Subscribe links in campaign emails (falls back to `APP_URL`; must not be localhost on a server) |
| `CAMPAIGN_PER_MINUTE`, `CAMPAIGN_PER_DAY` | Campaign sending pace (defaults 20 and 1,800; Microsoft 365 allows 30 a minute and 2,000 external recipients a day per mailbox) |
| `CAMPAIGN_CHECK_DOMAINS` | Check that a lead's email domain has a mail server before sending (default `true`) |
| `APP_PORT`, `API_PORT`, `DB_PORT`, `MAILPIT_PORT` | Ports for the app, API, database and test inbox (defaults 5173, 8001, 5433, 8026) |
| `APOLLO_API_KEY` | LinkedIn autofill on New Lead (Apollo People Enrichment). Backend only; matched lookups can use Apollo credits |

Apply changes with `docker compose up -d`.

## Sales process

```
Lead:         New -> Nurturing -> Revisit (optional) -> Demo -> Convert
Opportunity:  Opportunity -> Discovery -> Proposal -> Won
Lost:         available from any open stage (reason required)
Unqualified:  available from any open lead stage (reason required); the lead can be reopened
```

| Stage | System behavior |
| --- | --- |
| New | Creates a "Make first contact" task |
| Nurturing / Demo | Closes the previous follow-ups and saves the user's new task; with a demo date, the demo reminder (1 hour before) and a preparation task |
| Revisit | Needs a date to come back and a reason (bad timing, budget next period, asked to call back...); the follow-up task is due on that date |
| Unqualified | Closes the lead with a reason (not a fit, no budget, no authority...) and closes its open tasks; **Reopen** brings it back to New |
| Convert | Creates the Account, Contact and Opportunity (the user's new task goes on the opportunity); moves lead emails to the opportunity |
| Discovery | Records the customer's needs, budget, decision maker and timeline; sets probability to 40% |
| Proposal | Sets probability to 75%, saves the user's new task; the close-date reminder stays |
| Won / Lost | Closes the deal and its open tasks; Won saves the user's post-sale task, which stays open; optional customer email |

**Stage order.** Stages cannot be skipped. Moving forward past a stage requires the user to confirm that stage as
completed, with an optional note recorded in the stage history. Moving back and marking Lost are always allowed.
Implemented in `backend/app/services.py` (`confirm_skipped`).

**Opportunity stage tasks.** An opportunity moves forward (Change Stage, Mark as Won, the Kanban board, the AI
Assistant, with or without files) only when the open tasks of its current stage are done; the popup lists them and the
API refuses the change (409) with the list, changing nothing. Confirming a skipped stage doesn't get round it. Ticking
a task only marks it Done; moving the deal on is always its own step. Date reminders (the close-date reminder) are
not stage work and never hold a deal up. Moving back and Mark as Lost are not limited. Implemented in
`backend/app/services.py` (`require_stage_tasks_done`).

**Stage notes.** Every stage change a user makes needs a note: the Change Stage popup (path, Mark as Complete, Kanban),
the Conversion Comment on Convert ("Enter a conversion comment."), the Closing Note on Won, the Lost Notes on Lost
(with the Lost Reason), and the reason when a cancelled demo
moves the lead back to Nurturing. The API refuses a missing or blank note and then changes nothing. The note is saved
in the stage history (on conversion also as the new opportunity's first entry). Creating a record needs no note.
Implemented in `backend/app/schemas.py` (`StageNote`).

**New task with each stage change.** Every stage change except Lost also needs a New Task (subject and due date;
priority, assignee, reminder and description as on the task form), in the same popup below the note: the next
follow-up, the first task of the new opportunity on Convert, or a post-sale task (e.g. handover) on Won, which stays
open on the won deal. It replaces the system's automatic follow-up for that change; reminders tied to dates (demo,
close date) stay. It goes to the record's owner unless a user who may assign tasks picks someone else. The change,
note, task and any files are saved together or not at all. Implemented in `backend/app/schemas.py` (`StageTask`) and
`backend/app/services.py` (`add_stage_task`).

**Bulk upload.** Leads > Upload accepts .xlsx or .csv files with up to 100,000 rows (50 MB). Common column names
are recognised (First Name, Last Name, Title, Company, Email, Person Linkedin Url, Website, Company Linkedin Url,
Annual Revenue, # Employees, City, State or Region, Country, and Region (Country) for the country Region). A First Name or Last Name, and Company, are required. Rows whose email or LinkedIn
profile already belongs to an open lead are skipped. Implemented in `backend/app/routers/lead_files.py`.

**One lead per email.** An email can belong to one lead only: a lead can't be created or edited with an email that is
already on another lead (any stage) or a contact. The message names the record and its owner (only the owner for
records the user can't open). Implemented in `backend/app/routers/leads.py` (`check_email_free`).

**Lead email domain.** The email should be on the company's domain (as its Company Website; subdomains count).
Personal mailboxes are refused. Another company domain is asked about once, then saved with **Save anyway** (some
companies email from one domain and host their website on another). Implemented in `backend/app/services.py`
(`email_website_problem`, `is_personal_email`).

**Transfer.** A transferred lead or opportunity continues at its current stage. The new owner gets all open
follow-up tasks with their reminders and due dates (the previous owner's and the system's), and a notification
with the stage, the last note, the open tasks and the transfer note. Bulk transfers and the Admin's "transfer a
user's records" work the same way and are listed in Transfer History. Implemented in `backend/app/services.py`
(`reassign_system_tasks`, `handover_lines`).

**Transfer requests.** Leads > Transfer Requests lists To Approve, My Requests and All, page by page. In To Approve,
**Requested By** shows one requester's requests (only people with requests the user may decide are offered; the
filter and the counts cover the whole list, not the loaded page). The Admin and Managers can tick requests and use
**Approve Selected** or **Reject Selected** (one note for all; a reason is required to reject): up to 100 at a time,
only the ones ticked on the page shown (the header box ticks this page only; a new filter or page clears the ticks).
Each request is checked and decided on its own, exactly like a single Approve or Reject (who may decide it, still
pending, the lead still open and with the same owner, a pooled lead still unassigned), with its own history, Activity
Log line and the requester's notification; the result lists what was decided, what someone else decided or changed
meanwhile (left as it is) and what wasn't possible. Implemented in `backend/app/routers/transfer_requests.py`.

**Email campaigns.** The sender runs every minute in the API and sends up to `CAMPAIGN_PER_MINUTE` emails, never more
than `CAMPAIGN_PER_DAY` in 24 hours across all campaigns. Failed sends are retried 3 times; an address the mail
server rejects (550 / 5.1.x) is marked invalid and left out of later campaigns. Unsubscribe links are signed, so they
can't be guessed for another lead. Implemented in `backend/app/campaigns.py` and
`backend/app/routers/campaigns.py`. Setting up Outlook for campaigns: see [DEPLOY.md](DEPLOY.md).

## Roles and permissions

| Role | Default access |
| --- | --- |
| Salesperson | Views and edits own leads, opportunities, accounts, contacts, tasks and emails |
| Manager | Views and edits all records, reassigns owners, grants team access to salespeople |
| Admin | Full access, including user management and the permissions matrix |

- **Roles & Permissions** (Admin): enable or disable each permission for the Salesperson and Manager roles. Admin permissions are fixed.
- **Team access** (Users page): grants a salesperson read-only access to all team records.
- Records outside a user's access are hidden from lists, search, dashboards and direct links.

Access rules are implemented in `backend/app/security.py`.

## Running tests

```
docker compose exec api pip install -q pytest httpx
docker compose exec -e MAIL_ASYNC=false api pytest -q   # backend
cd frontend && npm test                                  # frontend
```

Backend tests run against a temporary database and do not send real email.

## Project structure

```
CRM-application/
├── backend/              FastAPI application (routers, models, security, email, scheduler, tests)
├── frontend/             React application (pages, components, styles)
├── database/             PostgreSQL schema, views and optional seed data
├── docker-compose.yml    Database, API, frontend and mail inbox services
└── .env.example          Environment variable template
```

See [backend/README.md](backend/README.md) and [frontend/README.md](frontend/README.md) for module details.

## Known limitations and roadmap

**Limitations**
- Runs as a single local deployment; a shared database or hosted environment is required for multi-user access across machines.
- Production email requires a Microsoft 365 mailbox (SMTP or Graph with an Azure app registration).
- Campaign emails are plain text; a mailbox can send to about 2,000 external recipients a day.
- Customer replies are not synced back into the CRM.
- Password links (new user setup: 72 hours, Forgot password: 60 minutes) work once; change the times with
  `PASSWORD_SETUP_HOURS` / `PASSWORD_RESET_MINUTES` (a reset link never lasts more than an hour). Links open `APP_URL`,
  so set it to the address people use.
- Passwords need at least 8 characters, an uppercase letter, a number and a special character when they are set;
  existing passwords keep working. Three incorrect passwords in a row pause signing in to that account for 5 minutes
  (there is no permanent lockout). Resetting or changing a password signs out the account's other sessions.

**Roadmap**
- AI assistant to draft follow-up emails from a previous conversation
- Email templates
- Inbound email sync

## AI email drafting

In **New Email**, click **Help me write** to open the writing bar. Before a draft exists, enter your request and
press **Enter** or the blue arrow; a blank request uses the saved sales stage. **Shift+Enter** adds a line.
After generation, the bar shows **Describe your change**, **Polish**, the refinement menu, and undo/redo.

- **New email:** the request writes an editable subject and message. A subject you already typed is kept unless
  you ask to change it; a blank subject is filled.
- **Change the draft:** describe an edit and press **Enter** or **Polish**. You can request changes to the message,
  the subject, or both. Otherwise the existing subject and facts are preserved.
- **Refine:** **Formalize** uses a formal business register, **Friendly** uses warmer conversational language,
  and **Shorten** removes filler, targeting about half the meaningful body length on longer drafts while keeping facts.
- **Start over:** **×** moves from the editing bar to the writing bar; a second **×** returns to **Help me write**.
  The current email stays intact until another draft succeeds. **Escape** closes the bar.
- **CRM emails only:** introductions and outreach, follow-ups, demo scheduling, discovery questions, proposals,
  negotiation, closure and customer handover. A request that isn't about writing this email (a general question such
  as "what is algebra", a leave request, a poem…), or a refinement of text that isn't a customer email, shows
  "Ask relevant to CRM" and keeps your subject, message and request as they were. A basic request such as "can you
  write an email" uses the saved sales stage to create a starting draft. Other requests without a clear purpose ask for
  more context. Writing by hand is always available.
- **Sender details:** the signed-in user's name and email fill any "[Your Name]"-style placeholder. The CRM doesn't
  know your company or job title, so drafts don't name, describe or invent them.

Example: "Follow up on the demo and ask about their timeline."

A draft fills only the subject and message. To, Cc, attachments, the related record, its owner and stage don't change,
and nothing is sent: **Open in Outlook** stays a separate action. The subject and message stay editable
while a draft is written; if you edit them, change To, close the bar or the composer, or press Cancel, that answer is
not applied. **Undo** / **Redo** restore the subject and message together and turn off once you edit the email
yourself. Errors, timeouts and refusals keep your email as it was. Always review the draft before sending.

How the server enforces this (`app/ai_email.py`, `POST /api/emails/draft`):
- Scope first: whenever the request carries text the user wrote (a typed request, or Formalize/Friendly/Shorten of
  the current draft), a short separate scope check with the same provider and model classifies it as a CRM email or
  unrelated before anything is drafted. Unrelated returns 422 "Ask relevant to CRM" and the drafting model is never
  called, so its sales context can't turn a general question into a stage introduction. Menu options, stage buttons
  and a plain "write an email" are written by the server and need no check. Clearly personal requests (leave or
  vacation requests, poems…) are refused before any call.
- The drafting model must then answer with structured JSON: `outcome` (`draft`, `unsupported` or `needs_context`),
  `subject` and `body`. Only a valid `draft` reaches the composer; `unsupported` ("Ask relevant to CRM") and
  `needs_context` return 422, whatever action or stage the client sent.
- The server decides whether it is a new email or a revision (`draft_type`), keeps the user's subject unless the
  request mentions the subject, adds the sender's signature once, replaces web links the user didn't supply with
  `[link]`, and rejects replies that are empty or only a greeting and signature.
- Drafts are instructed to use professional B2B sales language, to address the recipient as the CRM customer (never
  as the sender's manager or colleague), and not to invent dates, amounts, links, products, commitments or completed
  actions. The model receives the lead lifecycle (New → Nurturing → optional Revisit → Demo → Converted, with
  Unqualified/Lost outcomes) and the opportunity lifecycle (Opportunity → Discovery → Proposal → Won, with Lost
  outcomes); conversion is not a won deal.

Enable real AI generation in the root `.env` beside `docker-compose.yml`:

```dotenv
EMAIL_DRAFT_MODE=openai
OPENAI_API_KEY=your-openai-api-key
OPENAI_EMAIL_MODEL=gpt-4.1-mini
```

Run `docker compose up -d --build` after changing mode or model. Docker mounts the root
`.env` file as a read-only secret at `/run/secrets/ai_settings`. The key is not copied into
images, frontend code, or Docker environment configuration. It is read into backend memory
and sent to OpenAI as an authorization header. Never commit `.env` or put the key in a
`VITE_` variable. A backend run directly with Uvicorn can use backend environment variables.

In OpenAI mode, the backend uses the Responses API with structured output and `store: false`. Requests include the
description, the latest saved CRM stage, minimal customer context (name and company when available; no name when To
was changed to someone else) and, when a draft is being revised, its current subject and text. Instructions and draft
text are treated as untrusted data. Email addresses, attachments, internal notes, lost reasons and email history are
not included. Access requires the email permission and access to the related CRM record. Sample mode
(`EMAIL_DRAFT_MODE=sample`) is for backend tests: it doesn't interpret instructions or refine drafts. No API call
sends an email or changes the CRM.

### Open-source AI models (Ollama or any OpenAI-compatible server)

The AI Assistant, lead email drafts and campaign drafts all work with open-source models, not only OpenAI. Any model
family works (Qwen, Llama, Mistral, Granite, Gemma, Phi...). The AI Assistant needs a model with **tool calling**;
email drafting works with almost any chat model.

**Option 1: Ollama.** Install a model (`ollama pull qwen3.5:9b`, `ollama pull llama3.1:8b`, ...) and set in `.env`:

```dotenv
ASSISTANT_PROVIDER=ollama
OLLAMA_MODEL=qwen3.5:9b          # the AI Assistant: needs the "tools" tag on ollama.com
EMAIL_DRAFT_MODE=ollama          # lead email drafts and campaign drafts
OLLAMA_EMAIL_MODEL=qwen3.5:9b    # optional: defaults to OLLAMA_MODEL
OLLAMA_BASE_URL=http://host.docker.internal:11434
```

**Option 2: any OpenAI-compatible server** (vLLM, LM Studio, llama.cpp server, LocalAI, TGI, or a hosted
open-model API). Set in `.env`:

```dotenv
ASSISTANT_PROVIDER=openai_compatible
EMAIL_DRAFT_MODE=openai_compatible
LLM_BASE_URL=http://host.docker.internal:1234/v1   # LM Studio; vLLM: :8000/v1; llama.cpp: :8080/v1
LLM_MODEL=meta-llama-3.1-8b-instruct                # a name from the server's /v1/models list
LLM_EMAIL_MODEL=                                    # optional: defaults to LLM_MODEL
LLM_API_KEY=                                        # only if the server needs one
```

For the AI Assistant on vLLM, start the server with tool calling on: `--enable-auto-tool-choice` and the
`--tool-call-parser` for your model (e.g. `hermes` for Qwen, `llama3_json` for Llama 3.1, `mistral` for Mistral).

**Check the setup** as the Admin: `GET /api/assistant/status?check=true` says whether the server is reachable, the
model is there and (with Ollama) it supports tools, with a clear message for each problem.

Open models answer in different ways, and the backend handles them for every model (`backend/app/local_ai.py`):
reasoning left in the reply (`<think>`, `<thinking>`, `<reasoning>`) is removed; a tool call written as text instead
of a real tool call is read and run, in the formats the main model families use (Hermes / Qwen `<tool_call>`, Qwen
XML, Llama 3.1 `<|python_tag|>` and `<function=...>`, Mistral `[TOOL_CALLS]`, bare JSON naming a CRM tool); JSON
drafts in fences or after a preamble are pulled out, and the model is asked once more when a reply has no JSON; a
server or model without JSON-schema or thinking support gets the request again without it.

Smaller models are faster but less reliable at actions (creating leads, booking demos). On a laptop without a GPU,
use a 2B to 4B model, or run the model on a machine with a GPU and point `OLLAMA_BASE_URL` / `LLM_BASE_URL` at it.

Run `docker compose up -d --build`, reopen New Email, choose **Help me write**, describe the email, and click the blue arrow.
The local model needs no OpenAI key; email drafting in Ollama mode does not read or send that key.
Keep Ollama running. The first draft can take up to two minutes while the model loads.
The model stays loaded for 30 minutes after each draft to reduce reload delays; it continues
to use memory during that time. Adjust `OLLAMA_KEEP_ALIVE` to change this idle period.
Drafts use the same CRM context, validation, subject handling and signature rules as OpenAI drafts.
Nothing is sent or saved by the CRM; you send the email from Outlook. To switch back, set `EMAIL_DRAFT_MODE=openai`
and configure a valid `OPENAI_API_KEY`. For a backend running directly on your Mac, use
`OLLAMA_BASE_URL=http://localhost:11434`.

### Email drafting reliability

The writing bar shows a generate arrow before a draft exists, then Polish, the refinement menu, and undo/redo.
The arrow and Enter perform the same action; a blank request can use the record's saved sales stage.
A completed AI edit clears the instruction field. Editing the request, subject or message cancels pending work;
late responses are checked against the current composer before they can be applied.

Drafting is authenticated and checked against the record's permissions. The model receives minimal record context,
has no tools and cannot send email or modify a record. Requests and model output have size/schema checks; subjects
reject control characters before a provider call and before applying generated output. Provider failures are sanitized.
Only provider name, HTTP status and elapsed time are logged by the drafting code, without prompts, bodies or credentials.

The API accepts one draft per user, one local Ollama draft at a time, and at most four active drafts per process.
Busy requests return 429/503 with Retry-After rather than queuing indefinitely. Browser disconnects and deadlines
cancel the API's provider coroutine. Whether a disconnected inference stops immediately also depends on the model server.
These limits are per API process: use a shared admission/rate limiter before scaling to multiple workers or replicas
that share one model server. Hosted API usage budgets and deployment authentication/network controls must be configured
for the deployment. Human review remains required because model instructions and validation cannot guarantee factual accuracy.
