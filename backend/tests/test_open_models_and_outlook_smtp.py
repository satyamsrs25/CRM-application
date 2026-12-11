"""Any open-source model for AI Outreach and campaign drafts (no setting depends on the model's name), and the Outlook
SMTP connection (TLS with a checked certificate, password or OAuth sign-in, clear setup messages)."""
import asyncio
import json
import smtplib
import ssl

import httpx
import pytest

from app import ai_email, campaigns, local_ai, mailer
from app.routers import outreach


# ---------- open models ----------

@pytest.mark.parametrize("model", ["qwen2.5:7b-instruct", "llama3.1:8b", "mistral-nemo", "gemma3:4b"])
def test_outreach_sends_the_same_request_for_every_model(monkeypatch, model):
    monkeypatch.setenv("EMAIL_DRAFT_MODE", "ollama")
    monkeypatch.setenv("OLLAMA_EMAIL_MODEL", model)
    monkeypatch.setenv("OLLAMA_KEEP_ALIVE", "45m")
    monkeypatch.setenv("OLLAMA_TIMEOUT_SECONDS", "480")
    monkeypatch.delenv("OLLAMA_EMAIL_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("OUTREACH_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("OUTREACH_ATTEMPTS", raising=False)
    calls = []

    async def provider_text(endpoint, payload, key, local, purpose, timeout=None):
        calls.append((payload, timeout))
        return '{"opening": "Hi"}'
    monkeypatch.setattr(ai_email, "provider_text", provider_text)
    reply = asyncio.run(outreach.ask_json("Write it.", ("opening",), "outreach", temperature=0.4, max_tokens=100))
    assert reply == {"opening": "Hi"}
    [(payload, timeout)] = calls
    assert payload["model"] == model
    assert payload["format"]["required"] == ["opening"]  # the JSON schema, whatever the model
    assert payload["keep_alive"] == "45m"  # the model stays loaded between outreach drafts
    assert timeout == 480  # the Ollama timeout, not 20 seconds


def test_a_slow_open_model_is_asked_once_not_cut_off_and_resent(monkeypatch):
    monkeypatch.setenv("EMAIL_DRAFT_MODE", "ollama")
    monkeypatch.setenv("OLLAMA_EMAIL_MODEL", "llama3.1:8b")
    monkeypatch.delenv("OUTREACH_ATTEMPTS", raising=False)
    calls = []

    async def provider_text(*args, **kwargs):
        calls.append(1)
        raise ai_email.HTTPException(504, "AI drafting took too long.")
    monkeypatch.setattr(ai_email, "provider_text", provider_text)
    with pytest.raises(ai_email.HTTPException) as err:
        asyncio.run(outreach.ask_json("Write it.", ("opening",), "outreach", temperature=0.4))
    assert err.value.status_code == 504 and len(calls) == 1


class FakeClient:
    """httpx.AsyncClient without a network: keeps the timeout and the requests, answers with `answers` in turn."""
    made: list = []

    def __init__(self, answers, timeout=None):
        self.answers, self.timeout, self.sent = list(answers), timeout, []
        FakeClient.made.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, headers=None, json=None):
        self.sent.append(json)
        return self.answers.pop(0)


def fake_client(monkeypatch, *answers):
    FakeClient.made = []
    monkeypatch.setattr(ai_email.httpx, "AsyncClient", lambda timeout=None: FakeClient(answers, timeout))


OLLAMA_OK = httpx.Response(200, json={"done": True, "message": {"content": '{"subject": "S", "body": "B"}'}})
COMPATIBLE_OK = httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                                       "message": {"content": '{"subject": "S", "body": "B"}'}}]})


def test_campaign_and_lead_drafts_wait_for_the_configured_ollama_timeout(monkeypatch):
    monkeypatch.setenv("EMAIL_DRAFT_MODE", "ollama")
    monkeypatch.setenv("OLLAMA_TIMEOUT_SECONDS", "600")
    monkeypatch.setenv("OLLAMA_EMAIL_TIMEOUT_SECONDS", "420")
    fake_client(monkeypatch, OLLAMA_OK)
    payload = {"model": "mistral-nemo", "messages": [], "format": {"type": "object"}}
    asyncio.run(ai_email.provider_text("http://ollama.test/api/chat", payload, "", True, "campaign"))
    assert FakeClient.made[0].timeout.read == 420  # was a fixed 120 seconds


@pytest.mark.parametrize("setting, sent", [("", True), ("auto", True), ("on", True), ("off", False)])
def test_openai_compatible_servers_get_the_schema_for_any_model(monkeypatch, setting, sent):
    monkeypatch.setenv("EMAIL_DRAFT_MODE", "openai_compatible")
    monkeypatch.setenv("LLM_BASE_URL", "http://llm.test/v1")
    monkeypatch.setenv("LLM_JSON_SCHEMA", setting)
    fake_client(monkeypatch, COMPATIBLE_OK)
    payload = {"model": "qwen2.5:7b-instruct", "messages": [], "format": {"type": "object"}, "options": {}}
    text = asyncio.run(ai_email.provider_text("", payload, "", True, "outreach"))
    assert json.loads(text)["subject"] == "S"
    assert ("response_format" in FakeClient.made[0].sent[0]) is sent  # no exception for the model's name


def test_a_server_without_schema_support_is_asked_again_without_it(monkeypatch):
    monkeypatch.setenv("EMAIL_DRAFT_MODE", "openai_compatible")
    monkeypatch.setenv("LLM_BASE_URL", "http://llm.test/v1")
    monkeypatch.delenv("LLM_JSON_SCHEMA", raising=False)
    fake_client(monkeypatch, httpx.Response(400, json={"error": "response_format not supported"}), COMPATIBLE_OK)
    payload = {"model": "phi4", "messages": [], "format": {"type": "object"}, "options": {}}
    asyncio.run(ai_email.provider_text("", payload, "", True, "campaign"))
    first, second = FakeClient.made[0].sent
    assert "response_format" in first and "response_format" not in second


# ---------- Outlook SMTP ----------

class RecordingSMTP:
    """smtplib.SMTP without a network: records what the connection was asked to do."""
    log: list = []

    def __init__(self, host, port, timeout=None, **kw):
        RecordingSMTP.log = [("connect", host, port)]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        RecordingSMTP.log.append(("starttls", isinstance(context, ssl.SSLContext) and context.check_hostname))

    def ehlo_or_helo_if_needed(self):
        pass

    def login(self, user, password):
        RecordingSMTP.log.append(("login", user))

    def auth(self, mechanism, answer, initial_response_ok=True):
        RecordingSMTP.log.append(("auth", mechanism, answer(), answer("error")))

    def send_message(self, msg, to_addrs=None):
        RecordingSMTP.log.append(("send", msg))


@pytest.fixture
def outlook(monkeypatch):
    for key, value in {"MAIL_PROVIDER": "smtp", "SMTP_HOST": "smtp.office365.com", "SMTP_PORT": "587",
                       "SMTP_TLS": "false", "SMTP_USER": "sales@example.test", "SMTP_PASSWORD": "synthetic",
                       "MAIL_FROM": "sales@example.test", "SMTP_AUTH": "password"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(smtplib, "SMTP", RecordingSMTP)
    return RecordingSMTP


def test_outlook_always_uses_starttls_with_a_checked_certificate(outlook):
    assert mailer.send(["lead@example.test"], "Hello", "Body") is None
    steps = [step[0] for step in outlook.log]
    assert steps == ["connect", "starttls", "login", "send"]
    assert ("starttls", True) in outlook.log  # TLS even though SMTP_TLS=false, and the certificate is checked
    msg = outlook.log[-1][1]
    assert msg["Date"] and msg["Message-ID"].endswith("@example.test>")


def test_oauth_signs_in_to_outlook_smtp_with_a_token(outlook, monkeypatch):
    monkeypatch.setenv("SMTP_AUTH", "oauth")
    monkeypatch.setattr(mailer, "smtp_token", lambda: "synthetic-token")
    result = campaigns.send_one("lead@example.test", "Hello", "Body", sender_name="Asha", reply_to="asha@example.test",
                                unsubscribe="https://crm.example.test/u/1")
    assert result.outcome == "sent", result
    [auth] = [step for step in outlook.log if step[0] == "auth"]
    assert auth[1] == "XOAUTH2"
    assert auth[2] == "user=sales@example.test\x01auth=Bearer synthetic-token\x01\x01" and auth[3] == ""
    assert not [step for step in outlook.log if step[0] == "login"]  # no password sent
    assert mailer.mode()["auth"] == "oauth"


def test_oauth_without_the_app_settings_pauses_the_campaign_with_a_clear_message(outlook, monkeypatch):
    monkeypatch.setenv("SMTP_AUTH", "oauth")
    for key in ("MS_TENANT_ID", "MS_CLIENT_ID", "MS_CLIENT_SECRET"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(mailer, "_smtp_token", {"value": "", "expires": 0.0})
    result = campaigns.send_one("lead@example.test", "Hello", "Body", sender_name="Asha", reply_to="asha@example.test",
                                unsubscribe="https://crm.example.test/u/1")
    assert result.outcome == "setup" and "MS_TENANT_ID" in result.detail


def test_outlook_refusals_are_explained():
    disabled = smtplib.SMTPAuthenticationError(535, b"5.7.139 Authentication unsuccessful, SmtpClientAuthentication "
                                                    b"is disabled for the Tenant.")
    result = campaigns.classify_smtp(disabled)
    assert result.outcome == "setup" and "SMTP_AUTH=oauth" in result.detail
    send_as = smtplib.SMTPDataError(554, b"5.2.252 SendAsDenied; sales@example.test not allowed to send as x@example.test")
    result = campaigns.classify_smtp(send_as)
    assert result.outcome == "setup" and "MAIL_FROM" in result.detail
    quota = smtplib.SMTPDataError(554, b"5.2.0 STOREDRV.Submission.Exception:SubmissionQuotaExceededException")
    result = campaigns.classify_smtp(quota)
    assert result.outcome == "retry" and result.wait == 900
    other = smtplib.SMTPDataError(554, b"5.6.0 Something else")
    assert campaigns.classify_smtp(other).outcome == "failed"


def test_other_mail_servers_keep_their_settings(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "mailpit")
    monkeypatch.setenv("SMTP_PORT", "1025")
    monkeypatch.setenv("SMTP_TLS", "false")
    monkeypatch.setenv("SMTP_USER", "")
    monkeypatch.setattr(smtplib, "SMTP", RecordingSMTP)
    assert mailer.send(["lead@example.test"], "Hello", "Body") is None
    assert [step[0] for step in RecordingSMTP.log] == ["connect", "send"]  # no TLS, no login for the test inbox
