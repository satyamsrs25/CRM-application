"""The Activity Log (app/audit.py, GET /api/activity): what is recorded, who may read it, and how it is shown.
Users from conftest: 1 Priya (Manager), 2 Ravi (Salesperson), 3 Asha (Admin). All data is made up; mail is replaced."""
import re
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app import audit, mailer
from app.database import get_db
from app.main import app
from app.models import ActivityLog, Lead, User
from app.routers import leads as leads_router
from conftest import finish_stage_tasks, login_as

PRIYA, RAVI, ASHA = 1, 2, 3
TASK = {"title": "Synthetic follow-up task", "due_date": "2030-01-15T10:00:00"}
NOTE = "Synthetic stage note"


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "send", lambda *args, **kwargs: sent.append(args))
    return sent


def db():
    return next(app.dependency_overrides[get_db]())


def new_lead(client, last="Stage", **extra):
    res = client.post("/api/leads", json={"first_name": "Test", "last_name": last, "source": "Website",
                                          "company": f"{last} Synthetic Co", **extra})
    assert res.status_code == 201, res.text
    return res.json()


def activity(client, user=ASHA, **params):
    res = login_as(client, user).get("/api/activity", params=params)
    assert res.status_code == 200, res.text
    return res.json()


def actions(client, user=ASHA, **params):
    return [r["action"] for r in activity(client, user, page_size=100, **params)["rows"]]


def set_permission(client, role, permission, allowed):
    res = login_as(client, ASHA).put("/api/permissions", json={"role": role, "permission": permission, "allowed": allowed})
    assert res.status_code == 200, res.text


def join_team(member_id, manager_id=PRIYA):
    with db() as session:
        session.get(User, member_id).reports_to_id = manager_id
        session.commit()


# ---------- the reported problem: a new lead, with who and when ----------

def test_a_new_lead_is_in_the_log_with_who_when_and_a_link(client):
    before = datetime.now().replace(microsecond=0)
    lead = new_lead(client, last="Fernandes", email="maya@fernandes-synthetic.example")
    page = activity(client, q="Test Fernandes")
    assert page["total"] == 1
    row = page["rows"][0]
    assert (row["action"], row["by"], row["category"], row["link"]) == (
        "Lead created", "Ravi Kumar", "leads", f"/leads/{lead['id']}")
    assert "Owner: Ravi Kumar" in row["details"] and "Source: Website" in row["details"]
    assert "maya@" not in row["details"]  # no customer contact details
    # one moment, unambiguous: whole seconds with the server's UTC offset; stored like other timestamps (server time)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d", row["at"])
    stored = db().get(ActivityLog, row["id"]).created_at
    assert before <= stored <= datetime.now() and row["at"].startswith(stored.isoformat())
    assert page["timezone"] == {"label": "UTC", "name": "UTC"}


def test_dates_are_shown_and_filtered_in_the_viewers_time_zone(client, monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    with db() as session:
        for minute, label in ((29, "before"), (31, "after")):
            session.add(ActivityLog(actor_id=RAVI, action="Note added", target=f"Boundary {label}",
                                    created_at=datetime(2026, 12, 2, 13, minute, 7)))
        session.commit()
    # 13:29 and 13:31 in New York (UTC-5) are 23:59 on 2 Dec and 00:01 on 3 Dec in India (UTC+5:30)
    page = activity(client, q="Boundary", date_from="2026-12-03", date_to="2026-12-03", timezone="Asia/Kolkata")
    assert [r["target"] for r in page["rows"]] == ["Boundary after"]
    assert page["rows"][0]["at"] == "2026-12-02T13:31:07-05:00"
    assert page["timezone"] == {"label": "Asia/Kolkata", "name": "Asia/Kolkata"}
    # Chrome reports India as "Asia/Calcutta" (and Nepal, Ukraine... by their old names): read like Asia/Kolkata
    chrome = activity(client, q="Boundary", date_from="2026-12-03", date_to="2026-12-03", timezone="Asia/Calcutta")
    assert [r["target"] for r in chrome["rows"]] == ["Boundary after"]
    assert chrome["timezone"] == {"label": "Asia/Calcutta", "name": "Asia/Calcutta"}
    assert [r["target"] for r in activity(client, q="Boundary", date_to="2026-12-02", timezone="Asia/Kolkata")["rows"]] == ["Boundary before"]
    for zone in ("America/New_York", "America/Los_Angeles", "Europe/London"):
        local = activity(client, q="Boundary", date_from="2026-12-02", date_to="2026-12-02", timezone=zone)
        assert local["total"] == 2
        assert local["counts"]["tasks"] == 2
        assert local["timezone"]["name"] == zone
        assert activity(client, q="Boundary", date_from="2026-12-03", timezone=zone)["total"] == 0
    for bad in ("Not/A_Zone", "America", "", "../../etc/passwd"):  # a folder name used to fail with a server error
        assert login_as(client, ASHA).get("/api/activity", params={"timezone": bad}).status_code == 422, bad
    assert login_as(client, ASHA).get("/api/activity", params={"date_from": "02/12/2026"}).status_code == 422


@pytest.mark.parametrize("zone,day,hours", [
    ("America/New_York", "2026-03-08", 23),
    ("America/New_York", "2026-11-01", 25),
    ("Europe/London", "2026-03-29", 23),
    ("Europe/London", "2026-10-25", 25),
    ("Asia/Kolkata", "2026-03-08", 24),
])
def test_local_date_filters_include_whole_days_across_daylight_saving(client, monkeypatch, zone, day, hours):
    monkeypatch.setenv("TZ", "UTC")
    local_zone, _ = audit.display_zone(zone)
    date = datetime.strptime(day, "%Y-%m-%d").date()
    start, end = audit.day_range(date, date, local_zone)
    assert (end - start).total_seconds() == hours * 3600
    with db() as session:
        for stamp, label in [(start - timedelta(seconds=1), "Before"), (start, "First"),
                             (end - timedelta(seconds=1), "Last"), (end, "After")]:
            session.add(ActivityLog(actor_id=RAVI, action="Note added", target=label, created_at=stamp))
        session.commit()
    result = activity(client, date_from=day, date_to=day, timezone=zone)
    assert [row["target"] for row in result["rows"]] == ["Last", "First"]
    assert result["total"] == result["all"] == 2


# ---------- Admin and Managers only ----------

def test_salespeople_are_refused_even_with_team_visibility_or_user_management(client):
    assert client.get("/api/activity").status_code == 403  # Ravi
    for permission in ("view_team_records", "manage_team", "manage_users"):
        set_permission(client, "Salesperson", permission, True)
    login_as(client, RAVI)
    assert {"view_team_records", "manage_team", "manage_users"} <= set(client.get("/api/auth/me").json()["permissions"])
    for path in ("/api/activity", "/api/activity?category=leads", "/api/activity-log"):
        assert client.get(path).status_code == 403, path


def test_managers_see_their_own_and_their_teams_activity_only(client):
    join_team(RAVI)
    team_lead = new_lead(client, last="Teamwork")  # Ravi, in Priya's team
    new_lead(login_as(client, PRIYA), last="Managerwork")
    new_lead(login_as(client, ASHA), last="Adminwork", owner_id=RAVI)  # the Admin's own action
    res = login_as(client, ASHA).post("/api/users", json={"full_name": "Sam Outside", "email": "sam@crm.test",
                                                          "role": "Salesperson", "password": "Password@123"})
    outsider = res.json()["id"]
    new_lead(login_as(client, outsider), last="Outsidework")  # not in Priya's team
    with db() as session:
        session.add(ActivityLog(actor_id=None, action="Deleted leads removed for good", target="1 lead(s)"))
        session.commit()
    page = activity(client, PRIYA, page_size=100)
    assert page["scope"] == "team"
    assert {r["by"] for r in page["rows"]} == {"Ravi Kumar", "Priya Sharma"}  # no Admin, outsider or System lines
    assert {p["name"] for p in page["people"]} == {"Ravi Kumar", "Priya Sharma"}
    assert page["total"] == page["all"] == sum(page["counts"].values()) == len(page["rows"])
    assert activity(client, PRIYA, actor_id=outsider)["total"] == 0  # the filters can't reach outside the scope
    assert activity(client, PRIYA, actor_id=0)["total"] == 0
    assert activity(client, PRIYA, q="Adminwork")["total"] == 0
    # links follow record visibility: without "View team records" the team's leads are listed but not linked
    set_permission(client, "Manager", "view_team_records", False)
    rows = {r["target"]: r for r in activity(client, PRIYA, page_size=100)["rows"]}
    assert rows["Test Teamwork"]["link"] is None and rows["Test Managerwork"]["link"] is not None
    # the Admin sees everyone's lines, System included
    everyone = activity(client, ASHA, page_size=100)
    assert {"Sam Outside", "Asha Rao", "System"} <= {r["by"] for r in everyone["rows"]}
    assert {"id": 0, "name": "System"} in everyone["people"]
    assert activity(client, ASHA, actor_id=0)["rows"][0]["by"] == "System"
    # without either team permission a Manager has no Activity Log
    set_permission(client, "Manager", "manage_team", False)
    assert login_as(client, PRIYA).get("/api/activity").status_code == 403
    assert team_lead["id"]


def finished_campaign(name, maker):
    """A campaign made by `maker` that has just finished sending: the sender's real completion step writes the System
    line (app/campaigns.py _finish)."""
    from app import campaigns as engine
    from app.models import Campaign
    with db() as session:
        campaign = Campaign(name=name, subject="Hello", body="Hi there", send_at=datetime(2026, 12, 1, 10),
                            status="Sending", created_by_id=maker)
        session.add(campaign)
        session.flush()
        engine._finish(session, campaign)
        session.commit()
        return campaign.id


def test_managers_see_their_teams_campaign_completions_but_no_other_system_lines(client, outbox):
    join_team(RAVI)
    outsider = login_as(client, ASHA).post("/api/users", json={"full_name": "Sam Outside", "email": "sam@crm.test",
                                                               "role": "Salesperson", "password": "Password@123"}).json()["id"]
    team = finished_campaign("Team spring offer", RAVI)
    own = finished_campaign("Manager summer offer", PRIYA)
    finished_campaign("Outside autumn offer", outsider)
    finished_campaign("Admin winter offer", ASHA)
    with db() as session:
        session.add_all([
            # other automatic lines, also one about the team's own campaign: never shown to a Manager
            ActivityLog(actor_id=None, action="Campaign paused automatically", target="Team spring offer",
                        record_type="campaign", record_id=team),
            ActivityLog(actor_id=None, action="Deleted leads removed for good", target="1 lead(s)"),
            ActivityLog(actor_id=None, action="Lead unsubscribed", target="Test Person"),
            # a completion saved before this version, under the campaign's maker: still shown as it was
            ActivityLog(actor_id=RAVI, action="Campaign completed", target="Older team offer")])
        session.commit()
    assert db().scalar(select(ActivityLog.actor_id).where(ActivityLog.target == "Team spring offer",
                                                          ActivityLog.action == "Campaign completed")) is None  # System

    page = activity(client, PRIYA, page_size=100)
    system = {r["target"]: r for r in page["rows"] if r["by"] == "System"}
    assert set(system) == {"Team spring offer", "Manager summer offer"}
    assert {r["action"] for r in system.values()} == {"Campaign completed"}
    assert system["Team spring offer"]["link"] == f"/campaigns/{team}"
    assert system["Manager summer offer"]["link"] == f"/campaigns/{own}"
    assert "Older team offer" in {r["target"] for r in page["rows"]}
    assert page["total"] == page["all"] == sum(page["counts"].values()) == len(page["rows"])
    assert page["counts"]["campaigns"] == 3
    assert {"id": 0, "name": "System"} in page["people"]
    # the filters and the search reach the same lines and no others
    assert sorted(r["target"] for r in activity(client, PRIYA, actor_id=0)["rows"]) == ["Manager summer offer", "Team spring offer"]
    assert activity(client, PRIYA, q="system")["total"] == 2
    assert activity(client, PRIYA, action="Campaign completed")["total"] == 3
    assert activity(client, PRIYA, category="campaigns")["total"] == 3
    for hidden in ("Outside autumn", "Admin winter", "Test Person", "1 lead(s)"):
        assert activity(client, PRIYA, q=hidden)["total"] == 0, hidden
    assert not {"Campaign paused automatically", "Lead unsubscribed", "Deleted leads removed for good"} & set(page["actions"])
    # without View team records the team's completion is still listed, linked only where the campaign opens (her own)
    set_permission(client, "Manager", "view_team_records", False)
    links = {r["target"]: r["link"] for r in activity(client, PRIYA, actor_id=0)["rows"]}
    assert links == {"Team spring offer": None, "Manager summer offer": f"/campaigns/{own}"}

    # the Admin sees every completion, linked, and every System line
    admin = activity(client, ASHA, actor_id=0, page_size=100)["rows"]
    assert {"Team spring offer", "Manager summer offer", "Outside autumn offer", "Admin winter offer", "1 lead(s)",
            "Test Person"} <= {r["target"] for r in admin}
    assert all(r["link"] for r in admin if r["action"] == "Campaign completed")
    # Salespeople are still refused, also the maker of a completed campaign
    for salesperson in (RAVI, outsider):
        assert login_as(client, salesperson).get("/api/activity", params={"actor_id": 0}).status_code == 403


# ---------- counts, filters and pages over every permitted line ----------

def test_counts_and_pages_cover_every_line_newest_first(client):
    start = datetime(2026, 11, 1, 10, 0)
    with db() as session:
        session.add_all([ActivityLog(actor_id=RAVI, action="Task created" if i % 3 == 0 else "Lead created",
                                     target=f"Bulkrow {i:03d}", created_at=start + timedelta(minutes=i)) for i in range(130)])
        session.commit()
    page = activity(client, q="Bulkrow", page_size=50, page=3)
    assert (page["total"], page["pages"], page["page"], len(page["rows"])) == (130, 3, 3, 30)
    assert page["counts"]["tasks"] == 44 and page["counts"]["leads"] == 86 and page["all"] == 130
    first = activity(client, q="Bulkrow", page_size=50)["rows"]
    assert [r["target"] for r in first[:3]] == ["Bulkrow 129", "Bulkrow 128", "Bulkrow 127"]
    leads_only = activity(client, q="Bulkrow", category="leads", page_size=100)
    assert leads_only["total"] == 86 and {r["category"] for r in leads_only["rows"]} == {"leads"}
    assert leads_only["counts"]["tasks"] == 44  # the tabs keep their counts under the other filters
    assert activity(client, q="Bulkrow", action="Task created")["total"] == 44
    assert login_as(client, ASHA).get("/api/activity", params={"category": "nope"}).status_code == 422


def test_categories_are_the_same_in_python_and_in_sql(client):
    names = ["Lead created", "Leads uploaded", "Lead reassigned", "Leads assigned", "Lead transfer requested",
             "Lead requested from the Unassigned Pool", "Campaign cancelled", "Lead email marked invalid",
             "Lead unsubscribed", "Opportunity won", "Files attached", "Attachment deleted", "Task completed",
             "Tasks reassigned", "Note added", "Contact created", "Account created", "User added",
             "Password reset link sent", "AI Assistant: Move lead stage", "Analytics report sent",
             "Deleted leads removed for good", "Records transferred", "Demo cancelled", "Email sent",
             "Opportunities downloaded"]
    with db() as session:
        session.add_all([ActivityLog(actor_id=ASHA, action=name, target="Category check") for name in names])
        session.commit()
        got = dict(session.execute(select(ActivityLog.action, audit.category_sql(ActivityLog.action))
                                   .where(ActivityLog.target == "Category check")).all())
    assert got == {name: audit.category_of(name) for name in names}
    assert [audit.category_of(n) for n in ("Lead created", "Leads uploaded", "Lead reassigned", "Campaign cancelled",
                                            "Task completed", "User added", "Analytics report sent")] == [
        "leads", "data", "transfers", "campaigns", "tasks", "access", "records"]


# ---------- integrity: one line per action, nothing for a failed one ----------

def test_a_failed_action_leaves_no_line(client, monkeypatch):
    lead = new_lead(client, last="Rollback")
    assert client.put(f"/api/leads/{lead['id']}/stage", json={"task": TASK, "stage": "Nurturing", "note": NOTE}).status_code == 200

    def broken(*args, **kwargs):
        raise RuntimeError("synthetic failure after the audit line was added")

    monkeypatch.setattr(leads_router, "stage_notice", broken)
    with pytest.raises(RuntimeError):
        client.post(f"/api/leads/{lead['id']}/lost", json={"lost_reason": "Price", "lost_notes": NOTE})
    assert "Lead marked Lost" not in actions(client, q="Test Rollback")
    assert db().get(Lead, lead["id"]).stage == "Nurturing"
    # refused before anything changes: no line either
    before = activity(client)["all"]
    assert login_as(client, RAVI).post("/api/leads", json={"first_name": "", "source": "Website", "company": "X"}).status_code == 422
    assert activity(client)["all"] == before


def test_the_lead_to_deal_lifecycle_is_recorded_once_per_action(client, outbox):
    lead = new_lead(client, last="Lifecycle", email="life@lifecycle-synthetic.example")
    lid = lead["id"]
    assert client.put(f"/api/leads/{lid}", json={"title": "Head of Operations"}).status_code == 200
    assert client.post("/api/notes", json={"lead_id": lid, "body": "Synthetic confidential call notes"}).status_code == 201
    task = client.post("/api/tasks", json={"title": "Synthetic call back", "due_date": "2030-02-01T10:00:00",
                                           "lead_id": lid}).json()
    assert client.put(f"/api/tasks/{task['id']}", json={"priority": "High"}).status_code == 200
    assert client.put(f"/api/tasks/{task['id']}/complete").status_code == 200
    assert client.put(f"/api/leads/{lid}/stage", json={"task": TASK, "stage": "Nurturing", "note": NOTE}).status_code == 200
    res = client.post(f"/api/leads/{lid}/convert", json={"note": NOTE, "task": TASK, "completed_stages": ["Demo"]})
    assert res.status_code == 200, res.text
    opp_id = res.json()["opportunity"]["id"]
    finish_stage_tasks(client, opp_id)
    res = client.put(f"/api/opportunities/{opp_id}/stage", json={"task": TASK, "stage": "Discovery", "note": NOTE,
                                                                  "discovery_needs": "Synthetic needs"})
    assert res.status_code == 200, res.text
    finish_stage_tasks(client, opp_id)
    res = client.post(f"/api/opportunities/{opp_id}/won", json={"note": NOTE, "task": TASK, "final_value": 1000,
                                                                "completed_stages": ["Proposal"]})
    assert res.status_code == 200, res.text
    rows = activity(client, actor_id=RAVI, page_size=100)["rows"]
    got = [r["action"] for r in rows]
    for action in ("Lead created", "Lead updated", "Note added", "Task created", "Task updated", "Lead stage changed",
                   "Lead converted", "Opportunity stage changed", "Opportunity won"):
        assert got.count(action) == 1, (action, got)
    assert "Opportunity created" not in got  # the conversion line names the new deal: no second line for it
    assert got.index("Opportunity won") < got.index("Lead converted") < got.index("Lead created")  # newest first
    by_action = {r["action"]: r for r in rows}
    assert by_action["Lead updated"]["details"] == "Changed: title"
    assert by_action["Lead stage changed"]["details"].startswith("New → Nurturing")
    assert "Account: Lifecycle Synthetic Co (new)" in by_action["Lead converted"]["details"]
    assert "Proposal → Won" in by_action["Opportunity won"]["details"]
    text = " ".join(f"{r['target']} {r['details'] or ''}" for r in rows)
    assert "confidential" not in text and "life@" not in text  # no note text or customer email


def test_bulk_results_are_summarised_with_what_was_skipped(client):
    mine = [new_lead(client, last=f"Bulky{letter}") for letter in "ab"]
    theirs = new_lead(login_as(client, ASHA), last="Bulkyother", owner_id=PRIYA)
    res = login_as(client, RAVI).post("/api/leads/bulk-delete", json={"lead_ids": [m["id"] for m in mine] + [theirs["id"]]})
    assert res.json()["deleted"] == 2 and len(res.json()["skipped"]) == 1
    rows = activity(client, action="Leads deleted")["rows"]
    assert len(rows) == 1 and rows[0]["target"] == "2 of 3 leads" and "1 skipped" in rows[0]["details"]
    assert actions(client, action="Lead deleted").count("Lead deleted") == 2
    # the deleted leads' earlier lines stay, without a link to a record that no longer exists
    created = [r for r in activity(client, q="Test Bulkya")["rows"] if r["target"] == "Test Bulkya"]
    assert [r["action"] for r in created] == ["Lead deleted", "Lead created"] and created[1]["link"] is None


def converted(client, last):
    lead = new_lead(client, last=last)
    res = client.post(f"/api/leads/{lead['id']}/convert", json={"note": NOTE, "task": TASK,
                                                                "completed_stages": ["Nurturing", "Demo"]})
    assert res.status_code == 200, res.text
    return res.json()["opportunity"]


def test_accounts_contacts_emails_tasks_campaigns_bulk_lost_and_system_lines(client, outbox, monkeypatch):
    from app import scheduler
    from app.models import DeletedLead
    monkeypatch.setenv("CAMPAIGN_CHECK_DOMAINS", "false")
    account = client.post("/api/accounts", json={"name": "Coverage Synthetic Ltd", "industry": "Logistics"})
    assert account.status_code == 201, account.text
    contact = client.post("/api/contacts", json={"first_name": "Cora", "last_name": "Coverage", "account_id": account.json()["id"],
                                                 "email": "cora@coverage-synthetic.example"})
    assert contact.status_code == 201, contact.text
    lead = new_lead(client, last="Mailing", email="mail@mailing-synthetic.example")
    sent = client.post("/api/emails", data={"to": "mail@mailing-synthetic.example", "subject": "Synthetic subject",
                                            "body": "Synthetic secret body", "lead_id": str(lead["id"])})
    assert sent.status_code == 201, sent.text
    task = client.post("/api/tasks", json={"title": "Synthetic handover", "due_date": "2030-02-01T10:00:00"}).json()
    assert login_as(client, PRIYA).put(f"/api/tasks/{task['id']}", json={"owner_id": PRIYA}).status_code == 200
    # bulk Lost: two of Ravi's deals and one of Priya's (not his to close)
    ravis = [converted(login_as(client, RAVI), last) for last in ("Losta", "Lostb")]
    priyas = converted(login_as(client, PRIYA), "Lostc")
    res = login_as(client, RAVI).post("/api/opportunities/bulk-lost", json={
        "opportunity_ids": [o["id"] for o in ravis] + [priyas["id"]], "lost_reason": "Price", "lost_notes": NOTE})
    assert res.json()["closed"] == 2 and len(res.json()["skipped"]) == 1
    # a campaign paused, resumed and cancelled before it was due (nothing is sent)
    made = client.post("/api/campaigns", json={"name": "Coverage campaign", "subject": "Hello {first_name}",
                                               "body": "Hi {first_name}, a short note.", "lead_ids": [lead["id"]],
                                               "send_at": "2030-01-01T10:00:00"})
    assert made.status_code in (200, 201), made.text
    for step in ("pause", "resume", "cancel"):
        assert client.post(f"/api/campaigns/{made.json()['id']}/{step}").status_code == 200
    # the daily clean-up removes a lead deleted more than 90 days ago: a System line
    with db() as session:
        session.add(DeletedLead(lead_id=999999, name="Old Deleted", owner_id=RAVI, deleted_by_id=RAVI,
                                deleted_at=datetime.now() - timedelta(days=91), data="{}"))
        session.commit()
    with db() as session:
        scheduler.run_checks(session)
    rows = activity(client, page_size=100)["rows"]
    got = {r["action"]: r for r in rows}
    assert got["Account created"]["link"] == f"/accounts/{account.json()['id']}"
    assert got["Contact created"]["details"] == "Account: Coverage Synthetic Ltd"
    assert got["Email sent"]["target"] == "1 recipient(s)" and got["Email sent"]["link"] == f"/leads/{lead['id']}"
    assert (got["Task reassigned"]["by"], got["Task reassigned"]["details"]) == ("Priya Sharma", "To: Priya Sharma")
    assert got["Opportunities marked Lost"]["target"] == "2 of 3 opportunities"
    assert "1 skipped" in got["Opportunities marked Lost"]["details"]
    assert [r["action"] for r in rows].count("Opportunity lost") == 2
    assert {"Campaign paused", "Campaign resumed", "Campaign cancelled"} <= set(got)
    assert (got["Deleted leads removed for good"]["by"], got["Deleted leads removed for good"]["target"]) == ("System", "1 lead(s)")
    text = " ".join(f"{r['target']} {r['details'] or ''}" for r in rows)
    assert "secret body" not in text and "Synthetic subject" not in text and "cora@" not in text


def test_reading_the_log_changes_no_record_and_sends_nothing(client, outbox):
    lead = new_lead(client, last="Readonly")
    with db() as session:
        before = session.get(Lead, lead["id"]).updated_at
        lines = session.query(ActivityLog).count()
    sent = len(outbox)
    activity(client, ASHA, q="Readonly")
    activity(client, PRIYA)
    assert login_as(client, ASHA).get("/api/activity-log").status_code == 200
    with db() as session:
        assert session.get(Lead, lead["id"]).updated_at == before and session.query(ActivityLog).count() == lines
    assert len(outbox) == sent
