"""Password links: the "set your password" link a new user gets, and the "reset your password" link from Forgot password.

- A link carries a random token (secrets.token_urlsafe, 256 bits). Only its SHA-256 is stored (password_tokens table),
  so a database copy can't be used to sign in as anyone.
- Each link works once and expires: a setup link after PASSWORD_SETUP_HOURS (default 72), a reset link after
  PASSWORD_RESET_MINUTES (default 60, never more than an hour). A new link for the same user cancels that user's
  earlier unused links, and so does setting or changing the password.
- Once means once: the link is used up by one conditional UPDATE (consume), so of two submissions at the same moment
  only one sets the password. Expiry is checked by the server in the same statement.
- Using a link ends every session the user had (app/sessions.py): a reset signs out a browser someone else may have.
- The token is in the page address after the # (APP_URL/#/set-password/<token>), so the browser never sends it to the
  server in a request line or a Referer header; the app posts it to the API itself.
- Forgot password always answers the same way (status, words and delay, routers/auth.py), whether the address
  belongs to an active user, a deactivated one or nobody, so it can't be used to find out who has an account. The
  answer is sent before this module looks the address up, so the lookup, the new link and the email never change
  when it arrives. The email goes only to the active user's registered address. At most one reset email per user per
  RESET_COOLDOWN_SECONDS; a request inside that minute sends nothing and the earlier link keeps working.
"""
import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import mailer
from app.models import PasswordToken, User

SETUP = "setup"
RESET = "reset"
RESET_COOLDOWN_SECONDS = 60

LINK_INVALID = "This link is not valid. Ask for a new one from the sign-in page (Forgot password?)."
LINK_USED = "This link was already used. Sign in with your password, or ask for a new link from Forgot password?."
LINK_EXPIRED = "This link has expired. Ask for a new one from the sign-in page (Forgot password?)."
LINK_REPLACED = ("This link no longer works: a newer link was sent, or the password was already set. Use the latest "
                 "email, or ask for a new link from the sign-in page (Forgot password?).")
ACCOUNT_INACTIVE = "This account is deactivated. Contact your Admin."


def setup_hours() -> float:
    return float(os.getenv("PASSWORD_SETUP_HOURS", "72"))


def reset_minutes() -> float:
    """A reset link's lifetime in minutes: PASSWORD_RESET_MINUTES (default 60), between 1 and 60."""
    try:
        minutes = float(os.getenv("PASSWORD_RESET_MINUTES", "60"))
    except ValueError:
        minutes = 60.0
    return min(max(minutes, 1.0), 60.0)


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)  # UTC, stored without a zone


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def link_for(token: str) -> str:
    return mailer.app_link(f"/set-password/{token}")


UNSET = "!unset:"


def unusable_password_hash() -> str:
    """A password_hash no password matches (not a bcrypt hash: check_password returns False). A new user signs in only
    after setting a password from their link."""
    return UNSET + secrets.token_hex(16)


def cancel_unused(db: Session, user_id: int) -> None:
    """The user's unused links stop working (a newer link was sent, or the password was set or changed). They are
    marked used_at = expires_at = now, which find() tells apart from a link that was used (always before it expired)."""
    now = now_utc()
    db.execute(update(PasswordToken)
               .where(PasswordToken.user_id == user_id, PasswordToken.used_at.is_(None))
               .values(used_at=now, expires_at=now).execution_options(synchronize_session=False))


def new_token(db: Session, user: User, purpose: str) -> str:
    """A fresh link token for this user; their earlier unused links stop working."""
    now = now_utc()
    cancel_unused(db, user.id)
    lifetime = timedelta(hours=setup_hours()) if purpose == SETUP else timedelta(minutes=reset_minutes())
    token = secrets.token_urlsafe(32)
    db.add(PasswordToken(user_id=user.id, token_hash=_hash(token), purpose=purpose, created_at=now,
                         expires_at=now + lifetime))
    db.flush()
    return token


def _lifetime_text(purpose: str) -> str:
    if purpose == SETUP:
        hours = setup_hours()
        return f"{int(hours)} hours" if hours != 1 else "1 hour"
    minutes = reset_minutes()
    return f"{int(minutes)} minutes" if minutes % 60 else (f"{int(minutes // 60)} hour" + ("s" if minutes != 60 else ""))


def send_setup_link(db: Session, user: User) -> None:
    """Welcome email for a new user (or a fresh copy from the Admin): a link to set their own password.
    No password is ever emailed."""
    token = new_token(db, user, SETUP)
    link = link_for(token)
    name = mailer.person_name(user.full_name)
    intro = f"An account was created for you in SalesTrack CRM as {user.role}."
    details = (f"Username: {user.email}\n\nSet your password with the button below. "
               f"The link works once and expires in {_lifetime_text(SETUP)}. "
               "If it expires, use Forgot password? on the sign-in page to get a new one.")
    why = "This is an automatic email. Please don't reply to it."
    body = f"Hi {name},\n\n{intro}\n\n{details}\n\nSet your password: {link}\n\n{why}"
    mailer.queue(db, user.email, mailer.title_case("[SalesTrack] Your account is ready"), body,
                 html=mailer.notification_html(name, f"{intro}\n\n{details}", link, why, link_label="Set your password"))


def send_reset_link(db: Session, user: User) -> None:
    token = new_token(db, user, RESET)
    link = link_for(token)
    name = mailer.person_name(user.full_name)
    intro = "We received a request to reset your SalesTrack CRM password."
    details = (f"Username: {user.email}\n\nChoose a new password with the button below. "
               f"The link works once and expires in {_lifetime_text(RESET)}.")
    why = "If you didn't ask for this, you can ignore this email: your password stays the same."
    body = f"Hi {name},\n\n{intro}\n\n{details}\n\nReset your password: {link}\n\n{why}"
    mailer.queue(db, user.email, mailer.title_case("[SalesTrack] Reset your password"), body,
                 html=mailer.notification_html(name, f"{intro}\n\n{details}", link, why, link_label="Reset your password"))


def send_link_for(db: Session, user: User) -> str:
    """Admin's Reset password / Resend setup link: a reset link for a user who has a password, a fresh setup link for
    one who hasn't set theirs yet. Their current password (if any) keeps working until they use the link.
    Returns the message for the Admin."""
    if user.password_set:
        send_reset_link(db, user)
        return f"A password reset link was emailed to {user.email}. It works once and expires in {_lifetime_text(RESET)}."
    send_setup_link(db, user)
    return f"A new link to set their password was emailed to {user.email}. It expires in {_lifetime_text(SETUP)}."


def request_reset(db: Session, email: str) -> str:
    """Forgot password: emails a reset link to an active user's registered address when allowed. Returns what happened,
    for the server log only (never shown to the person asking): "sent user_id=N", "cooldown user_id=N",
    "inactive user_id=N" or "no_account". The address itself is not in it."""
    address = (email or "").strip().lower()
    user = db.scalar(select(User).where(func.lower(User.email) == address).order_by(User.id).limit(1))
    if user is None:
        return "no_account"
    if not user.is_active:
        return f"inactive user_id={user.id}"
    last = db.scalar(select(PasswordToken.created_at).where(PasswordToken.user_id == user.id, PasswordToken.purpose == RESET)
                     .order_by(PasswordToken.created_at.desc()).limit(1))
    if last is not None and (now_utc() - last).total_seconds() < RESET_COOLDOWN_SECONDS:
        return f"cooldown user_id={user.id}"  # one email a minute is enough; a repeated click doesn't flood the inbox
    send_reset_link(db, user)
    return f"sent user_id={user.id}"


def problem_code(problem: str) -> str:
    """A refused link's reason as one word, for the server log."""
    return {LINK_INVALID: "invalid", LINK_USED: "used", LINK_EXPIRED: "expired", LINK_REPLACED: "replaced",
            ACCOUNT_INACTIVE: "inactive"}.get(problem, "other")


def find(db: Session, token: str) -> tuple[PasswordToken | None, str]:
    """The token's row and "" when it can be used now, otherwise (row or None, the message to show)."""
    if not token or len(token) > 200:
        return None, LINK_INVALID
    row = db.scalar(select(PasswordToken).where(PasswordToken.token_hash == _hash(token)))
    if row is None:
        return None, LINK_INVALID
    if row.used_at is not None:
        return row, LINK_REPLACED if row.expires_at <= row.used_at else LINK_USED
    if row.expires_at <= now_utc():
        return row, LINK_EXPIRED
    user = db.get(User, row.user_id)
    if user is None or not user.is_active:
        return row, ACCOUNT_INACTIVE
    return row, ""


def consume(db: Session, row: PasswordToken) -> bool:
    """Uses the link up: True for the one request that gets it. A single conditional UPDATE, so of two submissions at
    the same moment only one succeeds (PostgreSQL makes the second wait, then finds it used). False: it was used,
    cancelled or expired a moment ago."""
    now = now_utc()
    table = PasswordToken.__table__
    result = db.execute(table.update().where(table.c.id == row.id, table.c.used_at.is_(None), table.c.expires_at > now)
                        .values(used_at=now))
    return result.rowcount == 1
