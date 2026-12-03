"""Server logs: one format for every part of the API, a request ID that follows each request into the work it starts,
and secrets taken out before anything is written. See docs/logging.md.

A line looks like this (time in UTC, level, logger, request ID, then the message with key=value fields):
  2026-12-02T09:15:02.481Z INFO crm.request [rid=6f1c2a9e0b7d4e21] request method=POST route=/api/leads status=201 duration_ms=38 user_id=8

- LOG_LEVEL (default INFO) sets how much is written. DEBUG adds successful reads, polls and the session heartbeat.
- Every API request gets a request ID (RequestLogMiddleware): the caller's X-Request-ID when it is a short safe value
  (nginx sends its own $request_id), otherwise a new random one. It is returned in the X-Request-ID response header,
  quoted as the reference in the answer to an unexpected server error, and stamped on every line written while the
  request is handled, also by threads it starts (emails sent after the commit, a campaign round started at once).
  Background jobs get their own ID per round (sched-..., camp-...).
- Every line passes through redact() before it is written, message and traceback alike: password-link, session and
  tracking tokens, Authorization headers, passwords, keys, connection-string credentials and email addresses are
  replaced. Code still never puts such values in log calls; redaction is the safety net, also at DEBUG.
- FailureLog keeps a failing background job observable without a flood: the first failure with its traceback, then
  one line every few minutes while it keeps failing, and one line when it works again.
"""
import contextvars
import logging
import os
import re
import secrets
import sys
import time
from datetime import datetime, timezone

from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse

request_id: contextvars.ContextVar[str] = contextvars.ContextVar("crm_request_id", default="-")

# An incoming X-Request-ID is used only when it looks like an ID: 8 to 64 letters, digits, ".", "_" or "-".
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{7,63}")
SERVER_ERROR = ("Something went wrong on the server. Please try again. If it keeps happening, tell your administrator "
                "and quote reference {rid}.")


def new_id(prefix: str = "") -> str:
    rid = secrets.token_hex(8)
    return f"{prefix}-{rid}" if prefix else rid


def safe_id(value: str | None) -> str:
    """The caller's request ID when it is safe to write in a log line and a header, otherwise a new one."""
    return value if value and SAFE_ID.fullmatch(value) else new_id()


class job_id:
    """`with job_id("sched"):` gives a background round its own request ID (and puts the old one back after)."""

    def __init__(self, prefix: str):
        self.prefix = prefix

    def __enter__(self) -> str:
        rid = new_id(self.prefix)
        self.token = request_id.set(rid)
        return rid

    def __exit__(self, *exc) -> None:
        request_id.reset(self.token)


def in_context(target):
    """A thread target that runs with the caller's request ID (threads don't inherit context variables)."""
    context = contextvars.copy_context()
    return lambda *args, **kwargs: context.run(target, *args, **kwargs)


# ---------- redaction ----------

_SECRET_NAMES = (r"password|passwd|pwd|new_password|current_password|secret|client_secret|api_key|apikey|x-api-key|"
                 r"access_token|refresh_token|id_token|session_token|token|authorization|cookie|set-cookie")
_RULES = [
    # Authorization: Bearer <token>
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer [redacted]"),
    # password=..., "token": "...", api_key: ..., Cookie: ... (in messages, query strings, JSON and headers)
    (re.compile(rf"(?i)(?<![A-Za-z0-9_])({_SECRET_NAMES})([\"']?\s*[:=]\s*[\"']?)([^\s\"'&,;}})]+)"),
     r"\1\2[redacted]"),
    # short query-string names that carry signed values: ?u=<lead>.<signature>, &sig=, &key=, &code=, &t=
    (re.compile(r"([?&](?:u|sig|signature|key|code|t)=)[^&\s#\"']+"), r"\1[redacted]"),
    # tokens in paths: password links, open and click tracking (a route template such as {token} stays readable)
    (re.compile(r"(/set-password/|/password-link/|/t/o/|/t/c/)(?!\{)[^\s\"'?#]+"), r"\1[redacted]"),
    # user:password@ in a connection string or URL
    (re.compile(r"\b([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^@\s/]+@"), r"\1[redacted]@"),
    # the API's login tokens (<base64 JSON>.<signature>) and other JWT-like values
    (re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]*)?"), "[redacted-token]"),
    # provider keys (sk-..., sk-proj-...)
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}"), "[redacted-key]"),
    # any other long opaque value with letters and digits (random tokens, hashes)
    (re.compile(r"(?<![A-Za-z0-9_-])(?=[A-Za-z0-9_-]*[0-9])(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{32,}(?![A-Za-z0-9_-])"),
     "[redacted]"),
    # email addresses (people's contact data)
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[email]"),
]


def redact(text: str) -> str:
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text


def safe_path(path: str, limit: int = 120) -> str:
    """A request path fit for a log line: tokens taken out, no control characters, not too long."""
    path = "".join(c if c.isprintable() else "?" for c in path)
    return redact(path)[:limit]


def error_text(exc: BaseException, limit: int = 200) -> str:
    """An exception as "ClassName: message" with secrets taken out, short enough for one line."""
    message = " ".join(str(exc).split())
    return redact(f"{exc.__class__.__name__}: {message}" if message else exc.__class__.__name__)[:limit]


# ---------- format ----------

class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id.get()
        return True


class AlreadyLoggedFilter(logging.Filter):
    """Leaves out a second report of an error RequestLogMiddleware has already logged with its request ID and
    traceback (uvicorn reports the re-raised error as "Exception in ASGI application")."""

    def filter(self, record: logging.LogRecord) -> bool:
        error = record.exc_info[1] if record.exc_info else None
        return not (record.name.startswith("uvicorn") and getattr(error, "_crm_logged", False))


class Formatter(logging.Formatter):
    """time level logger [rid=...] message: the message and any traceback redacted, one event per line (a traceback
    follows on the next lines)."""

    def formatTime(self, record, datefmt=None) -> str:  # noqa: N802 (logging's name)
        return datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds").replace(
            "+00:00", "Z")

    def format(self, record: logging.LogRecord) -> str:
        message = redact(record.getMessage()).replace("\r", " ").replace("\n", " | ")
        if record.exc_info:
            message += "\n" + redact(self.formatException(record.exc_info))
        if record.stack_info:
            message += "\n" + redact(self.formatStack(record.stack_info))
        rid = getattr(record, "request_id", None) or request_id.get()
        return f"{self.formatTime(record)} {record.levelname} {record.name} [rid={rid}] {message}"


def level() -> str:
    name = os.getenv("LOG_LEVEL", "INFO").strip().upper()
    return name if name in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL") else "INFO"


def configure() -> None:
    """Sends every log line (the API's own, uvicorn's and libraries') through one handler with the format above.
    Uvicorn's own access log is turned off: RequestLogMiddleware writes one safer line per request instead (no query
    strings, route templates instead of paths with tokens). Safe to call more than once."""
    root = logging.getLogger()
    for handler in [h for h in root.handlers if getattr(h, "crm", False)]:
        root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stderr)
    handler.crm = True
    handler.setFormatter(Formatter())
    handler.addFilter(RequestIdFilter())
    handler.addFilter(AlreadyLoggedFilter())
    root.addHandler(handler)
    root.setLevel(level())
    for name in ("uvicorn", "uvicorn.error"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
    access = logging.getLogger("uvicorn.access")
    access.handlers.clear()
    access.propagate = False
    access.disabled = True
    # SQL statements (with customer data in their parameters) and every HTTP call's full URL stay out, also at DEBUG
    for name in ("sqlalchemy", "httpx", "httpcore", "urllib3", "multipart"):
        logging.getLogger(name).setLevel(logging.WARNING)


# ---------- one line per API request ----------

log = logging.getLogger("crm.request")
QUIET_ROUTES = {"/api/auth/activity"}  # the session heartbeat (every 15 seconds while someone works)
READS = {"GET", "HEAD", "OPTIONS"}


def slow_ms() -> int:
    try:
        return int(os.getenv("LOG_SLOW_REQUEST_MS", "5000"))
    except ValueError:
        return 5000


class RequestLogMiddleware:
    """Gives each request its ID and writes one line when it ends: method, route template (/api/leads/{lead_id}, never
    the query string), status, duration and the signed-in user's ID.
    Levels: an unexpected error (500) ERROR with its traceback; 502/503/504 (a mail, AI or Apollo service the API
    called) and slow requests WARNING; other answers INFO, except successful reads, polls and the heartbeat (DEBUG).
    A 4xx answer is a normal outcome (wrong password, missing field, no access), never logged as a server error.
    An unexpected error gets a JSON answer with a safe message and the request ID, never the exception text."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        rid = safe_id(headers.get(b"x-request-id", b"").decode("latin-1"))
        token = request_id.set(rid)
        # started, and when the answer's last byte went out (work after it, such as Forgot password's lookup and
        # email or other background tasks, is reported separately as after_answer_ms)
        timing = {"started": time.perf_counter(), "answered": None}
        status = None

        async def send_with_id(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = rid
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                timing["answered"] = time.perf_counter()

        try:
            await self.app(scope, receive, send_with_id)
        except Exception as exc:
            fields = self.fields(scope, status or 500, timing)
            log.exception("request failed %s error=%s", fields, exc.__class__.__name__)
            if status is None:  # nothing was answered yet: a safe message with the reference
                await JSONResponse({"detail": SERVER_ERROR.format(rid=rid)}, status_code=500,
                                   headers={"X-Request-ID": rid})(scope, receive, send)
            status = -1  # already logged
            try:
                exc._crm_logged = True  # the server's own "Exception in ASGI application" line is then left out
            except AttributeError:
                pass
            raise  # as before: the server (and the test client) still see the error; the answer has been sent
        finally:
            if status != -1:
                self.write(scope, status, timing)
            request_id.reset(token)

    @staticmethod
    def route(scope) -> str:
        template = getattr(scope.get("route"), "path", None)
        return template or "unmatched:" + safe_path(scope.get("path", ""))

    @staticmethod
    def answer_ms(timing) -> float:
        """How long the caller waited for the whole answer (until now when it hasn't been sent)."""
        return ((timing["answered"] or time.perf_counter()) - timing["started"]) * 1000

    def fields(self, scope, status, timing) -> str:
        user_id = (scope.get("state") or {}).get("user_id")
        text = (f"method={scope.get('method')} route={self.route(scope)} status={status if status else '-'} "
                f"duration_ms={round(self.answer_ms(timing))}")
        after_ms = (time.perf_counter() - timing["answered"]) * 1000 if timing["answered"] else 0
        if after_ms >= 100:
            text += f" after_answer_ms={round(after_ms)}"
        return text + (f" user_id={user_id}" if user_id else "")

    def write(self, scope, status, timing) -> None:
        elapsed_ms = self.answer_ms(timing)
        route = self.route(scope)
        if status is None:  # the client went away before an answer
            level_ = logging.INFO
        elif status >= 500:
            level_ = logging.WARNING if status in (502, 503, 504) else logging.ERROR
        elif elapsed_ms >= slow_ms():
            level_ = logging.WARNING
        elif status < 400 and (scope.get("method") in READS or route in QUIET_ROUTES):
            level_ = logging.DEBUG
        else:
            level_ = logging.INFO
        if log.isEnabledFor(level_):
            slow = " slow=true" if elapsed_ms >= slow_ms() else ""
            log.log(level_, "request %s%s", self.fields(scope, status, timing), slow)


def upload_summary(logger: logging.Logger, operation: str, result: dict, dry_run: bool) -> None:
    """One line for a bulk upload (check or save): counts only, never the file's name, rows or the people in it."""
    logger.info("%s dry_run=%s rows=%s ready=%s created=%s duplicates=%s invalid=%s", operation, dry_run,
                result.get("rows"), result.get("ready"), result.get("created"), result.get("duplicates"),
                result.get("invalid"))


# ---------- background jobs: failures seen, not flooded ----------

class FailureLog:
    """For a job that runs again and again (the reminder check, the campaign sender): the first failure (or a
    different kind of failure) is logged with its traceback; while it keeps failing, one ERROR line every `every`
    seconds says how many rounds failed; the first round that works again says it recovered."""

    def __init__(self, logger: logging.Logger, job: str, every: float = 600.0, clock=time.monotonic):
        self.logger, self.job, self.every, self.clock = logger, job, every, clock
        self.failures, self.kind, self.last = 0, None, 0.0

    def failed(self, exc: BaseException) -> None:
        self.failures += 1
        now, kind = self.clock(), exc.__class__.__name__
        if self.failures == 1 or kind != self.kind:
            self.logger.error("job failed job=%s failures=%d error=%s", self.job, self.failures, error_text(exc),
                              exc_info=exc)
        elif now - self.last >= self.every:
            self.logger.error("job still failing job=%s failures=%d error=%s", self.job, self.failures,
                              error_text(exc))
        else:
            return
        self.kind, self.last = kind, now

    def succeeded(self) -> None:
        if self.failures:
            self.logger.warning("job recovered job=%s after_failures=%d", self.job, self.failures)
        self.failures, self.kind = 0, None
