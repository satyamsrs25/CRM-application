"""Reminders: (1) open leads and opportunities with no update or activity for 3+ days send nothing (no daily summary
on the bell or by email); they are listed in No Activity (3+ Days), and task reminders and overdue tasks still go;
(2) a demo's reminders stop once the demo time has passed (the task shows as overdue, but no bell reminder or email). Users: 1 Priya (Manager), 2 Ravi (Salesperson, set to report to Priya
below), 3 Asha (Admin). All data is made up."""
import inspect
from datetime import datetime, timedelta

import pytest

from app import idle_reminders, mailer, scheduler
from app.database import get_db
from app.main import app
from app.models import Account, Lead, Note, Notification, Opportunity, Task, User
from conftest import login_as

PRIYA, RAVI, ASHA = 1, 2, 3
TEN_AM = datetime.now().replace(hour=10, minute=0, second=0, microsecond=0)
OLD = TEN_AM - timedelta(days=5)


def db():
    return next(app.dependency_overrides[get_db]())


@pytest.fixture
def at_ten(monkeypatch):
    monkeypatch.setattr(idle_reminders, "now", lambda: TEN_AM)
    monkeypatch.setattr(scheduler, "now", lambda: TEN_AM)
    with db() as s:
        s.get(User, RAVI).reports_to_id = PRIYA
        s.commit()


def lead(name, owner=RAVI, stage="New", when=OLD, company="Synthetic Co"):
    with db() as s:
        row = Lead(first_name="Test", last_name=name, company=company, source="Website", stage=stage,
                   owner_id=owner, created_at=when, updated_at=when, assigned_at=when if owner else None)
        s.add(row)
        s.commit()
        return row.id


def opportunity(name, owner=RAVI, stage="Discovery", when=OLD):
    with db() as s:
        account = Account(name=f"{name} Account", owner_id=owner)
        s.add(account)
        s.flush()
        row = Opportunity(name=name, stage=stage, owner_id=owner, account_id=account.id, created_at=when, updated_at=when)
        s.add(row)
        s.commit()
        return row.id


IDLE_TITLE = "No activity for 3+ days"  # the title of the daily summary that is no longer sent


@pytest.fixture
def mails(monkeypatch):
    """Every email as it would go out (none really does)."""
    sent = []
    monkeypatch.setattr(mailer, "send", lambda to, subject, body, **kw: sent.append((tuple(to), subject)))
    with db() as s:  # everyone wants every kind of email, so a reminder email would show here
        for user in s.query(User):
            user.email_stage_updates = user.email_assignments = user.email_reminders = True
        s.commit()
    return sent


def test_records_idle_for_three_days_send_no_reminder_or_email_but_stay_listed(client, at_ten, mails):
    idle = lead("Idle")
    deal = opportunity("Synthetic Deal")
    with db() as s:  # a summary sent before the change stays (history is not deleted)
        s.add(Notification(user_id=RAVI, title=IDLE_TITLE, message="Synthetic earlier summary", kind="update",
                           created_at=TEN_AM - timedelta(days=1)))
        s.commit()
        for _ in range(2):  # the background checks, twice (as on two rounds of a day)
            result = scheduler.run_checks(s)
            assert result == {"reminders": 0, "overdue": 0}
        assert [n.message for n in s.query(Notification).filter_by(title=IDLE_TITLE)] == ["Synthetic earlier summary"]
    assert mails == []
    # no other way to send it: the generator is gone and nothing else refers to it
    assert not hasattr(idle_reminders, "send_idle_reminders")
    assert "idle" not in inspect.getsource(scheduler).split('"""', 2)[2].lower()
    # the No Activity (3+ Days) list views still show them
    login_as(client, ASHA)
    assert [r["id"] for r in client.get("/api/leads/page", params={"view": "idle"}).json()["items"]] == [idle]
    assert {o["id"]: o["idle"] for o in client.get("/api/opportunities").json()}[deal] is True


def test_task_reminders_still_email_overdue_tasks_go_on_the_bell_only_and_idle_records_send_nothing(client, at_ten, mails):
    quiet = lead("Quiet")
    with db() as s:
        s.add(Task(title="Synthetic follow-up", due_date=TEN_AM + timedelta(hours=2), reminder_at=TEN_AM - timedelta(minutes=5),
                   reminder_sent=False, owner_id=RAVI, lead_id=quiet, created_at=OLD, updated_at=OLD))
        s.add(Task(title="Synthetic overdue call", due_date=TEN_AM - timedelta(days=2), owner_id=RAVI, created_at=OLD,
                   updated_at=OLD))
        s.commit()
        assert scheduler.run_checks(s) == {"reminders": 1, "overdue": 1}
        titles = [n.title for n in s.query(Notification).filter_by(user_id=RAVI)]
    assert "Task reminder" in titles and "Task overdue" in titles and IDLE_TITLE not in titles
    subjects = [subject for to, subject in mails if to == ("ravi@crm.test",)]
    # only the reminder is emailed: overdue tasks are on the bell only (no automatic overdue emails)
    assert len(subjects) == 1 and "reminder" in subjects[0].lower() and "overdue" not in subjects[0].lower()


def test_activity_of_any_kind_ends_idleness_in_the_list_view(client, at_ten):
    ids = {name: lead(name) for name in ("Task", "Done", "Edited", "Still")}
    with db() as s:
        s.add(Task(title="Call", due_date=TEN_AM, owner_id=RAVI, lead_id=ids["Task"], created_at=TEN_AM - timedelta(hours=2),
                   updated_at=TEN_AM - timedelta(hours=2)))
        s.add(Task(title="Old call", due_date=OLD, owner_id=RAVI, lead_id=ids["Done"], status="Done", created_at=OLD,
                   updated_at=OLD, completed_at=TEN_AM - timedelta(hours=1)))
        s.get(Lead, ids["Edited"]).updated_at = TEN_AM - timedelta(hours=3)
        s.commit()
    listed = [r["id"] for r in login_as(client, ASHA).get("/api/leads/page", params={"view": "idle"}).json()["items"]]
    assert listed == [ids["Still"]]


def test_a_past_demo_shows_overdue_but_sends_no_more_reminders(client, at_ten):
    demo = lead("Demo", stage="Demo")
    with db() as s:
        past = Task(title="Conduct demo", due_date=TEN_AM - timedelta(days=2), reminder_at=TEN_AM - timedelta(days=2, hours=1),
                    reminder_sent=False, owner_id=RAVI, lead_id=demo, is_auto=True, priority="High")
        prep = Task(title="Prepare for demo", due_date=TEN_AM - timedelta(days=3), owner_id=RAVI, lead_id=demo, is_auto=True)
        follow = Task(title="Follow-up call", due_date=TEN_AM - timedelta(days=2), owner_id=RAVI, lead_id=demo)
        s.add_all([past, prep, follow])
        s.commit()
        # an earlier reminder for the demo, from before it happened
        s.add(Notification(user_id=RAVI, title="Task reminder", message="Conduct demo is due", kind="reminder",
                           task_id=past.id, created_at=TEN_AM - timedelta(days=2, hours=1)))
        s.commit()
        result = scheduler.run_checks(s)
        assert result["reminders"] == 1 and result["overdue"] == 1  # only the ordinary follow-up is chased
        overdue = [n.message for n in s.query(Notification).filter_by(user_id=RAVI, title="Task overdue")]
        assert len(overdue) == 1 and overdue[0].startswith("Follow-up call")
        assert s.get(Task, past.id).reminder_sent is True  # never sent late
        assert s.query(Notification).filter_by(user_id=RAVI, title="Task reminder").count() == 1
        past_id = past.id
    bell = login_as(client, RAVI).get("/api/notifications").json()
    assert all(n.get("task_id") != past_id for n in bell)  # the demo's reminder left the bell
    tasks = client.get("/api/tasks").json()
    assert any(t["title"] == "Conduct demo" and t["status"] == "Open" for t in tasks)  # still shows (overdue) in Tasks


def test_an_upcoming_demo_is_still_reminded(client, at_ten):
    demo = lead("Soon", stage="Demo")
    with db() as s:
        s.add(Task(title="Conduct demo", due_date=TEN_AM + timedelta(minutes=30), reminder_at=TEN_AM - timedelta(minutes=30),
                   owner_id=RAVI, lead_id=demo, is_auto=True))
        s.commit()
        assert scheduler.run_checks(s)["reminders"] == 1
