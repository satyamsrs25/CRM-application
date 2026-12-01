"""Password links: the "set your password" link a new user gets, and the "reset your password" link from Forgot password.

- A link carries a random token (secrets.token_urlsafe, 256 bits). Only its SHA-256 is stored (password_tokens table),
  so a database copy can't be used to sign in as anyone.
- Each link works once and expires: a setup link after PASSWORD_SETUP_HOURS (default 72), a reset link after
  PASSWORD_RESET_MINUTES (default 60). A new link for the same user cancels that user's earlier unused links.
- The token is in the page address after the # (APP_URL/#/set-password/<token>), so the browser never sends it to the
  server in a request line or a Referer header; the app posts it to the API itself.
- Forgot password always answers the same way, whether or not the email belongs to a user, so it can't be used to find
  out who has an account. At most one reset email per user per RESET_COOLDOWN_SECONDS.
"""
import hashlib
import hmac
from html import escape as html_escape
import os
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app import mailer
from app.models import LoginAttempt, PasswordToken, User

SETUP = "setup"
RESET = "reset"
RESET_COOLDOWN_SECONDS = 60


def login_attempt_key(email: str) -> str:
    """Keep attempt records private while applying the same throttle to registered and unknown emails."""
    pepper = os.getenv("SECRET_KEY", "salestrack-dev-secret-change-me").encode()
    normalized = (email or "").strip().lower().encode()
    return hmac.new(pepper, normalized, hashlib.sha256).hexdigest()


def clear_login_attempts(db: Session, email: str) -> None:
    db.execute(delete(LoginAttempt).where(LoginAttempt.email_hash == login_attempt_key(email)))

LINK_INVALID = "This link is not valid. Ask for a new one from the sign-in page (Forgot password?)."
LINK_USED = "This link was already used. Sign in with your password, or ask for a new link from Forgot password?."
LINK_EXPIRED = "This link has expired. Ask for a new one from the sign-in page (Forgot password?)."
ACCOUNT_INACTIVE = "This account is deactivated. Contact your Admin."


def setup_hours() -> float:
    return float(os.getenv("PASSWORD_SETUP_HOURS", "72"))


def reset_minutes() -> float:
    return float(os.getenv("PASSWORD_RESET_MINUTES", "60"))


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


def new_token(db: Session, user: User, purpose: str) -> str:
    """A fresh link token for this user; their earlier unused links stop working."""
    now = now_utc()
    db.execute(update(PasswordToken)
               .where(PasswordToken.user_id == user.id, PasswordToken.used_at.is_(None))
               .values(used_at=now))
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


def _password_email_html(first_name: str, email: str, intro: str, link: str, button: str,
                         lifetime: str, safety_note: str) -> str:
    """Outlook-friendly HTML for the setup and reset messages; action labels and URLs stay caller-controlled."""
    esc = html_escape
    return f'''<!doctype html>
<html lang="en"><body style="margin:0;padding:0;background:#f2f5f9;font-family:Arial,Helvetica,sans-serif;color:#202b3c">
<table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="background:#f2f5f9">
  <tr><td align="center" style="padding:32px 12px">
    <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="600" style="width:100%;max-width:600px;background:#ffffff;border:1px solid #e2e8f0;border-radius:8px">
      <tr><td style="padding:22px 32px;background:#0868c9;color:#ffffff;font-size:20px;font-weight:bold">SalesTrack</td></tr>
      <tr><td style="padding:32px">
        <h1 style="margin:0 0 20px;font-size:24px;line-height:1.3;color:#152238">{esc(button)}</h1>
        <p style="margin:0 0 16px;font-size:15px;line-height:1.6">Hello {esc(first_name)},</p>
        <p style="margin:0 0 20px;font-size:15px;line-height:1.6">{esc(intro)}</p>
        <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="margin:0 0 20px;background:#f7f9fc;border:1px solid #e3e9f1">
          <tr><td style="padding:14px 16px;font-size:13px;line-height:1.5;color:#526174">Account email</td></tr>
          <tr><td style="padding:0 16px 14px;font-size:15px;line-height:1.5;font-weight:bold;color:#202b3c">{esc(email)}</td></tr>
        </table>
        <p style="margin:0 0 20px;font-size:14px;line-height:1.6;color:#526174">This secure link works once and expires in {esc(lifetime)}.</p>
        <table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 22px">
          <tr><td align="center" bgcolor="#0868c9" style="border-radius:6px">
            <a href="{esc(link)}" style="display:inline-block;padding:13px 22px;color:#ffffff;text-decoration:none;font-size:15px;font-weight:bold">{esc(button)}</a>
          </td></tr>
        </table>
        <p style="margin:0 0 12px;font-size:13px;line-height:1.6;color:#526174">{esc(safety_note)}</p>
        <p style="margin:0;font-size:13px;line-height:1.6;color:#526174">If the button doesn&apos;t work, copy and paste this address into your browser:<br>
          <a href="{esc(link)}" style="color:#0868c9;word-break:break-all">{esc(link)}</a>
        </p>
      </td></tr>
      <tr><td style="padding:18px 32px;border-top:1px solid #e8edf3;font-size:12px;line-height:1.5;color:#718096">This is an automated message from SalesTrack. Please do not reply.</td></tr>
    </table>
  </td></tr>
</table>
</body></html>'''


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
    why = "If you weren't expecting a SalesTrack account, contact your administrator."
    body = f"Hi {name},\n\n{intro}\n\n{details}\n\nSet your password: {link}\n\n{why}"
    mailer.queue(db, user.email, mailer.title_case("[SalesTrack] Your account is ready"), body,
                 html=_password_email_html(name, user.email, intro, link, "Set your password",
                                           _lifetime_text(SETUP), why))


def send_reset_link(db: Session, user: User) -> None:
    token = new_token(db, user, RESET)
    link = link_for(token)
    name = mailer.person_name(user.full_name)
    intro = "We received a request to reset your SalesTrack CRM password."
    details = (f"Username: {user.email}\n\nChoose a new password with the button below. "
               f"The link works once and expires in {_lifetime_text(RESET)}.")
    why = "If you didn't request this change, ignore this email. Your password will stay the same. Never share this link."
    body = f"Hi {name},\n\n{intro}\n\n{details}\n\nReset your password: {link}\n\n{why}"
    mailer.queue(db, user.email, mailer.title_case("[SalesTrack] Reset your password"), body,
                 html=_password_email_html(name, user.email, intro, link, "Reset your password",
                                           _lifetime_text(RESET), why))


def send_link_for(db: Session, user: User) -> str:
    """Admin's Reset password / Resend setup link: a reset link for a user who has a password, a fresh setup link for
    one who hasn't set theirs yet. Their current password (if any) keeps working until they use the link.
    Returns the message for the Admin."""
    if user.password_set:
        send_reset_link(db, user)
        return f"A password reset link was emailed to {user.email}. It works once and expires in {_lifetime_text(RESET)}."
    send_setup_link(db, user)
    return f"A new link to set their password was emailed to {user.email}. It expires in {_lifetime_text(SETUP)}."


def request_reset(db: Session, email: str) -> None:
    """Forgot password: emails a reset link when the address is an active user's. Says nothing either way."""
    user = db.scalar(select(User).where(User.email == (email or "").strip().lower()))
    if user is None or not user.is_active:
        return
    last = db.scalar(select(PasswordToken.created_at).where(PasswordToken.user_id == user.id, PasswordToken.purpose == RESET)
                     .order_by(PasswordToken.created_at.desc()).limit(1))
    if last is not None and (now_utc() - last).total_seconds() < RESET_COOLDOWN_SECONDS:
        return  # one email a minute is enough; a repeated click doesn't flood the inbox
    send_reset_link(db, user)


def find(db: Session, token: str) -> tuple[PasswordToken | None, str]:
    """The token's row and "" when it can be used now, otherwise (row or None, the message to show)."""
    if not token or len(token) > 200:
        return None, LINK_INVALID
    row = db.scalar(select(PasswordToken).where(PasswordToken.token_hash == _hash(token)))
    if row is None:
        return None, LINK_INVALID
    if row.used_at is not None:
        return row, LINK_USED
    if row.expires_at <= now_utc():
        return row, LINK_EXPIRED
    user = db.get(User, row.user_id)
    if user is None or not user.is_active:
        return row, ACCOUNT_INACTIVE
    return row, ""
