"""Open-source models for the AI Assistant and email drafting: settings, a configuration check with clear messages,
and fixes for the ways open models answer differently from OpenAI's.

Two ways to run an open-source model (any model, not only Qwen):
1. Ollama (ASSISTANT_PROVIDER=ollama, EMAIL_DRAFT_MODE=ollama)
  OLLAMA_BASE_URL     default http://host.docker.internal:11434 (the API container reaching Ollama on your computer)
  OLLAMA_MODEL        the AI Assistant's model, e.g. qwen3.5:9b, llama3.1:8b, mistral-nemo (it must support tools)
  OLLAMA_EMAIL_MODEL  email drafting's model; when not set, OLLAMA_MODEL, then qwen3.5:9b
  OLLAMA_KEEP_ALIVE   default 30m (every request sends it, so the model stays loaded between drafts)
  OLLAMA_TIMEOUT_SECONDS        default 300: how long a request may take (a large model on a CPU is slow)
  OLLAMA_EMAIL_TIMEOUT_SECONDS  email drafts and AI Outreach; defaults to OLLAMA_TIMEOUT_SECONDS
2. Any OpenAI-compatible server: vLLM, LM Studio, llama.cpp server, LocalAI, TGI, or a hosted open-model API
   (ASSISTANT_PROVIDER=openai_compatible, EMAIL_DRAFT_MODE=openai_compatible)
  LLM_BASE_URL        the server's /v1 address, e.g. http://host.docker.internal:1234/v1 (LM Studio),
                      http://host.docker.internal:8000/v1 (vLLM), http://host.docker.internal:8080/v1 (llama.cpp)
  LLM_MODEL           the model name the server lists at /v1/models (the assistant needs one with tool calling)
  LLM_EMAIL_MODEL     email drafting's model; when not set, LLM_MODEL
  LLM_API_KEY         only if the server needs one (local servers usually don't)
  LLM_TIMEOUT_SECONDS default 300 for assistant requests
  LLM_EMAIL_TIMEOUT_SECONDS email draft timeout; defaults to LLM_TIMEOUT_SECONDS
  LLM_JSON_SCHEMA     auto (default): send the JSON schema as response_format and send again without it when the server
                      refuses it; off: never send it (for a server that stalls compiling schemas, e.g. some vLLM / TGI
                      builds); on: always send it

Lead emails, campaign drafts and AI Outreach use the same email model and the same request settings whatever the model
is: no setting depends on the model's name, so any model that `ollama list` or the server's /v1/models shows works.

Open models answer in different ways, and these are handled for all of them:
- reasoning left in the reply (<think>, <thinking>, <reasoning>, or text ending in a lone closing tag): removed.
- a tool call written as text instead of a real tool call, in the formats the main model families use: Hermes /
  Qwen <tool_call>, Qwen XML <function=...>, Llama 3.1 <|python_tag|> and <function=name>{...}</function>, Mistral
  [TOOL_CALLS], and a bare JSON {"name": ..., "arguments"/"parameters": ...}: read and run (bare JSON only when it
  names one of the CRM's tools, so ordinary text is never mistaken for an action).
- JSON drafts wrapped in fences or a preamble, or plain text when the server ignores the JSON format: the JSON is
  pulled out, and the model is asked once more when there is none.
- a model or server without a thinking switch, or without JSON-schema support: the request is sent again without it.

Seen first with Qwen 3.5 on Ollama (Ollama issues #14493, #14645, #14745):
- with "think": false, Ollama may ignore "format" (the JSON schema), so a reply can be plain text, JSON in a ```json
  fence, or JSON after a short preamble. json_text() pulls the JSON object out; the prompt also asks for JSON only.
- a reply can still carry its reasoning: "<think>...</think>", an unclosed "<think>", or text ending in a lone
  "</think>". without_thinking() removes all three.
- a tool call can come back as text in the reply instead of in tool_calls, in Hermes JSON
  (<tool_call>{"name": ..., "arguments": {...}}</tool_call>) or Qwen's XML
  (<tool_call><function=name><parameter=key>value</parameter></function></tool_call>). text_tool_calls() reads both,
  so the action is run instead of the raw markup being shown to the user.
- some Ollama builds refuse "think" for a model (400 "does not support thinking"): the request is sent again without it.
"""
import json
import os
import re

import httpx

DEFAULT_MODEL = "qwen3.5:9b"
JSON_ONLY = ("Reply with one JSON object only, exactly matching the schema you were given: no other text, no markdown "
             "fences, and no reasoning before or after it.")

_THINK_BLOCK = re.compile(r"<(think|thinking|reasoning)>.*?(?:</\1>|$)", flags=re.DOTALL | re.IGNORECASE)
_LONE_CLOSE = re.compile(r"</(?:think|thinking|reasoning)>", flags=re.IGNORECASE)
_TOOL_CALL = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|$)", flags=re.DOTALL | re.IGNORECASE)
_XML_FUNCTION = re.compile(r"<function=([\w.-]+)>(.*?)(?:</function>|$)", flags=re.DOTALL)
_XML_PARAMETER = re.compile(r"<parameter=([\w.-]+)>\s*(.*?)\s*</parameter>", flags=re.DOTALL)
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", flags=re.IGNORECASE)
_FENCE_ANY = re.compile(r"```(?:json)?\s*```|```(?:json)?\s*$", flags=re.IGNORECASE)


def base_url() -> str:
    return (os.getenv("OLLAMA_BASE_URL", "http://host.docker.internal:11434").strip() or
            "http://host.docker.internal:11434").rstrip("/")


def assistant_model() -> str:
    return os.getenv("OLLAMA_MODEL", "").strip()


def num_ctx() -> int:
    """One context size for every Ollama request (OLLAMA_NUM_CTX, default 16384): a request with a different size
    makes Ollama reload the model, so the assistant and email drafting (often the same model) share it."""
    try:
        return int(os.getenv("OLLAMA_NUM_CTX", "16384") or 16384)
    except ValueError:
        return 16384


def email_model() -> str:
    return os.getenv("OLLAMA_EMAIL_MODEL", "").strip() or assistant_model() or DEFAULT_MODEL


def llm_base_url() -> str:
    return os.getenv("LLM_BASE_URL", "").strip().rstrip("/")


def llm_model() -> str:
    return os.getenv("LLM_MODEL", "").strip()


def llm_email_model() -> str:
    return os.getenv("LLM_EMAIL_MODEL", "").strip() or llm_model()


def llm_api_key() -> str:
    return os.getenv("LLM_API_KEY", "").strip()


def llm_timeout() -> float:
    return float(os.getenv("LLM_TIMEOUT_SECONDS", "300") or 300)


def llm_email_timeout() -> float:
    return _seconds("LLM_EMAIL_TIMEOUT_SECONDS", llm_timeout())


def _seconds(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, "") or default)
    except ValueError:
        return default
    return value if value > 0 else default


def ollama_timeout() -> float:
    """How long an Ollama request may take (OLLAMA_TIMEOUT_SECONDS, default 300)."""
    return _seconds("OLLAMA_TIMEOUT_SECONDS", 300.0)


def ollama_email_timeout() -> float:
    """Email drafts and AI Outreach on Ollama (OLLAMA_EMAIL_TIMEOUT_SECONDS, else OLLAMA_TIMEOUT_SECONDS)."""
    return _seconds("OLLAMA_EMAIL_TIMEOUT_SECONDS", ollama_timeout())


def keep_alive() -> str:
    """Sent with every Ollama request: a request without it falls back to Ollama's 5 minutes, after which the model is
    unloaded and the next draft waits for it to load again."""
    return os.getenv("OLLAMA_KEEP_ALIVE", "").strip() or "30m"


def json_schema_mode() -> str:
    """LLM_JSON_SCHEMA for OpenAI-compatible servers: "auto" (default), "on" or "off"."""
    value = os.getenv("LLM_JSON_SCHEMA", "").strip().casefold()
    if value in ("off", "false", "0", "no"):
        return "off"
    if value in ("on", "true", "1", "yes"):
        return "on"
    return "auto"


def without_thinking(text: str | None) -> str:
    text = text or ""
    lower = text.lower()
    for tag in ("think", "thinking", "reasoning"):
        if f"</{tag}>" in lower and f"<{tag}>" not in lower:  # reasoning without its opening tag
            text = _LONE_CLOSE.split(text, maxsplit=1)[1]
            break
    return _THINK_BLOCK.sub("", text).strip()


def json_text(text: str | None) -> str:
    """The JSON object in a local model's reply (reasoning, fences or a preamble around it are dropped). Returns the
    text unchanged when no complete object is found, so the caller's own check reports it."""
    text = _FENCE.sub("", without_thinking(text).strip()).strip()
    if text.startswith("{"):
        try:
            json.loads(text)
            return text
        except ValueError:
            pass
    decoder = json.JSONDecoder()
    for start in [m.start() for m in re.finditer(r"\{", text)]:
        try:
            value, end = decoder.raw_decode(text, start)
        except ValueError:
            continue
        if isinstance(value, dict):
            return text[start:end]
    return text


def _xml_value(raw: str):
    try:
        return json.loads(raw)  # numbers, true/false, lists and objects
    except ValueError:
        return raw


_LLAMA_FUNCTION = re.compile(r"<function=([\w.-]+)>\s*(\{.*?\})\s*</function>", flags=re.DOTALL)
_MISTRAL = re.compile(r"\[TOOL_CALLS\]\s*", flags=re.IGNORECASE)
_PYTHON_TAG = re.compile(r"<\|python_tag\|>\s*", flags=re.IGNORECASE)


def _call_from_data(data, tool_names) -> list[dict]:
    """Tool calls from parsed JSON: {"name", "arguments"/"parameters"}, {"function": {...}}, or a list of them."""
    items = data if isinstance(data, list) else [data]
    calls = []
    for item in items:
        if not isinstance(item, dict):
            return []
        if isinstance(item.get("function"), dict):
            item = item["function"]
        name = item.get("name") or item.get("tool") or item.get("tool_name")
        args = item.get("arguments", item.get("parameters", item.get("tool_input", item.get("args", {}))))
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        if not isinstance(name, str) or not name or (tool_names is not None and name not in tool_names):
            return []
        calls.append({"name": name, "arguments": args if isinstance(args, dict) else {}})
    return calls


def _json_values(text: str):
    """Every JSON object or array in the text, with where it starts and ends."""
    decoder = json.JSONDecoder()
    i = 0
    while i < len(text):
        if text[i] in "{[":
            try:
                value, end = decoder.raw_decode(text, i)
            except ValueError:
                i += 1
                continue
            yield value, i, end
            i = end
        else:
            i += 1


def text_tool_calls(content: str | None, tool_names=None) -> tuple[list[dict], str]:
    """Tool calls written into the reply text, as (calls [{"name", "arguments"}], the text without them).
    tool_names: the tools the model was given; a call in an unmarked format (bare JSON, Mistral, Llama's python_tag)
    must name one of them, so ordinary text is never taken for an action."""
    content = content or ""
    names = set(tool_names) if tool_names is not None else None
    calls = []
    # 1. Hermes / Qwen: <tool_call> ... </tool_call>, with JSON or Qwen's XML inside
    for block in _TOOL_CALL.findall(content):
        block = block.strip()
        function = _XML_FUNCTION.search(block)
        if function and not function.group(2).lstrip().startswith("{"):
            calls.append({"name": function.group(1),
                          "arguments": {k: _xml_value(v) for k, v in _XML_PARAMETER.findall(function.group(2))}})
            continue
        if function:
            block = function.group(2)
            try:
                calls.append({"name": function.group(1), "arguments": json.loads(json_text(block))})
            except ValueError:
                pass
            continue
        try:
            calls += _call_from_data(json.loads(json_text(block)), None)
        except ValueError:
            continue
    if calls:
        return calls, _TOOL_CALL.sub("", content).strip()
    # 2. Llama 3.1: <function=name>{"arg": ...}</function>
    for name, raw in _LLAMA_FUNCTION.findall(content):
        try:
            args = json.loads(raw)
        except ValueError:
            continue
        if names is None or name in names:
            calls.append({"name": name, "arguments": args if isinstance(args, dict) else {}})
    if calls:
        return calls, _LLAMA_FUNCTION.sub("", content).strip()
    # 3. Mistral [TOOL_CALLS] [...], Llama 3.1 <|python_tag|>{...}, and bare JSON (in a ```json fence or not)
    marked = _MISTRAL.search(content) or _PYTHON_TAG.search(content)
    text = content[marked.end():] if marked else content
    for value, start, end in _json_values(text):
        found = _call_from_data(value, names) if (names is not None or marked) else []
        if found:
            rest = (content[:marked.start()] if marked else "") + text[:start] + text[end:]
            return found, _FENCE_ANY.sub("", rest).strip()
    return [], content


def refuses_think(response) -> bool:
    """Ollama said this model has no thinking switch: send the request again without "think"."""
    return response.status_code == 400 and "think" in (response.text or "").lower()


def error_message(response, model: str, *, what: str) -> str:
    """A short, safe message for an Ollama error (the raw error text isn't shown)."""
    text = (response.text or "").lower()
    if response.status_code == 404 or "not found" in text:
        return (f"The Ollama model {model} isn't installed. Run `ollama pull {model}` on the computer running Ollama, "
                f"or set the model name in .env to one from `ollama list`.")
    if "does not support tools" in text:
        return f"{model} can't use tools, which the {what} needs. Use a model that supports tools, e.g. {DEFAULT_MODEL}."
    if "memory" in text or "out of memory" in text or "cuda" in text:
        return f"Ollama doesn't have enough memory to run {model}. Close other apps or use a smaller model."
    return f"Ollama could not run {model} (error {response.status_code}). Check the Ollama logs and that the model loads."


def check(model: str, *, tools: bool, url: str | None = None) -> dict:
    """Is Ollama reachable at OLLAMA_BASE_URL and is the model installed (and able to use tools, when needed)?
    {"ok": bool, "model", "base_url", "capabilities": [...], "problems": [clear messages]}"""
    url = (url or base_url()).rstrip("/")
    out = {"ok": False, "model": model, "base_url": url, "capabilities": [], "problems": []}
    if not model:
        out["problems"].append("No Ollama model is set. Add OLLAMA_MODEL=qwen3.5:9b to .env.")
        return out
    try:
        res = httpx.post(f"{url}/api/show", json={"model": model}, timeout=10)
    except httpx.HTTPError:
        out["problems"].append(f"Ollama could not be reached at {url}. Start Ollama (ollama serve), and check "
                               "OLLAMA_BASE_URL in .env (from Docker: http://host.docker.internal:11434).")
        return out
    if res.status_code != 200:
        out["problems"].append(error_message(res, model, what="AI Assistant" if tools else "email drafting"))
        return out
    try:
        capabilities = list(res.json().get("capabilities") or [])
    except ValueError:
        capabilities = []
    out["capabilities"] = capabilities
    if tools and capabilities and "tools" not in capabilities:
        out["problems"].append(f"{model} can't use tools, which the AI Assistant needs. Use a model that supports "
                               f"tools, e.g. {DEFAULT_MODEL}.")
    out["ok"] = not out["problems"]
    return out


def check_compatible(model: str, *, url: str | None = None, key: str | None = None) -> dict:
    """Is the OpenAI-compatible server at LLM_BASE_URL reachable, and does it list the model?
    {"ok": bool, "model", "base_url", "problems": [clear messages]}"""
    url = (url or llm_base_url()).rstrip("/")
    key = llm_api_key() if key is None else key
    out = {"ok": False, "model": model, "base_url": url, "problems": []}
    if not url:
        out["problems"].append("No server is set. Add LLM_BASE_URL (the server's /v1 address) to .env.")
        return out
    if not model:
        out["problems"].append("No model is set. Add LLM_MODEL (a name from the server's /v1/models list) to .env.")
        return out
    try:
        res = httpx.get(f"{url}/models", headers={"Authorization": f"Bearer {key}"} if key else {}, timeout=10)
    except httpx.HTTPError:
        out["problems"].append(f"The model server could not be reached at {url}. Start it, and check LLM_BASE_URL in "
                               ".env (from Docker, use host.docker.internal instead of localhost).")
        return out
    if res.status_code in (401, 403):
        out["problems"].append("The model server refused the request. Check LLM_API_KEY in .env.")
        return out
    if res.status_code != 200:
        out["problems"].append(f"The model server answered {res.status_code} at {url}/models. Check that LLM_BASE_URL "
                               "ends with /v1.")
        return out
    try:
        listed = [m.get("id") for m in res.json().get("data", []) if isinstance(m, dict)]
    except (ValueError, AttributeError):
        listed = []
    if listed and model not in listed:
        out["problems"].append(f"The server doesn't list the model {model}. Available: {', '.join(listed[:8])}.")
    out["ok"] = not out["problems"]
    return out
