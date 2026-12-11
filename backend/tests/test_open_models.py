"""Open-source models beyond Qwen: the AI Assistant, lead email drafts and campaign drafts work with any open model,
through Ollama or any OpenAI-compatible server (vLLM, LM Studio, llama.cpp, LocalAI...). Models and servers are
MOCKED (no model runs). All data is made up."""
import json

import httpx
import pytest

from app import ai_email, assistant, local_ai
from conftest import login_as
from test_ai_email import isolate_key_configuration, model_reply, record, request  # noqa: F401 (fixtures)
from test_assistant_ollama import Reply, ollama  # noqa: F401 (fixture)

LEAD = {"first_name": "Mohan", "last_name": "Reddy", "company": "Orbit Synthetic", "email": "mohan@orbit.example",
        "source": "Referral"}
ASK = {"message": "Create a lead Mohan Reddy at Orbit Synthetic"}
DONE = "Created lead Mohan Reddy (Orbit Synthetic)."
TOOLS = {"create_lead", "crm_report"}


# ---------- tool calls written as text, by model family ----------

@pytest.mark.parametrize("family, content", [
    ("Hermes / Qwen", '<tool_call>{"name": "create_lead", "arguments": {"company": "Orbit"}}</tool_call>'),
    ("Qwen XML", "<tool_call><function=create_lead><parameter=company>Orbit</parameter></function></tool_call>"),
    ("Llama 3.1 python_tag", '<|python_tag|>{"name": "create_lead", "parameters": {"company": "Orbit"}}'),
    ("Llama 3.1 function tag", '<function=create_lead>{"company": "Orbit"}</function>'),
    ("Mistral", '[TOOL_CALLS] [{"name": "create_lead", "arguments": {"company": "Orbit"}}]'),
    ("bare JSON", '{"name": "create_lead", "parameters": {"company": "Orbit"}}'),
    ("JSON in a fence", '```json\n{"name": "create_lead", "arguments": "{\\"company\\": \\"Orbit\\"}"}\n```'),
    ("OpenAI-style function", '{"type": "function", "function": {"name": "create_lead", "arguments": {"company": "Orbit"}}}'),
])
def test_every_common_tool_call_format_is_read(family, content):
    calls, rest = local_ai.text_tool_calls(content, TOOLS)
    assert calls == [{"name": "create_lead", "arguments": {"company": "Orbit"}}], family
    assert rest == ""


@pytest.mark.parametrize("content", [
    'Their contact is {"name": "Ravi", "arguments": "none"}.',               # JSON that names no CRM tool
    '{"name": "delete_everything", "arguments": {}}',                         # a tool the model wasn't given
    "Here is how a call looks: [TOOL_CALLS] but nothing after it.",
])
def test_ordinary_text_is_never_taken_for_an_action(content):
    calls, rest = local_ai.text_tool_calls(content, TOOLS)
    assert calls == [] and rest == content


@pytest.mark.parametrize("text", ["<thinking>plan</thinking>Answer", "<reasoning>plan</reasoning>Answer",
                                  "plan\n</thinking>\nAnswer", "<think>plan</think>Answer"])
def test_reasoning_tags_of_other_models_are_removed(text):
    assert local_ai.without_thinking(text) == "Answer"


def test_llama_on_ollama_creates_a_lead_from_a_python_tag(client, ollama, monkeypatch):
    monkeypatch.setenv("OLLAMA_MODEL", "llama3.1:8b")
    script, _ = ollama
    script += [{"role": "assistant", "content": "<|python_tag|>" + json.dumps({"name": "create_lead", "parameters": LEAD})},
               {"role": "assistant", "content": DONE}]
    res = client.post("/api/assistant/chat", json=ASK)
    assert res.status_code == 200, res.text
    assert res.json()["reply"] == DONE and res.json()["links"][0]["name"] == "Mohan Reddy"


# ---------- an OpenAI-compatible server (vLLM, LM Studio, llama.cpp...) ----------

@pytest.fixture
def server(monkeypatch):
    """The assistant on an OpenAI-compatible server; each item in `script` is its next message (or a Reply)."""
    for name in ("OPENAI_API_KEY", "OLLAMA_MODEL", "LLM_API_KEY", "EMAIL_DRAFT_MODE", "OLLAMA_EMAIL_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ASSISTANT_PROVIDER", "openai_compatible")
    monkeypatch.setenv("LLM_BASE_URL", "http://vllm.synthetic:8000/v1/")
    monkeypatch.setenv("LLM_MODEL", "mistralai/Mistral-7B-Instruct-v0.3")
    script, sent = [], []

    def post(url, json=None, timeout=None, headers=None, **kw):
        sent.append((url, json, headers or {}, timeout))
        step = script.pop(0)
        return step if isinstance(step, Reply) else Reply(200, {"choices": [{"message": step}]})

    monkeypatch.setattr(assistant.httpx, "post", post)
    return script, sent


def test_the_assistant_runs_on_an_openai_compatible_server(client, server):
    script, sent = server
    assert client.get("/api/assistant/status").json() == {
        "enabled": True, "model": "mistralai/Mistral-7B-Instruct-v0.3", "provider": "openai_compatible"}
    script += [{"role": "assistant", "content": "[TOOL_CALLS] " + json.dumps([{"name": "create_lead", "arguments": LEAD}])},
               {"role": "assistant", "content": DONE}]
    res = client.post("/api/assistant/chat", json=ASK)
    assert res.status_code == 200, res.text
    assert res.json()["reply"] == DONE and res.json()["links"][0]["type"] == "Lead"
    url, body, headers, timeout = sent[0]
    assert url == "http://vllm.synthetic:8000/v1/chat/completions" and body["model"] == "mistralai/Mistral-7B-Instruct-v0.3"
    assert "Authorization" not in headers  # local servers need no key
    assert timeout.read == 300 and timeout.connect == 10


def test_a_server_api_key_is_sent_when_set(client, server, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-key")
    script, sent = server
    script.append({"role": "assistant", "content": "You have no open leads."})
    client.post("/api/assistant/chat", json={"message": "How many open leads do I have?"})
    assert sent[0][2] == {"Authorization": "Bearer synthetic-key"}


def test_a_model_without_tool_calling_is_explained(client, server):
    script, _ = server
    script.append(Reply(400, {"error": {"message": '"auto" tool choice requires --enable-auto-tool-choice'}}))
    res = client.post("/api/assistant/chat", json={"message": "How many open leads do I have?"})
    assert res.status_code == 502 and "doesn't support tool calling" in res.json()["detail"]


def test_an_unknown_model_on_the_server_is_explained(client, server):
    script, _ = server
    script.append(Reply(404, {"error": {"message": "model not found"}}))
    res = client.post("/api/assistant/chat", json={"message": "How many open leads do I have?"})
    assert res.status_code == 502 and "Check LLM_MODEL" in res.json()["detail"]


def test_provider_defaults(monkeypatch):
    for name in ("OPENAI_API_KEY", "OLLAMA_MODEL", "ASSISTANT_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LLM_BASE_URL", "http://lmstudio.synthetic:1234/v1")
    monkeypatch.setenv("LLM_MODEL", "google/gemma-3-12b")
    assert assistant.settings()["provider"] == "openai_compatible" and assistant.enabled()
    monkeypatch.setenv("OLLAMA_MODEL", "llama3.1:8b")  # Ollama comes first when both are set
    assert assistant.settings()["provider"] == "ollama"
    monkeypatch.setenv("ASSISTANT_PROVIDER", "openai_compatible")
    assert assistant.settings()["provider"] == "openai_compatible"


# ---------- email drafting on an OpenAI-compatible server ----------

@pytest.fixture
def drafting(monkeypatch):
    """Email drafting on an OpenAI-compatible server; `replies` are its next responses (status, body)."""
    monkeypatch.setenv("EMAIL_DRAFT_MODE", "openai_compatible")
    monkeypatch.setenv("LLM_BASE_URL", "http://lmstudio.synthetic:1234/v1")
    monkeypatch.setenv("LLM_MODEL", "meta-llama-3.1-8b-instruct")
    monkeypatch.delenv("LLM_EMAIL_MODEL", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setattr(ai_email, "api_key", lambda: "")
    replies, sent = [], []
    real_client = httpx.AsyncClient

    def handler(req):
        body = json.loads(req.content)
        sent.append((str(req.url), body, dict(req.headers)))
        if body["messages"][0]["content"] == ai_email.SCOPE_INSTRUCTIONS:
            return httpx.Response(200, json=chat('{"scope": "crm_email"}'))
        status, reply = replies.pop(0)
        return httpx.Response(status, json=reply)

    monkeypatch.setattr(ai_email.httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    return replies, sent


def chat(content, finish="stop"):
    return {"choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": finish}]}


def test_lead_email_drafting_on_an_openai_compatible_server(client, record, drafting):
    replies, sent = drafting
    replies.append((200, chat("Sure! Here's the email:\n```json\n" + model_reply(
        "Demo availability", "Hi Jack,\n\nWhen would you be free for a demo?") + "\n```")))
    res = client.post("/api/emails/draft", json=request(record))
    assert res.status_code == 200, res.text
    assert res.json()["subject"] == "Demo availability" and "free for a demo" in res.json()["body"]
    url, body, headers = sent[-1]
    assert url == "http://lmstudio.synthetic:1234/v1/chat/completions" and body["model"] == "meta-llama-3.1-8b-instruct"
    assert body["response_format"]["type"] == "json_schema" and "authorization" not in headers


def test_json_schema_mode_can_be_turned_off_for_a_server_that_stalls_on_it(client, record, drafting, monkeypatch):
    # a setting, not the model's name: any model on a server that stalls compiling schemas (LLM_JSON_SCHEMA=off)
    monkeypatch.setenv("LLM_MODEL", "qwen2.5:7b-instruct")
    monkeypatch.setenv("LLM_JSON_SCHEMA", "off")
    replies, sent = drafting
    replies.append((200, chat(model_reply("Demo availability", "Hi Jack,\n\nWhen would you be free for a demo?"))))
    response = client.post("/api/emails/draft", json=request(record))
    assert response.status_code == 200, response.text
    assert "response_format" not in sent[-1][1]


def test_a_server_without_json_schema_support_still_drafts(client, record, drafting):
    replies, sent = drafting
    replies += [(400, {"error": "response_format json_schema is not supported"}),
                (200, chat(model_reply("Demo availability", "Hi Jack,\n\nWhen would you be free for a demo?")))]
    res = client.post("/api/emails/draft", json=request(record))
    assert res.status_code == 200, res.text
    assert "response_format" not in sent[-1][1]


def test_a_reply_without_json_is_asked_for_again(client, record, drafting):
    replies, sent = drafting
    replies += [(200, chat("Hi Jack, when would you be free for a demo?")),
                (200, chat(model_reply("Demo availability", "Hi Jack,\n\nWhen would you be free for a demo?")))]
    assert client.post("/api/emails/draft", json=request(record)).status_code == 200
    assert sent[-1][1]["temperature"] == 0


def test_campaign_drafting_on_an_openai_compatible_server(client, drafting, monkeypatch):
    monkeypatch.setenv("LLM_EMAIL_MODEL", "qwen2.5-7b-instruct")
    replies, sent = drafting
    replies.append((200, chat(model_reply("A quick demo for [Company Name]",
                                          "Hello there,\n\nWould [Company Name] like a demo?\n\nBest regards,\nJohn"))))
    res = client.post("/api/campaigns/draft", json={"instructions": "Invite them to a 20-minute demo"})
    assert res.status_code == 200, res.text
    assert res.json()["subject"] == "A quick demo for {company}"
    assert res.json()["body"] == "Hi {full_name},\n\nWould {company} like a demo?\n\nBest regards,\n{sender_name}"
    assert sent[-1][1]["model"] == "qwen2.5-7b-instruct"


def test_email_drafting_mode_defaults(monkeypatch):
    monkeypatch.delenv("EMAIL_DRAFT_MODE", raising=False)
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    monkeypatch.delenv("OLLAMA_EMAIL_MODEL", raising=False)
    monkeypatch.setattr(ai_email, "api_key", lambda: "")
    monkeypatch.setenv("LLM_BASE_URL", "http://vllm.synthetic:8000/v1")
    monkeypatch.setenv("LLM_MODEL", "granite-3.3-8b-instruct")
    assert ai_email.mode() == "openai_compatible" and ai_email.configured()


# ---------- the setup check ----------

def test_the_admin_can_check_an_openai_compatible_server(client, monkeypatch):
    for name in ("OPENAI_API_KEY", "OLLAMA_MODEL", "OLLAMA_EMAIL_MODEL", "EMAIL_DRAFT_MODE", "LLM_EMAIL_MODEL", "LLM_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ai_email, "api_key", lambda: "")
    monkeypatch.setenv("ASSISTANT_PROVIDER", "openai_compatible")
    monkeypatch.setenv("LLM_BASE_URL", "http://vllm.synthetic:8000/v1")
    monkeypatch.setenv("LLM_MODEL", "Qwen/Qwen2.5-7B-Instruct")
    listed = ["Qwen/Qwen2.5-7B-Instruct"]
    monkeypatch.setattr(local_ai.httpx, "get", lambda url, headers=None, timeout=None: Reply(200, {"data": [{"id": m} for m in listed]}))
    check = login_as(client, 3).get("/api/assistant/status", params={"check": True}).json()["check"]
    assert check["ok"] and check["assistant"]["ok"] and check["email_drafting"]["ok"]
    listed[:] = ["meta-llama/Llama-3.1-8B-Instruct"]
    check = client.get("/api/assistant/status", params={"check": True}).json()["check"]
    assert not check["ok"] and "doesn't list the model Qwen/Qwen2.5-7B-Instruct" in check["assistant"]["problems"][0]

    def down(url, headers=None, timeout=None):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(local_ai.httpx, "get", down)
    problems = client.get("/api/assistant/status", params={"check": True}).json()["check"]["assistant"]["problems"]
    assert "could not be reached at http://vllm.synthetic:8000/v1" in problems[0]


# ---------- speed: the instructions stay the same between messages ----------

def test_the_instructions_are_identical_between_messages_so_servers_reuse_them(client, ollama, monkeypatch):
    """The current time goes with the user's latest message, not in the instructions: Ollama (and vLLM, llama.cpp)
    reuse their work on identical instructions and tools instead of reading ~6,000 tokens again each time."""
    from datetime import datetime as real_datetime

    monkeypatch.setenv("ASSISTANT_TOOL_ROUTING", "off")  # the same tools both times (routing has its own tests)
    script, sent = ollama
    script += [{"role": "assistant", "content": "You have no open leads."},
               {"role": "assistant", "content": "Still none."}]
    client.post("/api/assistant/chat", json={"message": "How many open leads do I have?"})

    class Later(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return real_datetime(2031, 5, 6, 10, 42, tzinfo=tz)

    monkeypatch.setattr(assistant, "datetime", Later)
    client.post("/api/assistant/chat", json={"message": "And now?"})
    first, second = sent[0][1], sent[1][1]
    assert first["messages"][0] == second["messages"][0]  # the same instructions, minutes apart
    assert first["tools"] == second["tools"] and first["options"]["num_ctx"] == second["options"]["num_ctx"]
    assert second["messages"][-1]["content"].startswith("And now?\n\n[Now: Tuesday, 06 May 2031, 10:42 AM")


def test_email_drafting_uses_the_assistants_context_size(monkeypatch):
    """A different context size makes Ollama reload the model: drafting and the assistant share one."""
    monkeypatch.setenv("OLLAMA_NUM_CTX", "12288")
    assert local_ai.num_ctx() == 12288
    import inspect
    source = inspect.getsource(ai_email)
    assert '"num_ctx": 8192' not in source and source.count("local_ai.num_ctx()") == 3
