"""Tasks > Overdue Tasks: the list view filters the tasks GET /api/tasks returns by their is_overdue flag
(frontend/src/listHelpers.js taskViews / isOverdueTask). These check what the view relies on: the app's one overdue rule
(Open and due before the start of today, server time; app/serializers.py task_out, the same as Home's count and the daily
overdue emails), every task this user may see and no other, and the flag following Done and rescheduling. "Today" is
fixed by the test, nothing waits. Users: 1 Priya (Manager), 2 Ravi (Salesperson), 3 Asha (Admin). All data made up."""
from datetime import datetime, timedelta

import pytest

from app import serializers
from app.models import Task
from app.routers import tasks as tasks_router
from conftest import login_as
from test_unassigned_pool import add_user

PRIYA, RAVI, ASHA = 1, 2, 3
TODAY = datetime(2026, 12, 2)  # the start of "today" for these tests


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    for module in (serializers, tasks_router):
        monkeypatch.setattr(module, "start_of_today", lambda: TODAY)


def add_task(client, title, due, owner=RAVI, priority="Normal"):
    res = login_as(client, ASHA).post("/api/tasks", json={"title": title, "due_date": due.isoformat(), "owner_id": owner,
                                                          "priority": priority})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def listed(client, user, **params):
    res = login_as(client, user).get("/api/tasks", params=params)
    assert res.status_code == 200, res.text
    return {t["title"]: t for t in res.json()}


def overdue_titles(client, user):
    return sorted(title for title, t in listed(client, user).items() if t["is_overdue"])


def db_session():
    from app.database import get_db
    from app.main import app
    return next(app.dependency_overrides[get_db]())


def test_the_overdue_rule_by_day_and_status(client):
    add_task(client, "Two days late", TODAY - timedelta(days=2) + timedelta(hours=10))
    add_task(client, "Last minute of yesterday", TODAY - timedelta(minutes=1))
    add_task(client, "Midnight today", TODAY)
    add_task(client, "Earlier today", TODAY + timedelta(hours=9))  # its time has passed by the afternoon: still today
    add_task(client, "Tomorrow", TODAY + timedelta(days=1, hours=10))
    done = add_task(client, "Done though late", TODAY - timedelta(days=3))
    closed = add_task(client, "Auto-closed though late", TODAY - timedelta(days=3))
    assert login_as(client, RAVI).put(f"/api/tasks/{done}/complete").status_code == 200
    s = db_session()
    s.get(Task, closed).status = "Auto-closed"  # what moving the record on does to its open tasks
    s.commit()
    tasks = listed(client, RAVI)
    assert overdue_titles(client, RAVI) == ["Last minute of yesterday", "Two days late"]
    assert {tasks[t]["status"] for t in ("Done though late", "Auto-closed though late")} == {"Done", "Auto-closed"}
    # the API's own overdue filter (Home's) agrees with the flag the view uses
    assert sorted(listed(client, RAVI, due="overdue")) == ["Last minute of yesterday", "Two days late"]


def test_every_task_has_a_due_date(client):
    res = login_as(client, ASHA).post("/api/tasks", json={"title": "No date", "owner_id": RAVI})
    assert res.status_code == 422
    task = add_task(client, "Dated", TODAY - timedelta(days=1))
    res = login_as(client, ASHA).put(f"/api/tasks/{task}", json={"due_date": None})
    assert res.status_code == 400 and "can't be empty" in res.json()["detail"]


def test_each_role_sees_its_own_overdue_tasks_and_no_more(client):
    sam = add_user("Sam Roy", "sam@crm.test", "Salesperson")
    late = TODAY - timedelta(days=1)
    add_task(client, "Ravi late", late, RAVI)
    add_task(client, "Sam late", late, sam)
    add_task(client, "Priya late", late, PRIYA)
    add_task(client, "Asha late", late, ASHA)
    assert overdue_titles(client, RAVI) == ["Ravi late"]  # a Salesperson: their own tasks only
    assert overdue_titles(client, sam) == ["Sam late"]
    everyone = ["Asha late", "Priya late", "Ravi late", "Sam late"]
    assert overdue_titles(client, PRIYA) == everyone  # a Manager sees the team's records
    assert overdue_titles(client, ASHA) == everyone
    # team access lets a Salesperson see (not change) the team's tasks, as for every other list
    assert login_as(client, PRIYA).put(f"/api/users/{RAVI}/team-access", json={"team_access": True}).status_code == 200
    assert overdue_titles(client, RAVI) == everyone


def test_the_whole_permitted_list_comes_back_for_counts_and_pages(client):
    for n in range(60):
        add_task(client, f"Late {n:02d}", TODAY - timedelta(days=1 + n % 5), priority=("High", "Normal", "Low")[n % 3])
    for n in range(7):
        add_task(client, f"Upcoming {n}", TODAY + timedelta(days=2 + n))
    tasks = listed(client, RAVI)
    assert len(tasks) == 67 and len(overdue_titles(client, RAVI)) == 60  # no server-side page: the view counts them all
    assert sum(1 for t in tasks.values() if t["is_overdue"] and t["priority"] == "High") == 20


def test_done_and_rescheduled_tasks_leave_the_overdue_view(client):
    first = add_task(client, "Reschedule me", TODAY - timedelta(days=2))
    second = add_task(client, "Finish me", TODAY - timedelta(days=2))
    third = add_task(client, "Tick me", TODAY - timedelta(days=2))
    fourth = add_task(client, "Move to today", TODAY - timedelta(days=2))
    assert len(overdue_titles(client, RAVI)) == 4
    assert login_as(client, RAVI).put(f"/api/tasks/{first}", json={"due_date": (TODAY + timedelta(days=3)).isoformat()}).json()["is_overdue"] is False
    assert login_as(client, RAVI).put(f"/api/tasks/{second}/complete").json()["is_overdue"] is False
    bulk = login_as(client, RAVI).post("/api/tasks/bulk", json={"ids": [third], "action": "complete"}).json()
    assert bulk["done"] and not bulk["skipped"]
    assert login_as(client, RAVI).put(f"/api/tasks/{fourth}", json={"due_date": (TODAY + timedelta(hours=8)).isoformat()}).json()["is_overdue"] is False
    assert overdue_titles(client, RAVI) == []
