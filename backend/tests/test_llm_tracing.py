"""Langfuse tracing of AI calls (app/llm_tracing.py): off without keys, and with them one generation per model call
with the model, prompt, reply, tokens, feature and user. Spans go to an in-memory exporter: nothing leaves the test."""
import asyncio

import httpx
import pytest
from fastapi import HTTPException
from langfuse import Langfuse
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import ai_email, assistant, llm_tracing
from app.security import Acting, _acting

PAYLOAD = {"model": "llama3.1:8b", "messages": [{"role": "user", "content": "Write to Maya at Northwind"}],
           "format": {"type": "object"}, "options": {"temperature": 0.2, "num_predict": 1200}}
OLLAMA_REPLY = {"done": True, "message": {"content": '{"subject": "Hello", "body": "Hi Maya"}'},
                "prompt_eval_count": 120, "eval_count": 30}


class FakeClient:
    def __init__(self, timeout=None):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, headers=None, json=None):
        return httpx.Response(200, json=OLLAMA_REPLY)


@pytest.fixture
def ollama(monkeypatch):
    monkeypatch.setenv("EMAIL_DRAFT_MODE", "ollama")
    monkeypatch.setattr(ai_email.httpx, "AsyncClient", FakeClient)


_memory = {}


def memory_client():
    """One Langfuse client for these tests (the SDK keeps one client per public key), exporting to memory."""
    if not _memory:
        exporter = InMemorySpanExporter()
        _memory["pair"] = (Langfuse(public_key="pk-lf-synthetic", secret_key="sk-lf-synthetic",
                                    base_url="http://127.0.0.1:9", span_exporter=exporter,
                                    tracer_provider=TracerProvider()), exporter)
    return _memory["pair"]


@pytest.fixture
def traced(monkeypatch):
    """Tracing on, into memory."""
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-synthetic")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-synthetic")
    monkeypatch.delenv("LANGFUSE_CAPTURE_CONTENT", raising=False)
    client, exporter = memory_client()
    exporter.clear()
    monkeypatch.setattr(llm_tracing, "_client", client)
    monkeypatch.setattr(llm_tracing, "_tried", True)

    def spans():
        client.flush()
        return [dict(s.attributes, _name=s.name) for s in exporter.get_finished_spans()]
    return spans


def draft():
    return asyncio.run(ai_email.provider_text("http://ollama.test/api/chat", dict(PAYLOAD), "", True, "campaign"))


def test_tracing_is_off_without_keys(ollama, monkeypatch):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    llm_tracing.reset()
    assert llm_tracing.client() is None
    assert '"Hi Maya"' in draft()  # the draft is unchanged


def test_a_draft_is_one_generation_with_model_prompt_reply_and_tokens(traced, ollama):
    token = _acting.set(Acting(id=7, role="Salesperson", full_name="Ravi", email="ravi@example.test",
                               permissions=frozenset(), session_id=1))
    try:
        reply = draft()
    finally:
        _acting.reset(token)
    [span] = traced()
    assert span["_name"] == "campaign" and span["langfuse.observation.type"] == "generation"
    assert span["langfuse.observation.model.name"] == "llama3.1:8b"
    assert "Northwind" in span["langfuse.observation.input"]
    assert span["langfuse.observation.output"] == reply
    assert span["langfuse.observation.usage_details"] == '{"input": 120, "output": 30}'
    assert span["langfuse.trace.name"] == "salestrack.campaign"
    assert span["langfuse.trace.tags"] == ("campaign", "ollama")
    assert span["user.id"] == "7"


def test_content_can_be_left_out(traced, ollama, monkeypatch):
    monkeypatch.setenv("LANGFUSE_CAPTURE_CONTENT", "false")
    draft()
    [span] = traced()
    assert "langfuse.observation.input" not in span and "langfuse.observation.output" not in span
    assert span["langfuse.observation.usage_details"] == '{"input": 120, "output": 30}'  # timing and tokens stay


def test_a_failed_call_is_recorded_as_an_error_and_raised_unchanged(traced, ollama, monkeypatch):
    async def down(*args, **kwargs):
        raise HTTPException(504, "AI drafting took too long.")
    monkeypatch.setattr(ai_email, "_provider_text", down)
    with pytest.raises(HTTPException) as err:
        draft()
    assert err.value.status_code == 504
    [span] = traced()
    assert span["langfuse.observation.level"] == "ERROR"
    assert span["langfuse.observation.status_message"] == "AI drafting took too long."


def test_a_broken_langfuse_never_stops_the_ai(ollama, monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-synthetic")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-synthetic")

    class Broken:
        def start_as_current_observation(self, **kwargs):
            raise RuntimeError("synthetic: langfuse unavailable")
    monkeypatch.setattr(llm_tracing, "_client", Broken())
    monkeypatch.setattr(llm_tracing, "_tried", True)
    assert '"Hi Maya"' in draft()


def test_each_assistant_model_call_is_recorded_with_its_tool_calls(traced, monkeypatch):
    monkeypatch.setattr(assistant, "settings", lambda: {"provider": "ollama", "model": "qwen2.5:7b-instruct"})
    reply = {"role": "assistant", "content": "",
             "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "search_leads", "arguments": "{}"}}]}
    monkeypatch.setattr(assistant, "call_ollama", lambda cfg, messages: reply)
    llm_tracing.set_session("assistant-12")
    try:
        assert assistant.call_model([{"role": "user", "content": "Show my leads"}]) == reply
    finally:
        llm_tracing.set_session(None)
    [span] = traced()
    assert span["_name"] == "assistant" and span["langfuse.observation.model.name"] == "qwen2.5:7b-instruct"
    assert "search_leads" in span["langfuse.observation.output"]
    assert span["session.id"] == "assistant-12"


def test_usage_reads_openai_and_responses_replies():
    state = {"gen": None, "usage": {}}
    token = llm_tracing._current.set(state)
    try:
        llm_tracing.usage(httpx.Response(200, json={"usage": {"prompt_tokens": 10, "completion_tokens": 4}}))
        llm_tracing.usage(httpx.Response(200, json={"usage": {"input_tokens": 5, "output_tokens": 2}}))
        llm_tracing.usage(httpx.Response(200, text="not json"))
    finally:
        llm_tracing._current.reset(token)
    assert state["usage"] == {"input": 15, "output": 6}  # a retried request adds its own tokens
