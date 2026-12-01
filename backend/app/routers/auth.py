"""Login, your own password, and user management (Admin only).

There is no public sign up: a default Admin is created on the first start (see app/security.py),
and the Admin adds Managers and Salespeople from the Users page.
Passwords are stored as bcrypt hashes. Login returns a token the app sends on every request.
"""
import os
import re
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

import bcrypt
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, selectinload

from app import mailer, password_links, schemas
from app.constants import LEAD_OPEN_STAGES, OPPORTUNITY_OPEN_STAGES
from app.database import get_db
from app.models import Account, Contact, Lead, LeadTransfer, Opportunity, Task, User
from app.models import ActivityLog, AuthSession, LoginAttempt, PasswordToken, RolePermission
from app.security import (PERMISSION_GROUPS, PERMISSIONS, ROLES, acting_user, default_permissions, authenticate, make_token, require, require_admin, team_ids,
                          role_permissions, user_permissions)
from app.services import get_or_404, log_activity, notify

router = APIRouter(prefix="/api", tags=["Login and users"])
protected = APIRouter(prefix="/api", tags=["Login and users"], dependencies=[Depends(authenticate)])

LOGIN_ATTEMPT_LIMIT = 3
LOGIN_LOCK_MINUTES = (5, 15, 30, 60)
LOGIN_ATTEMPTS_RETENTION_DAYS = 30
GENERIC_LOGIN_ERROR = "Wrong email or password. Check your details and try again."
DUMMY_PASSWORD_HASH = bcrypt.hashpw(b"not-a-real-password", bcrypt.gensalt(rounds=10)).decode()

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
    if (len(password) < 8 or not re.search(r"[A-Z]", password) or not re.search(r"\d", password)
            or not re.search(r"[^A-Za-z0-9]", password)):
        raise HTTPException(status_code=422, detail=(
            "Password must have at least 8 characters, including an uppercase letter, a number, and a special character"
        ))
    return password


# ---------- password links (no login needed): new user's "set your password", and Forgot password ----------

FORGOT_SENT = ("If that email belongs to an active SalesTrack account, a link to reset the password is on its way. "
               "Check your inbox (and spam folder).")


@router.post("/auth/forgot-password")
def forgot_password(data: schemas.ForgotPassword, db: Session = Depends(get_db)):
    """Emails a one-time reset link to an active user's registered address. The answer is the same whether or not the
    email has an account, so this can't be used to find out who has one."""
    email = data.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=422, detail="Enter a valid email address")
    password_links.request_reset(db, email)
    db.commit()  # the email goes out after the commit (mailer outbox)
    return {"message": FORGOT_SENT}


@router.get("/auth/password-link/{token}")
def check_password_link(token: str, db: Session = Depends(get_db)):
    """The set-password page checks its link first, so an expired or used link says so before anything is typed."""
    row, problem = password_links.find(db, token)
    if problem:
        raise HTTPException(status_code=410 if row is not None else 404, detail=problem)
    user = db.get(User, row.user_id)
    return {"purpose": row.purpose, "email": user.email, "full_name": user.full_name, "expires_at": row.expires_at}


@router.post("/auth/set-password")
def set_password(data: schemas.SetPassword, db: Session = Depends(get_db)):
    """Sets the password from a setup or reset link. The link then stops working, and so do the user's other links."""
    row, problem = password_links.find(db, data.token)
    if problem:
        raise HTTPException(status_code=410 if row is not None else 404, detail=problem)
    user = db.get(User, row.user_id)
    user.password_hash = hash_password(strong_enough(data.password))
    password_links.clear_login_attempts(db, user.email)
    row.used_at = password_links.now_utc()
    db.execute(update(PasswordToken).where(PasswordToken.user_id == user.id, PasswordToken.used_at.is_(None))
               .values(used_at=row.used_at))
    log_activity(db, user.id, "Password set" if row.purpose == password_links.SETUP else "Password reset by user",
                 user.full_name, "from the emailed link")
    db.commit()
    return {"message": "Your password was set. Sign in with your email and new password.", "email": user.email}


@router.post("/auth/login", response_model=schemas.LoginResponse)
def login(data: schemas.LoginRequest, db: Session = Depends(get_db)):
    email = data.email.strip().lower()
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    email_hash = password_links.login_attempt_key(email)
    db.execute(delete(LoginAttempt).where(
        LoginAttempt.last_attempt_at < now - timedelta(days=LOGIN_ATTEMPTS_RETENTION_DAYS)))
    attempt = db.get(LoginAttempt, email_hash)
    if attempt and attempt.locked_until and attempt.locked_until > now:
        seconds = max(1, int((attempt.locked_until - now).total_seconds() + 0.999))
        minutes = max(1, (seconds + 59) // 60)
        raise HTTPException(status_code=429,
                            detail=f"Too many sign-in attempts. Wait {minutes} minute(s), or use Forgot password.",
                            headers={"Retry-After": str(seconds)})

    user = db.scalar(select(User).where(User.email == email))
    stored_hash = user.password_hash if user and user.password_hash and not user.password_hash.startswith("!unset:") else DUMMY_PASSWORD_HASH
    password_ok = check_password(data.password, stored_hash)
    if user is None or not user.is_active or not password_ok:
        if db.bind.dialect.name == "postgresql":
            ensure_attempt = pg_insert(LoginAttempt).values(email_hash=email_hash, failed_attempts=0,
                                                              lockout_level=0, last_attempt_at=now).on_conflict_do_nothing(
                                                                  index_elements=[LoginAttempt.email_hash])
            db.execute(ensure_attempt)
        elif db.bind.dialect.name == "sqlite":
            ensure_attempt = sqlite_insert(LoginAttempt).values(email_hash=email_hash, failed_attempts=0,
                                                                  lockout_level=0, last_attempt_at=now).on_conflict_do_nothing(
                                                                      index_elements=[LoginAttempt.email_hash])
            db.execute(ensure_attempt)
        attempt = db.scalar(select(LoginAttempt).where(LoginAttempt.email_hash == email_hash).with_for_update())
        if attempt.locked_until and attempt.locked_until <= now:
            attempt.locked_until = None
            attempt.failed_attempts = 0
        attempt.failed_attempts += 1
        attempt.last_attempt_at = now
        if attempt.failed_attempts >= LOGIN_ATTEMPT_LIMIT:
            lock_minutes = LOGIN_LOCK_MINUTES[min(attempt.lockout_level, len(LOGIN_LOCK_MINUTES) - 1)]
            attempt.lockout_level = min(attempt.lockout_level + 1, len(LOGIN_LOCK_MINUTES) - 1)
            attempt.failed_attempts = 0
            attempt.locked_until = now + timedelta(minutes=lock_minutes)
            db.commit()
            raise HTTPException(status_code=429,
                                detail=f"Too many sign-in attempts. Wait {lock_minutes} minutes, or use Forgot password.",
                                headers={"Retry-After": str(lock_minutes * 60)})
        db.commit()
        raise HTTPException(status_code=401, detail=GENERIC_LOGIN_ERROR)

    password_links.clear_login_attempts(db, email)
    session_id = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    # Keep the session table bounded without doing a cleanup scan on every API request.
    db.execute(delete(AuthSession).where(
        (AuthSession.expires_at < now - timedelta(days=30)) |
        (AuthSession.revoked_at.is_not(None) & (AuthSession.revoked_at < now - timedelta(days=30)))
    ))
    absolute_hours = max(1, float(os.getenv("TOKEN_HOURS", "12")))
    db.add(AuthSession(
        session_hash=hashlib.sha256(session_id.encode()).hexdigest(), user_id=user.id,
        issued_at=now, last_activity_at=now, expires_at=now + timedelta(hours=absolute_hours),
    ))
    db.commit()
    return {"message": "Login successful", "user": with_permissions(db, user),
            "token": make_token(user.id, session_id),
            "idle_timeout_minutes": max(1, int(float(os.getenv("TOKEN_IDLE_MINUTES", "60"))))}


def with_permissions(db: Session, user: User) -> schemas.UserOut:
    """The user plus what they are allowed to do (the app shows or hides buttons with it)."""
    return schemas.UserOut.model_validate(user).model_copy(update={"permissions": sorted(user_permissions(db, user))})


@protected.get("/auth/me", response_model=schemas.UserOut)
def me(db: Session = Depends(get_db)):
    """The logged-in user and their permissions (the app calls this to check the saved login is still valid)."""
    return with_permissions(db, db.get(User, acting_user().id))


@protected.post("/auth/logout")
def logout(db: Session = Depends(get_db)):
    """Revoke this browser's server-side session."""
    session = db.get(AuthSession, acting_user().session_hash)
    if session and session.revoked_at is None:
        session.revoked_at = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
        db.commit()
    return {"message": "Signed out"}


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
    user = db.get(User, acting_user().id)
    if not check_password(data.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is wrong")
    user.password_hash = hash_password(strong_enough(data.new_password))
    password_links.clear_login_attempts(db, user.email)
    db.commit()
    return {"message": "Password changed"}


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
    if manager is None or manager.role != "Manager" or not manager.is_active:
        raise HTTPException(status_code=400, detail="Reports To must be an active Manager")
    return manager


def require_team_member(db: Session, user: User):
    """A Manager (Manage own team) may change only the Salespeople who report to them."""
    me = acting_user()
    if me.can("manage_users"):
        return me
    if not me.can("manage_team"):
        require("manage_users")
    if user.role != "Salesperson" or user.reports_to_id != me.id:
        raise HTTPException(status_code=403, detail=f"{user.full_name} isn't in your team. Only the Admin can change this user.")
    return me


@protected.post("/users", response_model=schemas.UserOut, status_code=status.HTTP_201_CREATED)
def create_user(data: schemas.UserCreate, db: Session = Depends(get_db)):
    """Admin adds a Manager, Salesperson or another Admin; a Manager (Manage own team) adds a Salesperson to their
    own team. They get a welcome email with a one-time link to set their own password (no password is emailed).
    Every add is in the Admin's Activity Log."""
    me = acting_user()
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
                reports_to_id=manager.id if manager else None)
    db.add(user)
    db.flush()
    password_links.send_setup_link(db, user)  # "set your password" link, sent after the save succeeds
    team = f" • Reports to {manager.full_name}" if manager else ""
    log_activity(db, me.id, "User added", user.full_name, f"{user.role} • {user.email}{team}"
                 + (" • added by their Manager" if not me.can("manage_users") else ""))
    db.commit()
    db.refresh(user)
    return user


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
    if "role" in changes:
        log_activity(db, me.id, "Role changed", user.full_name, f"{user.role} → {changes['role']}")
        notify(db, user.id, "Your role was changed", f"{me.full_name} changed your role from {user.role} to {changes['role']}.",
               link="/", category="assignment")
        user.role_changed_at = stamp
        if changes["role"] != "Salesperson":
            user.team_access = False  # team access is only for Salespeople (others already see the team)
            changes["reports_to_id"] = None  # only Salespeople report to a Manager
    for field, value in changes.items():
        setattr(user, field, value)
    db.commit()
    db.refresh(user)
    return user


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
ACTIVITY_CATEGORIES = {
    "access": "Users & Access",
    "data": "Uploads & Downloads",
    "transfers": "Lead / Opportunity Transfers",
    "ai": "AI Assistant",
    "records": "Records & Emails",
}
ACCESS_ACTIONS = ("User added", "User details changed", "User activated", "User deactivated", "Role changed",
                  "Password reset", "Permission changed", "Team access given", "Team access removed", "Users uploaded",
                  "Manager changed")


def category_of(action: str) -> str:
    if action.startswith("AI Assistant"):
        return "ai"
    if action in ACCESS_ACTIONS:
        return "access"
    if action.endswith((" uploaded", " downloaded")):
        return "data"
    if action == "Records transferred" or action.endswith((" reassigned", " transferred")):
        return "transfers"
    return "records"


def activity_scope(db: Session) -> set[int] | None:
    """Whose activity the user may see: None = everyone (Admin); a Manager = themselves and their team."""
    me = acting_user()
    if me.can("manage_users"):
        return None
    if me.role == "Manager" and (me.can("manage_team") or me.can("view_team_records")):
        return team_ids(db, me.id) | {me.id}
    raise HTTPException(status_code=403, detail="Only the Admin and Managers can see activity history")


@protected.get("/activity")
def activity_page(category: str | None = None, actor_id: int | None = None, action: str | None = None,
                  date_from: str | None = None, date_to: str | None = None, q: str | None = None,
                  page: int = 1, page_size: int = 25, db: Session = Depends(get_db)):
    """Activity history with tabs, filters and pages.
    Admin: everything (Manage Access > Activity Log). Manager: only their own and their team's activity
    (Manage Access > Team Activity): the Admin's actions are never shown to Managers. Salespeople: no access."""
    scope = activity_scope(db)
    query = select(ActivityLog).options(selectinload(ActivityLog.actor))
    if scope is not None:
        query = query.where(ActivityLog.actor_id.in_(scope))
    rows = db.scalars(query.order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc()).limit(5000)).all()
    people = {}
    for r in rows:
        if r.actor:
            people[r.actor.id] = r.actor.full_name
    counts = {key: 0 for key in ACTIVITY_CATEGORIES}
    for r in rows:
        counts[category_of(r.action)] += 1

    def keep(r) -> bool:
        if category and category_of(r.action) != category:
            return False
        if actor_id and r.actor_id != actor_id:
            return False
        if action and r.action != action:
            return False
        day = r.created_at.date().isoformat() if r.created_at else ""
        if date_from and day < date_from:
            return False
        if date_to and day > date_to:
            return False
        if q:
            text_ = " ".join([r.actor.full_name if r.actor else "System", r.action, r.target, r.details or ""]).lower()
            if q.strip().lower() not in text_:
                return False
        return True

    shown = [r for r in rows if keep(r)]
    page_size = min(max(page_size, 5), 100)
    pages = max(1, -(-len(shown) // page_size))
    page = min(max(page, 1), pages)
    chunk = shown[(page - 1) * page_size: page * page_size]
    actions = sorted({r.action for r in rows if not category or category_of(r.action) == category})
    return {
        "rows": [{"id": r.id, "at": r.created_at, "by": r.actor.full_name if r.actor else "System", "by_id": r.actor_id,
                  "action": r.action, "category": category_of(r.action), "target": r.target, "details": r.details}
                 for r in chunk],
        "total": len(shown), "page": page, "pages": pages, "page_size": page_size,
        "counts": counts, "all": len(rows),
        "categories": [{"key": k, "label": v} for k, v in ACTIVITY_CATEGORIES.items()],
        "actions": actions,
        "people": [{"id": i, "name": n} for i, n in sorted(people.items(), key=lambda x: x[1])],
        "scope": "all" if scope is None else "team",
    }


@protected.get("/activity-log")
def activity_log(limit: int = 300, db: Session = Depends(get_db)):
    """Manage Access > Activity Log: who added or changed users, permissions and record owners. Newest first."""
    require("manage_users")
    rows = db.scalars(select(ActivityLog).order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc())
                      .limit(min(max(limit, 1), 1000))).all()
    return [{"id": r.id, "at": r.created_at, "by": r.actor.full_name if r.actor else "System", "action": r.action,
             "target": r.target, "details": r.details} for r in rows]
