"""Bulk upload validation (Phase 2 issue 3). Rules confirmed with QA:
- a row with an invalid name, phone or email is skipped and listed with its row number and every reason;
- First Name required, 2+ letters, letters only; Last Name optional, same rule when given;
- Phone checked like the New Lead form (the row's Region (Country), India when none), saved in international format;
- Email must be name@domain.tld (no ",com", no "..", TLD of 2+ letters);
- leading, trailing and repeated spaces are removed automatically and listed as Changed.
All data is made up."""
import csv
import io

import pytest

from app.routers.lead_files import EMAIL_RE
from tests.conftest import login_as

HEADER = ["First Name", "Last Name", "Company", "Email", "Phone", "Region (Country)"]


def upload(client, rows, dry_run=True, header=HEADER):
    out = io.StringIO()
    csv.writer(out).writerows([header, *rows])
    res = login_as(client, 2).post("/api/leads/import", data={"dry_run": str(dry_run).lower()},
                                   files={"file": ("check.csv", out.getvalue().encode(), "text/csv")})
    assert res.status_code == 200, res.text
    return res.json()


@pytest.mark.parametrize("email", ["ana@acme.example", "ana.rao+crm@mail.acme-group.co.in", "o'neil@acme.com",
                                   "ANA@ACME.COM"])
def test_good_email_formats(email):
    assert EMAIL_RE.match(email)


@pytest.mark.parametrize("email", ["ana@acme,com", "ana@acme..com", "ana@.acme.com", "ana@acme.com.", ".ana@acme.com",
                                   "ana..rao@acme.com", "ana@acme.c", "ana@acme", "ana acme@acme.com", "ana@acme.c0m",
                                   "@acme.com", "ana@", "ana@-acme.com", "ana@acme-.com", "ana,rao@acme.com"])
def test_bad_email_formats(email):
    assert not EMAIL_RE.match(email)


def test_invalid_rows_are_skipped_with_clear_reasons(client):
    body = upload(client, [
        ["Asha", "Iyer", "Nimbus", "asha@nimbus.example", "98765 43210", ""],          # 2 fine (India by default)
        ["A", "Iyer", "Nimbus", "a@nimbus.example", "", ""],                         # 3 one-letter first name
        ["Ben", "Cole", "Orbit", "ben@orbit,com", "", ""],                            # 4 comma in the email
        ["Cara", "Diaz", "Acme", "cara@acme..com", "", ""],                           # 5 double dot
        ["Dev", "Rao", "Zen", "dev@zen.example", "0000000000", ""],                   # 6 repeated zeros
        ["Eva", "Lee", "Zen", "eva@zen.example", "12345", ""],                        # 7 too short
        ["Fay", "Kim", "Zen", "fay@zen.example", "+1 415 555 2671", "India"],         # 8 code isn't the Region's
        ["G2", "Ray", "Zen", "g2@zen,com", "0000000000", ""],                         # 9 three problems at once
        ["Hari", "Nair", "Zen", "hari@zen.example", "+1 415 555 2671", "United States"],  # 10 fine
    ])
    assert (body["rows"], body["ready"], body["invalid"]) == (9, 2, 7)
    reasons = {e["row"]: e["reason"] for e in body["errors"]}
    assert all(e["type"] == "Invalid" for e in body["errors"])
    assert reasons[3] == "First name 'A' is too short: use at least 2 letters."
    assert reasons[4] == "Email 'ben@orbit,com' is not a valid email address (like name@company.com)."
    assert reasons[5].startswith("Email 'cara@acme..com' is not a valid")
    assert reasons[6].startswith("Phone '0000000000': Enter a valid phone number for India (+91)")
    assert reasons[7].startswith("Phone '12345':")
    assert reasons[8].startswith("Phone '+1 415 555 2671':")
    assert "First name 'G2'" in reasons[9] and "Email 'g2@zen,com'" in reasons[9] and "Phone '0000000000'" in reasons[9]
    # the skipped rows are listed with what identifies them
    row9 = next(e for e in body["errors"] if e["row"] == 9)
    assert (row9["name"], row9["company"], row9["email"]) == ("G2 Ray", "Zen", "g2@zen,com")
    phones = {p["email"]: (p.get("phone"), p.get("phone_country")) for p in body["preview"]}
    assert phones == {"asha@nimbus.example": ("+91 98765 43210", None), "hari@zen.example": ("+1 415-555-2671", "US")}


def test_spaces_are_tidied_and_listed(client):
    body = upload(client, [["  Asha  ", "Iyer   Menon", " Nimbus  Labs ", " asha@nimbus.example ", " 98765  43210 ", ""],
                           ["Ben", "Cole", "Orbit", "ben@orbit.example", "", ""]], dry_run=False)
    assert body["created"] == 2 and body["errors"] == []
    notes = {w["row"]: w["reason"] for w in body["warnings"]}
    assert notes == {2: "Extra spaces removed: First Name, Last Name, Company, Email, Phone"}
    assert body["warnings"][0]["type"] == "Changed"
    lead = next(l for l in login_as(client, 1).get("/api/leads/page", params={"view": "unassigned"}).json()["items"]
                if l["email"] == "asha@nimbus.example")
    assert (lead["first_name"], lead["last_name"], lead["company"], lead["phone"]) == \
        ("Asha", "Iyer Menon", "Nimbus Labs", "+91 98765 43210")


def test_a_single_word_name_column_is_the_first_name(client):
    body = upload(client, [["Asha", "Nimbus"], ["Ben Cole", "Orbit"], ["X", "Zen"]], header=["Name", "Company"])
    assert body["ready"] == 2
    assert [(p["first_name"], p["last_name"]) for p in body["preview"]] == [("Asha", ""), ("Ben", "Cole")]
    assert body["errors"][0]["reason"] == "First name 'X' is too short: use at least 2 letters."


def test_nothing_is_saved_when_every_row_is_invalid(client):
    body = upload(client, [["A", "B", "Zen", "a@zen,com", "0", ""]], dry_run=False)
    assert body["created"] == 0 and body["invalid"] == 1
    assert login_as(client, 1).get("/api/leads/page", params={"view": "unassigned"}).json()["total"] == 0
