"""Local models through Ollama (Qwen 3.5 9B by default): settings shared by the AI Assistant and email drafting, the
fixes Qwen 3.5 needs, and a configuration check with clear messages.

Settings (.env)
  OLLAMA_BASE_URL     default http://host.docker.internal:11434 (the API container reaching Ollama on your computer)
  OLLAMA_MODEL        the AI Assistant's model, e.g. qwen3.5:9b (it must support tools)
  OLLAMA_EMAIL_MODEL  email drafting's model; when not set, OLLAMA_MODEL, then qwen3.5:9b
  OLLAMA_KEEP_ALIVE   default 30m

Qwen 3.5 on Ollama (seen with qwen3.5:9b; Ollama issues #14493, #14645, #14745):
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

_THINK_BLOCK = re.compile(r"<think>.*?(?:</think>|$)", flags=re.DOTALL | re.IGNORECASE)
_TOOL_CALL = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|$)", flags=re.DOTALL | re.IGNORECASE)
_XML_FUNCTION = re.compile(r"<function=([\w.-]+)>(.*?)(?:</function>|$)", flags=re.DOTALL)
_XML_PARAMETER = re.compile(r"<parameter=([\w.-]+)>\s*(.*?)\s*</parameter>", flags=re.DOTALL)
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", flags=re.IGNORECASE)


def base_url() -> str:
    return (os.getenv("OLLAMA_BASE_URL", "http://host.docker.internal:11434").strip() or
            "http://host.docker.internal:11434").rstrip("/")


def assistant_model() -> str:
    return os.getenv("OLLAMA_MODEL", "").strip()


def email_model() -> str:
    return os.getenv("OLLAMA_EMAIL_MODEL", "").strip() or assistant_model() or DEFAULT_MODEL


def without_thinking(text: str | None) -> str:
    text = text or ""
    if "</think>" in text.lower() and "<think>" not in text.lower():
        text = re.split(r"</think>", text, maxsplit=1, flags=re.IGNORECASE)[1]  # reasoning without its opening tag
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


def text_tool_calls(content: str | None) -> tuple[list[dict], str]:
    """Tool calls written into the reply text, as (calls [{"name", "arguments"}], the text without them)."""
    content = content or ""
    calls = []
    for block in _TOOL_CALL.findall(content):
        block = block.strip()
        function = _XML_FUNCTION.search(block)
        if function:
            calls.append({"name": function.group(1),
                          "arguments": {k: _xml_value(v) for k, v in _XML_PARAMETER.findall(function.group(2))}})
            continue
        try:
            data = json.loads(json_text(block))
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("name"):
            args = data.get("arguments", data.get("parameters", {}))
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            calls.append({"name": data["name"], "arguments": args if isinstance(args, dict) else {}})
    rest = _TOOL_CALL.sub("", content).strip() if calls else content
    return calls, rest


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
