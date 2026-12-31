"""Accounts, password hashing, sessions and rate limits."""

import hashlib
import hmac
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .store import Store

SESSION_HOURS = 12
MIN_PASSWORD = 10
ROLES = ("customer", "staff", "admin")


@dataclass(frozen=True)
class User:
    id: int
    name: str
    role: str
    customer_id: str | None

    @property
    def label(self) -> str:
        """How a reviewer appears in refunds and the audit log."""
        return f"{self.name} (user {self.id})"


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}${_scrypt(password, salt).hex()}"


def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024)


def check_password(password: str, stored: str) -> bool:
    salt, digest = stored.split("$")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)), bytes.fromhex(digest))


# Checked when the email is unknown, so response time does not reveal which emails exist.
_NOBODY = hash_password(secrets.token_hex(8))


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def add_user(
    conn: sqlite3.Connection, email: str, name: str, role: str, password: str,
    customer_id: str | None = None,
) -> int:
    if role not in ROLES:
        raise ValueError(f"Role must be one of: {', '.join(ROLES)}.")
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"Password must be at least {MIN_PASSWORD} characters.")
    if (role == "customer") != (customer_id is not None):
        raise ValueError("Customers need a customer ID, and staff must not have one.")
    return conn.execute(
        "INSERT INTO users (email, name, role, customer_id, password_hash) VALUES (?,?,?,?,?)",
        (email.strip().lower(), name.strip(), role, customer_id, hash_password(password))).lastrowid


class Auth:
    def __init__(self, store: Store):
        self.store = store

    def sign_in(self, email: str, password: str) -> tuple[str, User] | None:
        with self.store.read() as conn:
            row = conn.execute("SELECT * FROM users WHERE email=?", (email.strip().lower(),)).fetchone()
        ok = check_password(password, row["password_hash"] if row else _NOBODY)
        if not (row and ok):
            self.store.log(None, "system", "sign_in_failed", user_id=row["id"] if row else None)
            return None
        user = User(row["id"], row["name"], row["role"], row["customer_id"])
        token = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        with self.store.write() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at<=?", (now.isoformat(),))
            conn.execute("INSERT INTO sessions VALUES (?,?,?)", (
                _token_hash(token), user.id, (now + timedelta(hours=SESSION_HOURS)).isoformat()))
        self.store.log(None, "system", "signed_in", user_id=user.id, role=user.role)
        return token, user

    def user_for(self, token: str) -> User | None:
        with self.store.read() as conn:
            row = conn.execute(
                "SELECT u.id, u.name, u.role, u.customer_id FROM sessions s JOIN users u ON u.id=s.user_id"
                " WHERE s.token_hash=? AND s.expires_at>?",
                (_token_hash(token), datetime.now(UTC).isoformat())).fetchone()
        return User(**dict(row)) if row else None

    def sign_out(self, token: str) -> None:
        with self.store.write() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash=?", (_token_hash(token),))


class RateLimiter:
    """At most `limit` events per key in `seconds`. In memory, so it covers one process."""

    def __init__(self, limit: int, seconds: float, clock: Callable[[], float] = time.monotonic):
        self.limit, self.seconds, self.clock = limit, seconds, clock
        self._events: defaultdict[str, deque[float]] = defaultdict(deque)

    def blocked(self, key: str) -> bool:
        events = self._events.get(key)
        if not events:
            return False
        while events and events[0] <= self.clock() - self.seconds:
            events.popleft()
        if not events:
            del self._events[key]
            return False
        return len(events) >= self.limit

    def add(self, key: str) -> None:
        self._events[key].append(self.clock())
