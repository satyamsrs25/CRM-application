"""Per-person role grants: live authorization, revocation and independent bulk choices."""
import csv
import io
import json

import pytest
from sqlalchemy import select

from app import mailer
from app.database import get_db
from app.main import app
from app.models import ActivityLog, User
from tests.conftest import login_as


@pytest.fixture(autouse=True)
def no_real_mail(monkeypatch):
    monkeypatch.setattr(mailer, "send", lambda *a, **kw: None)
    monkeypatch.setenv("ALLOWED_EMAIL_DOMAINS", "")


def grant(client, user_id, **flags):
    return login_as(client, 3).put(f"/api/users/{user_id}/grants", json=flags)


def test_full_admin_grant_and_revocation_apply_to_an_existing_session(client):
    login_as(client, 2)
    token = client.headers["Authorization"]
    assert client.get("/api/activity").status_code == 403
    changed = grant(client, 2, grant_admin=True)
    assert changed.status_code == 200, changed.text
    assert changed.json()["role"] == "Salesperson"
    assert changed.json()["effective_role"] == "Admin"
    client.headers["Authorization"] = token
    assert client.get("/api/activity").status_code == 200
    assert client.get("/api/permissions").status_code == 200
    assert "manage_permissions" in client.get("/api/auth/me").json()["permissions"]
    assert grant(client, 2).status_code == 200
    client.headers["Authorization"] = token
    assert client.get("/api/activity").status_code == 403
    assert client.get("/api/permissions").status_code == 403
    assert client.get("/api/auth/me").json()["effective_role"] == "Salesperson"


def test_manager_grant_preserves_base_role_and_does_not_allow_granting(client):
    assert grant(client, 2, grant_manager=True).status_code == 200
    login_as(client, 2)
    me = client.get("/api/auth/me").json()
    assert (me["role"], me["effective_role"]) == ("Salesperson", "Manager")
    assert "manage_team" in me["permissions"]
    assert client.get("/api/activity").status_code == 200
    assert client.put("/api/users/1/grants", json={"grant_admin": True}).status_code == 403
    assert client.post("/api/users", json={"full_name": "Synthetic Person", "email": "new@example.test",
                                            "role": "Salesperson", "grant_admin": True}).status_code == 403


def test_only_full_admin_can_grant_even_with_legacy_manage_users_permission(client):
    login_as(client, 3).put("/api/permissions", json={"role": "Salesperson", "permission": "manage_users", "allowed": True})
    login_as(client, 2)
    assert client.put("/api/users/1/grants", json={"grant_admin": True}).status_code == 403
    assert client.post("/api/users", json={"full_name": "Synthetic Person", "email": "new@example.test",
                                            "role": "Manager", "grant_admin": True}).status_code == 403


def test_grants_are_audited_once_and_profile_save_still_works(client):
    assert grant(client, 2, grant_admin=True, grant_manager=True).status_code == 200
    assert grant(client, 2, grant_admin=True, grant_manager=True).status_code == 200
    with next(app.dependency_overrides[get_db]()) as db:
        rows = db.scalars(select(ActivityLog).where(ActivityLog.action == "User permissions changed")).all()
        assert len(rows) == 1
        assert rows[0].actor_id == 3
        assert "Admin permissions granted" in rows[0].details
        assert "Manager permissions granted" in rows[0].details
    login_as(client, 2)
    updated = client.put("/api/auth/me", json={"full_name": "Synthetic Updated"})
    assert updated.status_code == 200, updated.text
    assert updated.json()["grant_admin"] is True


def test_role_changes_clear_redundant_grants_and_admin_cannot_have_grants(client):
    assert grant(client, 3, grant_manager=True).status_code == 422
    assert grant(client, 1, grant_manager=True).status_code == 422
    assert grant(client, 2, grant_admin=True, grant_manager=True).status_code == 200
    changed = login_as(client, 3).put("/api/users/2", json={"role": "Admin"})
    assert changed.status_code == 200, changed.text
    assert not changed.json()["grant_admin"] and not changed.json()["grant_manager"]
    assert "manage_permissions" in changed.json()["permissions"]


def bulk(client, choices, dry=True):
    out = io.StringIO()
    csv.writer(out).writerows([["Full Name", "Email", "Role"], *[
        [f"Synthetic Person {i}", f"person{i}@example.test", "Salesperson"] for i in range(17)]])
    return client.post("/api/users/import", files={"file": ("people.csv", out.getvalue().encode(), "text/csv")},
                       data={"dry_run": str(dry).lower(), "grants": json.dumps(choices)})


def test_bulk_choices_cover_every_ready_user_and_remain_independent(client):
    login_as(client, 3)
    choices = {"person0@example.test": {"grant_admin": True}, "person16@example.test": {"grant_manager": True}}
    preview = bulk(client, choices)
    assert preview.status_code == 200, preview.text
    assert len(preview.json()["users"]) == 17 and len(preview.json()["preview"]) == 10
    assert "password" not in preview.text
    saved = bulk(client, choices, dry=False)
    assert saved.status_code == 200 and saved.json()["created"] == 17, saved.text
    with next(app.dependency_overrides[get_db]()) as db:
        people = {u.email: u for u in db.scalars(select(User)).all()}
        assert people["person0@example.test"].effective_role == "Admin"
        assert people["person16@example.test"].effective_role == "Manager"
        assert people["person1@example.test"].effective_role == "Salesperson"
        assert all(people[f"person{i}@example.test"].role == "Salesperson" for i in range(17))


def test_bulk_rejects_tampered_choices_before_creating_any_users(client):
    login_as(client, 3)
    response = bulk(client, {"not-in-file@example.test": {"grant_admin": True}}, dry=False)
    assert response.status_code == 422
    with next(app.dependency_overrides[get_db]()) as db:
        assert len(db.scalars(select(User)).all()) == 3


def test_manager_cannot_reset_or_deactivate_a_team_member_granted_admin(client):
    with next(app.dependency_overrides[get_db]()) as db:
        db.get(User, 2).reports_to_id = 1
        db.commit()
    assert grant(client, 2, grant_admin=True).status_code == 200
    login_as(client, 1)
    assert client.put("/api/users/2", json={"is_active": False}).status_code == 403
    assert client.post("/api/users/2/password-link").status_code == 403


def test_admin_granted_activity_is_hidden_from_the_users_regular_manager(client):
    with next(app.dependency_overrides[get_db]()) as db:
        db.get(User, 2).reports_to_id = 1
        db.add(ActivityLog(actor_id=2, action="Permissions changed", target="Synthetic private Admin action"))
        db.commit()
    assert grant(client, 2, grant_admin=True).status_code == 200
    response = login_as(client, 1).get("/api/activity", params={"q": "Synthetic private Admin action"})
    assert response.status_code == 200 and response.json()["total"] == 0
    response = login_as(client, 3).get("/api/activity", params={"q": "Synthetic private Admin action"})
    assert response.json()["total"] == 1


def test_new_user_can_receive_a_grant_without_changing_their_role(client):
    response = login_as(client, 3).post("/api/users", json={"full_name": "Synthetic New Manager",
        "email": "newmanager@example.test", "role": "Manager", "grant_admin": True})
    assert response.status_code == 201, response.text
    assert response.json()["role"] == "Manager" and response.json()["effective_role"] == "Admin"
