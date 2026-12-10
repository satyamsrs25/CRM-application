"""Login, your own password, and user management (Admin only).

There is no public sign up: a default Admin is created on the first start (see app/security.py),
and the Admin adds Managers and Salespeople from the Users page.
Passwords are stored as bcrypt hashes and must meet the password rule when set (app/passwords.py). Login starts a
server-side session (app/sessions.py) and returns a token the app sends on every request; after 3 incorrect passwords
in a row, signing in with that address is paused for 5 minutes (app/login_lockout.py).
"""
import asyncio
import logging
import os
import re
import secrets
from datetime import datetime
from time import monotonic

import bcrypt
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session, selectinload

from app import audit, login_lockout, mailer, password_links, passwords, schemas, sessions
from app.constants import LEAD_OPEN_STAGES, OPPORTUNITY_OPEN_STAGES
from app.database import get_db
from app.models import Account, Contact, Lead, LeadTransfer, Opportunity, Task, User
from app.models import ActivityLog, RolePermission
from app.security import (PERMISSION_GROUPS, PERMISSIONS, ROLES, acting_user, default_permissions, authenticate, bearer, read_claims, require, require_admin, team_ids,
                          role_permissions, user_permissions)
from app.services import get_or_404, log_activity, notify

log = logging.getLogger("crm.auth")
router = APIRouter(prefix="/api", tags=["Login and users"])
protected = APIRouter(prefix="/api", tags=["Login and users"], dependencies=[Depends(authenticate)])

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def allowed_domains() -> list[str]:
    """Email domains new users may have (ALLOWED_EMAIL_DOMAINS in .env, comma separated). Empty = any domain."""
    raw = os.getenv("ALLOWED_EMAIL_DOMAINS", "srsconsultinginc.com")
    return [d.strip().lower().lstrip("@") for d in raw.split(",") if d.strip()]


def check_user_email(email: str) -> str:
    """A valid company email: personal addresses (Gmail, Outlook.com...) are refused."""
    email = email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=422, detail="Enter a valid email address")
    domains = allowed_domains()
    if domains and email.rsplit("@", 1)[1] not in domains:
        raise HTTPException(status_code=422, detail="Use a company email address ending in "
                            + " or ".join("@" + d for d in domains) + ". Personal emails aren't allowed.")
    return email


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=10)).decode()


def check_password(password: str, stored: str | None) -> bool:
    try:
        return bool(stored) and bcrypt.checkpw(password.encode(), stored.encode())
    except ValueError:  # stored value is not a bcrypt hash
        return False


def strong_enough(password: str) -> str:
    """The password rule (app/passwords.py): checked wherever a password is set, never at sign-in."""
    problem = passwords.problem(password)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    return password


# compared with when the email has no account, so that answer takes as long as a wrong password (no faster reply
# that shows which addresses have an account)
NO_ACCOUNT_HASH = hash_password(secrets.token_urlsafe(16))


# ---------- password links (no login needed): new user's "set your password", and Forgot password ----------

# The one answer for every valid address: it never says whether an account exists or that an email was sent.
FORGOT_ANSWER = ("If this email address belongs to an active SalesTrack account, a link to reset the password will be "
                 "sent to it. Check your inbox and spam folder in a few minutes.")


def forgot_min_seconds() -> float:
    """Every Forgot password answer waits this long (FORGOT_PASSWORD_MIN_SECONDS, default 0.5, at most 5): the same
    short delay for every valid address. The account lookup, the link and the email run after the answer is sent
    (forgot_password), so their duration never shows in the answer's timing; the delay only keeps answers uniform."""
    try:
        return min(max(float(os.getenv("FORGOT_PASSWORD_MIN_SECONDS", "0.5")), 0.0), 5.0)
    except ValueError:
        return 0.5


async def _pause(seconds: float) -> None:
    await asyncio.sleep(seconds)


def _request_reset(db: Session, email: str) -> None:
    """The work behind Forgot password, run after the answer has been sent: find the account, save a new link and
    email it (MAIL_ASYNC=false sends it inside the commit, otherwise a mail thread does). A failure is logged with its
    traceback; the person already has the same answer as everyone. Closes the session itself, whenever the request's
    own dependency closes it."""
    try:
        outcome = password_links.request_reset(db, email)
        db.commit()  # the email goes out after the commit (mailer outbox)
        log.info("Password reset request: outcome=%s", outcome)  # never the address
    except Exception:
        db.rollback()
        log.exception("Password reset request failed")
    finally:
        db.close()


@router.post("/auth/forgot-password")
async def forgot_password(data: schemas.ForgotPassword, background: BackgroundTasks, db: Session = Depends(get_db)):
    """Emails a one-time reset link to an active user's registered address. A registered, unknown or deactivated
    address gets the same answer (status, words and the same delay); only a malformed address is refused.
    The answer is sent before the account is even looked up (a background task does the lookup, the link and the
    email), so a slow database or mail server can't make an address with an account answer later."""
    started = monotonic()
    email = data.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=422, detail="Enter a valid email address")
    await _pause(max(0.0, forgot_min_seconds() - (monotonic() - started)))
    background.add_task(_request_reset, db, email)  # runs once the answer has been sent
    return {"message": FORGOT_ANSWER}


@router.get("/auth/password-link/{token}")
def check_password_link(token: str, db: Session = Depends(get_db)):
    """The set-password page checks its link first, so an expired or used link says so before anything is typed."""
    row, problem = password_links.find(db, token)
    if problem:
        log.info("password link refused reason=%s", password_links.problem_code(problem))
        raise HTTPException(status_code=410 if row is not None else 404, detail=problem)
    user = db.get(User, row.user_id)
    return {"purpose": row.purpose, "email": user.email, "full_name": user.full_name, "expires_at": row.expires_at}


@router.post("/auth/set-password")
def set_password(data: schemas.SetPassword, db: Session = Depends(get_db)):
    """Sets the password from a setup or reset link. The link works once, also when the form is sent twice at the same
    moment (only one is accepted); the user's other links stop working, and so does every session they had."""
    row, problem = password_links.find(db, data.token)
    if problem:
        log.info("password link refused reason=%s", password_links.problem_code(problem))
        raise HTTPException(status_code=410 if row is not None else 404, detail=problem)
    strong_enough(data.password)  # a password that doesn't meet the rule leaves the link usable
    if not password_links.consume(db, row):  # another submission got it first, or it expired a moment ago
        db.rollback()
        _, problem = password_links.find(db, data.token)
        log.info("password link refused reason=%s (used at the same moment)",
                 password_links.problem_code(problem or password_links.LINK_USED))
        raise HTTPException(status_code=410, detail=problem or password_links.LINK_USED)
    user = db.get(User, row.user_id)
    user.password_hash = hash_password(data.password)
    password_links.cancel_unused(db, user.id)
    signed_out = sessions.end_all(db, user.id, sessions.ENDED_PASSWORD)
    log_activity(db, user.id, "Password set" if row.purpose == password_links.SETUP else "Password reset by user",
                 user.full_name, "from the emailed link" + (f"; {signed_out} signed-in session(s) ended" if signed_out else ""))
    db.commit()
    log.info("password set from link purpose=%s user_id=%s sessions_ended=%d", row.purpose, user.id, signed_out)
    return {"message": "Your password was set. Sign in with your email and new password.", "email": user.email}


def _paused(until) -> HTTPException:
    return HTTPException(status_code=429, headers={"Retry-After": str(login_lockout.retry_after(until))},
                         detail="Too many incorrect attempts. For your security, signing in to this account is paused. "
                                f"Try again in {login_lockout.wait_text(until)}.")


@router.post("/auth/login", response_model=schemas.LoginResponse)
def login(data: schemas.LoginRequest, db: Session = Depends(get_db)):
    """Checks the password and starts a server-side session (app/sessions.py). After 3 incorrect passwords in a row,
    signing in with that address is paused for 5 minutes (app/login_lockout.py): during the pause the password isn't
    checked, so the correct one doesn't get in either. The answers never show whether an address has an account."""
    email = data.email.strip().lower()
    key = login_lockout.key(email)
    until = login_lockout.paused_until(db, key)
    if until:
        log.info("sign-in refused reason=paused")
        raise _paused(until)
    user = db.scalar(select(User).where(func.lower(User.email) == email).order_by(User.id).limit(1))
    correct = check_password(data.password, user.password_hash if user else NO_ACCOUNT_HASH) and user is not None
    if not correct:
        failures, until = login_lockout.record_failure(db, key)
        db.commit()
        account = f"user_id={user.id}" if user is not None else "account=none"  # never the address typed
        if until:
            log.warning("sign-in paused after incorrect passwords %s failures=%d", account, failures)
            raise _paused(until)
        log.info("sign-in refused reason=wrong_password %s failures=%d", account, failures)
        pause = int(login_lockout.PAUSE.total_seconds() // 60)
        last = (f" One more incorrect attempt will pause signing in to this account for {pause} minutes."
                if failures == login_lockout.MAX_FAILURES - 1 else "")
        raise HTTPException(status_code=401, detail="Wrong email or password." + last)
    until = login_lockout.paused_until(db, key, lock=True)  # paused by a parallel attempt while this was checked
    if until:
        db.rollback()
        log.info("sign-in refused reason=paused user_id=%s", user.id)
        raise _paused(until)
    login_lockout.clear(db, key)
    if not user.is_active:
        db.commit()
        log.info("sign-in refused reason=inactive user_id=%s", user.id)
        raise HTTPException(status_code=403, detail="This account is deactivated. Contact your Admin.")
    token = sessions.start(db, user.id)
    db.commit()
    return {"message": "Login successful", "user": with_permissions(db, user), "token": token,
            "session": sessions.policy()}


@router.post("/auth/logout")
def logout(data: schemas.Logout | None = None, credentials=Depends(bearer), db: Session = Depends(get_db)):
    """Log Out, and the app's automatic sign-out after inactivity: ends this login's session on the server, so its
    token stops working everywhere at once (other tabs, a copied token). Always the same answer, also for a session
    that has already ended."""
    claims = read_claims(credentials.credentials) if credentials else None
    if claims and claims[1]:
        row = sessions.find(db, claims[0], claims[1])
        if row is not None:
            sessions.end(row, sessions.ENDED_IDLE if data and data.reason == "idle" else sessions.ENDED_LOGOUT)
            db.commit()
    return {"message": "Signed out"}


@protected.post("/auth/activity")
def report_activity(db: Session = Depends(get_db)):
    """The person used the app (typed, clicked, touched, the wheel, moved the mouse): their session's idle time starts
    again. The app sends this at most every 15 seconds and at once on Continue Session, never for background refreshes.
    An ended or run-out session is refused (401) and stays ended. Returns the inactivity settings."""
    me = acting_user()
    if me.session_id is None or not sessions.touch(db, me.session_id):
        db.rollback()
        raise HTTPException(status_code=401, detail="Please log in again", headers={"WWW-Authenticate": "Bearer"})
    db.commit()
    return sessions.policy()


def with_permissions(db: Session, user: User) -> schemas.UserOut:
    """The user plus what they are allowed to do (the app shows or hides buttons with it)."""
    return schemas.UserOut.model_validate(user).model_copy(update={"permissions": sorted(user_permissions(db, user))})


@protected.get("/auth/me", response_model=schemas.UserOut)
def me(db: Session = Depends(get_db)):
    """The logged-in user and their permissions (the app calls this to check the saved login is still valid)."""
    return with_permissions(db, db.get(User, acting_user().id))


@protected.put("/auth/me", response_model=schemas.UserOut)
def update_my_profile(data: schemas.ProfileUpdate, db: Session = Depends(get_db)):
    """My Profile: your name and which notifications you also get by email."""
    user = db.get(User, acting_user().id)
    changes = data.model_dump(exclude_unset=True, exclude_none=True)
    if "full_name" in changes:
        changes["full_name"] = " ".join(changes["full_name"].split())
    for field, value in changes.items():
        setattr(user, field, value)
    db.commit()
    db.refresh(user)
    return with_permissions(db, user)


@protected.put("/auth/password")
def change_my_password(data: schemas.PasswordChange, db: Session = Depends(get_db)):
    """Change Password: the new one must meet the password rule. The user's other sessions (other browsers and
    devices) are signed out and unused password links stop working; this session stays signed in."""
    me = acting_user()
    user = db.get(User, me.id)
    if not check_password(data.current_password, user.password_hash):
        log.info("password change refused reason=wrong_current_password user_id=%s", user.id)
        raise HTTPException(status_code=400, detail="Current password is wrong")
    user.password_hash = hash_password(strong_enough(data.new_password))
    password_links.cancel_unused(db, user.id)
    signed_out = sessions.end_all(db, user.id, sessions.ENDED_PASSWORD, keep=me.session_id)
    db.commit()
    log.info("password changed user_id=%s other_sessions_ended=%d", user.id, signed_out)
    return {"message": "Password changed", "other_sessions_signed_out": signed_out}


@protected.get("/users", response_model=list[schemas.UserOut])
def list_users(include_inactive: bool = False, db: Session = Depends(get_db)):
    """Active users for the owner / assigned-to dropdowns. include_inactive=true (Admin): everyone."""
    query = select(User).order_by(User.full_name)
    me = acting_user()
    if not (include_inactive and (me.can("manage_users") or me.can("grant_team_access") or me.can("manage_team"))):
        query = query.where(User.is_active.is_(True))
    return db.scalars(query).all()


# ---------- Admin: users ----------

def active_admins(db: Session) -> int:
    return db.scalar(select(func.count(User.id)).where(User.role == "Admin", User.is_active.is_(True)))


def check_manager(db: Session, manager_id: int | None) -> User | None:
    """The Manager a Salesperson reports to: an active Manager (None / 0 = no Manager)."""
    if not manager_id:
        return None
    manager = db.get(User, manager_id)
    if manager is None or not (manager.role == "Manager" or manager.grant_manager) or not manager.is_active:
        raise HTTPException(status_code=400, detail="Reports To must be an active Manager")
    return manager


def require_team_member(db: Session, user: User):
    """A Manager (Manage own team) may change only the Salespeople who report to them."""
    me = acting_user()
    if user.effective_role == "Admin" and not me.is_admin:
        raise HTTPException(status_code=403, detail="Only an Admin can change this user.")
    if me.can("manage_users"):
        return me
    if not me.can("manage_team"):
        require("manage_users")
    if user.effective_role != "Salesperson" or user.reports_to_id != me.id:
        raise HTTPException(status_code=403, detail=f"{user.full_name} isn't in your team. Only the Admin can change this user.")
    return me


@protected.post("/users", response_model=schemas.UserOut, status_code=status.HTTP_201_CREATED)
def create_user(data: schemas.UserCreate, db: Session = Depends(get_db)):
    """Admin adds a Manager, Salesperson or another Admin; a Manager (Manage own team) adds a Salesperson to their
    own team. They get a welcome email with a one-time link to set their own password (no password is emailed).
    Every add is in the Admin's Activity Log."""
    me = acting_user()
    if (data.grant_admin or data.grant_manager) and not me.is_admin:
        raise HTTPException(status_code=403, detail="Only an Admin can grant additional permissions")
    validate_grants(data.role, data.grant_admin, data.grant_manager)
    if me.can("manage_users"):
        manager = check_manager(db, data.reports_to_id) if data.role == "Salesperson" else None
    elif me.can("manage_team"):
        if data.role != "Salesperson":
            raise HTTPException(status_code=403, detail="Managers can add Salespeople only. Ask the Admin to add a Manager or Admin.")
        manager = db.get(User, me.id)  # always in the Manager's own team
    else:
        require_admin("add users")
    email = check_user_email(data.email)
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        raise HTTPException(status_code=409, detail="A user with this email already exists")
    password_hash = hash_password(strong_enough(data.password)) if data.password else password_links.unusable_password_hash()
    user = User(full_name=" ".join(data.full_name.split()), email=email, password_hash=password_hash, role=data.role,
                reports_to_id=manager.id if manager else None, grant_admin=data.grant_admin, grant_manager=data.grant_manager)
    db.add(user)
    db.flush()
    password_links.send_setup_link(db, user)  # "set your password" link, sent after the save succeeds
    team = f" • Reports to {manager.full_name}" if manager else ""
    log_activity(db, me.id, "User added", user.full_name, f"{user.role} • {user.email}{team}"
                 + (" • added by their Manager" if not me.can("manage_users") else ""))
    if user.grant_admin or user.grant_manager:
        log_grants(db, me, user, False, False)
    db.commit()
    db.refresh(user)
    return user


def validate_grants(role: str, admin: bool, manager: bool):
    if role == "Admin" and (admin or manager):
        raise HTTPException(status_code=422, detail="Admins already have all permissions")
    if role == "Manager" and manager:
        raise HTTPException(status_code=422, detail="Managers already have Manager permissions")


def log_grants(db, me, user, old_admin, old_manager):
    changes = []
    for label, before, after in (("Admin", old_admin, user.grant_admin), ("Manager", old_manager, user.grant_manager)):
        if before != after:
            changes.append(f"{label} permissions {'granted' if after else 'removed'}")
    if changes:
        user.access_changed_at = datetime.now().replace(microsecond=0)
        log_activity(db, me.id, "User permissions changed", user.full_name, "; ".join(changes))


@protected.put("/users/{user_id}/grants", response_model=schemas.UserOut)
def change_user_grants(user_id: int, data: schemas.UserGrants, db: Session = Depends(get_db)):
    me = acting_user()
    if not me.is_admin:
        raise HTTPException(status_code=403, detail="Only an Admin can grant additional permissions")
    user = get_or_404(db, User, user_id, "User")
    validate_grants(user.role, data.grant_admin, data.grant_manager)
    before = user.grant_admin, user.grant_manager
    user.grant_admin, user.grant_manager = data.grant_admin, data.grant_manager
    log_grants(db, me, user, *before)
    db.commit()
    db.refresh(user)
    return with_permissions(db, user)


@protected.put("/users/{user_id}", response_model=schemas.UserOut)
def update_user(user_id: int, data: schemas.UserUpdate, db: Session = Depends(get_db)):
    """Admin changes a user's name, email (their username), role, Manager (Reports To), or activates / deactivates
    them. A Manager (Manage own team) can only deactivate or activate the Salespeople in their team.
    Role and access changes are saved with the date and time (role_changed_at / access_changed_at) and logged."""
    user = get_or_404(db, User, user_id, "User")
    me = require_team_member(db, user)
    changes = data.model_dump(exclude_unset=True, exclude_none=True)
    if not me.can("manage_users") and set(changes) - {"is_active"}:
        raise HTTPException(status_code=403, detail="Managers can only deactivate or activate people in their team")
    if "reports_to_id" in changes:
        role = changes.get("role", user.role)
        manager = check_manager(db, changes["reports_to_id"]) if role == "Salesperson" else None
        if changes["reports_to_id"] and manager is None:
            raise HTTPException(status_code=400, detail="Only Salespeople report to a Manager")
        new_id = manager.id if manager else None
        if new_id != user.reports_to_id:
            log_activity(db, me.id, "Manager changed", user.full_name,
                         f"{user.reports_to_name or 'No Manager'} → {manager.full_name if manager else 'No Manager'}")
            if manager:
                notify(db, manager.id, "Salesperson added to your team",
                       f"{me.full_name} added {user.full_name} to your team.", link="/users", category="assignment")
        changes["reports_to_id"] = new_id
    if "is_active" in changes and changes["is_active"] is False and user.id == me.id:
        raise HTTPException(status_code=400, detail="You can't deactivate yourself")
    if changes.get("role") == user.role:
        changes.pop("role")
    losing_admin = user.role == "Admin" and user.is_active and (
        changes.get("role", "Admin") != "Admin" or changes.get("is_active") is False)
    if losing_admin and user.id == me.id:
        raise HTTPException(status_code=400, detail="You can't remove your own Admin access. Contact another Admin.")
    if losing_admin and active_admins(db) <= 1:
        raise HTTPException(status_code=400, detail="There must be at least one active Admin")
    if "full_name" in changes:
        changes["full_name"] = " ".join(changes["full_name"].split())
    if "email" in changes and changes["email"].strip().lower() == user.email:
        changes.pop("email")
    if "email" in changes:
        email = check_user_email(changes["email"])
        if db.scalar(select(User.id).where(User.email == email, User.id != user.id)) is not None:
            raise HTTPException(status_code=409, detail="A user with this email already exists")
        changes["email"] = email
    changed = [label for field, label in (("full_name", "name"), ("email", "email"))
               if field in changes and changes[field] != getattr(user, field)]
    if changed:
        log_activity(db, me.id, "User details changed", user.full_name, "Changed " + " and ".join(changed))
    stamp = datetime.now().replace(microsecond=0)
    if "is_active" in changes and changes["is_active"] != user.is_active:
        log_activity(db, me.id, "User activated" if changes["is_active"] else "User deactivated", user.full_name,
                     None if me.can("manage_users") else "By their Manager")
        user.access_changed_at = stamp
        if not changes["is_active"]:
            sessions.end_all(db, user.id, sessions.ENDED_DEACTIVATED)  # signed out everywhere, also if reactivated
    if "role" in changes:
        log_activity(db, me.id, "Role changed", user.full_name, f"{user.role} → {changes['role']}")
        notify(db, user.id, "Your role was changed", f"{me.full_name} changed your role from {user.role} to {changes['role']}.",
               link="/", category="assignment")
        user.role_changed_at = stamp
        if changes["role"] != "Salesperson":
            user.team_access = False  # team access is only for Salespeople (others already see the team)
            changes["reports_to_id"] = None  # only Salespeople report to a Manager
    previous_grants = user.grant_admin, user.grant_manager
    if changes.get("role") == "Admin":
        user.grant_admin = user.grant_manager = False
    elif changes.get("role") == "Manager":
        user.grant_manager = False
    log_grants(db, me, user, *previous_grants)
    for field, value in changes.items():
        setattr(user, field, value)
    db.commit()
    db.refresh(user)
    return with_permissions(db, user)


@protected.put("/users/{user_id}/password")
def reset_password(user_id: int, db: Session = Depends(get_db)):
    """Admin's Reset password: emails the user a one-time link to choose a new password (no password is set by the
    Admin or emailed). A user who hasn't set a password yet gets a fresh setup link instead."""
    require_admin("reset passwords")
    return send_password_link(user_id, db)


@protected.post("/users/{user_id}/password-link")
def send_password_link(user_id: int, db: Session = Depends(get_db)):
    """Reset password (Admin, or the user's Manager with Manage own team): a reset link for a user with a password, or a
    fresh setup link for one who hasn't set theirs (e.g. the welcome link expired). Earlier links stop working."""
    user = get_or_404(db, User, user_id, "User")
    me = require_team_member(db, user)
    if not user.is_active:
        raise HTTPException(status_code=400, detail=f"{user.full_name} is deactivated. Activate them first.")
    if user.id == me.id:
        raise HTTPException(status_code=400, detail="To change your own password, use Change Password in your profile menu.")
    reset = user.password_set
    message = password_links.send_link_for(db, user)
    log_activity(db, me.id, "Password reset link sent" if reset else "Password setup link sent", user.full_name, user.email)
    db.commit()
    log.info("password link sent purpose=%s user_id=%s by_user_id=%s", "reset" if reset else "setup", user.id, me.id)
    return {"message": message}


@protected.post("/users/{user_id}/transfer")
def transfer_records(user_id: int, data: schemas.TransferRecords, db: Session = Depends(get_db)):
    """Moves a user's open leads, open opportunities, accounts, contacts and open tasks to another user
    (e.g. when someone leaves). Closed records keep their owner, so the history stays correct."""
    source = get_or_404(db, User, user_id, "User")
    me = require_team_member(db, source)
    target = get_or_404(db, User, data.to_user_id, "User")
    if not me.can("manage_users") and target.id != me.id and target.id not in team_ids(db, me.id):
        raise HTTPException(status_code=403, detail="Pick yourself or someone in your team to receive the records")
    if source.id == target.id:
        raise HTTPException(status_code=400, detail="Pick a different user to receive the records")
    if not target.is_active:
        raise HTTPException(status_code=400, detail=f"{target.full_name} is deactivated")
    # each open lead's Transfer History shows the move (the stage, history and tasks stay as they are)
    for lead_id in db.scalars(select(Lead.id).where(Lead.owner_id == source.id, Lead.stage.in_(LEAD_OPEN_STAGES))).all():
        db.add(LeadTransfer(lead_id=lead_id, from_user_id=source.id, to_user_id=target.id, transferred_by_id=me.id,
                            note=f"{source.full_name}'s records moved to {target.full_name}"))
    moved = {}
    for label, model, extra in (
        ("leads", Lead, Lead.stage.in_(LEAD_OPEN_STAGES)),
        ("opportunities", Opportunity, Opportunity.stage.in_(OPPORTUNITY_OPEN_STAGES)),
        ("accounts", Account, None),
        ("contacts", Contact, None),
        ("tasks", Task, Task.status == "Open"),
    ):
        query = update(model).where(model.owner_id == source.id)
        if extra is not None:
            query = query.where(extra)
        moved[label] = db.execute(query.values(owner_id=target.id)).rowcount
    if data.deactivate:
        if source.id == me.id:
            raise HTTPException(status_code=400, detail="You can't deactivate yourself")
        if source.role == "Admin" and source.is_active and active_admins(db) <= 1:
            raise HTTPException(status_code=400, detail="There must be at least one active Admin")
        source.is_active = False
        sessions.end_all(db, source.id, sessions.ENDED_DEACTIVATED)
    total = sum(moved.values())
    log_activity(db, me.id, "Records transferred", f"{source.full_name} → {target.full_name}",
                 (", ".join(f"{n} {label}" for label, n in moved.items() if n) or "No open records")
                 + ("; user deactivated" if data.deactivate else ""))
    if total:
        summary = ", ".join(f"{n} {label}" for label, n in moved.items() if n)
        notify(db, target.id, "Records assigned to you", category="assignment", message=
               f"{me.full_name} moved {source.full_name}'s records to you: {summary}.", link="/")
    db.commit()
    return {"moved": moved, "total": total, "deactivated": bool(data.deactivate)}


# ---------- team access (Manager) ----------

@protected.put("/users/{user_id}/team-access", response_model=schemas.UserOut)
def set_team_access(user_id: int, data: schemas.TeamAccess, db: Session = Depends(get_db)):
    """A Manager (or Admin) lets a salesperson see the whole team's records, or takes it back."""
    me = require("grant_team_access")
    user = get_or_404(db, User, user_id, "User")
    if user.role != "Salesperson":
        raise HTTPException(status_code=400, detail="Team access is only for Salespeople (Managers and Admins already have it)")
    if user.team_access != data.team_access:
        user.team_access = data.team_access
        user.access_changed_at = datetime.now().replace(microsecond=0)
        log_activity(db, me.id, "Team access given" if data.team_access else "Team access removed", user.full_name)
        notify(db, user.id, "Team access given" if data.team_access else "Team access removed",
               f"{me.full_name} {'gave you access to see' if data.team_access else 'removed your access to'} "
               "the whole team's records.", link="/", category="assignment")
    db.commit()
    db.refresh(user)
    return user


# ---------- roles & permissions (Admin) ----------

@protected.get("/permissions")
def permission_matrix(db: Session = Depends(get_db)):
    """The Roles & Permissions page: every permission and which roles have it."""
    if not acting_user().can("manage_permissions"):
        require("manage_users")
    changes = {(r.role, r.permission): r for r in db.scalars(select(RolePermission)).all()}
    granted = {role: role_permissions(db, role) for role in ROLES}
    defaults = {role: default_permissions(role) for role in ROLES}
    group_of = {key: group for group, keys in PERMISSION_GROUPS.items() for key in keys}
    rows = []
    for key, (label, description, _) in PERMISSIONS.items():
        roles = {}
        for role in ROLES:
            row = changes.get((role, key))
            roles[role] = {
                "allowed": key in granted[role],
                "default": key in defaults[role],
                "locked": role == "Admin",
                "changed_by": row.updated_by.full_name if row and row.updated_by else None,
                "changed_at": row.updated_at if row else None,
            }
        rows.append({"key": key, "label": label, "description": description, "group": group_of.get(key, "Other"),
                     "roles": roles})
    return {"roles": list(ROLES), "permissions": rows}


@protected.put("/permissions")
def set_permission(data: schemas.PermissionChange, db: Session = Depends(get_db)):
    """Admin turns one permission on or off for Manager or Salesperson (the Admin's own are locked)."""
    me = require("manage_permissions")
    if data.permission not in PERMISSIONS:
        raise HTTPException(status_code=404, detail=f"Unknown permission {data.permission}")
    if data.role == "Admin":
        raise HTTPException(status_code=400, detail="The Admin's permissions can't be changed")
    row = db.get(RolePermission, (data.role, data.permission))
    if row is None:
        row = RolePermission(role=data.role, permission=data.permission, allowed=data.allowed)
        db.add(row)
    row.allowed = data.allowed
    row.updated_by_id = me.id
    label = PERMISSIONS[data.permission][0]
    log_activity(db, me.id, "Permission changed", f"{label} • {data.role}", "Allowed" if data.allowed else "Not allowed")
    db.commit()
    return {"message": f"{label} {'given to' if data.allowed else 'removed from'} {data.role}s"}


# ---------- activity log (Admin) and Team Activity (Manager) ----------

# Tabs of the Activity Log. An action's tab comes from its name (see category_of).
# ---------- Activity Log (app/audit.py): the Admin and Managers only ----------

def activity_scope(db: Session) -> set[int] | None:
    """Whose activity the user may see: None = everyone's; otherwise the actors whose lines are shown.
    Only the Admin and Managers: a Salesperson is refused even with team visibility or Manage users.
    The Admin (and a Manager the Admin has given Manage users) sees everyone's, System lines included. Other Managers
    see their own and their team's activity (Salespeople reporting to them) when they may manage their team or see
    team records, plus the automatic completion of their team's campaigns (audit.scope_condition); never the Admin's
    lines or other System lines."""
    me = acting_user()
    if me.role not in ("Admin", "Manager"):
        raise HTTPException(status_code=403, detail="Only the Admin and Managers can see the Activity Log")
    if me.role == "Admin" or me.can("manage_users"):
        return None
    if me.can("manage_team") or me.can("view_team_records"):
        members = team_ids(db, me.id) | {me.id}
        # An Admin grant retains Reports To, but their Admin activity stays private from ordinary Managers.
        return set(db.scalars(select(User.id).where(User.id.in_(members), User.effective_role != "Admin")))
    raise HTTPException(status_code=403, detail="Only the Admin and Managers can see the Activity Log")


def _day(value: str | None, label: str):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{label}: use a date like 2026-12-03") from None


def _activity_filters(scope, *, zone, actor_id=None, action=None, date_from=None, date_to=None, q=None) -> list:
    """WHERE conditions (everything except the category), applied in SQL before counting and paging."""
    conditions = []
    if scope is not None:
        conditions.append(audit.scope_condition(scope))
    if actor_id is not None:
        conditions.append(ActivityLog.actor_id.is_(None) if actor_id == 0 else ActivityLog.actor_id == actor_id)
    if action:
        conditions.append(ActivityLog.action == action)
    start, end = audit.day_range(_day(date_from, "From"), _day(date_to, "To"), zone)
    if start is not None:
        conditions.append(ActivityLog.created_at >= start)
    if end is not None:
        conditions.append(ActivityLog.created_at < end)
    words = (q or "").strip()
    if words:
        like = "%" + words.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        actor_name = select(User.full_name).where(User.id == ActivityLog.actor_id).scalar_subquery()
        matches = [ActivityLog.action.ilike(like, escape="\\"), ActivityLog.target.ilike(like, escape="\\"),
                   ActivityLog.details.ilike(like, escape="\\"), actor_name.ilike(like, escape="\\")]
        if "system".startswith(words.lower()):
            matches.append(ActivityLog.actor_id.is_(None))
        conditions.append(or_(*matches))
    return conditions


def _activity_row(row: ActivityLog, actor: str | None, links: dict) -> dict:
    by = "System" if row.actor_id is None else (actor or "Former user")
    return {"id": row.id, "at": audit.aware(row.created_at), "by": by, "by_id": row.actor_id, "action": row.action,
            "category": audit.category_of(row.action), "target": row.target, "details": row.details,
            "record_type": row.record_type,
            "link": links.get((row.record_type, row.record_id)) if row.record_type else None}


@protected.get("/activity")
def activity_page(category: str | None = None, actor_id: int | None = None, action: str | None = None,
                  date_from: str | None = None, date_to: str | None = None, q: str | None = None,
                  page: int = 1, page_size: int = 25, timezone: str = "UTC", db: Session = Depends(get_db)):
    """The Activity Log page: newest first, with category tabs (and their counts), Done by (0 = System), action,
    search and From / To days in the viewer's IANA time zone (UTC if omitted). Everything is filtered and counted in the database
    before paging, so counts and pages cover every permitted line. Reading never changes anything."""
    scope = activity_scope(db)
    try:
        zone, zone_label = audit.display_zone(timezone)
    except (KeyError, ValueError):
        raise HTTPException(status_code=422, detail="Choose a valid IANA time zone, such as Asia/Kolkata or America/New_York") from None
    if category and category not in audit.CATEGORIES:
        raise HTTPException(status_code=422, detail="Unknown activity type")
    conditions = _activity_filters(scope, zone=zone, actor_id=actor_id, action=action, date_from=date_from, date_to=date_to, q=q)
    kind = audit.category_sql(ActivityLog.action)
    counts = {key: 0 for key in audit.CATEGORIES}
    for key, n in db.execute(select(kind, func.count()).where(*conditions).group_by(kind)).all():
        counts[key] = n
    total = counts[category] if category else sum(counts.values())
    if category:
        conditions.append(kind == category)
    page_size = min(max(page_size, 5), 100)
    pages = max(1, -(-total // page_size))
    page = min(max(page, 1), pages)
    actor_name = select(User.full_name).where(User.id == ActivityLog.actor_id).scalar_subquery()
    found = db.execute(select(ActivityLog, actor_name.label("actor")).where(*conditions)
                       .order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc())
                       .offset((page - 1) * page_size).limit(page_size)).all()
    links = audit.record_links(db, [(r.record_type, r.record_id) for r, _ in found if r.record_type], scope)
    scoped = [audit.scope_condition(scope)] if scope is not None else []
    action_query = select(ActivityLog.action).where(*scoped).distinct()
    if category:
        action_query = action_query.where(kind == category)
    actor_ids = select(ActivityLog.actor_id).where(*scoped).distinct()
    # the email tells apart two people with the same name in the Done by filter
    people = [{"id": i, "name": n, "email": e} for i, n, e in db.execute(
        select(User.id, User.full_name, User.email).where(User.id.in_(actor_ids)).order_by(User.full_name)).all()]
    if db.scalar(select(ActivityLog.id).where(ActivityLog.actor_id.is_(None), *scoped).limit(1)):  # System lines seen
        people.append({"id": 0, "name": "System"})
    return {
        "rows": [_activity_row(r, actor, links) for r, actor in found],
        "total": total, "page": page, "pages": pages, "page_size": page_size,
        "counts": counts, "all": sum(counts.values()),
        "categories": [{"key": k, "label": v} for k, v in audit.CATEGORIES.items()],
        "actions": sorted(db.scalars(action_query).all()),
        "people": people,
        "scope": "all" if scope is None else "team",
        "timezone": {"label": zone_label, "name": str(zone)},
    }


@protected.get("/activity-log")
def activity_log(limit: int = 300, db: Session = Depends(get_db)):
    """The newest lines of the whole log (older screens and tools): as before, only for those who see everyone's
    activity (the Admin, or a Manager given Manage users); never a Salesperson."""
    if activity_scope(db) is not None:
        raise HTTPException(status_code=403, detail="Only the Admin can see the whole Activity Log")
    actor_name = select(User.full_name).where(User.id == ActivityLog.actor_id).scalar_subquery()
    query = select(ActivityLog, actor_name.label("actor"))
    found = db.execute(query.order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc())
                       .limit(min(max(limit, 1), 1000))).all()
    return [_activity_row(r, actor, {}) for r, actor in found]
