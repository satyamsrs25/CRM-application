# CRM Backend

Backend for our CRM POC. It is written in Python (FastAPI) and uses the PostgreSQL database from the `database` folder.

The flow is the same as Salesforce:

Lead -> Nurturing -> Demo -> Convert -> Opportunity -> Proposal -> Won / Lost

A lead or opportunity can be marked Lost at any open stage.

## How to run

You need Docker Desktop running. From the main project folder (not inside backend):

```
docker compose up --build
```

Then open http://localhost:8001/docs. All the APIs are listed there and you can try them from the browser.

- The first time, PostgreSQL creates the tables from `schema.sql` and `home-page-views.sql`. There is no sample data: the database starts empty.
- On the first start the API creates the default Admin (`admin@salestrack.local` / `Admin@2026`, or `ADMIN_EMAIL` / `ADMIN_PASSWORD` from `.env`).
- Every API except login needs a token: call `POST /api/auth/login`, copy `token`, click **Authorize** in the docs and paste it.
- The Admin adds users with `POST /api/users` (or the Users page in the app). There is no public sign up.
- Roles are checked on every change (see `app/security.py`): a Salesperson changes only their own records,
  a Manager changes any record and reassigns owners, an Admin also manages users.
- To start again with an empty database: `docker compose down -v` and then `docker compose up --build`
- PostgreSQL is on port 5433 (user `crm_user`, password `crm_pass`, database `crm_db`) if you want to check the tables, e.g. in pgAdmin.
- The API is on port 8001 because 8000 was already used on my laptop.
- Emails go to a test inbox (Mailpit) at http://localhost:8026, so nothing reaches real people while we test.

`database/seed-data.sql` has optional sample data. Docker does not load it; to try it, load it by hand (see the top of that file).

## Running the tests

```
cd backend
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
pytest -v
```

The tests use a temporary database and don't send real emails, so they don't touch the PostgreSQL data. Right now all 52 pass.

## Fields

We kept the fields close to the Salesforce forms.

Lead: salutation, first name, last name, company, title, industry, email, phone, lead source, source detail.
First name (new leads), last name and company are required. Lead Source LinkedIn needs `linkedin_url`; Other needs
`source_detail` (what the source is, up to 100 characters). On an edit these rules apply only when the edit changes
that field or the source, so older leads without them still save. The full name (`name`) is filled automatically from
first + last name.

Account: name, industry, phone, website, LinkedIn page, address. New accounts need a name and industry (no phone on
the form; one sent through the API is optional and kept as given); website and LinkedIn page are checked when given.

Contact: salutation, first name, last name, job title, email, phone, LinkedIn profile, account. New contacts (and New
Opportunity's new contact) need first name, last name, email and the account. The phone is optional; with
`phone_country` (default `IN`) it is checked by `phonenumbers` (Google's libphonenumber rules) and saved in
international format (`schemas.international_phone`). Conversion and imports keep their own rules.

Opportunity: name, stage, probability, expected value, final value, expected close date, account, primary contact.

Probability changes with the stage: Opportunity 20%, Proposal 75%, Won 100%, Lost 0%. It can also be edited.

## What happens at each step

- New lead: stage is New and a "Make first contact" task is created for the owner (due next day).
- Moving the stage: the old open tasks are closed automatically ("Auto-closed") and the user's new task is saved
  (`task` in the request: `title` and `due_date` required; `priority`, `reminder_at`, `description`, `owner_id`
  optional). It takes the place of the system follow-up the stage used to get (Follow-up call, Conduct demo, Send
  proposal, Follow up on proposal). Reminders tied to dates stay: with a demo date, "Conduct demo" (1 hour before)
  and "Prepare for demo"; on opportunities, "Close date coming up". Convert puts the task on the new opportunity;
  Won saves it after closing the other tasks, so the post-sale task stays open. Lost needs no task. The popups with
  files send the task as one JSON form field, `task`. A missing or invalid task is refused (422) before anything
  changes, and the record row is locked during the save, so a double click makes one change and one task.
- Every automatic task also shows up as a notification (bell icon) for the owner.
- Lost: needs a reason (Price, Competitor, No response, No budget, Not interested, Other).
- Convert: creates the Account (from company and industry, or you can pick an existing account), the Contact and the Opportunity at 20%. The lead becomes Converted.
- Won: final value is optional. If it's empty, the expected value is used.
- Once a lead is Converted/Lost or an opportunity is Won/Lost, the stage can't be changed again.
- Every stage change is saved in stage history (who changed it, when, and a note).
- The note is required for every stage change a user makes (`/stage`, `/convert`, `/won` `note`, `/lost` `lost_notes`,
  the `reason` of `/cancel-demo` without a new date, and the popups with files). Missing, null, empty or blank notes
  are refused (422) before anything changes; spaces around the note are trimmed. Creating a lead needs no note.
  On `/convert` the note is the Conversion Comment: the same field and check, with the message "Enter a conversion
  comment." (also when the field is left out). It is saved in the lead's and the new opportunity's stage history.
- Tasks can belong to a lead, an opportunity, or nothing (general task). Status is Open, Done or Auto-closed.

## Emails and notifications

Send Email (lead, opportunity or contact page; the account page shows the account's email history only):

- To, Cc, subject, message and up to 10 attachments (10 MB each, 25 MB in total).
- The email is saved in the `emails` table and the files in `email_attachments`, so it shows on the record even later.
- The salesperson's name is shown as the sender and replies go to their own email address.
- If the mail server can't be reached, the email is still saved with status "Failed" and the reason.

The owner gets an email when:

- a follow-up task is created for them (new lead, stage change, convert)
- a task's reminder time is reached
- a task is overdue (once a day while it stays open)
- someone else assigns a lead, opportunity or task to them

Only assignments show on the bell. Task alerts don't, because the Tasks page and Home already show what is due
and overdue. When a lead is converted, its emails also show on the new opportunity, contact and account.

Reminders and overdue tasks are checked every minute in the background (`app/scheduler.py`).

## LinkedIn autofill (New Lead)

`POST /leads/enrichment` (`app/apollo.py`, `app/routers/lead_enrichment.py`) looks a LinkedIn profile up in Apollo
(People Enrichment) and returns the lead details found. It saves and sends nothing; the form is saved as usual.

- Only `linkedin.com/in/<name>` profile addresses are accepted; new leads save them as `https://linkedin.com/in/<name>`
  (other LinkedIn links are kept as typed, as before). Conversion copies the address to the contact.
- Only Apollo's fixed endpoint is called, with `APOLLO_API_KEY` in the `x-api-key` header (backend only). Personal
  emails, phone reveal and waterfall enrichment are off. The LinkedIn page itself is never fetched.
- Filled: first and last name, company, title, industry, the email only when Apollo marks it verified, and the phone
  only for a direct business line. Values that don't fit the form are reported, not cut. No match fills nothing.
- Company details come from the same answer (`person.organization`), only when it is the person's current employer
  (its id matches `organization_id` and the current job): name, industry, `website_url` (Company Website) and
  `linkedin_url` (Company LinkedIn URL). The two links must pass the lead form's rules (`clean_url`), and the LinkedIn
  one must be a company, school or showcase page; otherwise they are reported, not used. Nothing is guessed (not from
  the email or the domain) and no company lookup is made.
- The profile URL must match: fields are filled only when the LinkedIn URL in Apollo's answer is the pasted profile
  (`url_verified: true`). A missing, invalid or different URL fails closed (`status: "unverified"`, nothing filled).
  A match means only that Apollo's record carries this profile address; it doesn't prove the details belong to the
  person. The form says "Apollo returned a matching profile URL. Review all details before saving." and, when the
  email was filled, that its verification status comes from Apollo (Apollo's deliverability check; the CRM doesn't
  confirm who owns the address). Values are passed on as Apollo gives them: names are never split or rebuilt.
- Same access as creating a lead. 10 lookups a minute per user; each user's answers are kept in memory for 10 minutes
  (only those fields), so the same profile doesn't use credits twice. Keys and personal details are never logged.
- Contacts: `POST /contacts/enrichment` (`{"linkedin_url": ..., "company": the chosen account}`) uses the same lookup,
  checks and cache, and returns only the person's details (`first_name`, `last_name`, `job_title`, `email`, `phone`),
  plus Apollo's current `employer` and `employer_matches` (compared like the duplicate check, `company_key`). It never
  fills, chooses or changes an account. Any signed-in user who can add contacts can use it.
- Without `APOLLO_API_KEY` the endpoint answers 503 and leads are entered by hand.

## Opportunity attachments

The Attachments card on the opportunity page (`app/routers/attachments.py`, table `opportunity_attachments`):

- PDF, Word (.docx), JPG and PNG, up to 20 MB each, one file per upload. Old .doc files are refused.
- The server checks what the file really is (its content, not the name or the browser's file type) and saves the
  detected type. A .docx must be a real Word package (it is never unpacked to disk).
- Files can be added and deleted only at the Opportunity and Proposal stages. Each file keeps the stage it was
  uploaded at. After Won / Lost the files can still be opened and downloaded.
- Viewing needs access to the opportunity, uploading needs edit access, and deleting also needs to be the uploader
  or a Manager / Admin. Delete only hides the file (who and when are saved) and adds a line to the Activity Log.
- Files are sent only with the `Authorization` header (a `?token=` address is refused); the app shows them from a
  temporary `blob:` address. Responses are not cached (`Cache-Control: private, no-store`, `nosniff`).
- Older databases get the table automatically on startup (`upgrade_database()` in `app/main.py`).
- The Change Stage popup (Opportunity / Proposal) can add up to 5 files: `POST /opportunities/{id}/stage-with-files`
  (`app/routers/opportunities.py`) does the same stage change as `PUT /stage` and saves the files with the new stage,
  in one transaction. Every file is checked first; if one is refused nothing is saved (no stage change, note, task,
  notification or file). The nginx limit is raised to 102 MB for these addresses only.
- The Mark as Won popup can add up to 5 files the same way: `POST /opportunities/{id}/won-with-files` does the same as
  `POST /won` and saves the files labelled Proposal (the stage being closed) while the deal is still open, then moves
  it to Won in the same transaction. If anything is refused, nothing changes and no thank-you email is sent.
Notification emails are sent only after the change is saved.

Mail settings (environment variables in `docker-compose.yml`; to use a real mail server, put them in a `.env` file,
see `.env.example` in the main folder):

| Setting | Meaning |
| --- | --- |
| `SMTP_HOST`, `SMTP_PORT` | Mail server. Docker uses Mailpit (`mailpit`, `1025`). Empty = no emails are sent |
| `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_TLS` | For a real company mail server later |
| `MAIL_FROM` | Sender address: every email goes out from it ("Name via SalesTrack"); replies go to the user (Reply-To) |
| `MAIL_PROVIDER`, `MS_TENANT_ID`, `MS_CLIENT_ID`, `MS_CLIENT_SECRET` | `graph` = send through Outlook / Microsoft 365 with OAuth (Microsoft Graph) instead of SMTP |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | The default Admin created on the first start |
| `SECRET_KEY` | Signs the login tokens (set your own) |
| `TOKEN_HOURS` | How long a login lasts (default 12) |
| `TOKEN_IDLE_MINUTES` | Sign out after this many minutes without authenticated API activity (default 60) |
| `APP_URL` | Link to the app inside notification emails |
| `CHECK_INTERVAL_SECONDS` | How often reminders are checked (default 60, 0 = off) |

## APIs for each screen

All APIs start with `/api`.

| Screen | API |
| --- | --- |
| Login (returns the token) | POST /auth/login |
| Me, change my password | GET /auth/me, PUT /auth/password |
| Users (Admin) | GET /users?include_inactive=true, POST /users, PUT /users/{id}, PUT /users/{id}/password, POST /users/{id}/transfer |
| Users (owner dropdown) | GET /users |
| Home | GET /home |
| Leads list | GET /leads (filters: stage, source, owner_id, search) |
| New lead | POST /leads |
| Lead transfer requests (ask for someone else's lead; the owner, the owner's Manager or the Admin approves or rejects; nothing moves without approval) | POST /leads/{id}/transfer-requests, GET /leads/{id}/transfer-requests, GET /transfer-requests?box=to_approve\|mine\|all, POST /transfer-requests/{id}/approve, /reject (reason required), /cancel |
| An account's leads (converted into it, or the same company name / website) | GET /accounts/{id}/leads |
| No duplicate accounts / contacts (one account per company name or website, one contact per email) | GET /accounts/duplicates?name=&website=, GET /contacts/duplicates?email=&account_id=&first_name=&last_name= (POST /accounts and /contacts refuse duplicates with 409) |
| Lead page | GET /leads/{id} (details, tasks, notes and history together) |
| Edit lead | PUT /leads/{id} |
| New lead: LinkedIn autofill | GET /leads/enrichment (is it on?), POST /leads/enrichment (`{"linkedin_url": ...}`) |
| Lead path bar | PUT /leads/{id}/stage |
| Mark lead lost | POST /leads/{id}/lost |
| Convert lead | POST /leads/{id}/convert |
| Opportunities list | GET /opportunities |
| Opportunity page | GET /opportunities/{id} |
| Edit opportunity | PUT /opportunities/{id} |
| Opportunity path bar | PUT /opportunities/{id}/stage |
| Won / Lost | POST /opportunities/{id}/won, POST /opportunities/{id}/lost |
| Tasks list | GET /tasks (filters: status, due=overdue/today/upcoming, owner_id) |
| Add / edit / complete task | POST /tasks, PUT /tasks/{id}, PUT /tasks/{id}/complete |
| Accounts | GET /accounts, POST /accounts (`industry` and `phone` required), GET /accounts/{id} |
| Contacts | GET /contacts, POST /contacts (`email`, a valid address, and `phone` required), GET /contacts/{id} |
| Notes | GET /notes, POST /notes |
| Notifications (bell) | GET /notifications (unseen updates + reminders for open tasks), PUT /notifications/read-all, PUT /notifications/{id}/read |
| Send email | POST /emails (form data with files) |
| Emails of a record | GET /emails?lead_id= (or opportunity_id, contact_id, account_id) |
| Download attachment | GET /emails/attachments/{id} |
| Opportunity files (list, upload one file) | GET /opportunities/{id}/attachments, POST /opportunities/{id}/attachments (form field `file`) |
| Open / download, delete an opportunity file | GET /opportunities/{id}/attachments/{attachment_id}/file (`?download=true` to save), DELETE /opportunities/{id}/attachments/{attachment_id} |
| Change Stage popup with files | POST /opportunities/{id}/stage-with-files (form fields `stage`, `note`, `task`, `files`) |
| Mark as Won popup with files | POST /opportunities/{id}/won-with-files (form fields `final_value`, `note`, `task`, `notify_customer`, `completed_stages`, `completed_note`, `files`) |
| Search box | GET /search?q= |
| DB check | GET /health/db |

The responses already include names next to the ids (owner_name, account_name, primary_contact_name and so on), so the screens don't need extra calls just to show a name.

Home has one dashboard per role. `start`/`end` = the period (default: the past 7 days up to now).

`GET /home?owner_id=&start=&end=` returns the Salesperson's cards (also a Manager's Me view; `owner_id` = one user's records):

- Action Needed: my tasks, Today (overdue first) and Upcoming (the next 7 days)
- Scheduled Demos: my demos, Today and Upcoming (the next 7 days)
- Overall Value: opportunities created in the period (open, won and lost amounts)
- Follow-up Radar: leads, accounts and contacts created in the period, split into upcoming, past and no activity (the Admin's Follow-up Radar uses it too, for every record)
- My Scorecard: deals won and lost, win rate, leads converted and average deal size in the period
- Recent Activity: the leads, opportunities, accounts and contacts changed last

`GET /home/team-charts?start=&end=` returns the team cards: Overall Value, Win/Loss Analysis (with the top lost reasons) and Team Performance. A Manager gets their own team (My Team view). The Admin gets every record, plus Lead Sources, Closing Soon (open opportunities closing in the next 30 days) and Recent Activity. The Admin chooses which cards Managers and Salespeople see with the "Home dashboard" permissions.

## Folder structure

```
backend/
  app/
    main.py          starts the app
    database.py      PostgreSQL connection
    models.py        tables (same as database/schema.sql)
    constants.py     dropdown values and the auto tasks for each stage
    services.py      common logic (stage history, auto-close and auto-create tasks, notifications)
    mailer.py        sending email (SMTP)
    scheduler.py     reminder and overdue checks every minute
    schemas.py       request and response formats
    serializers.py   adds names to the responses
    apollo.py        LinkedIn autofill: Apollo People Enrichment (server only)
    routers/         the APIs (auth, home, leads, lead_enrichment, opportunities, attachments, tasks, accounts, activity, emails)
  tests/             tests
  Dockerfile
  requirements.txt
```

## Not done yet

- Login tokens are signed with `SECRET_KEY`; there is no single sign-on (Microsoft login) yet.
- Phase 2 items are pending: Apollo.io import, bulk upload, SMS notifications and email templates.
- Emails go to the Mailpit test inbox. To send real emails, set the company SMTP settings above.
