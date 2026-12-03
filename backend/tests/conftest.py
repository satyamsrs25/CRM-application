"""Every test gets a fresh in-memory database with 3 users, so real data is never touched:
  1 Priya (Manager), 2 Ravi (Salesperson, the client logs in as Ravi by default), 3 Asha (Admin).
Use login_as(client, user_id) to act as someone else.
(Full PostgreSQL behaviour is checked by running the API against database/schema.sql.)"""
import itertools
import os
import sys

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["MAIL_ASYNC"] = "false"  # send notification emails before the request returns, so tests can check them
os.environ.setdefault("ALLOWED_EMAIL_DOMAINS", "")  # tests use example addresses; the SRS-only rule has its own test
os.environ["FORGOT_PASSWORD_MIN_SECONDS"] = "0"  # no waiting, whatever the container sets; the delay has its own test

from app import sessions  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import User  # noqa: E402
from app.routers.auth import hash_password  # noqa: E402


# The New Lead form (POST /api/leads) needs a valid Phone (Manimohan issue 35). Tests about other things don't send one,
# so a request that doesn't mention "phone" at all gets this valid number. Tests of the phone rule send "phone"
# themselves (None or "" for a missing one), or use client.request("POST", ...) to send no phone key at all.
# Each such lead gets its own number (TEST_LEAD_PHONE, then +91 97000 00001...): the same number on two leads is asked
# about (app/phone_matches.py), which tests of the phone-duplicate rule check themselves.
TEST_LEAD_PHONE = "+91 97000 00000"
_test_phones = itertools.count()


def test_lead_phone() -> str:
    return f"+91 97{next(_test_phones) % 10 ** 8:08d}"


def alpha(n) -> str:
    """A number as letters, for made-up names (a person's name can't contain digits): 1 -> 'B', 27 -> 'CH'."""
    return "".join(chr(65 + int(d)) for d in str(n))


class CrmTestClient(TestClient):
    def post(self, url, *args, **kwargs):
        body = kwargs.get("json")
        if str(url).split("?")[0].rstrip("/") == "/api/leads" and isinstance(body, dict) and "phone" not in body:
            kwargs["json"] = {**body, "phone": test_lead_phone()}
        return super().post(url, *args, **kwargs)


def session_token(user_id: int) -> str:
    """A login token for this user with its server-side session, as POST /api/auth/login makes (app/sessions.py)."""
    gen = app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        token = sessions.start(db, user_id)
        db.commit()
    finally:
        gen.close()
    return token


def login_as(client, user_id: int):
    """The next requests are made as this user (same as logging in: a new session)."""
    client.headers["Authorization"] = f"Bearer {session_token(user_id)}"
    return client


def finish_stage_tasks(client, opportunity_id: int) -> None:
    """Ticks the open tasks of the deal's current stage as Done, as a salesperson does before moving it on: an
    opportunity moves forward only when they are done (test_stage_tasks_before_progress.py has that rule's own tests).
    For tests about other rules that move a deal forward. The close-date reminder is not stage work and stays open."""
    for task in client.get(f"/api/opportunities/{opportunity_id}").json()["tasks"]:
        if task["status"] == "Open" and not task["is_date_reminder"]:
            res = client.put(f"/api/tasks/{task['id']}/complete")
            assert res.status_code == 200, res.text


@pytest.fixture
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    with Session() as db:
        db.add_all([
            User(full_name="Priya Sharma", email="priya@crm.test", role="Manager", password_hash=hash_password("Password@123")),
            User(full_name="Ravi Kumar", email="ravi@crm.test", role="Salesperson", password_hash=hash_password("Password@123")),
            User(full_name="Asha Rao", email="asha@crm.test", role="Admin", password_hash=hash_password("Password@123")),
        ])
        db.commit()

    def override():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override
    yield login_as(CrmTestClient(app), 2)  # no "with": skips startup, so the real database is never opened
    app.dependency_overrides.clear()
