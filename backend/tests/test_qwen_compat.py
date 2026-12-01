"""Qwen 3.5 9B through Ollama (Phase 2 issue 5): the AI Assistant, lead email drafting and campaign drafting work with
the quirks Qwen 3.5 shows on Ollama (app/local_ai.py), errors are clear, and the setup can be checked.
Ollama is MOCKED (no model runs). All data is made up."""
import json

import httpx
import pytest

from app import ai_email, local_ai
from conftest import login_as
from test_ai_email import isolate_key_configuration, model_reply, provider, record, request  # noqa: F401 (fixtures)
from test_assistant_ollama import Reply, ollama  # noqa: F401 (fixture)


# ---------- reading Qwen's replies ----------

@pytest.mark.parametrize("text", [
    '{"scope": "crm_email"}',
    '<think>The user wants an email.</think>{"scope": "crm_email"}',
    '<think>The user wants an email.</think>\n```json\n{"scope": "crm_email"}\n```',
    'The user wants an email.\n</think>\n\n{"scope": "crm_email"}',          # reasoning without its opening tag
    'Here is the JSON you asked for:\n{"scope": "crm_email"}\nHope this helps!',
])
def test_the_json_is_found_in_whatever_qwen_wraps_it_in(text):
    assert json.loads(local_ai.json_text(text)) == {"scope": "crm_email"}


def test_an_unclosed_think_block_leaves_nothing():
    assert local_ai.without_thinking("<think>still reasoning when it stopped") == ""
    assert local_ai.json_text("<think>still reasoning") == ""


def test_tool_calls_written_as_text_are_read_in_both_formats():
    hermes = 'Sure.\n<tool_call>\n{"name": "crm_report", "arguments": {"period": "this_month"}}\n</tool_call>'
    calls, rest = local_ai.text_tool_calls(hermes)
    assert calls == [{"name": "crm_report", "arguments": {"period": "this_month"}}] and rest == "Sure."
    xml = ("<tool_call>\n<function=create_lead>\n<parameter=first_name>\nMohan\n</parameter>\n"
           "<parameter=employees>\n120\n</parameter>\n</function>\n</tool_call>")
    calls, rest = local_ai.text_tool_calls(xml)
    assert calls == [{"name": "create_lead", "arguments": {"first_name": "Mohan", "employees": 120}}] and rest == ""
    assert local_ai.text_tool_calls("Just a normal answer.") == ([], "Just a normal answer.")


# ---------- AI Assistant ----------

def test_a_tool_call_qwen_prints_as_text_is_still_run(client, ollama):
    script, _ = ollama
    script += [
        {"role": "assistant", "content": (
            "<tool_call>\n<function=create_lead>\n<parameter=first_name>\nMohan\n</parameter>\n"
            "<parameter=last_name>\nReddy\n</parameter>\n<parameter=company>\nOrbit Synthetic\n</parameter>\n"
            "<parameter=email>\nmohan@orbit.example\n</parameter>\n<parameter=source>\nReferral\n</parameter>\n"
            "</function>\n</tool_call>")},
        {"role": "assistant", "content": "Created lead Mohan Reddy (Orbit Synthetic)."},
    ]
    res = client.post("/api/assistant/chat", json={"message": "Create a lead Mohan Reddy at Orbit Synthetic"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["reply"] == "Created lead Mohan Reddy (Orbit Synthetic)." and "<tool_call>" not in body["reply"]
    assert body["links"][0]["type"] == "Lead" and body["links"][0]["name"] == "Mohan Reddy"


def test_a_reasoning_only_answer_is_asked_again_then_explained(client, ollama):
    script, sent = ollama
    script += [{"role": "assistant", "content": "<think>Let me count the leads"}, {"role": "assistant", "content": "Hello!"}]
    question = {"message": "How many open leads do I have?"}
    assert client.post("/api/assistant/chat", json=question).json()["reply"] == "Hello!"
    assert sent[-1][1]["options"]["temperature"] == 0  # the second try
    script += [{"role": "assistant", "content": "<think>hmm"}, {"role": "assistant", "content": "</think>"}]
    res = client.post("/api/assistant/chat", json=question)
    assert res.status_code == 502 and "returned an empty answer" in res.json()["detail"]


def test_ollama_errors_are_clear(client, ollama):
    script, _ = ollama
    script.append(Reply(500, {"error": "model requires more system memory (9.1 GiB) than is available"}))
    res = client.post("/api/assistant/chat", json={"message": "How many open leads do I have?"})
    assert res.status_code == 502 and "enough memory" in res.json()["detail"] and "9.1" not in res.json()["detail"]


# ---------- lead email drafting ----------

@pytest.fixture
def local(provider, monkeypatch):
    monkeypatch.setenv("EMAIL_DRAFT_MODE", "ollama")
    monkeypatch.setattr(ai_email, "api_key", lambda: "")
    return provider


def ollama_reply(content):
    return {"done": True, "done_reason": "stop", "message": {"content": content}}


def test_a_draft_wrapped_in_thinking_and_a_fence_is_used(client, record, local):
    local[1]["json"] = ollama_reply("<think>Short and polite.</think>\n```json\n"
                                    + model_reply("Demo availability", "Hi Jack,\n\nWhen would you be free for a demo?")
                                    + "\n```")
    res = client.post("/api/emails/draft", json=request(record))
    assert res.status_code == 200, res.text
    assert "free for a demo" in res.json()["body"] and res.json()["subject"] == "Demo availability"
    payload = json.loads(local[0][0].content)
    assert local_ai.JSON_ONLY in payload["messages"][-1]["content"] and payload["format"] == ai_email.DRAFT_SCHEMA


def test_a_plain_text_draft_is_asked_for_once_more_in_json(client, record, monkeypatch):
    monkeypatch.setenv("EMAIL_DRAFT_MODE", "ollama")
    replies = [ollama_reply("Hi Jack, when would you be free for a demo?"),
               ollama_reply(model_reply("Demo availability", "Hi Jack,\n\nWhen would you be free for a demo?"))]
    sent = []
    real_client = httpx.AsyncClient

    def handler(req):
        if ai_email.SCOPE_INSTRUCTIONS == json.loads(req.content)["messages"][0]["content"]:
            return httpx.Response(200, json=ollama_reply('{"scope": "crm_email"}'))
        sent.append(json.loads(req.content))
        return httpx.Response(200, json=replies.pop(0))

    monkeypatch.setattr(ai_email.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    res = client.post("/api/emails/draft", json=request(record))
    assert res.status_code == 200, res.text
    assert len(sent) == 2 and sent[1]["options"]["temperature"] == 0


def test_the_email_model_falls_back_to_the_assistant_model(client, record, local, monkeypatch):
    monkeypatch.delenv("OLLAMA_EMAIL_MODEL", raising=False)
    monkeypatch.setenv("OLLAMA_MODEL", "qwen3.5:9b-q8")
    local[1]["json"] = ollama_reply(model_reply("Hello", "Hi Jack,\n\nQuick question about your demo."))
    assert client.post("/api/emails/draft", json=request(record)).status_code == 200
    assert json.loads(local[0][0].content)["model"] == "qwen3.5:9b-q8"


def test_a_missing_model_says_how_to_install_it(client, record, local, monkeypatch):
    monkeypatch.setenv("OLLAMA_EMAIL_MODEL", "qwen3.5:9b")
    local[1].update(status=404, json={"error": "model 'qwen3.5:9b' not found"})
    res = client.post("/api/emails/draft", json=request(record))
    assert res.status_code == 502 and "ollama pull qwen3.5:9b" in res.json()["detail"]


def test_with_only_a_local_model_set_drafting_uses_it(monkeypatch):
    monkeypatch.delenv("EMAIL_DRAFT_MODE", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("OLLAMA_MODEL", "qwen3.5:9b")
    assert ai_email.mode() == "ollama"
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-a-real-key")
    assert ai_email.mode() == "openai"
    monkeypatch.setenv("EMAIL_DRAFT_MODE", "sample")
    assert ai_email.mode() == "sample"


# ---------- campaign drafting (was OpenAI only) ----------

def test_campaign_drafting_works_with_the_local_model(client, local, monkeypatch):
    monkeypatch.setenv("OLLAMA_EMAIL_MODEL", "qwen3.5:9b")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama.synthetic:11434")
    local[1]["json"] = ollama_reply("<think>Invite them.</think>" + model_reply(
        "A quick demo for {company}", "Hi {First Name},\n\nWould {company} like a 20-minute demo next week?\n\nBest regards,\n{Your Name}"))
    res = client.post("/api/campaigns/draft", json={"instructions": "Invite them to a 20-minute demo next week"})
    assert res.status_code == 200, res.text
    draft = res.json()
    assert draft["subject"] == "A quick demo for {company}"
    assert draft["body"].startswith("Hi {first_name},") and draft["body"].endswith("{sender_name}")
    sent = local[0][0]
    assert str(sent.url) == "http://ollama.synthetic:11434/api/chat" and "authorization" not in sent.headers
    payload = json.loads(sent.content)
    assert payload["model"] == "qwen3.5:9b" and payload["messages"][0]["content"] == ai_email.CAMPAIGN_INSTRUCTIONS


def test_campaign_drafting_in_sample_mode_says_what_to_set(client, monkeypatch):
    monkeypatch.setenv("EMAIL_DRAFT_MODE", "sample")
    res = client.post("/api/campaigns/draft", json={"instructions": "Invite them to a demo"})
    assert res.status_code == 422 and "EMAIL_DRAFT_MODE=ollama" in res.json()["detail"]


# ---------- checking the setup ----------

def show(monkeypatch, status=200, capabilities=("completion", "tools", "thinking", "vision"), error=None):
    calls = []

    def post(url, json=None, timeout=None, **kw):
        calls.append((url, json))
        if error:
            raise error
        return Reply(status, {"capabilities": list(capabilities)} if status == 200 else {"error": "model not found"})

    monkeypatch.setattr(local_ai.httpx, "post", post)
    return calls


def test_the_admin_can_check_the_local_setup(client, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ASSISTANT_PROVIDER", raising=False)
    monkeypatch.delenv("EMAIL_DRAFT_MODE", raising=False)
    monkeypatch.delenv("OLLAMA_EMAIL_MODEL", raising=False)
    monkeypatch.setenv("OLLAMA_MODEL", "qwen3.5:9b")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama.synthetic:11434")
    calls = show(monkeypatch)
    assert login_as(client, 2).get("/api/assistant/status", params={"check": True}).status_code == 403  # Admin only
    body = login_as(client, 3).get("/api/assistant/status", params={"check": True}).json()
    assert body["check"]["ok"] is True and body["check"]["assistant"]["capabilities"][1] == "tools"
    assert body["check"]["email_drafting"]["model"] == "qwen3.5:9b"
    assert calls[0] == ("http://ollama.synthetic:11434/api/show", {"model": "qwen3.5:9b"})
    # not installed
    show(monkeypatch, status=404)
    problems = client.get("/api/assistant/status", params={"check": True}).json()["check"]["assistant"]["problems"]
    assert problems == ["The Ollama model qwen3.5:9b isn't installed. Run `ollama pull qwen3.5:9b` on the computer running "
                        "Ollama, or set the model name in .env to one from `ollama list`."]
    # no tools
    show(monkeypatch, capabilities=("completion",))
    check = client.get("/api/assistant/status", params={"check": True}).json()["check"]
    assert not check["ok"] and "can't use tools" in check["assistant"]["problems"][0] and check["email_drafting"]["ok"]
    # Ollama not running
    show(monkeypatch, error=httpx.ConnectError("refused"))
    problems = client.get("/api/assistant/status", params={"check": True}).json()["check"]["assistant"]["problems"]
    assert "could not be reached at http://ollama.synthetic:11434" in problems[0]
    # without check, the status stays as before (no call to Ollama)
    calls = show(monkeypatch)
    assert client.get("/api/assistant/status").json() == {"enabled": True, "model": "qwen3.5:9b", "provider": "ollama"}
    assert calls == []


def test_an_unreachable_ollama_fails_fast_with_a_clear_message(client, ollama, monkeypatch):
    seen = {}

    def post(url, json=None, timeout=None, **kw):
        seen["timeout"] = timeout
        raise httpx.ConnectTimeout("no answer")

    monkeypatch.setattr("app.assistant.httpx.post", post)
    res = client.post("/api/assistant/chat", json={"message": "How many open leads do I have?"})
    assert res.status_code == 502 and "could not be reached" in res.json()["detail"]
    assert seen["timeout"].connect == 10.0 and seen["timeout"].read == 300.0
