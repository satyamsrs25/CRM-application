"""Failed sign-in protection: after 3 incorrect passwords in a row for an email address, signing in with it is paused for
5 minutes (POST /api/auth/login answers 429 with a Retry-After header and when to try again).

- Kept in the database (failed_logins), so it holds across API restarts and several API workers, and refreshing the
  page or using another browser doesn't get round it.
- During the pause no password is checked at all, so the correct password doesn't get in either. When it ends, signing
  in works normally.
- Counted per email address as typed (trimmed, lower case), also for addresses with no account, so the answers never
  show which addresses have one. Only a SHA-256 of the address is stored.
- The count starts again after a successful sign-in, when a pause starts (three more incorrect passwords after it pause
  it again), and after WINDOW without an incorrect password. Attempts during a pause don't count or lengthen it.
  A password reset from an emailed link doesn't end a pause that has started.
- Parallel attempts: each incorrect password is counted in one atomic statement, and after a correct password the pause
  is checked again with the row locked, so parallel requests can't slip past it.
- Nothing blocks an account permanently: that threshold and how the Admin would unlock it aren't specified yet.
"""
import hashlib
import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, delete, or_, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from app.models import FailedLogin

MAX_FAILURES = 3
PAUSE = timedelta(minutes=5)
WINDOW = timedelta(minutes=15)
KEEP = timedelta(days=1)  # rows with no pause and no recent failure are deleted after this


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def key(email: str) -> str:
    return hashlib.sha256((email or "").strip().lower().encode()).hexdigest()


def paused_until(db: Session, email_key: str, *, lock: bool = False) -> datetime | None:
    """When the pause on this address ends, or None when it isn't paused. lock: hold the row until the commit."""
    query = select(FailedLogin).where(FailedLogin.email_hash == email_key).execution_options(populate_existing=True)
    if lock:
        query = query.with_for_update()
    row = db.scalar(query)
    return row.locked_until if row is not None and row.locked_until and row.locked_until > now_utc() else None


def record_failure(db: Session, email_key: str) -> tuple[int, datetime | None]:
    """Counts one incorrect password. Returns (incorrect passwords in a row, when the pause ends or None).
    A pause that another request started meanwhile is returned as it is, without counting this attempt."""
    now = now_utc()
    table = FailedLogin.__table__
    insert = postgresql.insert if db.get_bind().dialect.name == "postgresql" else sqlite.insert
    # every expression below reads the row as it was before this attempt (one statement, so parallel attempts queue)
    paused = table.c.locked_until > now
    starts_again = or_(table.c.locked_until <= now, table.c.last_failed_at < now - WINDOW)  # after a pause or a gap
    count = case((starts_again, 1), else_=table.c.failures + 1)
    statement = insert(table).values(email_hash=email_key, failures=1, last_failed_at=now, locked_until=None)
    statement = statement.on_conflict_do_update(index_elements=[table.c.email_hash], set_={
        "failures": case((paused, table.c.failures), else_=count),
        "locked_until": case((paused, table.c.locked_until), (count >= MAX_FAILURES, now + PAUSE), else_=None),
        "last_failed_at": case((paused, table.c.last_failed_at), else_=now),
    }).returning(table.c.failures, table.c.locked_until)
    failures, until = db.execute(statement).one()
    db.execute(delete(table).where(table.c.last_failed_at < now - KEEP,
                                   or_(table.c.locked_until.is_(None), table.c.locked_until < now)))
    return failures, (until if until is not None and until > now else None)


def clear(db: Session, email_key: str) -> None:
    """A correct password (outside a pause): the count starts again."""
    db.execute(delete(FailedLogin.__table__).where(FailedLogin.email_hash == email_key))


def wait_text(until: datetime) -> str:
    seconds = max(1, math.ceil((until - now_utc()).total_seconds()))
    if seconds <= 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    minutes = math.ceil(seconds / 60)
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


def retry_after(until: datetime) -> int:
    return max(1, math.ceil((until - now_utc()).total_seconds()))
