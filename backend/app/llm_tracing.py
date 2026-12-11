"""Langfuse tracing of every AI model call (lead emails, campaign drafts, AI Outreach, the AI Assistant).

Off unless both keys are set; then each model call is one "generation" in Langfuse with the model, the prompt and the
reply, the time taken, token counts, errors, which feature asked (draft, campaign, outreach...) and which CRM user.
SalesTrack's own screens don't change: the numbers are on the Langfuse website (Tracing, Dashboards).

Settings (environment variables):
  LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY   the project's API keys (Langfuse > Settings > API Keys)
  LANGFUSE_BASE_URL         https://cloud.langfuse.com (EU, default), https://us.cloud.langfuse.com (US), or your
                            own server's address when self-hosting
  LANGFUSE_CAPTURE_CONTENT  true (default): prompts and replies are sent to Langfuse. false: only the model, timing,
                            tokens and errors (no lead names, emails or message text leave SalesTrack)
  LANGFUSE_TRACING_ENVIRONMENT  e.g. development or production, to tell the traces apart (default: development)
  LANGFUSE_TRACING          false turns tracing off without removing the keys

Tracing never changes an AI request or its answer: if Langfuse is down or misconfigured, the call goes on as usual and
the problem is logged once. Traces are sent in the background (the SDK batches them), so requests don't wait for it.
"""
import contextvars
import logging
import os
from contextlib import contextmanager

from app import logs

log = logging.getLogger("crm.ai")

_client = None
_tried = False
# the generation being recorded in this request (so usage() can add the token counts from the model's reply)
_current: contextvars.ContextVar = contextvars.ContextVar("llm_generation", default=None)
# the AI Assistant's conversation, so all of its model calls group as one Langfuse session
_session: contextvars.ContextVar[str | None] = contextvars.ContextVar("llm_session", default=None)


def _on(name: str, default: bool = True) -> bool:
    value = os.getenv(name, "").strip().lower()
    return default if not value else value not in ("false", "0", "no", "off")


def enabled() -> bool:
    return (bool(os.getenv("LANGFUSE_PUBLIC_KEY", "").strip() and os.getenv("LANGFUSE_SECRET_KEY", "").strip())
            and _on("LANGFUSE_TRACING"))


def capture_content() -> bool:
    return _on("LANGFUSE_CAPTURE_CONTENT")


def client():
    """The Langfuse client (made once), or None when tracing is off or the SDK can't start."""
    global _client, _tried
    if not enabled():
        return None
    if not _tried:
        _tried = True
        try:
            from langfuse import Langfuse

            # keys and LANGFUSE_BASE_URL are read from the environment by the SDK
            _client = Langfuse(environment=os.getenv("LANGFUSE_TRACING_ENVIRONMENT", "").strip() or "development")
            log.info("langfuse tracing on base_url=%s content=%s", os.getenv("LANGFUSE_BASE_URL", "https://cloud.langfuse.com"),
                     "on" if capture_content() else "off")
        except Exception as exc:  # no package, bad settings: AI keeps working without tracing
            log.warning("langfuse tracing off error=%s", exc.__class__.__name__)
            _client = None
    return _client


def reset() -> None:
    """Forget the client (tests, or after the settings change)."""
    global _client, _tried
    _client, _tried = None, False


def shutdown() -> None:
    """Sends what is still waiting (on API shutdown)."""
    if _client is not None:
        try:
            _client.shutdown()
        except Exception:
            pass


def set_session(session_id) -> None:
    _session.set(str(session_id) if session_id else None)


def _user() -> tuple[str | None, str]:
    try:
        from app.security import _acting

        acting = _acting.get()
        return (str(acting.id), acting.role) if acting else (None, "")
    except Exception:
        return None, ""


@contextmanager
def generation(name: str, *, model: str, provider: str, input=None, parameters: dict | None = None):
    """Records one model call: `with generation("draft", model=..., provider="ollama", input=messages):`.
    Inside it, output() sets the reply and usage() adds token counts. An error raised inside is recorded and raised
    again unchanged."""
    lf = client()
    if lf is None:
        yield None
        return
    user_id, role = _user()
    try:
        from langfuse import propagate_attributes

        attributes = propagate_attributes(
            user_id=user_id, session_id=_session.get(), trace_name=f"salestrack.{name}", tags=[name, provider],
            metadata={"feature": name, "provider": provider, "role": role or "-", "request_id": logs.request_id.get()})
        observation = lf.start_as_current_observation(
            as_type="generation", name=name, model=model or "unknown",
            input=input if capture_content() else None,
            model_parameters={k: v for k, v in (parameters or {}).items() if isinstance(v, (str, int, float, bool))} or None,
            metadata={"provider": provider})
    except Exception as exc:
        log.warning("langfuse trace not started error=%s", exc.__class__.__name__)
        yield None
        return
    with attributes, observation as gen:
        state = {"gen": gen, "usage": {}}
        token = _current.set(state)
        try:
            yield gen
        except BaseException as exc:
            detail = getattr(exc, "detail", None) or exc.__class__.__name__
            _safe(gen.update, level="ERROR", status_message=str(detail)[:500])
            raise
        finally:
            if state["usage"]:
                _safe(gen.update, usage_details=state["usage"])
            _current.reset(token)


def output(value) -> None:
    """The model's reply for the current generation (left out when LANGFUSE_CAPTURE_CONTENT=false)."""
    state = _current.get()
    if state and capture_content():
        _safe(state["gen"].update, output=value)


def usage(response) -> None:
    """Adds the token counts in a model server's reply (Ollama, OpenAI Chat Completions or Responses) to the current
    generation; a retried request adds its own."""
    state = _current.get()
    if not state:
        return
    try:
        data = response.json()
    except Exception:
        return
    if not isinstance(data, dict):
        return
    if "prompt_eval_count" in data or "eval_count" in data:  # Ollama
        counts = {"input": data.get("prompt_eval_count") or 0, "output": data.get("eval_count") or 0}
    else:
        raw = data.get("usage") or {}
        if not isinstance(raw, dict):
            return
        counts = {"input": raw.get("prompt_tokens", raw.get("input_tokens")) or 0,
                  "output": raw.get("completion_tokens", raw.get("output_tokens")) or 0}
    for key, value in counts.items():
        if isinstance(value, int) and value > 0:
            state["usage"][key] = state["usage"].get(key, 0) + value


def _safe(method, **kwargs) -> None:
    try:
        method(**kwargs)
    except Exception:
        pass
