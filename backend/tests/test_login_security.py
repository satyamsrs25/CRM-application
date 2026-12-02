"""Login security: reset links (one hour, once, checked by the server), the password rule wherever a password is set,
failed sign-in protection (3 incorrect passwords pause signing in for 5 minutes), and server-side sessions (Log Out,
automatic sign-out after inactivity, password changes end them). Time is moved with controlled clocks, never waited
for. Users: 1 Priya (Manager), 2 Ravi (Salesperson), 3 Asha (Admin). All data is made up; no email leaves
(mailer.send is replaced)."""
import csv
import io
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import login_lockout, mailer, password_links, passwords, sessions
from app.database import get_db
from app.main import app
from app.models import FailedLogin, User, UserSession
from app.routers import auth
from app.routers.auth import hash_password
from app.security import make_token
from conftest import login_as, session_token

PRIYA, RAVI, ASHA = 1, 2, 3
PASSWORD = "Password@123"  # conftest's users
NEW = "Fresh#Start2026"


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "send", lambda to, subject, body, **kw: sent.append({"to": to, "body": body}))
    return sent


class Clock:
    """The server's "now" (UTC), moved by the test."""

    def __init__(self):
        self.at = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)

    def now(self):
        return self.at

    def move(self, **delta):
        self.at += timedelta(**delta)


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    for module in (password_links, login_lockout, sessions):
        monkeypatch.setattr(module, "now_utc", c.now)
    return c


def db():
    return next(app.dependency_overrides[get_db]())


def sign_in(client, email, password):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def me(client, token):
    return client.get("/api/auth/me", headers=bearer(token))


def link_in(mail):
    return mail["body"].split("/#/set-password/")[1].split()[0]


def forgot(client, email="ravi@crm.test"):
    res = client.post("/api/auth/forgot-password", json={"email": email})
    assert res.status_code == 200, res.text
    return res.json()


def set_password(client, token, password=NEW):
    return client.post("/api/auth/set-password", json={"token": token, "password": password})


# ---------- 1. reset links ----------

def test_forgot_password_goes_to_the_registered_address_and_answers_the_same_for_everyone(client, outbox, clock):
    answers = [forgot(client, "  RAVI@crm.TEST "), forgot(client, "nobody@crm.test")]
    assert answers[0] == answers[1]  # the same answer, account or not
    assert [m["to"] for m in outbox] == [["ravi@crm.test"]]  # one email, to the address on the account
    assert login_as(client, ASHA).put(f"/api/users/{PRIYA}", json={"is_active": False}).status_code == 200
    assert forgot(client, "priya@crm.test") == answers[0] and len(outbox) == 1  # deactivated: nothing sent


def test_a_reset_link_works_for_one_hour_only_and_the_server_checks_it(client, outbox, clock, monkeypatch):
    monkeypatch.setenv("PASSWORD_RESET_MINUTES", "1440")  # a longer setting is capped at one hour
    forgot(client)
    token = link_in(outbox[-1])
    assert "expires in 1 hour" in outbox[-1]["body"]
    clock.move(minutes=59, seconds=59)
    assert client.get(f"/api/auth/password-link/{token}").status_code == 200
    clock.move(seconds=1)
    for res in (client.get(f"/api/auth/password-link/{token}"), set_password(client, token)):
        assert res.status_code == 410 and res.json()["detail"] == password_links.LINK_EXPIRED
    assert sign_in(client, "ravi@crm.test", PASSWORD).status_code == 200  # the password didn't change


def test_a_new_users_setup_link_keeps_its_own_longer_lifetime(client, outbox, clock):
    res = login_as(client, ASHA).post("/api/users", json={"full_name": "Neha Iyer", "email": "neha@company.com"})
    assert res.status_code == 201, res.text
    setup = link_in(outbox[-1])
    assert "expires in 72 hours" in outbox[-1]["body"]
    clock.move(hours=71, minutes=59)
    assert client.get(f"/api/auth/password-link/{setup}").json()["purpose"] == "setup"
    clock.move(minutes=1)
    assert client.get(f"/api/auth/password-link/{setup}").status_code == 410
    forgot(client, "neha@company.com")  # a reset link for her: one hour, as for everyone
    reset = link_in(outbox[-1])
    assert client.get(f"/api/auth/password-link/{reset}").json()["purpose"] == "reset"
    clock.move(hours=1)
    assert client.get(f"/api/auth/password-link/{reset}").status_code == 410


def test_a_link_works_once_also_when_submitted_twice_at_the_same_moment(client, outbox, clock):
    forgot(client)
    token = link_in(outbox[-1])
    # two submissions both found the link unused; only the first to use it up gets it
    first, second = db(), db()
    row1, problem1 = password_links.find(first, token)
    row2, problem2 = password_links.find(second, token)
    assert problem1 == problem2 == ""
    assert password_links.consume(first, row1) is True
    first.rollback()  # (the link stays usable for the rest of this test)
    assert password_links.consume(second, row2) is True
    assert password_links.consume(second, row2) is False  # used up: no second time
    second.rollback()
    # through the API: the second submission is refused and its password is not set
    assert set_password(client, token, NEW).status_code == 200
    again = set_password(client, token, "Second#Try2026")
    assert again.status_code == 410 and again.json()["detail"] == password_links.LINK_USED
    assert sign_in(client, "ravi@crm.test", "Second#Try2026").status_code == 401
    assert sign_in(client, "ravi@crm.test", NEW).status_code == 200


def test_superseded_invalid_and_inactive_links(client, outbox, clock):
    forgot(client)
    first = link_in(outbox[-1])
    clock.move(seconds=61)  # one reset email a minute
    forgot(client)
    second = link_in(outbox[-1])
    replaced = client.get(f"/api/auth/password-link/{first}")
    assert replaced.status_code == 410 and replaced.json()["detail"] == password_links.LINK_REPLACED
    assert set_password(client, first).status_code == 410
    for bad in ("A" * 43, "x" * 300, "short"):
        assert client.get(f"/api/auth/password-link/{bad}").status_code == 404
        assert set_password(client, bad).status_code in (404, 422)
    # a deactivated user's link stops working (and works again only if they're reactivated in time)
    assert login_as(client, ASHA).put(f"/api/users/{RAVI}", json={"is_active": False}).status_code == 200
    inactive = set_password(client, second)
    assert inactive.status_code == 410 and inactive.json()["detail"] == password_links.ACCOUNT_INACTIVE
    assert login_as(client, ASHA).put(f"/api/users/{RAVI}", json={"is_active": True}).status_code == 200
    assert set_password(client, second).status_code == 200


def test_resetting_a_password_ends_every_session_the_user_had(client, outbox, clock):
    from_login = sign_in(client, "ravi@crm.test", PASSWORD).json()["token"]
    elsewhere = session_token(RAVI)  # another browser
    assert me(client, from_login).status_code == me(client, elsewhere).status_code == 200
    forgot(client)
    assert set_password(client, link_in(outbox[-1])).status_code == 200
    for token in (from_login, elsewhere):
        res = me(client, token)
        assert res.status_code == 401 and "password was changed" in res.json()["detail"]
    assert sign_in(client, "ravi@crm.test", NEW).status_code == 200


def test_change_password_keeps_this_session_and_ends_the_others_and_unused_links(client, outbox, clock):
    here, there = session_token(RAVI), session_token(RAVI)
    forgot(client)
    pending = link_in(outbox[-1])
    res = client.put("/api/auth/password", headers=bearer(here), json={"current_password": PASSWORD, "new_password": NEW})
    assert res.status_code == 200 and res.json()["other_sessions_signed_out"] >= 1
    assert me(client, here).status_code == 200 and me(client, there).status_code == 401
    assert client.get(f"/api/auth/password-link/{pending}").json()["detail"] == password_links.LINK_REPLACED


def test_deactivating_a_user_ends_their_sessions_for_good(client):
    token = session_token(RAVI)
    for active in (False, True):
        assert login_as(client, ASHA).put(f"/api/users/{RAVI}", json={"is_active": active}).status_code == 200
    assert me(client, token).status_code == 401  # reactivated: the old session stays ended
    assert sign_in(client, "ravi@crm.test", PASSWORD).status_code == 200


# ---------- 2. the password rule ----------

MISSING = {"Sh0rt!x": "at least 8 characters", "lower#case1": "an uppercase letter", "NoNumber#s": "a number",
           "NoSpecial123": "a special character"}


def test_the_rule_names_what_is_missing():
    for password, need in MISSING.items():
        assert passwords.problem(password) == f"Your password needs {need}.", password
    assert passwords.problem("a") == ("Your password needs at least 8 characters, an uppercase letter, a number and a "
                                      "special character.")
    for good in ("Valid#Pass1", "Ünïcode-Pass9", "With Space 1!A", "12345678aB?"):
        assert passwords.problem(good) is None, good
    assert passwords.problem("Aa1!" + "x" * 69) == "Use a shorter password (at most 72 characters)."  # bcrypt's limit
    assert passwords.problem("Aa1!" + "x" * 68) is None


def test_the_rule_applies_wherever_a_password_is_set(client, outbox):
    forgot(client, "priya@crm.test")
    link = link_in(outbox[-1])
    for password, need in MISSING.items():
        for res in (
            set_password(client, link, password),
            login_as(client, RAVI).put("/api/auth/password", json={"current_password": PASSWORD, "new_password": password}),
            login_as(client, ASHA).post("/api/users", json={"full_name": "Kiran Rao", "email": "kiran@company.com",
                                                            "password": password}),
        ):
            assert res.status_code == 422 and need in res.json()["detail"], (password, res.text)
    out = io.StringIO()
    csv.writer(out).writerows([["Full Name", "Email", "Role", "Password"],
                               ["Tara Nair", "tara@company.com", "Salesperson", "lower#case1"]])
    checked = login_as(client, ASHA).post("/api/users/import", data={"dry_run": "true"},
                                          files={"file": ("people.csv", out.getvalue().encode(), "text/csv")}).json()
    assert checked["ready"] == 0 and "an uppercase letter" in str(checked["errors"])
    # a password that meets the rule is accepted on each path (the link stayed usable after the refusals)
    assert set_password(client, link, "Priya#2026go").status_code == 200
    assert login_as(client, RAVI).put("/api/auth/password", json={"current_password": PASSWORD,
                                                                   "new_password": "Ravi#2026go"}).status_code == 200


def test_existing_passwords_that_predate_the_rule_still_sign_in(client):
    s = db()
    s.add(User(full_name="Old Timer", email="old@crm.test", role="Salesperson", password_hash=hash_password("oldpass12")))
    s.commit()
    assert sign_in(client, "old@crm.test", "oldpass12").status_code == 200


# ---------- 3. failed sign-in protection ----------

def test_three_incorrect_passwords_pause_signing_in_for_five_minutes(client, clock):
    first, second, third = (sign_in(client, "ravi@crm.test", "wrong") for _ in range(3))
    assert (first.status_code, first.json()["detail"]) == (401, "Wrong email or password.")
    assert second.status_code == 401 and "One more incorrect attempt will pause" in second.json()["detail"]
    assert third.status_code == 429 and third.headers["Retry-After"] == "300"
    assert "Try again in 5 minutes." in third.json()["detail"]
    clock.move(minutes=4, seconds=59)
    during = sign_in(client, "ravi@crm.test", PASSWORD)  # the correct password doesn't get past the wait
    assert during.status_code == 429 and "Try again in 1 second." in during.json()["detail"]
    other_browser = TestClient(app)  # a refresh or another browser: the pause is the server's
    assert sign_in(other_browser, "ravi@crm.test", PASSWORD).status_code == 429
    assert sign_in(client, "priya@crm.test", PASSWORD).status_code == 200  # other accounts aren't affected
    clock.move(seconds=1)
    assert sign_in(client, "ravi@crm.test", PASSWORD).status_code == 200  # after the pause: as usual


def test_when_the_count_starts_again(client, clock):
    def wrong():
        return sign_in(client, "ravi@crm.test", "wrong")

    wrong(), wrong()
    assert sign_in(client, "ravi@crm.test", PASSWORD).status_code == 200  # a sign-in: from 0 again
    assert wrong().json()["detail"] == "Wrong email or password."
    assert "One more" in wrong().json()["detail"]
    clock.move(minutes=15, seconds=1)  # 15 minutes without an incorrect password: from 0 again
    assert wrong().json()["detail"] == "Wrong email or password."
    wrong()
    assert wrong().status_code == 429
    clock.move(minutes=3)
    late = wrong()  # during the pause: not counted, and the pause isn't lengthened
    assert late.status_code == 429 and "Try again in 2 minutes." in late.json()["detail"]
    clock.move(minutes=2)
    assert wrong().json()["detail"] == "Wrong email or password."  # after a pause: from 0 again


def test_addresses_with_no_account_and_typing_variants_get_the_same_answers(client, clock):
    answers = [sign_in(client, "nobody@crm.test", "wrong") for _ in range(3)]
    assert [a.status_code for a in answers] == [401, 401, 429]  # as for a real account: nothing shows which exist
    for typed in (" RAVI@crm.test", "ravi@CRM.TEST ", "Ravi@Crm.Test"):  # one address, however it's typed
        sign_in(client, typed, "wrong")
    assert sign_in(client, "ravi@crm.test", PASSWORD).status_code == 429
    s = db()
    kept = s.query(FailedLogin).all()
    assert len(kept) == 2 and all("@" not in row.email_hash and len(row.email_hash) == 64 for row in kept)


def test_parallel_attempts_are_each_counted_and_cant_slip_past_a_pause(client, clock, monkeypatch):
    key = login_lockout.key("ravi@crm.test")
    s = db()
    counts = [login_lockout.record_failure(s, key) for _ in range(4)]
    s.commit()
    until = clock.at + login_lockout.PAUSE
    assert counts == [(1, None), (2, None), (3, until), (3, until)]  # the 4th, during the pause, isn't counted
    clock.move(minutes=5)
    assert login_lockout.record_failure(s, key) == (1, None)
    s.rollback()
    s.query(FailedLogin).delete()
    s.commit()
    # three incorrect passwords land while a correct one is being checked: the correct one is refused too
    real = auth.check_password

    def racing(password, stored):
        correct = real(password, stored)
        other = db()
        for _ in range(3):
            login_lockout.record_failure(other, key)
        other.commit()
        return correct

    monkeypatch.setattr(auth, "check_password", racing)
    assert sign_in(client, "ravi@crm.test", PASSWORD).status_code == 429


def test_a_deactivated_account_with_the_correct_password_is_not_counted_as_a_failure(client, clock):
    assert login_as(client, ASHA).put(f"/api/users/{RAVI}", json={"is_active": False}).status_code == 200
    assert [sign_in(client, "ravi@crm.test", PASSWORD).status_code for _ in range(4)] == [403] * 4


# ---------- 4. sessions: Log Out and automatic sign-out end them on the server ----------

def test_only_a_token_with_a_live_session_works_and_log_out_ends_it(client, clock):
    assert me(client, make_token(RAVI)).status_code == 401  # a token from before sessions (no session id)
    res = sign_in(client, "ravi@crm.test", PASSWORD)
    assert res.json()["session"] == {"idle_minutes": 30, "warning_seconds": 60}
    token = res.json()["token"]
    assert me(client, token).status_code == 200
    assert client.post("/api/auth/logout", headers=bearer(token), json={"reason": "idle"}).status_code == 200
    assert me(client, token).status_code == 401
    assert client.post("/api/auth/logout", headers=bearer(token)).status_code == 200  # again: the same answer
    assert client.post("/api/auth/logout", headers={"Authorization": ""}).status_code == 200
    assert db().query(UserSession.end_reason).filter(UserSession.ended_at.is_not(None)).all() == [("idle",)]


def test_the_server_limit_is_the_approved_31_minutes_plus_a_30_second_tolerance():
    # warn at 30 minutes, 60 seconds to Continue Session: the browser signs out 31 minutes after the last activity. The
    # server allows 30 s more: a last activity can wait up to 15 s for its report, and a report needs time to arrive
    assert sessions.policy() == {"idle_minutes": 30, "warning_seconds": 60}
    assert (sessions.REPORT_EVERY_SECONDS, sessions.SYNC_MARGIN_SECONDS, sessions.SYNC_TOLERANCE_SECONDS) == (15, 15, 30)
    assert sessions.server_idle_limit() == timedelta(minutes=31, seconds=30)


def test_inactivity_ends_a_session_on_the_server_and_only_reported_activity_counts(client, clock):
    idle, active = session_token(RAVI), session_token(RAVI)
    clock.move(minutes=20)
    # background refreshes (the bell, the user check, list pages) and direct API requests work but never count
    for token in (idle, active):
        for path in ("/api/notifications", "/api/auth/me", "/api/campaigns", "/api/leads"):
            assert client.get(path, headers=bearer(token)).status_code == 200, path
    assert client.post("/api/auth/activity", headers=bearer(active)).json() == {"idle_minutes": 30, "warning_seconds": 60}
    for _ in range(45):  # the bell polling every 15 s, up to 31:15 after the start: it never extends the session
        clock.move(seconds=15)
        assert client.get("/api/notifications", headers=bearer(idle)).status_code == 200
    clock.move(seconds=14)
    assert me(client, idle).status_code == 200  # 31:29
    clock.move(seconds=1)
    ended = me(client, idle)  # 31:30
    assert ended.status_code == 401 and "after 30 minutes without activity" in ended.json()["detail"]
    assert me(client, active).status_code == 200  # its activity 11:30 ago keeps it open
    clock.move(minutes=19, seconds=59)
    assert me(client, active).status_code == 200  # 31:29 after its last activity
    clock.move(seconds=1)
    assert me(client, active).status_code == 401  # 31:30
    clock.move(minutes=-60)
    assert me(client, idle).status_code == 401  # an ended session stays ended, whatever the clock says


def test_an_activity_report_cannot_bring_back_an_ended_or_run_out_session(client, clock, outbox):
    late, out, reset = (session_token(RAVI) for _ in range(3))
    racing = session_token(PRIYA)
    # run out: the report itself is refused, and the session stays ended even within the limit again
    clock.move(minutes=31, seconds=30)
    assert client.post("/api/auth/activity", headers=bearer(late)).status_code == 401
    clock.move(minutes=-10)
    assert client.post("/api/auth/activity", headers=bearer(late)).status_code == 401
    assert me(client, late).status_code == 401
    clock.move(minutes=-21, seconds=-30)  # back to the start for the others
    # signed out (Log Out or the automatic sign-out)
    assert client.post("/api/auth/logout", headers=bearer(out), json={"reason": "idle"}).status_code == 200
    assert client.post("/api/auth/activity", headers=bearer(out)).status_code == 401
    # the password was reset elsewhere
    forgot(client)
    assert set_password(client, link_in(outbox[-1])).status_code == 200
    assert client.post("/api/auth/activity", headers=bearer(reset)).status_code == 401
    assert me(client, reset).status_code == 401
    # a report racing the limit: the update itself checks it again, so it never revives the session
    s = db()
    row = s.query(UserSession).filter(UserSession.user_id == PRIYA).order_by(UserSession.id.desc()).first()
    before = row.last_active_at
    clock.move(minutes=31, seconds=30)
    assert sessions.touch(s, row.id) is False
    s.commit()
    s.refresh(row)
    assert row.last_active_at == before and me(client, racing).status_code == 401


def test_the_session_limit_and_turning_automatic_sign_out_off(client, clock, monkeypatch):
    monkeypatch.setenv("SESSION_IDLE_MINUTES", "0")
    token = session_token(RAVI)
    clock.move(hours=11, minutes=59)
    assert me(client, token).status_code == 200  # no inactivity limit
    clock.move(minutes=1)
    assert me(client, token).status_code == 401  # TOKEN_HOURS (12) after signing in, however active
    assert sign_in(client, "ravi@crm.test", PASSWORD).json()["session"]["idle_minutes"] == 0
