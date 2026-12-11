"""Sending email over SMTP.

Settings (environment variables):
  SMTP_HOST       mail server. In Docker this is the Mailpit test inbox (http://localhost:8026).
                  If empty, emails are not sent (used by the automatic tests).
  SMTP_PORT       default 1025 (Mailpit). Use 587 for most real mail servers.
  SMTP_USER / SMTP_PASSWORD / SMTP_TLS=true   for a real mail server: Outlook / Microsoft 365 is
                  smtp.office365.com, port 587, TLS (always used for Outlook, and the server's certificate is
                  checked), with the mailbox's own login
  SMTP_AUTH       password (default) or oauth. Microsoft is turning off password sign-in for SMTP (SMTP AUTH Basic
                  authentication: off by default from the end of December 2026, then removed). oauth signs in to
                  smtp.office365.com with a token for the SMTP_USER mailbox (XOAUTH2), from the Azure app in
                  MS_TENANT_ID / MS_CLIENT_ID / MS_CLIENT_SECRET (SMTP.SendAsApp permission, and the app's service
                  principal given access to the mailbox in Exchange). MAIL_PROVIDER=graph is the other OAuth route.
  MAIL_FROM       sender address, default crm@salestrack.local (Outlook SMTP: the SMTP_USER mailbox, or a mailbox
                  it has "Send As" rights for).
                  Every email goes out from this address, shown as "<user name> via SalesTrack";
                  replies go to the salesperson (Reply-To).
  MAIL_PROVIDER   smtp (default) or graph = Microsoft 365 / Outlook with OAuth (no SMTP password):
  MS_TENANT_ID / MS_CLIENT_ID / MS_CLIENT_SECRET
                  an Azure app registration with the Mail.Send application permission (admin consent);
                  emails are sent from the MAIL_FROM mailbox through Microsoft Graph.
  MAIL_ASYNC      true (default) sends notification emails in the background after the save
  APP_URL         link used in notification emails, default http://localhost:5173

Emails queued during a request are sent only after the database commit succeeds,
so a failed save never sends an email.
"""
import base64
import html as html_text
import json
import re
import logging
import os
import smtplib
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from sqlalchemy import event
from sqlalchemy.orm import Session

from app import logs

log = logging.getLogger("crm.mail")


def settings() -> dict:
    return {
        "host": os.getenv("SMTP_HOST", ""),
        "port": int(os.getenv("SMTP_PORT", "1025")),
        "user": os.getenv("SMTP_USER", ""),
        "password": password(),
        "tls": os.getenv("SMTP_TLS", "false").lower() == "true",
        "sender": os.getenv("MAIL_FROM", "crm@salestrack.local"),
        "app_url": os.getenv("APP_URL", "http://localhost:5173").rstrip("/"),
    }


def password() -> str:
    """The mailbox password. Outlook: used exactly as written. Gmail (testing): Google shows App Passwords in groups
    of four ("abcd efgh ijkl mnop"); the spaces aren't part of it, so they are removed."""
    value = os.getenv("SMTP_PASSWORD", "")
    if os.getenv("SMTP_HOST", "").strip().lower() == "smtp.gmail.com":
        value = value.replace(" ", "")
    return value


def provider() -> str:
    return os.getenv("MAIL_PROVIDER", "smtp").strip().lower()


# Outlook / Microsoft 365's SMTP servers: they need STARTTLS on port 587, so it is used even when SMTP_TLS is not set
OUTLOOK_HOSTS = {"smtp.office365.com", "smtp-mail.outlook.com", "smtp.outlook.com"}


def is_outlook(host: str | None = None) -> bool:
    return (host if host is not None else os.getenv("SMTP_HOST", "")).strip().lower() in OUTLOOK_HOSTS


def smtp_auth() -> str:
    """SMTP_AUTH: "oauth" (XOAUTH2 with a Microsoft token) or "password" (default)."""
    return "oauth" if os.getenv("SMTP_AUTH", "").strip().lower() in ("oauth", "oauth2", "xoauth2") else "password"


def use_tls(cfg: dict) -> bool:
    return cfg["tls"] or is_outlook(cfg["host"])


def _xoauth2(user: str, token: str):
    """The XOAUTH2 answer for smtplib.auth: the token first; an empty answer when the server replies with an error
    challenge (so it ends the exchange with its error code instead of waiting)."""
    calls = {"n": 0}

    def answer(challenge=None):
        calls["n"] += 1
        return f"user={user}\x01auth=Bearer {token}\x01\x01" if calls["n"] == 1 else ""
    return answer


@contextmanager
def smtp_session(timeout: float = 15):
    """A signed-in SMTP connection for SMTP_HOST, used by notification emails and campaigns alike: SSL on port 465,
    otherwise STARTTLS when SMTP_TLS=true or the server is Outlook's; certificates are checked; the login is the
    mailbox password, or an OAuth token (SMTP_AUTH=oauth)."""
    cfg = settings()
    context = ssl.create_default_context()
    if cfg["port"] == 465:
        connection = smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=timeout, context=context)
    else:
        connection = smtplib.SMTP(cfg["host"], cfg["port"], timeout=timeout)
    with connection as smtp:
        if use_tls(cfg) and cfg["port"] != 465:
            smtp.starttls(context=context)
        if smtp_auth() == "oauth":
            user = cfg["user"] or cfg["sender"]
            smtp.ehlo_or_helo_if_needed()
            smtp.auth("XOAUTH2", _xoauth2(user, smtp_token()), initial_response_ok=True)
        elif cfg["user"]:
            smtp.login(cfg["user"], cfg["password"])
        yield smtp


def stamp(msg: EmailMessage, sender: str) -> None:
    """Date and Message-ID: mail servers and spam filters expect both, and Python doesn't add them."""
    if "Date" not in msg:
        msg["Date"] = formatdate(localtime=True)
    if "Message-ID" not in msg:
        domain = sender.rsplit("@", 1)[-1] if "@" in sender else None
        msg["Message-ID"] = make_msgid(domain=domain)


def smtp_problem(text: str) -> str | None:
    """A clear setup message for Outlook's known refusals (None for any other error)."""
    lowered = (text or "").lower()
    if "5.7.139" in lowered or "5.7.30" in lowered or "basic authentication" in lowered \
            or "smtpclientauthentication is disabled" in lowered:
        return ("Outlook has turned off password sign-in (SMTP AUTH) for this mailbox. Ask IT to allow SMTP AUTH for "
                "it, or use OAuth: SMTP_AUTH=oauth (or MAIL_PROVIDER=graph) with MS_TENANT_ID, MS_CLIENT_ID and "
                "MS_CLIENT_SECRET.")
    if "5.7.60" in lowered or "sendasdenied" in lowered or "not allowed to send as" in lowered:
        return ("Outlook refused to send as MAIL_FROM: it must be the SMTP_USER mailbox, or that mailbox needs "
                "Send As rights on it.")
    if "5.7.57" in lowered or "client was not authenticated" in lowered:
        return "Outlook needs a login before sending: check SMTP_USER / SMTP_PASSWORD, and SMTP_TLS=true on port 587."
    if "5.7.3 " in lowered or "authentication unsuccessful" in lowered:
        return ("Outlook refused the login: check SMTP_USER / SMTP_PASSWORD (a mailbox with MFA can't use its "
                "password here; use SMTP_AUTH=oauth or MAIL_PROVIDER=graph).")
    return None


def is_quota(text: str) -> bool:
    """Outlook's sending limit for the mailbox was reached (try again later, not a wrong address)."""
    lowered = (text or "").lower()
    return any(sign in lowered for sign in ("submissionquotaexceeded", "recipientthresholdexceeded",
                                            "sending quota", "daily user sending limit"))


def mode() -> dict:
    """Where emails go, without secrets. Used by GET /api/health/email."""
    cfg = settings()
    if provider() == "graph":
        ready = all(os.getenv(k) for k in ("MS_TENANT_ID", "MS_CLIENT_ID", "MS_CLIENT_SECRET"))
        return {"mode": "real email" if ready else "off", "provider": "Microsoft 365 (Graph, OAuth)",
                "sender": cfg["sender"],
                "detail": "Emails are sent from the Outlook mailbox" if ready
                else "MS_TENANT_ID, MS_CLIENT_ID and MS_CLIENT_SECRET are needed"}
    if not cfg["host"]:
        return {"mode": "off", "detail": "SMTP_HOST is empty: emails are not sent"}
    test_inbox = cfg["host"] in ("mailpit", "localhost", "127.0.0.1") and cfg["port"] == 1025
    return {
        "mode": "test inbox" if test_inbox else "real email",
        "host": cfg["host"],
        "port": cfg["port"],
        "tls": use_tls(cfg),
        "login": bool(cfg["user"]) or smtp_auth() == "oauth",
        "auth": smtp_auth(),
        "sender": cfg["sender"],
        "detail": "Emails land in Mailpit at http://localhost:8026" if test_inbox else "Emails are delivered to real inboxes",
    }


def app_link(path: str | None) -> str:
    return f"{settings()['app_url']}/#{path or '/'}"


# Name shown on system emails (notifications, reminders, welcome emails). Nobody reads replies to these.
SYSTEM_NAME = "SalesTrack (no-reply)"


def company_name() -> str:
    """The company name used in email wording (COMPANY_NAME in .env)."""
    return os.getenv("COMPANY_NAME", "").strip() or "SalesTrack"


def envelope(to: list[str], cc: list[str] | None = None) -> list[str]:
    """Who the mail server delivers an SMTP email to: every To and Cc address, once each (letter case ignored). Given to
    the server explicitly, so a Cc address is delivered to, not only shown in the Cc header."""
    out, seen = [], set()
    for address in [*to, *(cc or [])]:
        if address and address.lower() not in seen:
            seen.add(address.lower())
            out.append(address)
    return out


def send(to: list[str], subject: str, body: str, *, cc: list[str] | None = None, sender_name: str = SYSTEM_NAME,
         reply_to: str | None = None, attachments: list[tuple[str, str, bytes]] = (), html: str | None = None) -> str | None:
    """Sends one email (html: a formatted version shown by mail apps; body stays the plain-text version).
    Returns None when sent, or the error text."""
    cfg = settings()
    if provider() == "graph":
        return send_graph(to, subject, body, cc=cc or [], sender_name=sender_name, reply_to=reply_to,
                          attachments=attachments, html=html)
    if not cfg["host"]:
        log.info("email not sent: SMTP_HOST is not set recipients=%d", len(to) + len(cc or []))
        return None
    started = time.monotonic()
    msg = EmailMessage()
    msg["From"] = formataddr((sender_name, cfg["sender"]))
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if reply_to:
        msg["Reply-To"] = reply_to
    msg["Subject"] = subject
    stamp(msg, cfg["sender"])
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")
    for filename, content_type, data in attachments:
        main, _, sub = (content_type or "application/octet-stream").partition("/")
        msg.add_attachment(data, maintype=main, subtype=sub or "octet-stream", filename=filename)
    try:
        # port 465 uses SSL from the start; other ports (587) switch to TLS with STARTTLS (smtp_session)
        with smtp_session(timeout=15) as smtp:
            smtp.send_message(msg, to_addrs=envelope(to, cc))  # To and Cc: in the headers and the envelope
        log.info("email sent transport=smtp recipients=%d duration_ms=%d", len(to) + len(cc or []),
                 (time.monotonic() - started) * 1000)
        return None
    except (OSError, smtplib.SMTPException, KeyError, ValueError) as exc:
        log.warning("email not sent transport=smtp recipients=%d duration_ms=%d error=%s", len(to) + len(cc or []),
                    (time.monotonic() - started) * 1000, logs.error_text(exc))
        return smtp_problem(str(exc)) or str(exc) or exc.__class__.__name__


# ---------- Microsoft 365 / Outlook through Microsoft Graph (OAuth, client credentials) ----------

_graph_token: dict = {"value": "", "expires": 0.0}
GRAPH_MAX_ATTACHMENTS = 3 * 1024 * 1024  # sendMail accepts up to about 3 MB of attachments in one request


def _post_json(url: str, data: bytes, headers: dict) -> dict:
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=20) as response:
        text = response.read().decode() or "{}"
        return json.loads(text)


_smtp_token: dict = {"value": "", "expires": 0.0}


def _ms_token(cache: dict, scope: str) -> str:
    """A Microsoft app token (client credentials) for scope, kept until a minute before it expires."""
    if cache["value"] and cache["expires"] > time.time() + 60:
        return cache["value"]
    if not all(os.getenv(k) for k in ("MS_TENANT_ID", "MS_CLIENT_ID", "MS_CLIENT_SECRET")):
        raise ValueError("Outlook OAuth is not set up: MS_TENANT_ID, MS_CLIENT_ID and MS_CLIENT_SECRET are needed")
    tenant = os.getenv("MS_TENANT_ID", "")
    form = urllib.parse.urlencode({
        "client_id": os.getenv("MS_CLIENT_ID", ""),
        "client_secret": os.getenv("MS_CLIENT_SECRET", ""),
        "scope": scope,
        "grant_type": "client_credentials",
    }).encode()
    result = _post_json(f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token", form,
                        {"Content-Type": "application/x-www-form-urlencoded"})
    cache.update(value=result["access_token"], expires=time.time() + int(result.get("expires_in", 3600)))
    return cache["value"]


def graph_token() -> str:
    return _ms_token(_graph_token, "https://graph.microsoft.com/.default")


def smtp_token() -> str:
    """The token for SMTP_AUTH=oauth (Exchange Online's SMTP, XOAUTH2)."""
    return _ms_token(_smtp_token, "https://outlook.office365.com/.default")


def send_graph(to: list[str], subject: str, body: str, *, cc: list[str], sender_name: str,
               reply_to: str | None, attachments, html: str | None = None) -> str | None:
    sender = settings()["sender"]
    if not all(os.getenv(k) for k in ("MS_TENANT_ID", "MS_CLIENT_ID", "MS_CLIENT_SECRET")):
        return "Outlook (Graph) is not set up: MS_TENANT_ID, MS_CLIENT_ID and MS_CLIENT_SECRET are needed"
    if sum(len(d) for _, _, d in attachments) > GRAPH_MAX_ATTACHMENTS:
        return "Attachments over 3 MB in total can't be sent through Outlook yet"
    people = lambda addresses: [{"emailAddress": {"address": a}} for a in addresses]  # noqa: E731
    message = {
        "subject": subject,
        "body": {"contentType": "HTML", "content": html} if html else {"contentType": "Text", "content": body},
        "from": {"emailAddress": {"address": sender, "name": sender_name}},
        "toRecipients": people(to),
        "ccRecipients": people(cc),
        "replyTo": people([reply_to] if reply_to else []),
        "attachments": [{"@odata.type": "#microsoft.graph.fileAttachment", "name": n, "contentType": t,
                         "contentBytes": base64.b64encode(d).decode()} for n, t, d in attachments],
    }
    started, count = time.monotonic(), len(to) + len(cc)
    try:
        _post_json(f"https://graph.microsoft.com/v1.0/users/{urllib.parse.quote(sender)}/sendMail",
                   json.dumps({"message": message, "saveToSentItems": True}).encode(),
                   {"Authorization": f"Bearer {graph_token()}", "Content-Type": "application/json"})
        log.info("email sent transport=graph recipients=%d duration_ms=%d", count, (time.monotonic() - started) * 1000)
        return None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        log.warning("email not sent transport=graph recipients=%d status=%s detail=%s", count, exc.code,
                    logs.redact(" ".join(detail.split()))[:200])
        return f"Outlook refused the email ({exc.code}): {detail}"
    except (OSError, KeyError, ValueError) as exc:
        log.warning("email not sent transport=graph recipients=%d error=%s", count, logs.error_text(exc))
        return str(exc) or exc.__class__.__name__


# ---------- outbox: send after commit ----------

def queue(db: Session, to: str, subject: str, body: str, *, sender_name: str = SYSTEM_NAME,
          html: str | None = None) -> None:
    db.info.setdefault("outbox", []).append((to, subject, body, sender_name, html))


def _deliver(messages: list[tuple[str, str, str, str, str | None]]) -> None:
    for to, subject, body, sender_name, html in messages:
        send([to], subject, body, sender_name=sender_name, html=html)


# ---------- standard capital letters in automatic emails ----------
# Subjects in title case ("[SalesTrack] Lead Assigned to You"), people's names with capitals ("vikram sake" ->
# "Vikram Sake") and every line starting with a capital. Words that already have a capital (IBM, iPhone, McKay) and
# anything that isn't a word (emails, links, numbers) are left as they are. Campaign emails are the sender's own words
# and are not changed.
LINK_LABEL = "Open in SalesTrack"  # the label before the link in automatic emails ("Open in SalesTrack: https://...")
BUTTON_LABEL = LINK_LABEL  # the older name
SMALL_WORDS = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "nor", "of", "off", "on", "or", "per", "so",
               "the", "to", "up", "via", "vs", "yet"}
PERSON_LABELS = {"Lead", "Contact", "Owner", "Name", "Salesperson", "Manager", "Assigned by", "Assigned to",
                 "Requested by", "Approved by", "Rejected by", "Deleted by", "Restored by", "Created by", "Changed by",
                 "Transferred by", "Transferred to", "Previous owner", "New owner", "Username"}
_WORD = re.compile(r"^[a-z][a-z']*$")


def title_case(text: str) -> str:
    """An email subject in title case: "Lead assigned to you" -> "Lead Assigned to You"."""
    words = text.split(" ")
    real = [i for i, w in enumerate(words) if w[:1].isalpha()]
    out = []
    for i, word in enumerate(words):
        if not _WORD.match(word) or (word in SMALL_WORDS and real and i not in (real[0], real[-1])):
            out.append(word)
        else:
            out.append(word[0].upper() + word[1:])
    return " ".join(out)


def person_name(name: str | None) -> str:
    """A person's name with standard capitals: "vikram sake" / "VIKRAM SAKE" -> "Vikram Sake", "o'brien" ->
    "O'Brien". Mixed-case names (McKay, DeSouza) and short all-caps parts (initials such as "RK") stay as typed."""
    if not name:
        return name or ""

    def fix(part: str) -> str:
        if part.islower() or (part.isupper() and len(part) > 2):
            return re.sub(r"(^|[-'])([a-z])", lambda m: m.group(1) + m.group(2).upper(), part.lower())
        return part
    return " ".join(fix(word) for word in name.split(" "))


def tidy_line(line: str) -> str:
    """One line of an automatic email: a person's name after "Lead:", "Owner:"... gets capitals, and a line that
    starts with a lowercase word starts with a capital (not when it starts with an email address or a link)."""
    first = line.split(" ", 1)[0]
    if _WORD.match(first.rstrip(":")) and "@" not in first and "://" not in first:
        line = line[0].upper() + line[1:]
    detail = re.match(r"^([A-Z][A-Za-z ]{0,28}): (.+)$", line)
    if detail and detail.group(1) in PERSON_LABELS and "@" not in detail.group(2):
        return f"{detail.group(1)}: {person_name(detail.group(2))}"
    return line


def tidy_text(text: str) -> str:
    return "\n".join(tidy_line(line) for line in text.split("\n"))


# ---------- notification emails: the same text, laid out (Outlook joins the lines of plain-text emails) ----------

_DETAIL = re.compile(r"^([A-Z][A-Za-z /]{0,28}): (.+)$")  # "Company: Acme" -> a row of the details table


# The words shown for the link in a notification email, by the page it opens: "Click here to view the lead" (a blue,
# underlined link, no label) in place of the full address. The plain-text version keeps the address.
_LINK_TEXTS = [
    (r"/leads/\d+", "Click here to view the lead"),
    (r"/leads", "Click here to view your leads"),
    (r"/opportunities/\d+", "Click here to view the opportunity"),
    (r"/opportunities", "Click here to view your opportunities"),
    (r"/accounts/\d+", "Click here to view the account"),
    (r"/contacts/\d+", "Click here to view the contact"),
    (r"/tasks", "Click here to view your tasks"),
    (r"/campaigns/\d+", "Click here to view the campaign"),
    (r"/campaigns", "Click here to view your email campaigns"),
    (r"/transfer-requests\?request=\d+", "Click here to view the request"),
    (r"/transfer-requests", "Click here to view the requests"),
    (r"/analytics", "Click here to view the report"),
    (r"/team-activity", "Click here to view your team's activity"),
    (r"/activity", "Click here to view the Activity Log"),
    (r"/users", "Click here to view Manage Access"),
]
DEFAULT_LINK_TEXT = "Click here to view in SalesTrack"


def link_text(url: str | None) -> str:
    """The clickable words for a SalesTrack link ("http://host/#/leads/7" or "/leads/7") -> "Click here to view the lead"."""
    path = (url or "").split("#", 1)[-1] if "#" in (url or "") else (url or "")
    for pattern, words in _LINK_TEXTS:
        if re.match(pattern + r"(?:[/?]|$)", path):
            return words
    return DEFAULT_LINK_TEXT


def notification_html(first_name: str, message: str, link_url: str | None, why: str, *,
                      link_label: str = LINK_LABEL, link_words: str | None = None) -> str:
    """The HTML version of a notification email: each line of the message on its own line, "Label: value" lines as a
    details table, "- " lines as a list, and the link as blue clickable text after its label: "Open in SalesTrack:
    Click here to view the lead" (the words say which page it opens, see link_text). Password emails
    (link_label="Set your password") still show the address itself unless link_words is given."""
    esc = html_text.escape
    parts, rows, items = [], [], []

    def flush():
        if rows:
            parts.append('<table cellpadding="0" cellspacing="0" style="border-collapse:collapse;margin:8px 0 14px">'
                         + "".join(f'<tr><td style="padding:4px 16px 4px 0;color:#5c5c5c;vertical-align:top;'
                                   f'white-space:nowrap">{esc(k)}</td><td style="padding:4px 0;color:#181818;'
                                   f'font-weight:600">{esc(v)}</td></tr>' for k, v in rows) + "</table>")
            rows.clear()
        if items:
            parts.append('<ul style="margin:4px 0 14px;padding-left:20px">'
                         + "".join(f'<li style="margin:2px 0">{esc(i)}</li>' for i in items) + "</ul>")
            items.clear()

    for line in message.splitlines():
        line = line.strip()
        detail = _DETAIL.match(line)
        if detail and detail.group(2)[:1].islower() and line.endswith("."):
            detail = None  # a sentence ("No open tasks: add the next follow-up."), not a detail
        if not line:
            flush()
        elif line.startswith("- "):
            if rows:
                flush()
            items.append(line[2:])
        elif detail:
            if items:
                flush()
            rows.append(detail.groups())
        else:
            flush()
            parts.append(f'<p style="margin:0 0 10px">{esc(line)}</p>')
    flush()
    # notification emails: only the blue link ("Click here to view the lead"); password emails keep their label
    # ("Set your password: https://..."). The plain-text version always keeps "Open in SalesTrack: <address>".
    label = f"{esc(link_label)}: " if link_label and link_label != LINK_LABEL else ""
    if link_words is None:
        link_words = link_text(link_url) if link_label == LINK_LABEL else link_url
    link_html = (f'<p style="margin:18px 0">{label}<a href="{esc(link_url)}" target="_blank" rel="noopener" '
                 f'style="color:#0176d3;text-decoration:underline;font-weight:600;word-break:break-word">'
                 f'{esc(link_words)}</a></p>' if link_url else "")
    return ('<div style="font-family:Segoe UI,Arial,sans-serif;font-size:14px;line-height:1.5;color:#181818">'
            f'<p style="margin:0 0 12px">Hi {esc(first_name)},</p>{"".join(parts)}{link_html}'
            f'<p style="margin:18px 0 0;color:#747474;font-size:12px">{esc(why)}</p></div>')


@event.listens_for(Session, "after_commit")
def _send_outbox(session: Session) -> None:
    messages = session.info.pop("outbox", [])
    if not messages:
        return
    # Real mail servers can take a few seconds per email; send in the background so a click
    # (e.g. Mark Stage as Complete) returns at once. MAIL_ASYNC=false sends before returning (tests).
    if os.getenv("MAIL_ASYNC", "true").lower() == "true":
        # the request's ID goes with the emails it sends (app/logs.py)
        threading.Thread(target=logs.in_context(_deliver), args=(messages,), daemon=True, name="crm-mail").start()
    else:
        _deliver(messages)


@event.listens_for(Session, "after_rollback")
def _clear_outbox(session: Session) -> None:
    session.info.pop("outbox", None)
