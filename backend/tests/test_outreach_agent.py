import base64
import re
import pytest

from app.routers import outreach
from app.routers.outreach import ANGLES, SERVICE_BULLETS, STATS, choose_stat, ensure_cold_email_variation, prompt_for, validate_reply


def context(command="AI1", day="Monday"):
    return {
        "command_code": command,
        "word_limit": 180 if command in ("AI1", "AI2") else 90,
        "cta_week_phrase": "next week" if day in ("Thursday", "Friday") else "this week or next",
        "prospect_profile": {
            "first_name": "Jane", "job_title": "Data Director", "company": "Bluebird",
            "company_domain": "bluebird.example",
        },
        "previous_subject": "",
        "previous_opening": "",
        "sender_name": "Ravi Kumar",
        "sender_company": "SRS Consulting",
    }


def cold_email(day="Monday"):
    body = "\n".join([
        "Jane, how is your team measuring AI readiness across its current data workflows?",
        "Gartner found that 50% of projects were abandoned after proof of concept.",
        *[f"• {line}" for line in SERVICE_BULLETS],
        f"Would you be open to 30 minutes {('next week' if day in ('Thursday', 'Friday') else 'this week or next')}?",
        "Best,", "Ravi Kumar", "SRS Consulting",
    ])
    return {"subject": "bluebird.example Data Director AI readiness", "body": body}


def test_stat_rotation_uses_every_fact_before_repeating():
    assert choose_stat([])[0] == 0
    used = list(range(len(STATS)))
    assert choose_stat(used)[0] == (used[-1] + 1) % len(STATS)
    assert len(ANGLES) == 5


def test_prompt_includes_the_dynamic_code_angle_and_exact_output_rule():
    value = context()
    value.update(angle_to_use=ANGLES[0], statistic={"source": STATS[0][0], "fact": STATS[0][1]})
    value["prospect_profile"].update(name="Jane Doe", linkedin_profile_data="Jane Doe, Data Director at Bluebird")
    prompt = prompt_for(value)
    assert "AI1" in prompt and ANGLES[0] in prompt
    assert all(line in prompt for line in SERVICE_BULLETS)
    assert all(f'"{field}"' in prompt for field in outreach.PIECE_FIELDS["AI1"])
    assert "No explanations" in prompt and "Jane Doe, Data Director at Bluebird" in prompt


def test_cold_email_rules_accept_a_valid_draft_and_reject_a_hyphen():
    value = context()
    subject, body = validate_reply(cold_email(), value, STATS[0])
    assert subject.startswith("bluebird.example")
    assert "50%" in body
    invalid = cold_email()
    invalid["body"] = invalid["body"].replace("current data workflows", "current AI-enabled data workflows")
    with pytest.raises(ValueError, match="hyphens"):
        validate_reply(invalid, value, STATS[0])


def test_cold_email_uses_the_correct_thursday_cta_and_changes_each_run():
    value = context(day="Thursday")
    value["cta_week_phrase"] = "next week"
    draft = cold_email(day="Thursday")
    validate_reply(draft, value, STATS[0])
    value["previous_subject"] = draft["subject"]
    value["previous_opening"] = draft["body"].splitlines()[0]
    with pytest.raises(ValueError, match="Change the subject and opening"):
        validate_reply(draft, value, STATS[0])


def test_repeated_cold_email_subject_and_opening_are_changed_before_validation():
    value = context()
    value["angle_to_use"] = ANGLES[0]
    value["previous_subject"] = "bluebird.example Data Director AI readiness"
    value["previous_opening"] = "How is Bluebird assessing AI readiness?"
    subject, body = ensure_cold_email_variation(
        value["previous_subject"], value["previous_opening"] + "\nA relevant message.", value
    )
    assert subject.casefold() != value["previous_subject"].casefold()
    assert subject.startswith("bluebird.example") and "Data" in subject
    assert body.splitlines()[0].casefold() != value["previous_opening"].casefold()
    assert body.splitlines()[0].endswith("?")


def test_spam_terms_are_blocked_in_subject_and_body():
    draft = cold_email()
    draft["subject"] = "Free bluebird.example Data Director AI readiness"
    with pytest.raises(ValueError, match="spam term"):
        validate_reply(draft, context(), STATS[0])


def test_global_outreach_panel_can_generate_without_an_open_crm_lead(client, monkeypatch):
    monkeypatch.setattr(outreach, "extract_screenshot_text", lambda image: "Jane Doe, AI Program Director at Bluebird")
    monkeypatch.setattr(outreach.mailer, "company_name", lambda: "SRS Consulting")

    async def fake_model(dynamic):
        assert dynamic["profile_screenshot_attached"] is True
        assert "Text extracted from the LinkedIn screenshot" in dynamic["prospect_profile"]["linkedin_profile_data"]
        assert dynamic["linkedin_screenshot"] == ""
        # a small model's typical slips: a greeting, a made up statistic and a meeting request are all removed
        return {"connection_line": "Hi Jane, your AI program work at Bluebird caught my eye.",
                "value_line": "Gartner says 80% fail. Could we schedule a quick call next week?"}

    monkeypatch.setattr(outreach, "generate_with_model", fake_model)
    response = client.post("/api/outreach/generate", json={
        "command_code": "AI3",
        "timezone": "Asia/Calcutta",
        "selected_angle": ANGLES[0],
        "linkedin_profile_data": "Jane Doe, AI Program Director at Bluebird",
        "linkedin_screenshot": base64.b64encode(b"\x89PNG\r\n\x1a\n").decode(),
        "screenshot_mime": "image/png",
        "prospect_name": "Jane Doe",
    })
    assert response.status_code == 200, response.text
    body = response.json()["body"]
    assert response.json()["subject"] == ""
    assert body.startswith("Jane, your AI program work at Bluebird caught my eye.")
    assert outreach.SHORT_STATS[0] in body and "80%" not in body
    assert [line[2:] for line in body.splitlines() if line.startswith("• ")] == list(SERVICE_BULLETS)
    assert len(re.findall(r"Would you be open to a 30 minute conversation (?:this week or next|next week)\?", body)) == 1
    assert "quick call" not in body
    assert "\nBest,\n" in body and body.endswith("\nSRS Consulting")


def test_api_repairs_a_repeated_cold_email_subject_and_opening(client, monkeypatch):
    previous_subject = "bluebird.example: AI readiness for your Data team"
    previous_opening = "Jane, how is Bluebird assessing AI readiness?"

    async def repeated_model(_dynamic):
        return {"subject_topic": "AI readiness", "opening_question": "How is Bluebird assessing AI readiness?",
                "value_line": "We help data teams find where AI will pay off first."}

    monkeypatch.setattr(outreach, "generate_with_model", repeated_model)
    response = client.post("/api/outreach/generate", json={
        "command_code": "AI1",
        "timezone": "Asia/Calcutta",
        "selected_angle": ANGLES[0],
        "prospect_name": "Jane Doe",
        "prospect_first_name": "Jane",
        "prospect_title": "Data Director",
        "prospect_company": "Bluebird",
        "company_domain": "bluebird.example",
        "linkedin_profile_data": "Jane Doe leads data operations at Bluebird.",
        "previous_subject": previous_subject,
        "previous_opening": previous_opening,
        "sender_name": "Ravi Kumar",
        "sender_company": "SRS Consulting",
    })
    assert response.status_code == 200, response.text
    assert response.json()["subject"].casefold() != previous_subject.casefold()
    assert response.json()["body"].splitlines()[0].casefold() != previous_opening.casefold()


def test_unusable_model_answers_fall_back_to_a_valid_draft(client, monkeypatch):
    async def broken_model(_dynamic):
        raise ValueError("unusable reply")

    monkeypatch.setattr(outreach, "generate_with_model", broken_model)
    for command in ("AI1", "AI2", "AI3", "AI4"):
        response = client.post("/api/outreach/generate", json={
            "command_code": command, "timezone": "UTC", "selected_angle": ANGLES[2],
            "linkedin_profile_data": "Rahul Verma\nDirector of IT Infrastructure at Northwind Logistics\nnorthwind.io",
            "previous_message": "Hi Rahul, an earlier note." if command in ("AI2", "AI4") else "",
            "sender_name": "Ravi Kumar", "sender_company": "SRS Consulting",
        })
        assert response.status_code == 200, (command, response.text)
        draft = response.json()
        assert "Rahul" in draft["body"]
        if command == "AI1":
            assert draft["subject"].startswith("northwind.io:") and "Infrastructure" in draft["subject"]


def test_profile_details_are_read_from_pasted_linkedin_text():
    found = outreach.profile_from_text(
        "Rahul Verma · 2nd\nDirector of IT Infrastructure at Northwind Logistics\nDallas · Contact info\nwww.northwind.io")
    assert found == {"full_name": "Rahul Verma", "job_title": "Director of IT Infrastructure",
                     "company": "Northwind Logistics", "company_website": "northwind.io"}
    assert outreach.role_area("VP of Data Engineering") == "Data Engineering"
    assert outreach.role_area("Founder & CEO") == ""


def test_a_stuck_model_request_is_sent_again(monkeypatch):
    import asyncio
    from fastapi import HTTPException
    calls = []

    async def flaky(endpoint, payload, key, local, purpose, timeout=None):
        calls.append(timeout)
        if len(calls) == 1:  # the model server never answered the first request
            raise HTTPException(504, "AI drafting took too long. Your email is unchanged; please try again.")
        return '{"reference_line": "Following up on my earlier note.", "value_line": "We can help."}'

    monkeypatch.setattr(outreach.ai_email, "mode", lambda: "openai_compatible")
    monkeypatch.setattr(outreach.ai_email, "open_model", lambda: "qwen2.5:7b-instruct")
    monkeypatch.setattr(outreach.ai_email, "provider_text", flaky)
    reply = asyncio.run(outreach.ask_json("prompt", ("reference_line", "value_line"), "outreach", temperature=0))
    assert reply["reference_line"] == "Following up on my earlier note."
    assert calls == [20, 20]


def test_statistic_is_chosen_for_the_prospect_and_never_repeats_in_a_row():
    stat_id, stat = choose_stat([], "Director of Information Security", "Leads cyber security at AQR Capital")
    assert stat[0] == "IBM" and stat_id == 2
    next_id, _ = choose_stat([stat_id], "Director of Information Security", "Leads cyber security at AQR Capital")
    assert next_id == 3  # the other security statistic, not a repeat
    assert choose_stat([], "VP of IT Infrastructure and Operations", "")[0] == 1
    every = list(range(len(STATS)))
    assert choose_stat(every, "Director of Information Security", "")[0] != every[-1]


def test_an_opening_question_off_the_angle_is_replaced():
    value = context()
    value.update(angle_to_use=ANGLES[3], command_code="AI1")
    value["prospect_profile"].update(name="Jane Doe")
    pieces = outreach.model_pieces({"subject_topic": "data foundations",
                                    "opening_question": "How do you assess security against emerging threats?",
                                    "value_line": "We help."}, value)
    assert pieces["opening_question"] == ""  # a security question on a data foundations run
    pieces = outreach.model_pieces({"opening_question": "How reliable is the data behind your reporting today?"}, value)
    assert pieces["opening_question"] == "How reliable is the data behind your reporting today?"


def test_outreach_chats_are_saved_searchable_and_private(client):
    from conftest import login_as
    mine = login_as(client, 1)
    state = {"profileText": "Saravanan Kumar, Director of Information Security at AQR Capital Management",
             "drafts": [{"command_code": "AI1", "subject": "aqr.com: AI readiness", "body": "Saravanan, how ...?"}]}
    created = mine.post("/api/outreach/conversations", json={"prospect_name": "Saravanan Kumar",
                                                            "company": "AQR Capital Management", "state": state})
    assert created.status_code == 201, created.text
    chat = created.json()
    assert chat["title"] == "Saravanan Kumar · AQR Capital Management"
    mine.post("/api/outreach/conversations", json={"prospect_name": "Arvin Patel", "company": "Contoso", "state": {}})

    assert [c["prospect_name"] for c in mine.get("/api/outreach/conversations?q=aqr").json()] == ["Saravanan Kumar"]
    assert [c["company"] for c in mine.get("/api/outreach/conversations?q=arvin").json()] == ["Contoso"]
    assert mine.get(f"/api/outreach/conversations/{chat['id']}").json()["state"] == state

    state["drafts"].append({"command_code": "AI2", "subject": "Following up", "body": "Hi Saravanan,"})
    assert mine.put(f"/api/outreach/conversations/{chat['id']}", json={"prospect_name": "Saravanan Kumar",
                    "company": "AQR Capital Management", "state": state}).status_code == 200
    assert len(mine.get(f"/api/outreach/conversations/{chat['id']}").json()["state"]["drafts"]) == 2
    assert mine.patch(f"/api/outreach/conversations/{chat['id']}", json={"title": "AQR security lead"}).json()["title"] == "AQR security lead"

    other = login_as(client, 2)  # another user never sees, changes or deletes it
    assert all(c["id"] != chat["id"] for c in other.get("/api/outreach/conversations").json())
    assert other.get(f"/api/outreach/conversations/{chat['id']}").status_code == 404
    assert other.delete(f"/api/outreach/conversations/{chat['id']}").status_code == 404

    mine = login_as(client, 1)
    assert mine.delete(f"/api/outreach/conversations/{chat['id']}").status_code == 204
    assert mine.get(f"/api/outreach/conversations/{chat['id']}").status_code == 404


def test_a_new_prospect_continues_the_angle_and_statistic_rotation(client, monkeypatch):
    async def broken_model(_dynamic):
        raise ValueError("unusable reply")

    monkeypatch.setattr(outreach, "generate_with_model", broken_model)
    profile = "Rahul Verma\nDirector of IT Infrastructure at Northwind Logistics\nnorthwind.io"
    ask = {"command_code": "AI1", "timezone": "UTC", "selected_angle": ANGLES[0], "linkedin_profile_data": profile,
           "sender_name": "Ravi Kumar", "sender_company": "SRS Consulting"}
    first = client.post("/api/outreach/generate", json=ask).json()
    assert first["angle"] == ANGLES[0]
    client.post("/api/outreach/conversations", json={"prospect_name": "Rahul Verma", "company": "Northwind", "state": {
        "drafts": [{"command_code": "AI1", "angle": first["angle"], "stat_id": first["stat_id"],
                    "created_at": "2026-12-08T10:00:00Z"}]}})
    # the next prospect's chat starts again from the first angle, but the server continues the rotation
    second = client.post("/api/outreach/generate", json={**ask, "linkedin_profile_data": profile.replace("Rahul", "Asha")})
    assert second.status_code == 200, second.text
    assert second.json()["angle"] == ANGLES[1]
    assert second.json()["stat_id"] != first["stat_id"]


def test_follow_up_subject_refers_back_with_domain_and_title(client, monkeypatch):
    async def broken_model(_dynamic):
        raise ValueError("unusable reply")

    monkeypatch.setattr(outreach, "generate_with_model", broken_model)
    response = client.post("/api/outreach/generate", json={
        "command_code": "AI2", "timezone": "UTC", "selected_angle": ANGLES[3], "previous_angle": ANGLES[0],
        "used_stats": [0], "previous_message": "Hi Rahul, an earlier note.",
        "linkedin_profile_data": "Rahul Verma\nDirector of IT Infrastructure at Northwind Logistics\nnorthwind.io",
        "sender_name": "Ravi Kumar", "sender_company": "SRS Consulting"})
    subject = response.json()["subject"]
    assert subject.startswith("northwind.io: ") and "Infrastructure" in subject
    assert any(opener in subject for opener in outreach.FOLLOW_UP_OPENERS)


def test_linkedin_messages_keep_one_value_point_under_90_words():
    for command in ("AI3", "AI4"):
        value = context(command)
        value["angle_to_use"] = ANGLES[1]
        value["prospect_profile"].update(first_name="Rahul", job_title="Director of IT Infrastructure",
                                         company="Northwind Logistics")
        long_line = "We help infrastructure leaders connect new AI capabilities to the platforms, tools and processes " \
                    "their teams already rely on every day."
        pieces = {"connection_line": "Your work leading infrastructure at Northwind Logistics across many regions stood out to me.",
                  "reference_line": "Following up on my earlier message about your infrastructure work at Northwind.",
                  "value_line": long_line}
        _, body = outreach.build_message(pieces, value, 1, STATS[1])
        assert outreach.word_count(body) < 90
        assert long_line in body or outreach.SHORT_VALUE_LINES[ANGLES[1]] in body


def test_a_typed_company_website_is_cleaned_and_regenerates_the_same_draft(client, monkeypatch):
    assert outreach.clean_domain("https://www.AQR.com/about?x=1") == "aqr.com"
    assert outreach.clean_domain("AQR Capital") == "" and outreach.clean_domain("") == ""

    async def broken_model(_dynamic):
        raise ValueError("unusable reply")

    monkeypatch.setattr(outreach, "generate_with_model", broken_model)
    ask = {"command_code": "AI1", "timezone": "UTC", "selected_angle": ANGLES[3],
           "linkedin_profile_data": "Rahul Verma\nDirector of IT Infrastructure at Northwind Logistics",
           "sender_name": "Ravi Kumar", "sender_company": "SRS Consulting"}
    first = client.post("/api/outreach/generate", json=ask).json()
    assert first["missing_site"] is True and "Enter it below" in first["notes"][0]
    # the website typed under the draft: the same angle, and the subject now carries the domain
    again = client.post("/api/outreach/generate", json={
        **ask, "regenerate": True, "company_domain": "https://www.Northwind.io/", "prospect_name": "Rahul Verma",
        "prospect_first_name": "Rahul", "prospect_title": first["prospect"]["title"],
        "prospect_company": first["prospect"]["company"], "used_stats": []}).json()
    assert again["missing_site"] is False and again["notes"] == []
    assert again["angle"] == first["angle"] == ANGLES[3]
    assert again["subject"].startswith("northwind.io: ")
