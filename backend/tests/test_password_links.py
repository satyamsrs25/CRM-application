"""New users set their own password from an emailed link; anyone can reset a forgotten password the same way
(app/password_links.py). All data is made up."""
from datetime import timedelta

import pytest

from app import mailer, password_links
from app.database import get_db
from app.main import app
from app.models import PasswordToken
from tests.conftest import login_as


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "send", lambda to, subject, body, **kw: sent.append(
        {"to": to, "subject": subject, "body": body, "html": kw.get("html")}))
    return sent


def token_in(mail) -> str:
    return mail["body"].split("/#/set-password/")[1].split()[0]


def db():
    return next(app.dependency_overrides[get_db]())


def add_user(client, email="neha@company.com"):
    login_as(client, 3)
    res = client.post("/api/users", json={"full_name": "Neha Iyer", "email": email, "role": "Salesperson"})
    assert res.status_code == 201, res.text
    client.headers.pop("Authorization")
    return res.json()


def test_new_user_without_a_password_gets_a_link_and_sets_it(client, outbox):
    add_user(client)
    mail = outbox[-1]
    assert mail["to"] == ["neha@company.com"] and mail["subject"] == "[SalesTrack] Your Account Is Ready"
    assert "expires in 72 hours" in mail["body"] and "Set your password: <a href=" in mail["html"]
    # can't sign in before setting a password (no password exists yet)
    assert client.post("/api/auth/login", json={"email": "neha@company.com", "password": "anything1"}).status_code == 401
    token = token_in(mail)
    info = client.get(f"/api/auth/password-link/{token}").json()
    assert info["purpose"] == "setup" and info["email"] == "neha@company.com"
    # the usual password rule
    assert client.post("/api/auth/set-password", json={"token": token, "password": "short"}).status_code == 422
    res = client.post("/api/auth/set-password", json={"token": token, "password": "Neha2026go!"})
    assert res.status_code == 200, res.text
    assert client.post("/api/auth/login", json={"email": "neha@company.com", "password": "Neha2026go!"}).status_code == 200
    # one use only
    again = client.post("/api/auth/set-password", json={"token": token, "password": "Other@2026x"})
    assert again.status_code == 410 and "already used" in again.json()["detail"]
    assert client.get(f"/api/auth/password-link/{token}").status_code == 410
    log = login_as(client, 3).get("/api/activity-log").json()
    assert any(entry["action"] == "Password set" for entry in log)


def test_only_a_hash_of_the_token_is_stored(client, outbox):
    add_user(client)
    token = token_in(outbox[-1])
    rows = db().query(PasswordToken).all()
    assert len(rows) == 1 and rows[0].token_hash != token and len(rows[0].token_hash) == 64


def test_expired_and_unknown_links(client, outbox):
    add_user(client)
    token = token_in(outbox[-1])
    session = db()
    row = session.query(PasswordToken).one()
    row.expires_at = password_links.now_utc() - timedelta(minutes=1)
    session.commit()
    res = client.post("/api/auth/set-password", json={"token": token, "password": "Neha2026go!"})
    assert res.status_code == 410 and "expired" in res.json()["detail"]
    assert client.post("/api/auth/set-password", json={"token": "made-up", "password": "Neha2026go!"}).status_code == 404


def test_a_new_link_cancels_the_earlier_one(client, outbox):
    user = add_user(client)
    first = token_in(outbox[-1])
    login_as(client, 3)
    res = client.post(f"/api/users/{user['id']}/password-link")
    assert res.status_code == 200 and "neha@company.com" in res.json()["message"]
    second = token_in(outbox[-1])
    assert first != second
    assert client.get(f"/api/auth/password-link/{first}").status_code == 410
    assert client.get(f"/api/auth/password-link/{second}").status_code == 200


def test_only_admin_or_their_manager_can_resend(client, outbox):
    user = add_user(client)
    login_as(client, 2)  # a Salesperson
    assert client.post(f"/api/users/{user['id']}/password-link").status_code == 403


def test_forgot_password_emails_a_reset_link(client, outbox):
    res = client.post("/api/auth/forgot-password", json={"email": " Ravi@CRM.test "})
    assert res.status_code == 200
    mail = outbox[-1]
    assert mail["to"] == ["ravi@crm.test"] and mail["subject"] == "[SalesTrack] Reset Your Password"
    assert "expires in 1 hour" in mail["body"] and "Password@123" not in mail["body"]
    token = token_in(mail)
    assert client.get(f"/api/auth/password-link/{token}").json()["purpose"] == "reset"
    assert client.post("/api/auth/set-password", json={"token": token, "password": "NewPass@2026"}).status_code == 200
    assert client.post("/api/auth/login", json={"email": "ravi@crm.test", "password": "Password@123"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "ravi@crm.test", "password": "NewPass@2026"}).status_code == 200


def test_forgot_password_says_the_same_for_unknown_emails(client, outbox):
    known = client.post("/api/auth/forgot-password", json={"email": "ravi@crm.test"}).json()
    unknown = client.post("/api/auth/forgot-password", json={"email": "nobody@crm.test"}).json()
    assert known == unknown
    assert [m["to"] for m in outbox] == [["ravi@crm.test"]]
    assert client.post("/api/auth/forgot-password", json={"email": "not an email"}).status_code == 422


def test_forgot_password_is_limited_to_one_email_a_minute(client, outbox):
    for _ in range(3):
        assert client.post("/api/auth/forgot-password", json={"email": "ravi@crm.test"}).status_code == 200
    assert len(outbox) == 1


def test_deactivated_users_get_no_link_and_cant_use_one(client, outbox):
    client.post("/api/auth/forgot-password", json={"email": "ravi@crm.test"})
    token = token_in(outbox[-1])
    login_as(client, 3)
    assert client.put("/api/users/2", json={"is_active": False}).status_code == 200
    client.headers.pop("Authorization")
    res = client.post("/api/auth/set-password", json={"token": token, "password": "NewPass@2026"})
    assert res.status_code == 410 and "deactivated" in res.json()["detail"]
    count = len(outbox)
    db_session = db()
    db_session.query(PasswordToken).delete()
    db_session.commit()
    client.post("/api/auth/forgot-password", json={"email": "ravi@crm.test"})
    assert len(outbox) == count


def test_a_password_sent_by_an_older_screen_still_works_but_is_never_emailed(client, outbox):
    login_as(client, 3)
    client.post("/api/users", json={"full_name": "Kiran Rao", "email": "kiran@company.com", "password": "Start@2026"})
    assert "Start@2026" not in outbox[-1]["body"] and "/#/set-password/" in outbox[-1]["body"]
    client.headers.pop("Authorization")
    assert client.post("/api/auth/login", json={"email": "kiran@company.com", "password": "Start@2026"}).status_code == 200


def test_the_admins_reset_password_emails_a_reset_link(client, outbox):
    login_as(client, 3)
    res = client.post("/api/users/2/password-link")
    assert res.status_code == 200
    assert res.json()["message"] == ("A password reset link was emailed to ravi@crm.test. It works once and expires in "
                                     "1 hour.")
    mail = outbox[-1]
    assert mail["subject"] == "[SalesTrack] Reset Your Password" and "Password@123" not in mail["body"]
    token = token_in(mail)
    assert client.get(f"/api/auth/password-link/{token}").json()["purpose"] == "reset"
    assert any(e["action"] == "Password reset link sent" for e in client.get("/api/activity-log").json())
    client.headers.pop("Authorization")
    # the current password works until the new one is set from the link
    assert client.post("/api/auth/login", json={"email": "ravi@crm.test", "password": "Password@123"}).status_code == 200
    assert client.post("/api/auth/set-password", json={"token": token, "password": "Fresh@2026go"}).status_code == 200
    assert client.post("/api/auth/login", json={"email": "ravi@crm.test", "password": "Password@123"}).status_code == 401


def test_a_user_who_never_set_a_password_gets_a_new_setup_link(client, outbox):
    user = add_user(client)
    login_as(client, 3)
    listed = next(u for u in client.get("/api/users").json() if u["id"] == user["id"])
    assert listed["password_set"] is False  # Users page: "Invite pending"
    res = client.put(f"/api/users/{user['id']}/password")
    assert res.json()["message"].startswith("A new link to set their password was emailed to neha@company.com.")
    assert outbox[-1]["subject"] == "[SalesTrack] Your Account Is Ready"
    client.headers.pop("Authorization")
    client.post("/api/auth/set-password", json={"token": token_in(outbox[-1]), "password": "Neha2026go!"})
    listed = next(u for u in login_as(client, 3).get("/api/users").json() if u["id"] == user["id"])
    assert listed["password_set"] is True


def test_nobody_resets_their_own_password_this_way(client, outbox):
    login_as(client, 3)
    res = client.post("/api/users/3/password-link")
    assert res.status_code == 400 and "Change Password" in res.json()["detail"]
