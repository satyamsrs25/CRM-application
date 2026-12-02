"""Email Campaign "Help me write": the recipient's full name, their company and the sender's name are always
placeholders the CRM fills in for each recipient ({full_name}, {company}, {sender_name}), whatever the model wrote, and a written
request gets a new subject from the AI. The model (Ollama) is MOCKED. All data is made up."""
import json

import pytest

from app import ai_email
from test_ai_email import isolate_key_configuration, model_reply, provider  # noqa: F401 (fixtures)
from test_qwen_compat import local, ollama_reply  # noqa: F401 (fixture)


@pytest.mark.parametrize("written, expected", [
    ("[Recipient's Name]", "{full_name}"), ("[Prospect Name]", "{full_name}"), ("{{ First Name }}", "{first_name}"),
    ("<Client Name>", "{full_name}"), ("[Full Name]", "{full_name}"), ("[Company Name]", "{company}"), ("[Recipient's Company]", "{company}"),
    ("{Organization}", "{company}"), ("[Your Name]", "{sender_name}"), ("<Your Full Name>", "{sender_name}"),
    ("[Sales Rep Name]", "{sender_name}"), ("[Meeting Date]", "[Meeting Date]"),
])
def test_placeholder_variants_become_the_campaign_fields(written, expected):
    assert ai_email.campaign_placeholders(written) == expected


@pytest.mark.parametrize("body, first_line", [
    ("Hi there,\n\nA quick note.", "Hi {full_name},"),
    ("Dear Sir/Madam,\n\nA quick note.", "Hi {full_name},"),
    ("Hello team, hope you are well.\n\nA quick note.", "Hi {full_name}, hope you are well."),
    ("Hi {full_name},\n\nA quick note.", "Hi {full_name},"),
    ("Hi {first_name},\n\nA quick note.", "Hi {first_name},"),  # the model's own choice of the first name is kept
])
def test_the_greeting_always_names_the_recipient(body, first_line):
    assert ai_email.campaign_greeting(body).split("\n")[0] == first_line


def test_a_greeting_is_added_when_there_is_none():
    assert ai_email.campaign_greeting("We have a new release.").startswith("Hi {full_name},\n\nWe have a new release.")


@pytest.mark.parametrize("body, ending", [
    ("Thanks for reading.\n\nBest regards,\nJohn Smith", "Best regards,\n{sender_name}"),
    ("Thanks for reading.\n\nKind regards, Priya", "Kind regards,\n{sender_name}"),
    ("Thanks for reading.", "Thanks for reading.\n\nBest regards,\n{sender_name}"),
    ("Thanks.\n\nBest regards,\n{sender_name}", "Best regards,\n{sender_name}"),
])
def test_the_email_is_always_signed_with_the_senders_name(body, ending):
    assert ai_email.campaign_sign_off(body).endswith(ending)


def test_a_new_campaign_gets_the_fields_and_a_new_subject(client, local):
    local[1]["json"] = ollama_reply(model_reply(
        "Join our 20-minute demo, [Company Name]",
        "Hello there,\n\nWe'd love to show [Recipient's Company] our new reporting.\n\nWould a 20-minute demo next week "
        "work?\n\nBest regards,\nJohn Doe\n[Your Title]"))
    res = client.post("/api/campaigns/draft", json={
        "instructions": "Invite them to a 20-minute demo of our new reporting next week",
        "current_subject": "Quick question for {company}",      # the page's starting subject
        "current_body": ai_email.CAMPAIGN_SAMPLE_BODY})          # and its starting example
    assert res.status_code == 200, res.text
    draft = res.json()
    assert draft["subject"] == "Join our 20-minute demo, {company}"  # the AI's subject, not the starting one
    assert draft["body"].startswith("Hi {full_name},\n\nWe'd love to show {company} our new reporting.")
    assert draft["body"].endswith("Best regards,\n{sender_name}") and "John Doe" not in draft["body"]
    sent = json.loads(json.loads(local[0][0].content)["messages"][1]["content"].split("\n\n")[0])
    assert sent["task"] == "new_campaign_email" and sent["existing_message"] == "" and sent["existing_subject"] == ""
    assert sent["subject_rule"] == "write a new subject that fits the email"


def test_a_change_request_gets_a_subject_that_fits_but_tone_buttons_keep_it(client, local):
    mine = "Hi {first_name},\n\nOur spring event is on 12 March.\n\nBest regards,\n{sender_name}"
    local[1]["json"] = ollama_reply(model_reply("Spring event: save the date", mine.replace("event", "customer event")))
    res = client.post("/api/campaigns/draft", json={"instructions": "Say it's a customer event",
                                                    "current_subject": "Our event", "current_body": mine})
    assert res.json()["subject"] == "Spring event: save the date"
    local[1]["json"] = ollama_reply(model_reply("Something else", mine))
    res = client.post("/api/campaigns/draft", json={"action": "formalize", "current_subject": "Our event",
                                                    "current_body": mine})
    assert res.json()["subject"] == "Our event"
    sent = json.loads(json.loads(local[0][-1].content)["messages"][1]["content"].split("\n\n")[0])
    assert sent["subject_rule"] == "keep"


def test_tone_buttons_need_a_real_draft_not_the_starting_example(client, local):
    res = client.post("/api/campaigns/draft", json={"action": "shorten", "current_subject": "Quick question for {company}",
                                                    "current_body": ai_email.CAMPAIGN_SAMPLE_BODY})
    assert res.status_code == 422 and "Write or generate the email first" in res.json()["detail"]


# ---------- filling the fields when the campaign is sent ----------

class Someone:
    def __init__(self, first=None, last=None, name=None, company=None, email=None):
        self.first_name, self.last_name, self.name, self.company, self.email = first, last, name, company, email


class Sender:
    full_name, email = "Saranya Utkuri", "saranya@company.example"


TEMPLATE = "Hi {full_name} ({first_name}), an update for {company}. {sender_name}"


@pytest.mark.parametrize("lead, filled", [
    (Someone("SaiVikram", "Sake", "SaiVikram Sake", "Orbit Synthetic", "vikram@orbit.example"),
     "Hi SaiVikram Sake (SaiVikram), an update for Orbit Synthetic. Saranya Utkuri"),
    # a company saved as "..." (or "-", "N/A") is treated as missing: the email's domain names it
    (Someone("Asha", "Rao", "Asha Rao", "...", "asha@acme-retail.example"),
     "Hi Asha Rao (Asha), an update for Acme Retail. Saranya Utkuri"),
    (Someone("Asha", "Rao", "Asha Rao", "N/A", "asha@gmail.com"),
     "Hi Asha Rao (Asha), an update for your team. Saranya Utkuri"),
    # no full name stored: built from the first and last name
    (Someone("Ben", "Cole", None, "Nimbus", "ben@nimbus.example"),
     "Hi Ben Cole (Ben), an update for Nimbus. Saranya Utkuri"),
    (Someone(None, None, "...", "-", None), "Hi there (there), an update for your team. Saranya Utkuri"),
])
def test_fields_are_filled_for_each_recipient(lead, filled):
    from app import campaigns
    assert campaigns.fill(TEMPLATE, lead, Sender()) == filled
