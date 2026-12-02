"""The password rule, checked by the server wherever a password is set: Set your password and Reset your password (the
emailed links), Change Password, a password given when adding a user (older screens, scripts) or in a users upload,
and the default Admin's ADMIN_PASSWORD. Signing in never checks it, so existing passwords keep working until they're
changed. The app shows the same rule and words (frontend/src/domain.js passwordMissing).

At least 8 characters, with an uppercase letter, a number and a special character (anything that isn't a letter, a
number or a space, such as ! @ # ?). At most 72 bytes: bcrypt, which stores the passwords, uses no more than that.
"""
import unicodedata

MIN_LENGTH = 8
MAX_BYTES = 72
RULE = ("At least 8 characters, with an uppercase letter, a number and a special character (such as ! @ # ?).")


def _upper(c: str) -> bool:
    return unicodedata.category(c) == "Lu"


def _number(c: str) -> bool:
    return unicodedata.category(c) == "Nd"


def _special(c: str) -> bool:
    return not unicodedata.category(c).startswith(("L", "N")) and not c.isspace()


def missing(password: str) -> list[str]:
    """What the password still needs, in the rule's order (empty: it meets the rule)."""
    password = password or ""
    needs = []
    if len(password) < MIN_LENGTH:
        needs.append("at least 8 characters")
    if not any(_upper(c) for c in password):
        needs.append("an uppercase letter")
    if not any(_number(c) for c in password):
        needs.append("a number")
    if not any(_special(c) for c in password):
        needs.append("a special character")
    return needs


def _join(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def problem(password: str) -> str | None:
    """The message for a password that doesn't meet the rule, or None. The same words as the app's."""
    needs = missing(password)
    if needs:
        return f"Your password needs {_join(needs)}."
    if len((password or "").encode()) > MAX_BYTES:
        return "Use a shorter password (at most 72 characters)."
    return None
