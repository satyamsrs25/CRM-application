"""The Outreach Agent for CRM records: stage emails for leads and opportunities, the campaign template, and the Tasks
column of the Leads list."""
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException

from app import mailer
from app.database import get_db
from app.main import app
from app.models import Account, Contact, Email, Lead, Opportunity, Task
from app.routers import outreach, outreach_records


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv("OPENAI_ENV_FILE", raising=False)
    monkeypatch.setenv("EMAIL_DRAFT_MODE", "sample")  # the stage emails are written without an AI service
    monkeypatch.setattr(mailer, "send", lambda *a, **kw: None)


def db_session():
    return next(app.dependency_overrides[get_db]())


def new_lead(client, **values):
    body = {"source": "Website", "first_name": "Jack", "last_name": "Jones", "company": "Bluebird",
            "email": "jack@bluebird.example", "welcome_email": False, **values}
    response = client.post("/api/leads", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def draft(client, record_id, field="lead_id", **extra):
    return client.post("/api/outreach/record-draft", json={"record_field": field, "record_id": record_id, **extra})


def set_stage(lead_id, stage):
    db = db_session()
    db.get(Lead, lead_id).stage = stage
    db.commit()


def test_a_new_lead_gets_the_agents_cold_email_first(client, monkeypatch):
    lead = new_lead(client)
    calls = []

    async def fake_agent(db, record, option_id, timezone):
        calls.append((record.id, option_id, timezone))
        return {"subject": "Bluebird: AI in your systems", "body": "Hi Jack,\n\nA short note.", "notes": []}

    monkeypatch.setattr(outreach_records, "agent_email", fake_agent)
    response = draft(client, lead["id"], timezone="Asia/Kolkata")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["option_id"] == "cold_email" and data["options"][0]["option_id"] == "cold_email"
    assert len(data["options"]) == 5  # the cold email and the four New stage emails
    assert (data["to"], data["stage"], data["subject"]) == ("jack@bluebird.example", "New", "Bluebird: AI in your systems")
    assert calls == [(lead["id"], "cold_email", "Asia/Kolkata")]


def test_when_the_cold_email_is_not_possible_the_stage_email_is_written_instead(client, monkeypatch):
    lead = new_lead(client)

    async def no_website(*_args):
        raise HTTPException(422, "Add the company website")

    monkeypatch.setattr(outreach_records, "agent_email", no_website)
    data = draft(client, lead["id"]).json()
    assert data["option_id"] == data["options"][1]["option_id"] != "cold_email"
    assert data["subject"] and data["body"]
    assert "add the company website" in data["notes"][0] and data["notes"][0].startswith("No cold email:")


def test_a_nurturing_lead_with_an_earlier_email_is_offered_a_follow_up(client, monkeypatch):
    lead = new_lead(client)
    set_stage(lead["id"], "Nurturing")
    assert draft(client, lead["id"]).json()["options"][0]["option_id"] != "follow_up"  # nothing sent yet
    db = db_session()
    db.add(Email(lead_id=lead["id"], to_address="jack@bluebird.example", subject="Hello", body="First note",
                 status="Sent", sent_at=datetime.now(UTC).replace(tzinfo=None), sent_by_id=2))
    db.commit()
    seen = {}

    async def fake_agent(db, record, option_id, timezone):
        seen["option"] = option_id
        return {"subject": "Re: Hello", "body": "Following up.", "notes": []}

    monkeypatch.setattr(outreach_records, "agent_email", fake_agent)
    data = draft(client, lead["id"]).json()
    assert data["option_id"] == "follow_up" and seen["option"] == "follow_up"


def test_another_stage_email_can_be_picked_and_an_unknown_one_is_refused(client):
    lead = new_lead(client)
    set_stage(lead["id"], "Demo")
    first = draft(client, lead["id"]).json()
    assert "cold_email" not in [o["option_id"] for o in first["options"]]
    other = first["options"][2]["option_id"]
    assert draft(client, lead["id"], option_id=other).json()["option_id"] == other
    assert draft(client, lead["id"], option_id="cold_email").status_code == 422


def test_an_opportunity_email_goes_to_its_primary_contact(client):
    db = db_session()
    account = Account(name="Example customer", owner_id=2)
    db.add(account)
    db.flush()
    contact = Contact(first_name="Mia", last_name="Ray", email="mia@example.com", account_id=account.id, owner_id=2)
    db.add(contact)
    db.flush()
    opportunity = Opportunity(name="Reporting project", account_id=account.id, owner_id=2, stage="Proposal",
                              primary_contact_id=contact.id)
    bare = Opportunity(name="No contact", account_id=account.id, owner_id=2, stage="Discovery")
    db.add_all([opportunity, bare])
    db.commit()
    response = draft(client, opportunity.id, field="opportunity_id")
    assert response.status_code == 200, response.text
    data = response.json()
    assert (data["to"], data["first_name"], data["stage"], data["company"]) == ("mia@example.com", "Mia", "Proposal", "Example customer")
    assert len(data["options"]) == 4
    missing = draft(client, bare.id, field="opportunity_id")
    assert missing.status_code == 422 and "primary contact" in missing.json()["detail"]


def test_a_lead_without_an_email_address_gets_no_draft(client):
    lead = new_lead(client, email=None, phone=None, linkedin_url="https://www.linkedin.com/in/jack-jones")
    response = draft(client, lead["id"])
    assert response.status_code == 422 and "email address" in response.json()["detail"]


def test_the_campaign_template_keeps_the_placeholders(client, monkeypatch):
    async def no_model(_dynamic):
        raise RuntimeError("offline")

    monkeypatch.setattr(outreach, "generate_with_model", no_model)
    response = client.post("/api/outreach/campaign-draft", json={"timezone": "UTC"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert "{company}" in data["subject"] or "{company}" in data["body"]
    assert "{first_name}" in data["body"]


def test_the_leads_list_shows_the_last_task_done_and_the_next_one_due(client):
    lead = new_lead(client)
    db = db_session()
    now = datetime.now(UTC).replace(tzinfo=None)
    db.query(Task).filter(Task.lead_id == lead["id"]).delete()
    db.add_all([
        Task(title="Intro call", lead_id=lead["id"], owner_id=2, status="Done", completed_at=now - timedelta(days=2),
             due_date=now - timedelta(days=3)),
        Task(title="Send deck", lead_id=lead["id"], owner_id=2, status="Open", due_date=now - timedelta(days=1)),
        Task(title="Book demo", lead_id=lead["id"], owner_id=2, status="Open", due_date=now + timedelta(days=4)),
        Email(lead_id=lead["id"], to_address="jack@bluebird.example", subject="Hi", body="x", status="Sent",
              sent_at=now, sent_by_id=2),
    ])
    db.commit()
    page = client.get("/api/leads/page").json()
    row = next(item for item in page["items"] if item["id"] == lead["id"])
    summary = row["task_summary"]
    assert summary["last_done"] == "Intro call"
    assert summary["next"] == "Send deck" and summary["next_overdue"] is True
    assert summary["emails_sent"] == 1
