"""Login sessions, kept on the server (user_sessions), so signing out really ends a login.

- Signing in starts a session. Its random id is in the signed login token (app/security.py); only the id's SHA-256 is
  stored, so a database copy can't be turned into a login.
- Every protected request checks the session (app/security.py authenticate). It stops working when:
    Log Out or the app's automatic sign-out after inactivity ends it (POST /api/auth/logout),
    the password is reset from an emailed link or changed (Change Password keeps only the session it was changed in),
    the user is deactivated,
    TOKEN_HOURS (default 12) have passed since signing in, however active the person was, or
    no activity was reported for longer than the server's idle limit (below).
- Inactivity (approved: warn after 30 minutes, 60 seconds to Continue Session, then sign out): the app warns after
  SESSION_IDLE_MINUTES (default 30) without the person typing, clicking, touching, using the wheel or moving the
  mouse, counts down SESSION_WARNING_SECONDS (default 60), then signs out: 31 minutes after their last activity.
  It reports the person's own activity here (POST /api/auth/activity) at most every REPORT_EVERY_SECONDS, and at
  once on Continue Session; background refreshes (notifications, campaign progress and engagement), other API
  requests and timers never report it, so they never keep a session open.
- The server ends a session with no reported activity for SESSION_IDLE_MINUTES + SESSION_WARNING_SECONDS (31
  minutes) + SYNC_TOLERANCE_SECONDS (30 seconds) = 31 minutes 30 seconds. The tolerance is only what the server can't
  see: the person's last activity can be up to REPORT_EVERY_SECONDS (15 s) after the last report the server received,
  and a report (e.g. Continue Session in the last second of the countdown) needs a moment to arrive (SYNC_MARGIN_SECONDS,
  15 s). Each side measures with its own clock, so the two clocks don't need to agree. Without it, a person who
  answered the warning in time could be refused. The server is the backstop for a closed, sleeping or tampered-with
  browser, and for a copied token used directly against the API.
- An activity report can't bring back a session that has ended or run out: it is refused like any request, and the
  update only applies to an open session still within its limits. SESSION_IDLE_MINUTES=0 turns automatic sign-out
  off (the 12-hour limit stays).
- A token made before sessions existed has no session id and is not accepted: everyone signs in again once.
"""
import hashlib
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.models import UserSession

REPORT_EVERY_SECONDS = 15  # the app reports activity at most this often (frontend/src/idleSession.js REPORT_EVERY_MS)
SYNC_MARGIN_SECONDS = 15  # time for a report to arrive
SYNC_TOLERANCE_SECONDS = REPORT_EVERY_SECONDS + SYNC_MARGIN_SECONDS
KEEP_ENDED_DAYS = 30  # ended and expired sessions are deleted this long after they expire

log = logging.getLogger("crm.sessions")

ENDED_IDLE = "idle"
ENDED_LOGOUT = "logout"
ENDED_PASSWORD = "password"
ENDED_DEACTIVATED = "deactivated"


def message(reason: str | None) -> str:
    """The 401 answer for a session that can't be used (the app shows the sign-in page)."""
    if reason == ENDED_IDLE:
        return f"You were signed out after {idle_minutes():g} minutes without activity. Please sign in again."
    if reason == ENDED_PASSWORD:
        return "Your password was changed. Please sign in again with the new password."
    return "Please log in again"


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)  # UTC, stored without a zone


def token_hours() -> float:
    return float(os.getenv("TOKEN_HOURS", "12"))


def idle_minutes() -> float:
    """Minutes without activity before the warning; 0 = no automatic sign-out."""
    try:
        return max(float(os.getenv("SESSION_IDLE_MINUTES", "30")), 0.0)
    except ValueError:
        return 30.0


def warning_seconds() -> int:
    """How long the warning counts down before signing out (10 seconds to 10 minutes)."""
    try:
        return min(max(int(os.getenv("SESSION_WARNING_SECONDS", "60")), 10), 600)
    except ValueError:
        return 60


def policy() -> dict:
    """What the app's inactivity timer uses (sent with the login and with each activity report)."""
    return {"idle_minutes": idle_minutes(), "warning_seconds": warning_seconds()}


def server_idle_limit() -> timedelta | None:
    minutes = idle_minutes()
    if not minutes:
        return None
    return timedelta(minutes=minutes, seconds=warning_seconds() + SYNC_TOLERANCE_SECONDS)


def _hash(session_id: str) -> str:
    return hashlib.sha256(session_id.encode()).hexdigest()


def start(db: Session, user_id: int) -> str:
    """A new session for this user (after a correct password). Returns the login token for it."""
    from app.security import make_token  # avoid a circular import

    now = now_utc()
    session_id = secrets.token_urlsafe(24)
    row = UserSession(user_id=user_id, token_hash=_hash(session_id), created_at=now, last_active_at=now,
                      expires_at=now + timedelta(hours=token_hours()))
    db.add(row)
    db.execute(delete(UserSession).where(UserSession.expires_at < now - timedelta(days=KEEP_ENDED_DAYS)))
    db.flush()
    log.info("session started user_id=%s session_id=%s", user_id, row.id)  # the row's number, never the token
    return make_token(user_id, session_id)


def find(db: Session, user_id: int, session_id: str) -> UserSession | None:
    row = db.scalar(select(UserSession).where(UserSession.token_hash == _hash(session_id)))
    return row if row is not None and row.user_id == user_id else None


def ended_reason(row: UserSession | None, now: datetime | None = None) -> str | None:
    """Why this session can't be used now (None: it can)."""
    now = now or now_utc()
    if row is None:
        return "unknown"
    if row.ended_at is not None:
        return row.end_reason or "ended"
    if row.expires_at <= now:
        return "expired"
    limit = server_idle_limit()
    if limit is not None and row.last_active_at + limit <= now:
        return ENDED_IDLE
    return None


def end(row: UserSession, reason: str) -> None:
    if row.ended_at is None:
        row.ended_at, row.end_reason = now_utc(), reason
        log.info("session ended user_id=%s session_id=%s reason=%s", row.user_id, row.id, reason)


def end_all(db: Session, user_id: int, reason: str, *, keep: int | None = None) -> int:
    """Ends the user's open sessions (all of them, or all but `keep`). Returns how many."""
    query = update(UserSession).where(UserSession.user_id == user_id, UserSession.ended_at.is_(None))
    if keep is not None:
        query = query.where(UserSession.id != keep)
    ended = db.execute(query.values(ended_at=now_utc(), end_reason=reason)
                       .execution_options(synchronize_session=False)).rowcount or 0
    if ended:
        log.info("sessions ended user_id=%s reason=%s count=%d", user_id, reason, ended)
    return ended


def touch(db: Session, row_id: int) -> bool:
    """The person was active: their session's idle time starts again. Only an open session still within its limits
    (one conditional UPDATE): a report can never bring back a session that ended or ran out. Returns whether it did."""
    now = now_utc()
    query = update(UserSession).where(UserSession.id == row_id, UserSession.ended_at.is_(None),
                                      UserSession.expires_at > now)
    limit = server_idle_limit()
    if limit is not None:
        query = query.where(UserSession.last_active_at > now - limit)
    return (db.execute(query.values(last_active_at=now).execution_options(synchronize_session=False)).rowcount or 0) == 1
