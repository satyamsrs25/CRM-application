"""Cc on emails the CRM sends itself: campaigns (app/campaigns.py send_one) and the mailer (app/mailer.py send: Resend
from an email's history, notifications). With SMTP each Cc address is in the Cc header AND the envelope (the server
delivers to it); with Microsoft Graph it is in the message's ccRecipients. To, Subject, body and attachments stay as
they were. Nothing leaves this test: the SMTP server is a stand-in that keeps what it is given, and the Graph calls
are replaced. All addresses are made up (@example.test)."""
import json
import smtplib
from email import message_from_bytes, message_from_string, policy

import pytest

from app import campaigns, mailer

TO = "ana.recipient@example.test"
CC = ["cc.one@example.test", "Cc.Two+sales@example.test"]


class FakeSMTP(smtplib.SMTP):
    """smtplib's own send_message (headers and envelope worked out as for a real server), without a network: sendmail
    keeps (from, envelope, message)."""
    sent: list = []
    fail_next = False  # the next sendmail fails (a server that is down), as for an email that needs Resend

    def __init__(self, host="", port=0, timeout=None, **kw):
        super().__init__()  # no host: nothing is connected

    def ehlo_or_helo_if_needed(self):
        pass

    def starttls(self, *a, **kw):
        return 220, b"ready"

    def login(self, *a, **kw):
        return 235, b"ok"

    def sendmail(self, from_addr, to_addrs, msg, mail_options=(), rcpt_options=()):
        if FakeSMTP.fail_next:
            FakeSMTP.fail_next = False
            raise smtplib.SMTPServerDisconnected("synthetic: server unavailable")
        FakeSMTP.sent.append((from_addr, list(to_addrs), msg))
        return {}


@pytest.fixture
def smtp(monkeypatch):
    for key, value in {"MAIL_PROVIDER": "smtp", "SMTP_HOST": "smtp.example.test", "SMTP_PORT": "587",
                       "SMTP_TLS": "true", "SMTP_USER": "crm@example.test", "SMTP_PASSWORD": "synthetic",
                       "MAIL_FROM": "crm@example.test"}.items():
        monkeypatch.setenv(key, value)
    FakeSMTP.sent, FakeSMTP.fail_next = [], False
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    return FakeSMTP.sent


def parsed(raw):
    return (message_from_bytes(raw, policy=policy.default) if isinstance(raw, bytes)
            else message_from_string(raw, policy=policy.default))


def test_a_campaign_email_carries_its_cc_in_the_header_and_the_envelope(smtp):
    result = campaigns.send_one(TO, "Synthetic offer", "Hello Ana", sender_name="Ravi Kumar",
                                reply_to="ravi@example.test", unsubscribe="https://crm.example.test/u/1",
                                html="<p>Hello Ana</p>", cc=CC)
    assert result.outcome == "sent"
    [(sender, envelope, raw)] = smtp
    msg = parsed(raw)
    assert envelope == [TO, *CC]  # the server delivers to the recipient and to each Cc address
    assert msg["To"] == TO and msg["Cc"] == ", ".join(CC)  # one recipient in To; the Cc shown in Outlook
    assert msg["Subject"] == "Synthetic offer" and msg["Reply-To"] == "ravi@example.test"
    assert msg["List-Unsubscribe"] == "<https://crm.example.test/u/1>"  # the one-click unsubscribe stays
    assert "Bcc" not in msg and sender == "crm@example.test"
    # no Cc: only the recipient
    smtp.clear()
    campaigns.send_one(TO, "Synthetic offer", "Hello Ana", sender_name="Ravi Kumar", reply_to="ravi@example.test",
                       unsubscribe="https://crm.example.test/u/1")
    assert smtp[0][1] == [TO] and "Cc" not in parsed(smtp[0][2])


def test_the_mailer_delivers_to_cc_once_and_keeps_to_subject_body_and_attachments(smtp):
    error = mailer.send([TO, "second.to@example.test"], "Synthetic proposal", "Please see the attached file.",
                        cc=[*CC, "ANA.RECIPIENT@example.test"], attachments=[("terms.txt", "text/plain", b"synthetic")])
    assert error is None
    [(_, envelope, raw)] = smtp
    msg = parsed(raw)
    assert envelope == [TO, "second.to@example.test", *CC]  # an address in both To and Cc is delivered to once
    assert msg["To"] == f"{TO}, second.to@example.test"
    assert msg["Cc"] == ", ".join([*CC, "ANA.RECIPIENT@example.test"])  # the Cc header as entered
    assert msg["Subject"] == "Synthetic proposal"
    assert msg.get_body(("plain",)).get_content().strip() == "Please see the attached file."
    assert [part.get_filename() for part in msg.iter_attachments()] == ["terms.txt"]


def test_with_graph_cc_goes_in_cc_recipients_for_campaigns_and_the_mailer(monkeypatch):
    for key in ("MS_TENANT_ID", "MS_CLIENT_ID", "MS_CLIENT_SECRET"):
        monkeypatch.setenv(key, "synthetic")
    monkeypatch.setenv("MAIL_PROVIDER", "graph")
    monkeypatch.setenv("MAIL_FROM", "crm@example.test")
    monkeypatch.setattr(mailer, "graph_token", lambda: "synthetic-token")
    calls = []

    def post_json(url, data, headers):  # the mailer's Graph call
        calls.append((url, json.loads(data)))
        return {}
    monkeypatch.setattr(mailer, "_post_json", post_json)

    class Answer:  # the campaign sender's Graph call
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(request, timeout=None):
        calls.append((request.full_url, json.loads(request.data)))
        return Answer()
    monkeypatch.setattr(campaigns.urllib.request, "urlopen", urlopen)

    assert campaigns.send_one(TO, "Synthetic offer", "Hello", sender_name="Ravi Kumar", reply_to="ravi@example.test",
                              unsubscribe="https://crm.example.test/u/1", cc=CC).outcome == "sent"
    assert mailer.send([TO], "Synthetic proposal", "Hello", cc=CC) is None
    assert len(calls) == 2
    for url, body in calls:
        message = body["message"]
        assert url.endswith("/users/crm%40example.test/sendMail")
        assert [r["emailAddress"]["address"] for r in message["toRecipients"]] == [TO]
        assert [r["emailAddress"]["address"] for r in message["ccRecipients"]] == CC
        assert "bccRecipients" not in message  # nobody hidden is added
        assert body["saveToSentItems"] is True  # a copy in the sending mailbox's Sent Items (the CRM mailbox)


def test_resend_from_history_keeps_the_saved_cc(client, smtp):
    """POST /api/emails (kept for the API) saves the Cc; when it failed, Resend sends it with the same Cc."""
    lead = client.post("/api/leads", json={"first_name": "Ana", "last_name": "Recipient", "company": "Synthetic Co",
                                           "source": "Website", "email": TO})
    assert lead.status_code == 201, lead.text
    FakeSMTP.fail_next = True
    res = client.post("/api/emails", data={"to": TO, "cc": "cc.one@example.test; Cc.Two+sales@example.test",
                                           "subject": "Synthetic note", "body": "Hello", "lead_id": lead.json()["id"]})
    assert res.status_code == 201, res.text
    assert res.json()["cc_address"] == ", ".join(CC) and res.json()["status"] == "Failed"
    smtp.clear()
    again = client.post(f"/api/emails/{res.json()['id']}/resend")
    assert again.status_code == 200, again.text
    [(_, envelope, raw)] = smtp
    assert envelope == [TO, *CC] and parsed(raw)["Cc"] == ", ".join(CC)
