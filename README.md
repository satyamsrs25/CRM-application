# SalesTrack CRM

SalesTrack helps sales teams manage leads, follow-ups, demos and opportunities in one place. It brings together a sales dashboard, task management, List and Kanban views, personal saved views, email campaigns and optional AI assistance.

![SalesTrack sales dashboard](docs/screenshots/dashboard.jpg)

Screenshots show the actual application in an isolated test environment with fictional users and records. Campaign engagement figures are test signals, not evidence of real customer opens.

## Contents

- [Application overview](#application-overview)
- [Roles and access](#roles-and-access)
- [Sales workflow](#sales-workflow)
- [Tasks and overdue work](#tasks-and-overdue-work)
- [Email and campaign tracking](#email-and-campaign-tracking)
- [Login and session security](#login-and-session-security)
- [Getting started](#getting-started)
- [Configuration](#configuration)
- [AI and Apollo integrations](#ai-and-apollo-integrations)
- [Development and tests](#development-and-tests)
- [Project structure](#project-structure)
- [Deployment and current limitations](#deployment-and-current-limitations)
- [Demo recording](#demo-recording)

## Application overview

| Area | What you can do |
| --- | --- |
| Home: Dashboard | See active tasks, scheduled demos, pipeline values, follow-up activity, scorecards and recent records. Choose a reporting period and currency. |
| Home: Analytics | Build charts, change reporting dimensions, download results and share reports with permitted users. |
| Leads | Create or upload leads, request assignment, transfer ownership, record notes, track stages and convert a qualified lead. |
| Opportunities | Work deals through Discovery and Proposal to Won or Lost, with stage tasks, notes, close dates and file attachments. |
| Tasks | Create follow-ups, set reminders, filter lists, find overdue tasks and mark completed work Done. |
| Accounts and Contacts | Maintain companies and the people associated with them, linked to leads and opportunities. |
| Email Campaigns | Send paced campaigns, use merge fields and optional AI drafting, and inspect sending status and tracked engagement. |
| AI Assistant | Ask about permitted CRM records and request supported actions. Record-changing actions use the application's permission and workflow checks. |
| Manage Access | Manage users, teams and permissions, and inspect activity according to your role. |

<details>
<summary>View Home Analytics</summary>

![Home Analytics with example charts](docs/screenshots/analytics.jpg)

</details>

### Lists, boards and saved views

- Leads and Opportunities have List and Kanban views, search, sorting and filters.
- Leads include Owner filtering where permitted, an Unassigned Pool and a Stalled filter with its count.
- Opportunities include Owner, Currency, Overdue / Stuck and Closing This Month filters. Board amounts remain grouped by currency rather than being combined into a single converted total.
- Standard views show **Save as View**. A personal saved view shows **Manage View**, with **Update View**, Rename and Delete. Changed filters, search or sorting show **Unsaved changes** until explicitly saved.
- Saved views are personal and cannot grant access to records outside the user's existing permissions.
- Kanban cards show stage duration, stalled borders and accessible task/contact details. Closed records stay neutral; missing stage evidence is not replaced with an invented date.

![Lead Kanban board with stage badges and filters](docs/screenshots/leads-kanban.jpg)

## Roles and access

| Role | Default responsibilities |
| --- | --- |
| Salesperson | Work owned records and tasks, request leads from the pool, transfer owned leads, and use permitted email, upload and reporting features. |
| Manager | View and edit team records, assign and reassign owners, approve eligible requests, manage Salespeople reporting to them, and grant team visibility. |
| Admin | Manage users and role permissions, inspect the Activity Log and control global email tracking, in addition to sales work. |

The Admin can change Manager and Salesperson permissions in **Manage Access > Permissions**. Team visibility and management of direct reports are separate permissions: do not assume that every Manager action is restricted to the same reporting group. A Salesperson granted team access gains visibility, not permission to edit other owners' records. Pooled leads hide contact details from Salespeople until assigned.

The API enforces permissions for lists, searches, reports, direct record links and changes. Hiding a button is not the access-control boundary.

<details>
<summary>View the permissions screen</summary>

![Admin permission matrix](docs/screenshots/permissions.jpg)

</details>

## Sales workflow

```text
Lead:         New -> Nurturing -> Revisit (optional) -> Demo -> Convert
Opportunity:  Opportunity -> Discovery -> Proposal -> Won
Other exits:  Lost from an open stage; Unqualified for an open lead
```

1. Create a lead manually, optionally using Apollo enrichment from a LinkedIn profile URL, or check and upload an Excel/CSV file.
2. Uploaded leads enter the Unassigned Pool. Salespeople request assignment; eligible Managers or Admins assign them or decide the request.
3. Complete follow-ups and record notes as the lead progresses. Stage changes require the relevant note and next task; Demo and Revisit have their own date requirements.
4. Convert a ready lead into an opportunity, creating or reusing the associated account/contact as appropriate. The original lead remains marked Converted.
5. Complete the opportunity's current-stage tasks before moving forward. Record Discovery details, follow up on the Proposal, then mark the deal Won or Lost with the required information.

Required stages cannot simply be bypassed. If earlier work happened outside the CRM, the application can require confirmation of that completed stage. Revisit is optional. Moving back and closing Lost follow their own checks.

Transfers retain the record's stage and history and hand over open follow-up tasks with their due dates and reminders. Deleted leads can be restored by permitted users within the retention period; restored leads return to the Unassigned Pool.

<details>
<summary>View the opportunity board</summary>

![Opportunity stages and amounts on the Kanban board](docs/screenshots/opportunities-kanban.jpg)

</details>

### Stage ageing

Stage ratings use fixed thresholds, shared by the lists, record pages and boards. There is no configurable Stage Limits button.

| Record | Stage | Needs attention from | Stalled from |
| --- | --- | --- | --- |
| Lead | New | 2 days | 5 days |
| Lead | Nurturing | 7 days | 14 days |
| Lead | Revisit | 14 days | 30 days |
| Lead | Demo | 5 days | 10 days |
| Opportunity | Opportunity | 2 days | 5 days |
| Opportunity | Discovery | 7 days | 14 days |
| Opportunity | Proposal | 14 days | 30 days |

Unassigned waiting time is neutral. Assignment and stage-history evidence determine the clock; transferring ownership does not restart the stage duration. Won/Lost records are not rated. These ratings do not trigger automatic three-day inactivity emails.

### Uploads and duplicate checks

Use **Leads > Upload > Check file** before saving. The preview reports ready rows, duplicates, invalid rows and warnings. Supported files are `.xlsx` and `.csv`; download the sample file for the current columns.

- First Name and Company are required for lead imports; names, supplied phone numbers and supplied emails are validated.
- Existing lead/contact emails and duplicate LinkedIn profiles on open leads are checked before import.
- Invalid rows are listed with their reasons. Some optional invalid values are left blank with a warning.
- A different business email domain from the company website is retained with a warning; it is not automatically discarded just for differing. Personal-mailbox handling has separate checks.
- Uploaded leads start at New without an owner. Importing historical stages or assigning multiple owners from spreadsheet columns is not an advertised workflow.
- Downloads require a reason and are recorded in the Activity Log. Upload/download history is available to permitted users.

## Tasks and overdue work

The Tasks dropdown contains All Tasks, My Tasks, Open Tasks, Completed Tasks, **Overdue Tasks**, and My Open Tasks when team visibility makes that distinction useful.

**Overdue Tasks shows Open tasks due before today in the server's time zone.** A task due earlier today is not overdue until the next day. Done and Auto-closed tasks are excluded. The default Compose server time zone is America/New_York.

- Search and column filters combine with the chosen view; filtering happens before the displayed list is paged.
- Changing views resets the page and clears selected rows.
- Marking a task Done or moving its due date into the future removes it from the overdue view when appropriate.
- The Due Date column's Overdue filter uses the browser's day, so it can differ from the server-based view near midnight. Refresh a page left open overnight to load the new overdue flags.
- Reminder and daily overdue notifications follow existing owner preferences. Past demo tasks do not continue generating demo reminder emails.

![Overdue Tasks in the Tasks list-view dropdown](docs/screenshots/overdue-tasks.jpg)

## Email and campaign tracking

### Individual email drafts

**Send Email > Open in Outlook** hands the draft, including To, Cc, subject and body, to Outlook on the web. Review it, add attachments there and send from Outlook. This UI workflow does not send the email through the CRM or record an open signal. Long drafts offer a copy fallback rather than silently truncating the message.

### CRM-sent campaigns

Campaigns are sent by the backend through configured SMTP or Microsoft Graph, not by opening Outlook. Choose recipients from selected leads or typed email addresses, add merge fields and optional Cc, then send or schedule.

- Default pacing is 20 emails per minute and 1,800 per day across campaigns. These application settings are not a guarantee of the mailbox provider's allowed quota.
- Sending status, retries, Pause, Resume and Cancel help manage delivery. Sent means accepted by the mail service, not proof of inbox delivery or reading.
- A campaign's Cc addresses receive a copy for each recipient's email.
- Unsubscribed and invalid recipients are excluded according to the campaign checks.
- Tracking requires both the Admin's global setting and the campaign's Track opens / Track clicks choices.
- **Unique Opens**, **Unique Clicks** and **No Open Detected** filter the recipient list. Completed tracked campaigns refresh while visible, normally every 30 seconds; sending campaigns refresh more frequently.

![Completed campaign with recipient engagement](docs/screenshots/campaign-engagement.jpg)

The screenshot uses simulated test signals, with collection switched off at capture time. Historical signals remain visible when tracking is off.

### Public links must be reachable

Set `APP_URL` to the address users open and `PUBLIC_URL` to an externally reachable HTTPS base serving `/api/public/` routes. `PUBLIC_URL` falls back to `APP_URL` when empty. Notification and password links use `APP_URL`; campaign tracking and unsubscribe links use the public base.

`localhost` links cannot be reached by recipients on other machines or by external mail-image services. After changing the public address, send a new tracked test email: existing messages retain the URLs embedded when sent. A public-looking URL alone does not verify DNS, HTTPS or proxy reachability.

An open signal means an image request, and a click signal means a tracked-link request. Image blocking, privacy proxies, scanners and forwarding affect results. **No Open Detected does not mean unread.** A forwarded email's signals belong to its original campaign recipient. The default signal retention is 90 days; collection does not store IP address, location or device details.

## Login and session security

- New users receive a one-time password-setup link, valid for 72 hours by default. Password reset links work once and expire within one hour.
- Password-setting paths require at least 8 characters, an uppercase letter, a number and a special character. Passwords are limited to 72 UTF-8 bytes for bcrypt. Existing passwords are still accepted at sign-in until changed.
- Three consecutive incorrect passwords pause sign-in for five minutes. Lockout state persists across browsers and API restarts; permanent account blocking is not implemented.
- Server-side sessions support logout and revocation. Resetting a password ends all sessions; Change Password keeps the current session and ends other sessions. Deactivation also revokes sessions.
- Default inactivity behavior is a warning after 30 minutes, then a 60-second Continue Session countdown before sign-out. Tabs share activity; background polling does not count. The server also enforces expiry, with a short reporting tolerance and a default 12-hour maximum session lifetime.

Forgot Password uses the address entered at sign-in. Every validly formatted address (registered, unknown or deactivated) gets the same answer, and only an active account's registered address receives a reset email, at most once a minute. The answer is sent before the account is looked up: the lookup, the new link and the email happen afterwards, so a slow database or mail server can't make an address with an account answer later. Every answer also waits the same short delay (`FORGOT_PASSWORD_MIN_SECONDS`, default 0.5 seconds).

## Getting started

For a fresh local installation, install Git and Docker Desktop, then run:

```powershell
git clone --branch qa_main https://github.com/satyamsrs25/CRM-application.git
cd CRM-application
Copy-Item .env.example .env
```

On macOS/Linux, use `cp .env.example .env` for the last step. Keep the `.env` file even when optional integrations are unused: Compose mounts it as a backend secret file. Do not commit it. These copy instructions are for a fresh clone; do not overwrite an existing configured `.env`.

Review the settings, then start:

```sh
docker compose up -d --build
```

| Service | Local address |
| --- | --- |
| Application | http://localhost:5173 |
| API documentation | http://localhost:8001/docs |
| Mailpit test inbox | http://localhost:8026 |
| PostgreSQL | `localhost:5433`, database `crm_db` |

With the default mail configuration, messages go to Mailpit. **An existing `.env` can enable real email**; check the active transport before testing sends or restarting background jobs.

### First sign-in

1. Use the initial Admin defined by `ADMIN_EMAIL` and `ADMIN_PASSWORD` (local defaults: `admin@salestrack.local` / `Admin@2026`).
2. Change the password through the profile menu. Set a strong `SECRET_KEY` and suitable initial credentials before shared deployment.
3. Open **Manage Access > People > Add User** to add Managers and Salespeople. New users set their own passwords from the emailed link; there is no public sign-up.

New installations initialize the schema automatically. Existing installations run the startup upgrade; records persist in the PostgreSQL Docker volume. Before an update, back up and rehearse schema changes, inspect pending campaigns/reminders and preserve the existing environment configuration.

## Configuration

See [.env.example](.env.example) for supported settings and [DEPLOY.md](DEPLOY.md) for deployment instructions. Do not put secrets in frontend `VITE_` variables.

| Settings | Purpose |
| --- | --- |
| `APP_URL`, `PUBLIC_URL` | User-facing links and public campaign links; use reachable HTTPS addresses for shared deployment. |
| `MAIL_PROVIDER` | `smtp` (default) or `graph`. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_TLS`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_FROM` | SMTP transport and sender; defaults target Mailpit. |
| `MS_TENANT_ID`, `MS_CLIENT_ID`, `MS_CLIENT_SECRET` | Microsoft Graph application credentials when `MAIL_PROVIDER=graph`; requires appropriate mailbox/send permissions. |
| `COMPANY_NAME` | Company wording in customer emails and drafting context. |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `SECRET_KEY` | Initial Admin and authentication configuration. |
| `ALLOWED_EMAIL_DOMAINS` | Domains permitted for new user accounts; separate from lead-email validation. |
| `PASSWORD_SETUP_HOURS`, `PASSWORD_RESET_MINUTES` | Default setup lifetime 72 hours; reset lifetime capped at 60 minutes. |
| `SESSION_IDLE_MINUTES`, `SESSION_WARNING_SECONDS` | Defaults 30 minutes and 60 seconds. `0` idle minutes disables the inactivity policy. |
| `LOG_LEVEL`, `LOG_SLOW_REQUEST_MS` | Server log detail (default `INFO`) and the slow-request warning threshold (default 5000 ms). See [docs/logging.md](docs/logging.md) for viewing logs, request IDs and redaction. |
| `CAMPAIGN_PER_MINUTE`, `CAMPAIGN_PER_DAY`, `CAMPAIGN_CHECK_DOMAINS` | Campaign pacing and mail-domain checks. |
| `APOLLO_API_KEY` | Optional backend enrichment; matching lookups can consume Apollo credits. |
| `OPENAI_*`, `OLLAMA_*`, `LLM_*`, `ASSISTANT_PROVIDER`, `EMAIL_DRAFT_MODE` | Optional AI providers; examples below. |
| `APP_PORT`, `API_PORT`, `DB_PORT`, `MAILPIT_PORT` | Service bindings; defaults 5173, 8001, 5433 and 8026. |

Environment changes may need container recreation; image/code changes need a rebuild. For an existing installation, use a controlled API/frontend update after checking backups and pending mail:

```sh
docker compose up -d --build --no-deps api frontend
```

Do not remove database volumes when applying ordinary updates.

## AI and Apollo integrations

AI is optional. The Assistant and email drafting can use OpenAI, Ollama or a configured OpenAI-compatible model server. Compatibility depends on the server's endpoints, model output and tool support; not every model supports CRM actions equally well.

| Setup | Example backend settings in `.env` |
| --- | --- |
| OpenAI | `ASSISTANT_PROVIDER=openai`, `EMAIL_DRAFT_MODE=openai`, `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_EMAIL_MODEL` |
| Ollama | `ASSISTANT_PROVIDER=ollama`, `EMAIL_DRAFT_MODE=ollama`, `OLLAMA_MODEL`, optional `OLLAMA_EMAIL_MODEL`, `OLLAMA_BASE_URL=http://host.docker.internal:11434` |
| OpenAI-compatible chat server | `ASSISTANT_PROVIDER=openai_compatible`, `EMAIL_DRAFT_MODE=openai_compatible`, `LLM_BASE_URL`, `LLM_MODEL`, optional `LLM_EMAIL_MODEL` / `LLM_API_KEY` |

The Assistant uses tools for supported CRM actions; configure the model server's tool calling accordingly. Email drafting has no record-changing tools. `OPENAI_BASE_URL` can redirect the OpenAI provider to a gateway; the OpenAI email mode uses its `/responses` endpoint. For a chat-completions server, configure the explicit `openai_compatible` mode and `LLM_BASE_URL` instead. The Admin can inspect integration availability using `GET /api/assistant/status?check=true`.

**Help me write** supports an initial draft and refinements such as Polish, Formalize, Friendly and Shorten, with Undo/Redo. It is available in individual email and campaign composition. Drafts remain editable and require review; generation does not send email. Provider errors should leave the user's existing draft intact.

AI requests use the current question and permitted CRM context; using a remote provider sends that context outside the deployment. The application does not self-train from users' edits. Shared prompt codes and editable team prompt libraries are not implemented.

Apollo autofill can populate available person/company fields from a LinkedIn profile. Review the returned data before saving. Autofill is disabled without backend configuration; it is not a guarantee that every profile or contact field can be found.

## Development and tests

| Layer | Technology |
| --- | --- |
| Frontend | React 19, Vite 6, CSS |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2, Pydantic |
| Database | PostgreSQL 16 |
| Authentication | bcrypt and server-side sessions |
| Email | SMTP or Microsoft Graph; Mailpit for isolated testing |
| Deployment | Docker Compose and nginx |
| Tests | Pytest and Node's test runner |

Run tests in a disposable development environment rather than a live mail-enabled deployment.

Backend (from `backend/`, with a Python environment activated):

```sh
python -m pip install -r requirements.txt
python -m pytest -q
```

Backend test fixtures use an isolated in-memory database. PostgreSQL-specific behavior still needs integration checks.

Frontend (from `frontend/`):

```sh
npm ci
npm test
node --test src/passwordLinks.test.js src/idleSession.test.js src/campaignRefresh.test.js src/campaignSample.test.js
npm run build
```

`npm test` currently runs `src/domain.test.js`; the explicit command covers the additional focused suites. `npm run test:integration` is available for the integration harness; inspect [frontend/tests/integration.test.js](frontend/tests/integration.test.js) before running it against any environment.

Useful diagnostics:

```sh
docker compose ps
docker compose logs --tail 100 api frontend
docker compose config --quiet
```

## Project structure

```text
backend/app/          API routes, models, permissions, sessions, mail, AI and background work
backend/tests/        Backend tests and isolated fixtures
frontend/src/         React pages, UI helpers and frontend tests
frontend/nginx.conf   Frontend serving and API proxy routes
database/             PostgreSQL schema, views and optional seed scripts
docs/screenshots/     Current README images using fictional scratch data
docs/logging.md       Server logs: how to view them, request IDs, settings and known gaps
docker-compose.yml    Database, API, frontend and test-mail services
.env.example          Configuration template; keep real .env untracked
DEPLOY.md             Deployment, transport, backup and HTTPS guidance
```

## Deployment and current limitations

- Users on different machines need a shared reachable deployment. Their `localhost` does not refer to the CRM host.
- Configure external HTTPS, public callback reachability and mailbox permissions separately; installing the application does not validate them automatically.
- CRM-sent SMTP campaigns do not guarantee an Outlook Sent Items copy. Customer replies are not automatically synchronized into CRM activity.
- Account lockout is temporary. Permanent blocking and an Admin unlock workflow are not implemented.
- AI output requires human review. Local-model speed and action reliability depend on hardware and model-server capabilities.
- The legacy demo recording below may show older screens. The screenshots and feature descriptions above reflect the current code, including Overdue Tasks.

## Demo recording

[Watch the earlier SalesTrack demo (SRS sign-in required)](https://srsconsultinc-my.sharepoint.com/personal/nagamani_ch_srsconsultinginc_com/_layouts/15/stream.aspx?id=%2fpersonal%2fnagamani_ch_srsconsultinginc_com%2fDocuments%2fSalesTrack_CRM+application.mov&share=cQqXZCWENaJQT63KiSb3KpnnEgUBgmKLffuHpxHn7NkSH7kzgg)

The recording introduces the three roles and the lead-to-opportunity workflow. It is retained for background, not as a screen-by-screen reference for the latest version.
