"""Server logs (app/logs.py, docs/logging.md): a request ID that follows the request, one line per request at the right
level, a safe answer with a reference for an unexpected error (traceback in the log), background failures without a
flood, and no passwords, tokens, email addresses or provider keys in any line. Users from conftest: 1 Priya (Manager),
2 Ravi (Salesperson), 3 Asha (Admin). All data is made up; nothing is sent."""
import io
import logging
import re
import smtplib
import threading
import time

import httpx
import pytest
from fastapi import HTTPException

from app import assistant, logs, mailer
from app.routers import auth
from app.main import app
from app.security import make_token
from conftest import CrmTestClient, login_as

PRIYA = 1
SECRETS = ["Synthetic#Pass1", "ravi@crm.test", "maya.fernandes@northwind.example", "sk-proj-abcdefghijklmnop1234",
           "crm_pass", "eyJ1aWQiOjJ9.c2lnbmF0dXJlLXZhbHVl"]


@pytest.fixture
def server_log():
    """Every log line as the server writes it (app/logs.py format and redaction), plus the raw records."""
    stream, records = io.StringIO(), []
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logs.Formatter())
    handler.addFilter(logs.RequestIdFilter())
    handler.addFilter(lambda record: records.append(record) or True)
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    yield type("Log", (), {"text": lambda self: stream.getvalue(), "records": records})()
    root.removeHandler(handler)
    root.setLevel(old_level)


def lines(log, pattern):
    return [line for line in log.text().splitlines() if re.search(pattern, line)]


# ---------- request IDs ----------

def test_every_answer_carries_a_request_id_that_is_on_its_log_line(client, server_log):
    res = client.get("/api/auth/me")
    rid = res.headers["X-Request-ID"]
    assert re.fullmatch(r"[0-9a-f]{16}", rid)
    [line] = lines(server_log, r"crm\.request .*route=/api/auth/me ")
    assert f"[rid={rid}]" in line and "method=GET" in line and "status=200" in line and "user_id=2" in line
    assert re.search(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z DEBUG ", line)  # UTC time, level


def test_a_safe_incoming_request_id_is_kept_and_an_unsafe_one_replaced(client, server_log):
    assert client.get("/api/auth/me", headers={"X-Request-ID": "nginx-7f3a9c21d4e5"}).headers["X-Request-ID"] == \
        "nginx-7f3a9c21d4e5"
    for bad in ("short", "x" * 65, "has space inside", "<script>alert(1)</script>", "../../etc/passwd"):
        rid = client.get("/api/auth/me", headers={"X-Request-ID": bad}).headers["X-Request-ID"]
        assert rid != bad and re.fullmatch(r"[0-9a-f]{16}", rid)
    assert "<script>" not in server_log.text() and "has space" not in server_log.text()


def test_the_request_id_follows_work_into_a_thread_and_a_background_round():
    seen = []
    token = logs.request_id.set("req-1234abcd")
    try:
        thread = threading.Thread(target=logs.in_context(lambda: seen.append(logs.request_id.get())))
        thread.start()
        thread.join()
        with logs.job_id("sched") as rid:
            seen.append(logs.request_id.get())
        seen.append(logs.request_id.get())
    finally:
        logs.request_id.reset(token)
    assert seen[0] == "req-1234abcd" and seen[1] == rid and rid.startswith("sched-") and seen[2] == "req-1234abcd"


def test_emails_a_request_sends_are_logged_under_its_id(client, server_log, monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "send", lambda to, subject, body, **kw: (
        sent.append(to), logging.getLogger("crm.mail").info("email sent transport=test recipients=%d", len(to))))
    res = client.post("/api/auth/forgot-password", json={"email": "ravi@crm.test"})
    rid = res.headers["X-Request-ID"]
    assert sent and lines(server_log, rf"\[rid={rid}\] email sent transport=test")
    assert lines(server_log, rf"\[rid={rid}\] Password reset request: outcome=sent user_id=2")


def test_work_after_the_answer_is_reported_apart_from_the_wait_for_the_answer(client, server_log, monkeypatch):
    """Forgot password answers first and works after (lookup, link, email). The request line's duration_ms is the wait
    for the answer; the work after it is after_answer_ms, so a slow mail server doesn't look like a slow answer."""
    monkeypatch.setattr(mailer, "send", lambda to, subject, body, **kw: time.sleep(0.3))
    rid = client.post("/api/auth/forgot-password", json={"email": "ravi@crm.test"}).headers["X-Request-ID"]
    [line] = lines(server_log, rf"\[rid={rid}\] request method=POST route=/api/auth/forgot-password ")
    assert int(re.search(r"duration_ms=(\d+)", line).group(1)) < 250
    assert int(re.search(r"after_answer_ms=(\d+)", line).group(1)) >= 300
    assert " INFO " in line and "slow=true" not in line


# ---------- levels: business outcomes are not server errors ----------

def test_refusals_are_info_and_successful_reads_and_the_heartbeat_are_debug(client, server_log):
    client.get("/api/auth/me")
    client.post("/api/auth/activity")
    client.put("/api/auth/me", json={"full_name": "Ravi Kumar"})
    client.post("/api/auth/forgot-password", json={"email": "not an email"})
    client.post("/api/auth/login", json={"email": "ravi@crm.test", "password": "Wrong#Pass123"})
    client.get("/api/leads/999999")
    levels = {(r.levelname, re.search(r"route=(\S+) status=(\d+)", r.getMessage()).groups())
              for r in server_log.records if r.name == "crm.request"}
    assert ("DEBUG", ("/api/auth/me", "200")) in levels
    assert ("DEBUG", ("/api/auth/activity", "200")) in levels  # the session heartbeat: quiet at INFO
    assert ("INFO", ("/api/auth/me", "200")) in levels  # a change (PUT) is INFO
    assert ("INFO", ("/api/auth/forgot-password", "422")) in levels
    assert ("INFO", ("/api/auth/login", "401")) in levels
    assert ("INFO", ("/api/leads/{lead_id}", "404")) in levels  # the route, never the raw path
    assert not [r for r in server_log.records if r.levelno >= logging.ERROR]


def test_an_unexpected_error_is_logged_with_its_traceback_and_answered_safely(client, server_log, monkeypatch):
    def broken(db, user):
        raise RuntimeError("boom for ravi@crm.test password=Synthetic#Pass1 Bearer eyJ1aWQiOjJ9.c2lnbmF0dXJlLXZhbHVl")

    monkeypatch.setattr(auth, "with_permissions", broken)
    with pytest.raises(RuntimeError):  # the error still reaches the server (and the test client), after the answer
        client.get("/api/auth/me")
    # what the browser gets (a client that doesn't re-raise server errors sees the answer that was sent)
    browser = CrmTestClient(app, raise_server_exceptions=False)
    browser.headers.update(client.headers)
    res = browser.get("/api/auth/me")
    rid = res.headers["X-Request-ID"]
    assert res.status_code == 500
    assert res.json() == {"detail": logs.SERVER_ERROR.format(rid=rid)}  # no exception text for the user
    text = server_log.text()
    [failed] = lines(server_log, rf"ERROR crm\.request \[rid={rid}\] request failed")
    assert "route=/api/auth/me status=500" in failed and "error=RuntimeError" in failed
    assert "Traceback (most recent call last)" in text and "RuntimeError: boom for [email] password=[redacted]" in text
    assert all(secret not in text for secret in SECRETS)
    assert len(lines(server_log, rf"\[rid={rid}\] .*route=/api/auth/me")) == 1  # logged once, not twice


def test_the_servers_second_report_of_a_logged_error_is_left_out():
    error = RuntimeError("boom")
    record = logging.LogRecord("uvicorn.error", logging.ERROR, __file__, 1, "Exception in ASGI application", None,
                               (RuntimeError, error, None))
    keep = logs.AlreadyLoggedFilter()
    assert keep.filter(record)  # an error nobody logged yet: kept
    error._crm_logged = True
    assert not keep.filter(record)  # already logged by the request middleware: left out
    own = logging.LogRecord("crm.request", logging.ERROR, __file__, 1, "request failed", None, (RuntimeError, error, None))
    assert keep.filter(own)


# ---------- auth: what happened, never the address or password ----------

def test_sign_in_lockout_and_sign_out_are_logged_without_addresses_or_passwords(client, server_log, caplog):
    client.headers.pop("Authorization")
    with caplog.at_level(logging.DEBUG):
        for _ in range(3):
            client.post("/api/auth/login", json={"email": "RAVI@crm.test", "password": "Synthetic#Pass1"})
        client.post("/api/auth/login", json={"email": "nobody@crm.test", "password": "Synthetic#Pass1"})
        login_as(client, PRIYA)
        client.post("/api/auth/logout")
    assert lines(server_log, r"sign-in refused reason=wrong_password user_id=2 failures=1")
    assert lines(server_log, r"WARNING crm\.auth .*sign-in paused after incorrect passwords user_id=2 failures=3")
    assert lines(server_log, r"sign-in refused reason=wrong_password account=none failures=1")
    assert lines(server_log, rf"session ended user_id={PRIYA} session_id=\d+ reason=logout")
    for text in (server_log.text(), caplog.text):  # also the raw messages, before redaction
        assert all(secret not in text.lower() for secret in ("ravi@crm.test", "nobody@crm.test", "synthetic#pass1"))


def test_password_link_events_are_logged_without_the_token(client, server_log, monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "send", lambda to, subject, body, **kw: sent.append(body))
    client.post("/api/auth/forgot-password", json={"email": "ravi@crm.test"})
    token = sent[-1].split("/#/set-password/")[1].split()[0]
    client.get(f"/api/auth/password-link/{token}")
    client.post("/api/auth/set-password", json={"token": token, "password": "Fresh#Start2026"})
    client.post("/api/auth/set-password", json={"token": token, "password": "Fresh#Start2027"})
    assert lines(server_log, r"password set from link purpose=reset user_id=2 sessions_ended=1")
    assert lines(server_log, r"password link refused reason=used")
    assert lines(server_log, r"route=/api/auth/password-link/\{token\} status=200")
    text = server_log.text()
    assert token not in text and "Fresh#Start" not in text


# ---------- redaction ----------

def test_redaction_removes_tokens_secrets_and_contact_details():
    login_token = make_token(2, "abcDEF123_session-id-value")
    samples = {
        "GET /api/auth/password-link/Zk3_9qLmNoPqRsTuVwXyZ0123456789abcdEFGHijk": "Zk3_9qLmNoPqRsTuVwXyZ",
        "https://crm.example/#/set-password/AbC123dEf456GhI789jKl012MnO345pQr678": "AbC123dEf456",
        "GET /api/public/t/o/eyJyIjo0Mn0.c2lnbmF0dXJl.gif": "eyJyIjo0Mn0",
        "GET /api/public/t/c/opaque123token456/k9 HTTP/1.1": "opaque123token456",
        "/api/public/unsubscribe?u=42.f00dfeed1234": "f00dfeed1234",
        "/api/emails/attachments/5?token=" + login_token: login_token,
        "Authorization: Bearer " + login_token: login_token,
        "postgresql+psycopg://crm_user:crm_pass@db:5432/crm_db": "crm_pass",
        "OPENAI_API_KEY=sk-proj-abcdefghijklmnop1234 rejected": "sk-proj-abcdefghijklmnop1234",
        '{"password": "Synthetic#Pass1", "x-api-key": "apollo-key-1"}': "Synthetic#Pass1",
        "x-api-key: apollo-key-1": "apollo-key-1",
        "Cookie: session=abc123": "abc123",
        "550 5.1.1 <maya.fernandes@northwind.example>: Recipient address rejected": "maya.fernandes@northwind.example",
        "hash 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08": "9f86d081884c7d659a2f",
    }
    for text, secret in samples.items():
        assert secret not in logs.redact(text), text
    # the fields that make a line useful stay readable
    kept = "request method=GET route=/api/leads/{lead_id} status=200 duration_ms=12 user_id=8 job=campaign_sender"
    assert logs.redact(kept) == kept
    assert logs.safe_path("/api/public/t/o/abc123def456.gif\n") == "/api/public/t/o/[redacted]?"


def test_sql_errors_do_not_carry_parameter_values():
    from app.database import engine
    assert engine.hide_parameters


# ---------- background jobs ----------

def test_a_failing_background_job_is_logged_once_then_rarely_then_its_recovery():
    stream = io.StringIO()
    logger = logging.getLogger("crm.test_job")
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logs.Formatter())
    logger.addHandler(handler)
    logger.propagate = False
    now = [1000.0]
    job = logs.FailureLog(logger, "reminder_check", every=600, clock=lambda: now[0])
    try:
        for _ in range(10):  # ten rounds a minute apart: one traceback
            try:
                raise ConnectionError("database at postgresql://crm_user:crm_pass@db:5432 is down")
            except ConnectionError as exc:
                job.failed(exc)
            now[0] += 60
        try:
            raise ConnectionError("still down")
        except ConnectionError as exc:
            job.failed(exc)  # 600 s after the first line: one short reminder
        try:
            raise ValueError("a different problem")
        except ValueError as exc:
            job.failed(exc)  # a new kind of failure: its own traceback
        job.succeeded()
        job.succeeded()
    finally:
        logger.removeHandler(handler)
        logger.propagate = True
    text = stream.getvalue()
    assert text.count("job failed job=reminder_check") == 2 and text.count("Traceback") == 2
    assert text.count("job still failing job=reminder_check failures=11") == 1
    assert text.count("job recovered job=reminder_check after_failures=12") == 1
    assert "crm_pass" not in text


# ---------- mail and AI providers: outcome and timing, never content or addresses ----------

def test_a_mail_server_refusal_is_logged_without_addresses_or_subject(monkeypatch, caplog):
    class Refusing:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def send_message(self, *args, **kwargs):
            raise smtplib.SMTPRecipientsRefused({"maya.fernandes@northwind.example": (550, b"no such user")})

    monkeypatch.setenv("SMTP_HOST", "mail.invalid")
    monkeypatch.setenv("SMTP_TLS", "false")
    monkeypatch.setattr(mailer.smtplib, "SMTP", Refusing)
    with caplog.at_level(logging.INFO, logger="crm.mail"):
        error = mailer.send(["maya.fernandes@northwind.example"], "[SalesTrack] Proposal for Northwind", "body")
    assert error
    [record] = [r for r in caplog.records if r.name == "crm.mail"]
    message = record.getMessage()
    assert record.levelname == "WARNING" and "transport=smtp recipients=1" in message
    assert "error=SMTPRecipientsRefused" in message
    assert "northwind" not in message.lower() and "Proposal" not in message


def test_an_ai_provider_failure_is_logged_with_provider_status_and_time(monkeypatch, caplog):
    monkeypatch.setattr(assistant, "settings", lambda: {"provider": "openai_compatible", "model": "m", "key": "",
                                                        "base_url": "http://models.invalid/v1"})

    def timed_out(cfg, messages):
        raise HTTPException(504, "The AI model took too long to answer.") from httpx.ReadTimeout("slow")

    monkeypatch.setattr(assistant, "call_chat", timed_out)
    with caplog.at_level(logging.INFO, logger="crm.assistant"), pytest.raises(HTTPException):
        assistant.call_model([{"role": "user", "content": "Summarise Maya Fernandes at Northwind"}])
    [record] = [r for r in caplog.records if "ai_call" in r.getMessage()]
    message = record.getMessage()
    assert record.levelname == "WARNING"
    assert "provider=openai_compatible purpose=assistant outcome=failed status=504 error=ReadTimeout" in message
    assert "elapsed_ms=" in message and "Maya" not in message  # never the prompt
