"""Bulk upload: unique emails, the company-domain rule, and who owns the uploaded leads (the file's Lead Owner /
Lead Owner Email columns, else the Unassigned Pool). Users: 1 Priya (Manager), 2 Ravi (Salesperson), 3 Asha (Admin).
All data is made up."""
import csv
import io

from tests.conftest import alpha, login_as

HEADER = ["First Name", "Last Name", "Company", "Email", "Website", "Lead Owner"]


def upload(client, rows, dry_run=False, **form):
    out = io.StringIO()
    csv.writer(out).writerows([HEADER, *rows])
    data = {"dry_run": str(dry_run).lower(), **{k: v for k, v in form.items() if k not in ("owner_ids", "counts")}}
    if "owner_ids" in form:
        data["owner_ids"] = [str(i) for i in form["owner_ids"]]
    if "counts" in form:
        data["counts"] = form["counts"]
    return client.post("/api/leads/import", files={"file": ("team.csv", out.getvalue().encode(), "text/csv")}, data=data)


def add_salesperson(client, name, email):
    res = login_as(client, 3).post("/api/users", json={"full_name": name, "email": email, "password": "Start@2026",
                                                       "role": "Salesperson"})
    assert res.status_code in (200, 201), res.text
    return res.json()["id"]


def owners_of(client, *last_names, as_user=1):
    items = login_as(client, as_user).get("/api/leads/page", params={"view": "all", "limit": 500}).json()["items"]
    return {l["last_name"]: l["owner_id"] for l in items if l["last_name"] in last_names}


def rows(n, prefix="Row", owner=""):
    return [["Ana", f"{prefix}{alpha(i)}", "Acme", f"{prefix.lower()}{i}@acme-example.com", "acme-example.com", owner]
            for i in range(n)]


def test_email_on_another_domain_is_kept_with_a_note(client):
    res = upload(client, [["Asha", "Iyer", "Acme", "asha@acme-group.example", "acme-example.com", ""],
                          ["Ben", "Cole", "Acme", "ben@acme-example.com", "https://www.acme-example.com", ""]])
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["created"] == 2 and body["with_blanks"] == 1
    assert "on another domain than the company website (acme-example.com)" in body["warnings"][0]["reason"]
    # uploaded leads are in the Unassigned Pool; the Manager sees their details there
    emails = {l["last_name"]: l["email"] for l in login_as(client, 1).get(
        "/api/leads/page", params={"view": "unassigned"}).json()["items"]}
    assert emails == {"Iyer": "asha@acme-group.example", "Cole": "ben@acme-example.com"}


def test_emails_already_in_the_crm_are_skipped_whatever_the_stage(client):
    lead = client.post("/api/leads", json={"first_name": "Test", "source": "Website", "last_name": "Old", "company": "Acme", "email": "old@acme-example.com"}).json()
    client.post(f"/api/leads/{lead['id']}/lost", json={"lost_reason": "Price", "lost_notes": "Synthetic"})
    res = upload(client, [["Ana", "Again", "Acme", "OLD@acme-example.com", "acme-example.com", ""],
                          ["Ben", "Fresh", "Acme", "fresh@acme-example.com", "acme-example.com", ""],
                          ["Cal", "Twice", "Acme", "fresh@acme-example.com", "acme-example.com", ""]], dry_run=True)
    body = res.json()
    assert (body["ready"], body["duplicates"]) == (1, 2)
    assert "old@acme-example.com is already in the CRM" in body["errors"][0]["reason"]


def test_rows_without_an_owner_go_to_the_unassigned_pool_whatever_owner_is_sent(client):
    """A row with no Lead Owner goes to the Unassigned Pool, whoever uploads it. An owner sent with the upload form
    (the old one / even / counts choices) is not used, and the uploader is Created By."""
    tara = add_salesperson(client, "Tara Nair", "tara@crm.test")
    ravi = login_as(client, 2)
    for form in ({}, {"owner_id": "1"}, {"assign": "even", "owner_ids": [2, tara]},
                 {"assign": "counts", "counts": [f"{tara}:1"]}, {"owner_id": "3"}):
        res = upload(ravi, rows(2), dry_run=True, **form)
        assert res.status_code == 200, (form, res.text)
        body = res.json()
        assert (body["owner"], body["pool"], body["pooled"]) == ("Unassigned Pool", True, 2)
        assert body["owners"] == [{"id": 0, "name": "Unassigned Pool", "count": 2}]
        assert all(p["owner_name"] == "Unassigned Pool" for p in body["preview"])
    done = upload(ravi, rows(3), owner_id=str(tara), assign="one").json()
    assert done["created"] == 3
    got = owners_of(client, "RowA", "RowB", "RowC")
    assert got == {"RowA": None, "RowB": None, "RowC": None}
    items = login_as(client, 1).get("/api/leads/page", params={"view": "unassigned"}).json()["items"]
    assert {(l["created_by_id"], l["owner_name"], l["in_pool"]) for l in items} == {(2, None, True)}
    # nobody is told leads were assigned to them (none were)
    for user in (tara, 1, 2):
        bell = login_as(client, user).get("/api/notifications").json()
        assert not any(n["title"] in ("Leads assigned to you", "Leads created for your team") for n in bell)


def test_the_admin_assigns_each_lead_to_the_owner_in_the_file(client):
    """The Admin's upload: a Lead Owner (name, any case and spacing) or Lead Owner Email goes straight to that user,
    Salesperson, Manager or Admin, as an assignment from the pool. Other rows go to the pool with the reason."""
    tara = add_salesperson(client, "Tara Nair", "tara@crm.test")
    out = io.StringIO()
    csv.writer(out).writerows([
        ["First Name", "Last Name", "Company", "Email", "Website", "Lead Owner", "Lead Owner Email"],
        ["Ana", "ByEmail", "Acme", "byemail@acme-example.com", "acme-example.com", "", "TARA@crm.test"],
        ["Ana", "ByName", "Acme", "byname@acme-example.com", "acme-example.com", "  ravi   KUMAR ", ""],
        ["Ana", "Manager", "Acme", "manager@acme-example.com", "acme-example.com", "Priya Sharma", ""],
        ["Ana", "Admin", "Acme", "admin@acme-example.com", "acme-example.com", "", "asha@crm.test"],
        ["Ana", "Blank", "Acme", "blank@acme-example.com", "acme-example.com", "", ""],
        ["Ana", "Nobody", "Acme", "nobody@acme-example.com", "acme-example.com", "No Such Person", ""],
    ])
    send = lambda dry: login_as(client, 3).post(  # login_as switches the one test client
        "/api/leads/import", data={"dry_run": str(dry).lower(), "owner_id": str(tara)},
        files={"file": ("owners.csv", out.getvalue().encode(), "text/csv")})
    check = send(True)
    assert check.status_code == 200, check.text
    body = check.json()
    assert body["pool"] is False and body["pooled"] == 2 and body["created"] == 0
    assert [(o["name"], o["count"]) for o in body["owners"]] == [
        ("Asha Rao", 1), ("Priya Sharma", 1), ("Ravi Kumar", 1), ("Tara Nair", 1), ("Unassigned Pool", 2)]
    assert {"Lead Owner", "Lead Owner Email"} <= set(body["columns_used"])
    assert [p["owner_name"] for p in body["preview"]] == ["Tara Nair", "Ravi Kumar", "Priya Sharma", "Asha Rao",
                                                         "Unassigned Pool"]
    reasons = {w["name"]: w["reason"] for w in body["warnings"]}
    assert reasons["Ana Nobody"] == "Owner not used (no user is called No Such Person): added to the Unassigned Pool"
    assert owners_of(client, "ByEmail", as_user=3) == {}  # a check saves nothing

    done = send(False).json()
    assert done["created"] == 6
    assert owners_of(client, "ByEmail", "ByName", "Manager", "Admin", "Blank", "Nobody", as_user=3) == {
        "ByEmail": tara, "ByName": 2, "Manager": 1, "Admin": 3, "Blank": None, "Nobody": None}
    # the assigned lead: in its owner's list, assignment time and Transfer History saved, owner told once
    mine = login_as(client, 2).get("/api/leads/page", params={"view": "my"}).json()["items"]
    lead = next(l for l in mine if l["last_name"] == "ByName")
    assert lead["assigned_at"] and not lead["in_pool"] and lead["created_by_id"] == 3
    detail = login_as(client, 2).get(f"/api/leads/{lead['id']}").json()
    assert [(t["from_user_id"], t["to_user_id"], t["transferred_by_id"]) for t in detail["transfers"]] == [(None, 2, 3)]
    told = [n for n in login_as(client, 2).get("/api/notifications").json() if n["title"] == "New lead assigned to you"]
    # the email doesn't say the lead came from an upload
    assert len(told) == 1 and told[0]["message"] == "Asha Rao has assigned 1 new lead to you."
    # the uploader isn't told about leads they gave themselves
    assert not any("assigned to you" in n["title"] for n in login_as(client, 3).get("/api/notifications").json())


def test_a_manager_assigns_to_their_team_and_a_salesperson_only_to_themselves(client):
    tara = add_salesperson(client, "Tara Nair", "tara@crm.test")
    res = login_as(client, 3).put("/api/users/2", json={"reports_to_id": 1})  # Ravi reports to Priya
    assert res.status_code == 200, res.text
    data = [["Ana", "Team", "Acme", "team@acme-example.com", "acme-example.com", "Ravi Kumar"],
            ["Ana", "Self", "Acme", "self@acme-example.com", "acme-example.com", "Priya Sharma"],
            ["Ana", "Other", "Acme", "other@acme-example.com", "acme-example.com", "Tara Nair"]]
    body = upload(login_as(client, 1), data).json()  # Priya, a Manager
    assert owners_of(client, "Team", "Self", "Other", as_user=3) == {"Team": 2, "Self": 1, "Other": None}
    assert body["warnings"][0]["reason"] == ("Owner not used (you can't assign leads to Tara Nair): "
                                             "added to the Unassigned Pool")
    data = [["Ana", "Mine", "Acme", "mine@acme-example.com", "acme-example.com", "ravi@crm.test"],
            ["Ana", "Boss", "Acme", "boss@acme-example.com", "acme-example.com", "Priya Sharma"]]
    upload(login_as(client, 2), data)  # Ravi, a Salesperson
    assert owners_of(client, "Mine", "Boss", as_user=3) == {"Mine": 2, "Boss": None}
    # an inactive user isn't given leads
    assert login_as(client, 3).put(f"/api/users/{tara}", json={"is_active": False}).status_code == 200
    body = upload(login_as(client, 3), [["Ana", "Gone", "Acme", "gone@acme-example.com", "acme-example.com",
                                         "Tara Nair"]]).json()
    assert owners_of(client, "Gone", as_user=3) == {"Gone": None} and "Tara Nair is inactive" in body["warnings"][0]["reason"]
    # an upload without owner columns still works
    out = io.StringIO()
    csv.writer(out).writerows([["First Name", "Last Name", "Company"], ["Nia", "NoOwner", "Acme"]])
    res = login_as(client, 1).post("/api/leads/import", data={"dry_run": "true"},
                                   files={"file": ("x.csv", out.getvalue().encode(), "text/csv")})
    assert res.status_code == 200 and res.json()["ready"] == 1


def test_skipped_rows_are_listed_with_name_company_and_email(client):
    client.post("/api/leads", json={"first_name": "Test", "source": "Website", "last_name": "Old", "company": "Acme", "email": "old@acme-example.com",
                                    "company_website": "acme-example.com"})
    body = upload(client, [["Asha", "Iyer", "Acme", "OLD@acme-example.com", "acme-example.com", ""],
                           ["", "", "Acme", "ben@acme-example.com", "acme-example.com", ""],  # no name at all
                           ["Cara", "Lee", "Acme", "cara@gmail.com", "acme-example.com", ""]], dry_run=True).json()
    assert body["errors"] == [
        {"row": 2, "type": "Duplicate", "reason": "Email old@acme-example.com is already in the CRM (duplicate)",
         "name": "Asha Iyer", "company": "Acme", "email": "OLD@acme-example.com"},
        {"row": 3, "type": "Invalid", "reason": "First Name is missing", "name": "", "company": "Acme",
         "email": "ben@acme-example.com"}]  # First Name is required, as on the New Lead form (upload rules, issue 3)
    note = body["warnings"][0]
    assert (note["row"], note["type"], note["name"], note["email"]) == (4, "Changed", "Cara Lee", "cara@gmail.com")
    assert note["reason"].startswith("Left blank: email 'cara@gmail.com' isn't on the company's domain")
