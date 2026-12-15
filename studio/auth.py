"""Users, roles and login for PIDORA Studio.

  * users live in MongoDB ("users"); passwords are stored as PBKDF2-SHA256 hashes, never in clear text
  * login returns a signed token (HMAC-SHA256, 12 h); the web app keeps it in an httpOnly cookie
  * roles: admin (everything + user management) · engineer (all project work)
  * the first admin is created from the backend:
        CREATE_ADMIN.bat                       (asks for user name and password)
        python -m studio.auth create-admin --username admin
    or automatically at start-up from backend/.env (ADMIN_USERNAME / ADMIN_PASSWORD) if no user exists yet.
"""
from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import json
import secrets
import sys
import time

from studio import db
from studio.settings import settings

ROLES = ("admin", "engineer")
ITERATIONS = 240_000
TOKEN_HOURS = 12
MAX_FAILED = 5                 # wrong passwords in a row ...
LOCK_MINUTES = 15              # ... lock the account this long
COMMON = {"password", "password1", "password123", "admin123", "welcome1", "qwerty123", "12345678", "123456789",
          "1234567890", "pidora123", "changeme", "letmein1"}


class Locked(Exception):
    """Too many wrong passwords."""

    def __init__(self, minutes: int):
        super().__init__(f"Too many wrong passwords - the account is locked for {minutes} more minute(s).")
        self.minutes = minutes


# ---------------------------------------------------------------- passwords

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return f"pbkdf2_sha256${ITERATIONS}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, it, salt, dk = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        calc = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), int(it))
        return hmac.compare_digest(calc, base64.b64decode(dk))
    except (ValueError, TypeError):
        return False


def generate_password() -> str:
    """Temporary password for a new user / a reset: Pidora@ + 3 random digits (e.g. Pidora@583).
    The user must replace it at the first login."""
    return f"Pidora@{secrets.randbelow(900) + 100}"


PASSWORD_RULES = ("at least 10 characters with 3 of: upper case, lower case, digit, symbol; "
                  "not containing the user name; not a Pidora@... password")


def check_password_rules(password: str, username: str = "") -> None:
    """Rules for a password the user chooses."""
    kinds = sum([any(c.isupper() for c in password), any(c.islower() for c in password),
                 any(c.isdigit() for c in password), any(not c.isalnum() for c in password)])
    if len(password) < 10 or kinds < 3:
        raise ValueError("The password needs at least 10 characters and 3 of: upper case, lower case, digit, symbol.")
    low = password.lower()
    if username and username.lower() in low:
        raise ValueError("The password must not contain the user name.")
    if low.startswith("pidora@") or low in COMMON:
        raise ValueError("Choose your own password - not a Pidora@... or common password.")


# ---------------------------------------------------------------- tokens

def _secret() -> bytes:
    s = settings().auth_secret
    if s:
        return s.encode()
    f = settings().storage / "auth_secret"           # generated once, kept with the data (not in git)
    if not f.exists():
        f.write_text(secrets.token_urlsafe(48), encoding="utf-8")
    return f.read_text(encoding="utf-8").strip().encode()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_token(user: dict) -> str:
    payload = {"sub": user["_id"], "role": user["role"], "v": user.get("token_version", 0),
               "exp": int(time.time()) + TOKEN_HOURS * 3600}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_token(token: str) -> dict | None:
    """The active user of a valid token, or None."""
    try:
        body, sig = token.split(".")
        good = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return None
        p = json.loads(_unb64(body))
        if p.get("exp", 0) < time.time():
            return None
    except (ValueError, TypeError, json.JSONDecodeError):
        return None
    u = db.col("users").find_one({"_id": p.get("sub")})
    if not u or not u.get("active", True) or u.get("token_version", 0) != p.get("v", 0):
        return None
    return u


# ---------------------------------------------------------------- users

def public(u: dict) -> dict:
    return {"id": u["_id"], "username": u["username"], "name": u.get("name") or u["username"], "role": u["role"],
            "active": u.get("active", True), "created_at": u.get("created_at"), "last_login": u.get("last_login"),
            "must_change_password": bool(u.get("must_change_password")),
            "locked": bool(u.get("locked_until") and u["locked_until"] > time.time())}


def create_user(username: str, password: str | None = None, role: str = "engineer", name: str = "") -> tuple[dict, str | None]:
    """New user. Without a password one is generated (Pidora@123) and must be changed at the first login.
    Returns (user, generated password or None)."""
    username = username.strip().lower()
    if not username or len(username) < 3 or not username.replace(".", "").replace("_", "").replace("-", "").isalnum():
        raise ValueError("The user name needs at least 3 characters: letters, digits, . _ -")
    if role not in ROLES:
        raise ValueError(f"Role must be one of: {', '.join(ROLES)}")
    temp = None
    if not password:
        password = temp = generate_password()
    else:
        check_password_rules(password, username)
    if db.col("users").find_one({"username": username}):
        raise ValueError(f"User '{username}' already exists.")
    u = {"_id": db.new_id(), "username": username,
         "name": name.strip() or username, "role": role, "password": hash_password(password), "active": True,
         "token_version": 0, "created_at": db.now(), "must_change_password": temp is not None}
    db.col("users").insert_one(u)
    return u, temp


def set_password(username: str, password: str | None = None) -> str | None:
    """Own new password (checked, clears the must-change flag) - or, without one, a generated temporary
    password (admin reset; must be changed at the next login). Signs the user out everywhere, unlocks the
    account. Returns the generated password or None."""
    username = username.strip().lower()
    temp = None
    if password:
        check_password_rules(password, username)
    else:
        password = temp = generate_password()
    r = db.col("users").update_one({"username": username},
                                   {"$set": {"password": hash_password(password), "must_change_password": temp is not None,
                                             "failed_logins": 0, "locked_until": 0},
                                    "$inc": {"token_version": 1}})
    if not r.matched_count:
        raise ValueError(f"User '{username}' not found.")
    return temp


def login(username: str, password: str) -> dict | None:
    """The user, or None for a wrong user name / password. Raises Locked after MAX_FAILED wrong passwords."""
    u = db.col("users").find_one({"username": (username or "").strip().lower()})
    if not u or not u.get("active", True):
        return None
    now = time.time()
    if u.get("locked_until", 0) > now:
        raise Locked(int((u["locked_until"] - now) // 60) + 1)
    if not verify_password(password or "", u.get("password", "")):
        n = u.get("failed_logins", 0) + 1
        sets = {"failed_logins": 0, "locked_until": now + LOCK_MINUTES * 60} if n >= MAX_FAILED else {"failed_logins": n}
        db.col("users").update_one({"_id": u["_id"]}, {"$set": sets})
        if n >= MAX_FAILED:
            raise Locked(LOCK_MINUTES)
        return None
    db.col("users").update_one({"_id": u["_id"]}, {"$set": {"last_login": db.now(), "failed_logins": 0, "locked_until": 0}})
    return u


def bootstrap_admin() -> None:
    """At start-up: create the admin from backend/.env when there is no user yet."""
    s = settings()
    if s.admin_username and s.admin_password and db.col("users").count_documents({}) == 0:
        try:
            u, _ = create_user(s.admin_username, None, "admin", "Administrator")
            db.col("users").update_one({"_id": u["_id"]}, {"$set": {"password": hash_password(s.admin_password)}})
            print(f"[auth] admin user '{s.admin_username}' created from .env - remove ADMIN_PASSWORD from .env now")
        except ValueError as e:
            print(f"[auth] could not create the admin from .env: {e}")


# ---------------------------------------------------------------- command line (CREATE_ADMIN.bat)

def _cli(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m studio.auth", description="PIDORA Studio users")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-admin", help="create an admin user")
    c.add_argument("--username")
    c.add_argument("--name", default="Administrator")
    r = sub.add_parser("reset-password", help="set a new password for a user")
    r.add_argument("--username")
    sub.add_parser("list", help="list the users")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "list":
            for u in db.col("users").find({}, {"password": 0}).sort("username", 1):
                print(f"{u['username']:20} {u['role']:9} {'active' if u.get('active', True) else 'disabled'}")
            return 0
        username = a.username or input("User name: ").strip()
        if a.cmd == "create-admin":
            u, temp = create_user(username, None, "admin", a.name)
        else:
            temp = set_password(username, None)
        print()
        print(f"  User name : {username.lower()}")
        print(f"  Password  : {temp}")
        print()
        print("  Temporary password - it must be changed at the first login (http://localhost:3100/login).")
        return 0
    except ValueError as e:
        print(f"Error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
