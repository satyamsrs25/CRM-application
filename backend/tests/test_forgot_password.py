"""Forgot password never tells who has an account: a registered, unknown or deactivated address gets the same status,
words and minimum response time, and the reset email goes only to an active account's registered address. Email is
replaced by a list (nothing is sent) and time is moved by controlled clocks. Users from conftest: 1 Priya (Manager),
2 Ravi (Salesperson), 3 Asha (Admin). All data is made up."""
import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from app import mailer, password_links
from app.main import app
from app.routers import auth
from conftest import login_as

PRIYA, RAVI, ASHA = 1, 2, 3


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "send", lambda to, subject, body, **kw: sent.append({"to": to, "body": body}))
    return sent


@pytest.fixture
def clock(monkeypatch):
    """The server's "now" (UTC) for password links, moved by the test."""
    state = {"at": datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)}
    monkeypatch.setattr(password_links, "now_utc", lambda: state["at"])
    state["move"] = lambda **delta: state.update(at=state["at"] + timedelta(**delta))
    return state


def ask(client, email):
    return client.post("/api/auth/forgot-password", json={"email": email})


def link_in(mail):
    return mail["body"].split("/#/set-password/")[1].split()[0]


def test_registered_unknown_and_deactivated_addresses_get_the_same_answer(client, outbox):
    login_as(client, ASHA).put(f"/api/users/{PRIYA}", json={"is_active": False})
    client.headers.pop("Authorization")
    answers = [ask(client, address) for address in ("ravi@crm.test", "  RAVI@Crm.Test ", "nobody@crm.test",
                                                   "priya@crm.test")]
    assert {res.status_code for res in answers} == {200}
    assert {res.text for res in answers} == {'{"message":"%s"}' % auth.FORGOT_ANSWER}
    # the words promise nothing: no "sent", no "registered to your account", no "not found"
    words = auth.FORGOT_ANSWER.lower()
    assert words.startswith("if this email address belongs to an active") and "on its way" not in words
    assert "no account" not in words and "not found" not in words


def test_only_an_active_accounts_registered_address_gets_the_email(client, outbox, clock):
    ask(client, "nobody@crm.test")
    assert outbox == []
    ask(client, " RAVI@CRM.TEST ")  # trimmed and lower-cased like sign-in
    assert [m["to"] for m in outbox] == [["ravi@crm.test"]]  # the address saved on the account
    assert login_as(client, ASHA).put(f"/api/users/{PRIYA}", json={"is_active": False}).status_code == 200
    client.headers.pop("Authorization")
    ask(client, "priya@crm.test")
    assert len(outbox) == 1  # deactivated: nothing sent


def test_malformed_addresses_are_still_refused(client, outbox):
    for bad in ("not an email", "ravi@crm", "ravi crm.test", ""):
        res = ask(client, bad)
        assert res.status_code == 422, bad
    assert outbox == []


def test_one_email_a_minute_then_a_new_link_replaces_the_old_one(client, outbox, clock):
    first = ask(client, "ravi@crm.test").json()
    old = link_in(outbox[-1])
    clock["move"](seconds=30)
    assert ask(client, "ravi@crm.test").json() == first  # same answer inside the minute, nothing sent
    assert len(outbox) == 1
    assert client.get(f"/api/auth/password-link/{old}").status_code == 200  # the earlier link still works
    clock["move"](seconds=31)
    assert ask(client, "ravi@crm.test").json() == first
    assert len(outbox) == 2
    new = link_in(outbox[-1])
    res = client.get(f"/api/auth/password-link/{old}")
    assert res.status_code == 410 and res.json()["detail"] == password_links.LINK_REPLACED
    assert client.post("/api/auth/set-password", json={"token": new, "password": "Fresh#Start2026"}).status_code == 200
    res = client.post("/api/auth/set-password", json={"token": new, "password": "Other#Start2026"})
    assert res.status_code == 410 and res.json()["detail"] == password_links.LINK_USED  # once only


def test_every_answer_takes_at_least_the_minimum_time(client, outbox, monkeypatch):
    """A controlled clock: reading the request "took" 80 ms or 10 ms; both answers wait until the same minimum
    (FORGOT_PASSWORD_MIN_SECONDS) has passed."""
    monkeypatch.setenv("FORGOT_PASSWORD_MIN_SECONDS", "0.5")
    readings, waits = [], []

    async def pause(seconds):
        waits.append(seconds)

    monkeypatch.setattr(auth, "monotonic", lambda: readings.pop(0))
    monkeypatch.setattr(auth, "_pause", pause)
    for address, took in (("ravi@crm.test", 0.08), ("nobody@crm.test", 0.01)):
        readings[:] = [100.0, 100.0 + took]
        assert ask(client, address).status_code == 200
        assert round(took + waits[-1], 6) == 0.5
    readings[:] = [100.0, 101.2]  # already slower than the minimum: no extra wait
    ask(client, "nobody@crm.test")
    assert waits[-1] == 0.0


def test_the_answer_is_sent_before_the_lookup_the_link_and_the_email(client, monkeypatch):
    """The order of events on the wire, for an address with an account: the whole answer goes out first, then the
    account is looked up and the email sent (here inside the commit, as with MAIL_ASYNC=false). So a slow database or
    mail server can't make this answer arrive later than one for an unknown address."""
    events = []
    monkeypatch.setattr(mailer, "send", lambda to, subject, body, **kw: events.append("email sent"))
    real_lookup = password_links.request_reset
    monkeypatch.setattr(password_links, "request_reset",
                        lambda db, email: (events.append("account looked up"), real_lookup(db, email))[1])
    body = json.dumps({"email": "ravi@crm.test"}).encode()
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": "/api/auth/forgot-password", "raw_path": b"/api/auth/forgot-password", "query_string": b"",
             "root_path": "", "client": ("testclient", 50000), "server": ("testserver", 80),
             "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"),
                         (b"content-length", str(len(body)).encode())]}
    messages = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive():
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            events.append(f"answer status {message['status']}")
        elif message["type"] == "http.response.body" and not message.get("more_body"):
            events.append("answer sent")

    asyncio.run(app({**scope}, receive, send))
    assert events == ["answer status 200", "answer sent", "account looked up", "email sent"]


def test_a_failure_after_the_answer_is_logged_and_the_answer_is_unchanged(client, outbox, monkeypatch, caplog):
    def broken(db, email):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(password_links, "request_reset", broken)
    with caplog.at_level(logging.ERROR, logger="crm.auth"):
        res = ask(client, "ravi@crm.test")
    assert res.status_code == 200 and res.json() == {"message": auth.FORGOT_ANSWER}
    [record] = [r for r in caplog.records if r.name == "crm.auth"]
    assert record.getMessage() == "Password reset request failed" and record.exc_info  # with its traceback
    assert outbox == []


def test_the_minimum_time_setting_is_bounded(monkeypatch):
    for value, expected in (("0.5", 0.5), ("0", 0.0), ("-3", 0.0), ("60", 5.0), ("soon", 0.5)):
        monkeypatch.setenv("FORGOT_PASSWORD_MIN_SECONDS", value)
        assert auth.forgot_min_seconds() == expected
    monkeypatch.delenv("FORGOT_PASSWORD_MIN_SECONDS")
    assert auth.forgot_min_seconds() == 0.5


def test_the_server_log_records_the_outcome_but_never_the_address(client, outbox, caplog):
    with caplog.at_level(logging.INFO, logger="crm.auth"):
        ask(client, "ravi@crm.test")
        ask(client, "nobody@crm.test")
    text = caplog.text
    assert "outcome=sent user_id=2" in text and "outcome=no_account" in text
    assert "ravi@crm.test" not in text and "nobody@crm.test" not in text and "set-password/" not in text
