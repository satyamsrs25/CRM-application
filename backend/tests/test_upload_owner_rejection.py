"""Unknown explicit owner emails reject only their own rows, during check and save."""
import csv
import io

import pytest

from app import mailer
from tests.conftest import login_as


@pytest.mark.parametrize("owner_header", ["Lead Owner", "Lead Owner Email"])
def test_unknown_owner_email_is_rejected_instead_of_pooled(client, monkeypatch, owner_header):
    monkeypatch.setattr(mailer, "send", lambda *a, **kw: None)
    out = io.StringIO()
    csv.writer(out).writerows([
        ["First Name", "Last Name", "Company", "Email", "Website", owner_header],
        ["Synthetic", "Unknown", "Acme", "unknown@acme-example.com", "acme-example.com", "absent@crm.test"],
        ["Synthetic", "Known", "Acme", "known@acme-example.com", "acme-example.com", " RAVI@CRM.TEST "],
        ["Synthetic", "Blank", "Acme", "blank@acme-example.com", "acme-example.com", ""],
    ])
    for dry in (True, False):
        response = login_as(client, 3).post("/api/leads/import",
            data={"dry_run": str(dry).lower()},
            files={"file": ("owners.csv", out.getvalue().encode(), "text/csv")})
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["ready"] == 2
        assert any(e["row"] == 2 and e["reason"] == "Owner email not found in the CRM." for e in result["errors"])
    items = login_as(client, 3).get("/api/leads/page", params={"view": "all", "limit": 500}).json()["items"]
    assert {item["last_name"]: item["owner_id"] for item in items} == {"Known": 2, "Blank": None}
