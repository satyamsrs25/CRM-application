# Server logs

SalesTrack writes its logs to the container output. No external monitoring service is used, and the browser never
sends its logs anywhere.

## Viewing the logs

| What | Command |
| --- | --- |
| API, live | `docker compose logs -f api` |
| API, last 30 minutes | `docker compose logs --since 30m api` |
| One request or background round | `docker compose logs api \| grep "rid=6f1c2a9e0b7d4e21"` |
| Errors and warnings only | `docker compose logs api \| grep -E " (ERROR\|WARNING) "` |
| Web server (nginx) access log | `docker compose logs frontend` |
| Browser side | the browser's developer console (F12 > Console) |

When someone reports an unexpected error, the message on their screen ends with **reference** and an ID. Search the
API log for `rid=<that ID>`: the request's lines are shown, including the error's traceback.

## What a line looks like

```text
2026-12-02T09:15:02.481Z INFO crm.request [rid=6f1c2a9e0b7d4e21] request method=POST route=/api/leads status=201 duration_ms=38 user_id=8
```

Each line has the time in UTC, the level, the part of the API (`crm.auth`, `crm.mail`, `crm.campaigns`...), the
request ID, and a message with `key=value` fields. A traceback, when there is one, follows on the next lines.

### Request IDs

- nginx gives every request an ID (`$request_id`), writes it in its access log (`rid=...`) and passes it to the API
  in the `X-Request-ID` header. Any `X-Request-ID` sent by a browser or another client is replaced by nginx.
- The API accepts an incoming ID only if it has 8 to 64 letters, digits, `.`, `_` or `-`. Otherwise it creates its own.
  The ID is returned in the `X-Request-ID` response header.
- Work started by a request keeps its ID, including emails sent after the save and a campaign round started at once.
- Each round of a background job gets its own ID: `sched-...` for reminders and overdue checks, and `camp-...` for the
  campaign sender.

## Levels

| Level | Used for |
| --- | --- |
| ERROR | An unexpected server error (HTTP 500, with traceback). A background job that fails, logged once with a traceback and then at most every 10 minutes while it keeps failing. Startup failures. |
| WARNING | HTTP 502/503/504 from a mail, AI or Apollo service the API called. Slow requests (`LOG_SLOW_REQUEST_MS`). Sign-in paused after 3 incorrect passwords. Email not sent. Campaign rounds with retries or failures. AI and Apollo timeouts or refusals. A background job that recovered. |
| INFO | Changes (POST, PUT, PATCH, DELETE) and every 4xx answer. Sign-in, sign-out, session ends, password links and changes. Upload and download summaries. Emails sent. Campaign and reminder rounds that did something. Startup and shutdown. |
| DEBUG | Successful reads (GET), polls (notifications, campaign progress) and the session heartbeat. |

A 4xx answer (wrong password, a missing field, no access, a used link) is a normal outcome and is logged as INFO,
never as an error.

## What is logged

| Area | Lines |
| --- | --- |
| API requests | One line per request: method, route template (for example `/api/leads/{lead_id}`), status, duration and the signed-in user's ID. `duration_ms` is how long the caller waited for the answer; work done after the answer was sent (Forgot password's lookup and email) is shown as `after_answer_ms`. Query strings are never logged. |
| Unexpected errors | `request failed` with the route, the error class and the full traceback. The user gets a safe message with the reference, never the exception text. |
| Sign-in and sessions | `sign-in refused reason=wrong_password\|paused\|inactive`, `sign-in paused after incorrect passwords`, `session started`, `session ended reason=logout\|idle\|expired`, and `sessions ended reason=password\|deactivated count=N`. |
| Passwords | `Password reset request: outcome=sent\|cooldown\|inactive\|no_account` (written after the answer, with the same request ID) or `Password reset request failed` with its traceback, `password link refused reason=invalid\|used\|expired\|replaced`, `password set from link`, `password changed`, `password link sent` (by an Admin or Manager). |
| Records | Every change is on its request line, with its route, status and user ID. The business history is the Activity Log page (Admin and Managers; `app/audit.py`), kept separate from these technical logs. Activity dates display in the viewer's device time zone; the browser sends its IANA zone to `/api/activity?timezone=...`, and From/To filters use whole days in that zone, including daylight-saving changes. API clients that omit the zone use UTC. Stored history is unchanged. |
| Uploads and downloads | `lead_upload`, `opportunity_upload` and `user_upload` with dry_run, rows, ready, created, duplicates and invalid. `lead_download` and `opportunity_download` with row counts. Individual rows are never logged. |
| Database and startup | `startup`, `startup complete`, `startup failed step=database_upgrade\|default_admin` with the traceback, and `shutdown`. Database errors show the SQL statement but never its values. |
| Email | `email sent` or `email not sent`, with the transport (smtp or graph), number of recipients, duration and a short error. |
| Campaigns | `campaign round sent= invalid= retry= failed= skipped= duration_ms=`, and `campaigns paused reason=...`. |
| Background jobs | `reminder check reminders= overdue=`, `job failed`, `job still failing` and `job recovered`. |
| Apollo | `Apollo lookup: <status>`, `Apollo lookup failed`, `Apollo lookup timed out` and `Apollo could not be reached`, each with `elapsed_ms`. |
| AI providers | `ai_call` (AI Assistant) and `draft_provider` (email drafts): provider, outcome, status, error class and `elapsed_ms`. |
| Browser | Requests that fail with a 5xx error or get no answer go to the browser console only. The console line shows the method, the path without its query string or tokens, the status, and the reference. Screens that fail to draw are also logged to the console. |

## What is never logged

Passwords, reset, setup and session tokens, `Authorization` headers, cookies, API keys and other credentials,
connection strings, request or response bodies, AI prompts and replies, email subjects and bodies, attachment
contents, and customer or user contact details (email addresses, phone numbers).

As a safety net, every line is redacted before it is written, at every level including DEBUG. This covers the
message and any traceback. Password-link and tracking tokens in paths, login tokens, `Bearer` values,
`password=`/`token=`/`api_key=`-style values, signed query values, `user:password@` in URLs, provider keys
(`sk-...`), long random values and email addresses are replaced with `[redacted]`, `[redacted-token]`,
`[redacted-key]` or `[email]`.

nginx's access log uses the same rules (`log_format crm_safe` in `frontend/nginx.conf`): no query strings, password-link
and tracking tokens replaced, and no user agent or referrer. Each line also shows the upstream address, status and
time (`ups=`, `ustatus=`, `urt=`), so a 502 or 504 while the API is down can be followed with its `rid=`. nginx returns
the same ID in the `X-Request-ID` header, also on its own error pages.

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. Set it in `.env`, then recreate the API container (`docker compose up -d --no-deps api`). |
| `LOG_SLOW_REQUEST_MS` | `5000` | A request slower than this many milliseconds is logged as WARNING with `slow=true`. |

SQL statements and every HTTP call made by `httpx` stay out of the log even at DEBUG, because they can contain customer
data.

## Known gaps

- **Storage and rotation:** logs stay in Docker's default log storage. Set rotation for the server, for example the
  `json-file` driver with `max-size` and `max-file` in Docker's `daemon.json`. Nothing is shipped to a central log
  service.
- **nginx error log:** when the API can't be reached, nginx's own error lines include the whole request line, and
  their format can't be changed. Login tokens are never in it: the app sends them only in the Authorization header,
  the API accepts no `?token=`, and nginx refuses a request with a token in the address before proxying it
  (checked by `frontend/tests/nginx-token-logging.sh`). Other query strings, such as list search text, can still
  appear in those error lines while the API is down.
- **Browser logs:** these stay in each person's browser. They are not collected.
- **Text format:** lines are `key=value` text, not JSON. Log tools can still parse them, but no JSON option is built
  in.
- **Per-recipient campaign results** are kept in the database (status and error on each recipient), not written to
  the log one by one. Only the round totals are logged.
- **Outbound calls without their own line:** the AI and Ollama connection checks on settings screens. Their results
  appear on screen.
- **IP addresses** appear in nginx's access log (`$remote_addr`), as in any web server log.
