"""SQLite account database, session token management, security audit log, and Google OAuth 2.0 verifier."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import smtplib
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PBKDF2_ITERATIONS = 200_000
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_MINUTES = 15

VALID_ROLES: dict[str, str] = {
    "admin": "Admin",
    "free": "Free",
    "standard": "Standard",
    "pro": "Pro",
    "advanced": "Advanced",
}
SESSION_TTL_DAYS = 30


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso(dt: datetime | None = None) -> str:
    return (dt or _utc_now()).isoformat()


def hash_password_pbkdf2(password: str, salt_hex: str) -> str:
    """Compute 200,000-iteration PBKDF2-HMAC-SHA256 hex digest."""
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        PBKDF2_ITERATIONS,
    ).hex()


def hash_session_token(raw_token: str) -> str:
    """Hash a raw session token with SHA-256 so raw tokens are never stored in the database."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class AccountDatabase:
    """Comprehensive SQLite database for user accounts, Google OAuth links, sessions, and audit logs."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL DEFAULT '',
                    password_salt TEXT NOT NULL DEFAULT '',
                    google_sub TEXT UNIQUE,
                    google_email TEXT NOT NULL DEFAULT '',
                    google_name TEXT NOT NULL DEFAULT '',
                    google_picture TEXT NOT NULL DEFAULT '',
                    auth_provider TEXT NOT NULL DEFAULT 'email',
                    role TEXT NOT NULL DEFAULT 'free',
                    billing_cycle TEXT NOT NULL DEFAULT 'none',
                    billing_status TEXT NOT NULL DEFAULT 'active',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    activation_otp_hash TEXT NOT NULL DEFAULT '',
                    activation_otp_expires_at TEXT NOT NULL DEFAULT '',
                    failed_login_attempts INTEGER NOT NULL DEFAULT 0,
                    locked_until TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_login_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS user_sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    ip_address TEXT NOT NULL DEFAULT '',
                    user_agent TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    last_active_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS security_audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    email TEXT NOT NULL DEFAULT '',
                    event_type TEXT NOT NULL,
                    ip_address TEXT NOT NULL DEFAULT '',
                    detail TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS oauth_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    google_client_id TEXT NOT NULL DEFAULT '',
                    google_client_secret TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS smtp_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    smtp_host TEXT NOT NULL DEFAULT '',
                    smtp_port INTEGER NOT NULL DEFAULT 587,
                    smtp_user TEXT NOT NULL DEFAULT '',
                    smtp_password TEXT NOT NULL DEFAULT '',
                    smtp_from_email TEXT NOT NULL DEFAULT '',
                    require_email_activation INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS monthly_usage (
                    user_id INTEGER NOT NULL,
                    year_month TEXT NOT NULL,
                    car_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, year_month, car_hash),
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS invoices (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    invoice_no TEXT NOT NULL UNIQUE,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    email TEXT NOT NULL,
                    plan_tier TEXT NOT NULL,
                    billing_cycle TEXT NOT NULL,
                    amount_sgd REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    issued_at TEXT NOT NULL,
                    due_at TEXT NOT NULL,
                    paid_at TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS pricing_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    plans_json TEXT NOT NULL DEFAULT '{}',
                    banner_enabled INTEGER NOT NULL DEFAULT 0,
                    banner_title TEXT NOT NULL DEFAULT 'Year-End Drive',
                    banner_subtitle TEXT NOT NULL DEFAULT 'Switch to Annual to get 2 months free across Standard, Pro & Advanced.',
                    banner_ends_at TEXT NOT NULL DEFAULT 'Dec 31, 2026',
                    updated_at TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS promo_campaigns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    promo_code TEXT NOT NULL UNIQUE,
                    discount_offer TEXT NOT NULL,
                    eligible_tiers TEXT NOT NULL DEFAULT 'Pro (Hero Tier)',
                    redemptions INTEGER NOT NULL DEFAULT 0,
                    max_redemptions INTEGER NOT NULL DEFAULT 100,
                    schedule_window TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL
                );
                """
            )
            cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(users)").fetchall()}
            if "role" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'free'")
                conn.execute("UPDATE users SET role = 'admin' WHERE id = 1")
            if "billing_cycle" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN billing_cycle TEXT NOT NULL DEFAULT 'none'")
            if "billing_status" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN billing_status TEXT NOT NULL DEFAULT 'active'")
            conn.execute(
                "UPDATE users SET role = 'free' WHERE role IN ('basic', 'premium_l1', 'premium_l2') OR role IS NULL OR role = ''"
            )
            conn.execute("UPDATE users SET role = 'admin' WHERE id = 1")
            if "is_active" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1")
            if "activation_otp_hash" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN activation_otp_hash TEXT NOT NULL DEFAULT ''")
            if "activation_otp_expires_at" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN activation_otp_expires_at TEXT NOT NULL DEFAULT ''")

    def log_event(
        self,
        event_type: str,
        email: str = "",
        user_id: int | None = None,
        ip_address: str = "",
        detail: str = "",
    ) -> None:
        """Record an immutable security event in security_audit_log."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO security_audit_log (user_id, email, event_type, ip_address, detail, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (user_id, email.lower().strip(), event_type, ip_address, detail, _utc_iso()),
            )

    def get_oauth_config(self, env_client_id: str = "", env_client_secret: str = "") -> dict[str, Any]:
        """Return configured Google OAuth 2.0 Client ID and Secret status (DB overrides or env fallback)."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM oauth_settings WHERE id = 1").fetchone()
        db_cid = str(row["google_client_id"]).strip() if row else ""
        db_sec = str(row["google_client_secret"]).strip() if row else ""
        client_id = db_cid or env_client_id.strip()
        client_secret = db_sec or env_client_secret.strip()
        return {
            "google_client_id": client_id,
            "has_client_secret": bool(client_secret),
            "google_client_secret": client_secret,
            "is_configured": bool(client_id),
        }

    def save_oauth_config(self, google_client_id: str, google_client_secret: str = "") -> dict[str, Any]:
        """Persist Google OAuth 2.0 Client ID and optional Client Secret in SQLite."""
        cid = google_client_id.strip()
        sec = google_client_secret.strip()
        now = _utc_iso()
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM oauth_settings WHERE id = 1").fetchone()
            if existing and not sec:
                sec = str(existing["google_client_secret"] or "")
            conn.execute(
                """
                INSERT INTO oauth_settings (id, google_client_id, google_client_secret, updated_at)
                VALUES (1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    google_client_id = excluded.google_client_id,
                    google_client_secret = excluded.google_client_secret,
                    updated_at = excluded.updated_at
                """,
                (cid, sec, now),
            )
        return self.get_oauth_config()

    def get_smtp_config(self, environ: dict[str, str] | None = None) -> dict[str, Any]:
        """Return SMTP settings and email OTP activation flag (SQLite overrides or env fallback)."""
        env_map = os.environ if environ is None else environ
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM smtp_settings WHERE id = 1").fetchone()
        host = (str(row["smtp_host"]).strip() if row else "") or str(env_map.get("FW_SMTP_HOST", "")).strip()
        port = int(row["smtp_port"]) if (row and row["smtp_port"]) else int(env_map.get("FW_SMTP_PORT", "587") or 587)
        user = (str(row["smtp_user"]).strip() if row else "") or str(env_map.get("FW_SMTP_USER", "")).strip()
        password = (str(row["smtp_password"]).strip() if row else "") or str(env_map.get("FW_SMTP_PASS", "")).strip()
        from_email = (str(row["smtp_from_email"]).strip() if row else "") or str(env_map.get("FW_SMTP_FROM", "")).strip() or user
        env_req = str(env_map.get("FW_REQUIRE_EMAIL_OTP", "")).strip().lower() in ("1", "true", "yes")
        req_activation = bool(int(row["require_email_activation"])) if row else env_req
        return {
            "smtp_host": host,
            "smtp_port": port,
            "smtp_user": user,
            "has_smtp_password": bool(password),
            "smtp_password": password,
            "smtp_from_email": from_email,
            "require_email_activation": req_activation,
            "is_configured": bool(host and user and password),
        }

    def save_smtp_config(
        self,
        smtp_host: str,
        smtp_port: int,
        smtp_user: str,
        smtp_password: str = "",
        smtp_from_email: str = "",
        require_email_activation: bool = True,
    ) -> dict[str, Any]:
        """Persist SMTP email server configuration and activation requirement in SQLite."""
        host = smtp_host.strip()
        user = smtp_user.strip()
        pw = smtp_password.strip()
        from_addr = smtp_from_email.strip() or user
        port = max(1, int(smtp_port or 587))
        now = _utc_iso()
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM smtp_settings WHERE id = 1").fetchone()
            if existing and not pw:
                pw = str(existing["smtp_password"] or "")
            conn.execute(
                """
                INSERT INTO smtp_settings (
                    id, smtp_host, smtp_port, smtp_user, smtp_password, smtp_from_email,
                    require_email_activation, updated_at
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    smtp_host = excluded.smtp_host,
                    smtp_port = excluded.smtp_port,
                    smtp_user = excluded.smtp_user,
                    smtp_password = excluded.smtp_password,
                    smtp_from_email = excluded.smtp_from_email,
                    require_email_activation = excluded.require_email_activation,
                    updated_at = excluded.updated_at
                """,
                (host, port, user, pw, from_addr, 1 if require_email_activation else 0, now),
            )
        return self.get_smtp_config()

    def count_users(self) -> int:
        """Return total number of registered accounts in SQLite."""
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
            return int(row["cnt"]) if row else 0

    def get_user_by_id(self, user_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return dict(row) if row else None

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        norm = email.strip().lower()
        if not norm:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE email = ? OR google_email = ?",
                (norm, norm),
            ).fetchone()
            return dict(row) if row else None

    def register_email_user(
        self,
        email: str,
        password: str,
        ip_address: str = "",
        require_activation: bool = False,
    ) -> dict[str, Any]:
        """Register a new user account with email and PBKDF2-HMAC-SHA256 hashed password."""
        norm_email = email.strip().lower()
        if not norm_email or "@" not in norm_email or "." not in norm_email.split("@")[-1]:
            raise ValueError("Please enter a valid email address.")
        if len(password) < 6:
            raise ValueError("Password must be at least 6 characters.")

        existing = self.get_user_by_email(norm_email)
        if existing and existing.get("password_hash"):
            raise ValueError("An account with this email already exists. Please sign in.")

        salt_hex = secrets.token_hex(16)
        pw_hash = hash_password_pbkdf2(password, salt_hex)
        now = _utc_iso()

        with self._connect() as conn:
            if existing:
                # Account was previously created via Google OAuth; attach password and set provider='both'
                conn.execute(
                    """
                    UPDATE users
                    SET password_hash = ?, password_salt = ?, auth_provider = 'both',
                        updated_at = ?, last_login_at = ?
                    WHERE id = ?
                    """,
                    (pw_hash, salt_hex, now, now, existing["id"]),
                )
                user_id = int(existing["id"])
            else:
                existing_count = int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])
                initial_role = "admin" if existing_count == 0 else "free"
                is_active_val = 0 if (require_activation and existing_count > 0) else 1
                cur = conn.execute(
                    """
                    INSERT INTO users (
                        email, password_hash, password_salt, auth_provider, role, is_active,
                        created_at, updated_at, last_login_at
                    ) VALUES (?, ?, ?, 'email', ?, ?, ?, ?, ?)
                    """,
                    (norm_email, pw_hash, salt_hex, initial_role, is_active_val, now, now, now),
                )
                user_id = int(cur.lastrowid)

        self.log_event("register", email=norm_email, user_id=user_id, ip_address=ip_address, detail="Email account registered")
        user = self.get_user_by_id(user_id)
        assert user is not None
        return user

    def authenticate_email_user(
        self,
        email: str,
        password: str,
        ip_address: str = "",
    ) -> dict[str, Any]:
        """Authenticate an email + password login with brute-force lockout protection."""
        norm_email = email.strip().lower()
        user = self.get_user_by_email(norm_email)
        if not user:
            self.log_event("login_failed", email=norm_email, ip_address=ip_address, detail="Account not found")
            raise ValueError("No account found for this email. Please create an account first.")

        if int(user.get("is_active", 1)) == 0:
            self.log_event(
                "login_blocked_unactivated",
                email=norm_email,
                user_id=int(user["id"]),
                ip_address=ip_address,
                detail="Account pending OTP activation",
            )
            raise ValueError("Account not activated yet. Please verify the 6-digit OTP sent to your email.")

        user_id = int(user["id"])
        locked_until = str(user.get("locked_until") or "")
        if locked_until:
            try:
                lock_dt = datetime.fromisoformat(locked_until)
                if lock_dt > _utc_now():
                    mins = max(1, int((lock_dt - _utc_now()).total_seconds() // 60) + 1)
                    raise ValueError(f"Account temporarily locked due to failed attempts. Try again in {mins} min.")
            except ValueError as exc:
                if "temporarily locked" in str(exc):
                    raise

        pw_hash = str(user.get("password_hash") or "")
        pw_salt = str(user.get("password_salt") or "")
        if not pw_hash or not pw_salt:
            self.log_event("login_failed", email=norm_email, user_id=user_id, ip_address=ip_address, detail="Google-only account")
            raise ValueError("This account uses Google Sign-In. Please click Continue with Google.")

        cand_hash = hash_password_pbkdf2(password, pw_salt)
        if not secrets.compare_digest(cand_hash.encode("utf-8"), pw_hash.encode("utf-8")):
            attempts = int(user.get("failed_login_attempts") or 0) + 1
            new_lock = ""
            if attempts >= MAX_FAILED_ATTEMPTS:
                new_lock = _utc_iso(_utc_now() + timedelta(minutes=LOCKOUT_MINUTES))
            with self._connect() as conn:
                conn.execute(
                    "UPDATE users SET failed_login_attempts = ?, locked_until = ?, updated_at = ? WHERE id = ?",
                    (attempts, new_lock, _utc_iso(), user_id),
                )
            self.log_event(
                "login_failed",
                email=norm_email,
                user_id=user_id,
                ip_address=ip_address,
                detail=f"Invalid password (attempt {attempts})",
            )
            raise ValueError("Invalid email or password.")

        now = _utc_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE users
                SET failed_login_attempts = 0, locked_until = '', last_login_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (now, now, user_id),
            )
        self.log_event("login_success", email=norm_email, user_id=user_id, ip_address=ip_address, detail="Password login")
        updated = self.get_user_by_id(user_id)
        assert updated is not None
        return updated

    def authenticate_or_link_google_user(
        self,
        google_sub: str,
        google_email: str,
        google_name: str = "",
        google_picture: str = "",
        link_to_user_id: int | None = None,
        ip_address: str = "",
    ) -> dict[str, Any]:
        """Sign in, register, or link an existing user account with a verified Google identity."""
        norm_email = google_email.strip().lower()
        sub = google_sub.strip()
        if not norm_email or "@" not in norm_email or not sub:
            raise ValueError("Verified Google email and subject ID are required.")

        now = _utc_iso()
        with self._connect() as conn:
            # 1. If linking to an currently signed-in account:
            if link_to_user_id is not None:
                target = conn.execute("SELECT * FROM users WHERE id = ?", (link_to_user_id,)).fetchone()
                if not target:
                    raise ValueError("Signed-in user account not found.")
                conflict = conn.execute(
                    "SELECT id FROM users WHERE google_sub = ? AND id != ?",
                    (sub, link_to_user_id),
                ).fetchone()
                if conflict:
                    raise ValueError("This Google account is already linked to another user.")
                has_pw = bool(target["password_hash"] and target["password_salt"])
                provider = "both" if has_pw else "google"
                conn.execute(
                    """
                    UPDATE users
                    SET google_sub = ?, google_email = ?, google_name = ?, google_picture = ?,
                        auth_provider = ?, updated_at = ?, last_login_at = ?
                    WHERE id = ?
                    """,
                    (sub, norm_email, google_name, google_picture, provider, now, now, link_to_user_id),
                )
                user_id = int(link_to_user_id)
                event_type = "google_account_linked"
            else:
                # 2. Check by google_sub first, then by email
                row = conn.execute("SELECT * FROM users WHERE google_sub = ?", (sub,)).fetchone()
                if not row:
                    row = conn.execute(
                        "SELECT * FROM users WHERE email = ? OR google_email = ?",
                        (norm_email, norm_email),
                    ).fetchone()
                if row:
                    user_id = int(row["id"])
                    has_pw = bool(row["password_hash"] and row["password_salt"])
                    provider = "both" if has_pw else "google"
                    conn.execute(
                        """
                        UPDATE users
                        SET google_sub = ?, google_email = ?, google_name = ?, google_picture = ?,
                            auth_provider = ?, failed_login_attempts = 0, locked_until = '',
                            updated_at = ?, last_login_at = ?
                        WHERE id = ?
                        """,
                        (sub, norm_email, google_name, google_picture, provider, now, now, user_id),
                    )
                    event_type = "google_oauth_login"
                else:
                    existing_count = int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])
                    initial_role = "admin" if existing_count == 0 else "free"
                    cur = conn.execute(
                        """
                        INSERT INTO users (
                            email, google_sub, google_email, google_name, google_picture,
                            auth_provider, role, created_at, updated_at, last_login_at
                        ) VALUES (?, ?, ?, ?, ?, 'google', ?, ?, ?, ?)
                        """,
                        (norm_email, sub, norm_email, google_name, google_picture, initial_role, now, now, now),
                    )
                    user_id = int(cur.lastrowid)
                    event_type = "google_oauth_register"

        self.log_event(
            event_type,
            email=norm_email,
            user_id=user_id,
            ip_address=ip_address,
            detail=f"Google account ({norm_email}) verified",
        )
        user = self.get_user_by_id(user_id)
        assert user is not None
        return user

    def unlink_google_account(self, user_id: int, ip_address: str = "") -> dict[str, Any]:
        """Unlink Google account from a user (requires user to have a password set so they aren't locked out)."""
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("Account not found.")
        if not (user.get("password_hash") and user.get("password_salt")):
            raise ValueError("Please set an account password first before unlinking Google Sign-In.")
        now = _utc_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE users
                SET google_sub = NULL, google_email = '', google_name = '', google_picture = '',
                    auth_provider = 'email', updated_at = ?
                WHERE id = ?
                """,
                (now, user_id),
            )
        self.log_event("google_account_unlinked", email=user["email"], user_id=user_id, ip_address=ip_address)
        updated = self.get_user_by_id(user_id)
        assert updated is not None
        return updated

    def change_user_password(
        self,
        user_id: int,
        current_password: str,
        new_password: str,
        confirm_password: str,
        ip_address: str = "",
    ) -> dict[str, Any]:
        """Verify current password (unless setting initial password on a Google-only account) and update PBKDF2 hash."""
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User account not found.")

        has_existing_pw = bool(user.get("password_hash") and user.get("password_salt"))
        if has_existing_pw:
            if not current_password:
                raise ValueError("Current password is incorrect.")
            cand_hash = hash_password_pbkdf2(current_password, str(user["password_salt"]))
            if not secrets.compare_digest(cand_hash.encode("utf-8"), str(user["password_hash"]).encode("utf-8")):
                self.log_event(
                    "password_change_failed",
                    email=user["email"],
                    user_id=user_id,
                    ip_address=ip_address,
                    detail="Incorrect current password",
                )
                raise ValueError("Current password is incorrect.")

        if len(new_password) < 4:
            raise ValueError("New password must be at least 4 characters.")
        if new_password != confirm_password:
            raise ValueError("New password and confirmation do not match.")

        salt_hex = secrets.token_hex(16)
        pw_hash = hash_password_pbkdf2(new_password, salt_hex)
        provider = "both" if user.get("google_sub") else "email"
        now = _utc_iso()

        with self._connect() as conn:
            conn.execute(
                """
                UPDATE users
                SET password_hash = ?, password_salt = ?, auth_provider = ?, updated_at = ?
                WHERE id = ?
                """,
                (pw_hash, salt_hex, provider, now, user_id),
            )
        self.log_event("password_changed", email=user["email"], user_id=user_id, ip_address=ip_address)
        updated = self.get_user_by_id(user_id)
        assert updated is not None
        return updated

    def create_session(
        self,
        user_id: int,
        ip_address: str = "",
        user_agent: str = "",
    ) -> str:
        """Create a cryptographically random 256-bit session token and store its SHA-256 hash in SQLite."""
        raw_token = secrets.token_urlsafe(32)
        token_hash = hash_session_token(raw_token)
        now = _utc_now()
        expires = now + timedelta(days=SESSION_TTL_DAYS)
        with self._connect() as conn:
            # Clean up expired sessions
            conn.execute("DELETE FROM user_sessions WHERE expires_at < ?", (_utc_iso(now),))
            conn.execute(
                """
                INSERT INTO user_sessions (token_hash, user_id, ip_address, user_agent, created_at, expires_at, last_active_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    token_hash,
                    user_id,
                    ip_address[:120],
                    user_agent[:250],
                    _utc_iso(now),
                    _utc_iso(expires),
                    _utc_iso(now),
                ),
            )
        return raw_token

    def get_user_by_session_token(self, raw_token: str | None) -> dict[str, Any] | None:
        """Validate a raw session token from cookie/header against user_sessions and return the user dict."""
        if not raw_token:
            return None
        token_hash = hash_session_token(raw_token)
        now_iso = _utc_iso()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT s.token_hash, s.expires_at, u.*
                FROM user_sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ?
                """,
                (token_hash,),
            ).fetchone()
            if not row:
                return None
            if str(row["expires_at"]) < now_iso:
                conn.execute("DELETE FROM user_sessions WHERE token_hash = ?", (token_hash,))
                return None
            conn.execute(
                "UPDATE user_sessions SET last_active_at = ? WHERE token_hash = ?",
                (now_iso, token_hash),
            )
            return dict(row)

    def revoke_session(self, raw_token: str | None, ip_address: str = "") -> None:
        """Delete a single session token on sign-out."""
        if not raw_token:
            return
        token_hash = hash_session_token(raw_token)
        user = self.get_user_by_session_token(raw_token)
        with self._connect() as conn:
            conn.execute("DELETE FROM user_sessions WHERE token_hash = ?", (token_hash,))
        if user:
            self.log_event("logout", email=user["email"], user_id=int(user["id"]), ip_address=ip_address)

    def revoke_other_sessions(self, user_id: int, keep_raw_token: str | None, ip_address: str = "") -> int:
        """Revoke all active sessions for user_id except keep_raw_token."""
        keep_hash = hash_session_token(keep_raw_token) if keep_raw_token else ""
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM user_sessions WHERE user_id = ? AND token_hash != ?",
                (user_id, keep_hash),
            )
            deleted = int(cur.rowcount or 0)
        user = self.get_user_by_id(user_id)
        if user:
            self.log_event(
                "sessions_revoked",
                email=user["email"],
                user_id=user_id,
                ip_address=ip_address,
                detail=f"Revoked {deleted} other session(s)",
            )
        return deleted

    def list_user_sessions(self, user_id: int, current_raw_token: str | None = None) -> list[dict[str, Any]]:
        """List active sessions for user_id."""
        cur_hash = hash_session_token(current_raw_token) if current_raw_token else ""
        now_iso = _utc_iso()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT token_hash, ip_address, user_agent, created_at, last_active_at, expires_at
                FROM user_sessions
                WHERE user_id = ? AND expires_at >= ?
                ORDER BY last_active_at DESC
                """,
                (user_id, now_iso),
            ).fetchall()
        return [
            {
                "id_prefix": str(r["token_hash"])[:10],
                "ip_address": str(r["ip_address"] or "127.0.0.1"),
                "user_agent": str(r["user_agent"] or "Browser Session"),
                "created_at": str(r["created_at"]),
                "last_active_at": str(r["last_active_at"]),
                "is_current": str(r["token_hash"]) == cur_hash,
            }
            for r in rows
        ]

    def list_audit_logs(self, user_id: int, limit: int = 15) -> list[dict[str, Any]]:
        """Return recent security audit log events for user_id."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT event_type, email, ip_address, detail, created_at
                FROM security_audit_log
                WHERE user_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_all_users(self) -> list[dict[str, Any]]:
        """Return all registered accounts with active session counts (public-safe fields only)."""
        now_iso = _utc_iso()
        cur_month = _utc_now().strftime("%Y-%m")
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    u.id, u.email, u.auth_provider, u.role, u.billing_cycle, u.billing_status,
                    u.is_active, u.google_email, u.google_name,
                    u.failed_login_attempts, u.locked_until, u.created_at, u.last_login_at,
                    (SELECT COUNT(*) FROM user_sessions s WHERE s.user_id = u.id AND s.expires_at >= ?) AS active_sessions,
                    (SELECT COUNT(*) FROM monthly_usage m WHERE m.user_id = u.id AND m.year_month = ?) AS plates_used_month,
                    (SELECT i.invoice_no FROM invoices i WHERE i.user_id = u.id ORDER BY i.id DESC LIMIT 1) AS last_invoice_no,
                    (SELECT i.status FROM invoices i WHERE i.user_id = u.id ORDER BY i.id DESC LIMIT 1) AS last_invoice_status
                FROM users u
                ORDER BY u.id ASC
                """,
                (now_iso, cur_month),
            ).fetchall()
        return [
            {
                **dict(r),
                "is_active": bool(int(r["is_active"]) if r["is_active"] is not None else 1),
                "role": str(r["role"] or ("admin" if int(r["id"]) == 1 else "free")),
                "role_label": VALID_ROLES.get(
                    str(r["role"] or ("admin" if int(r["id"]) == 1 else "free")),
                    "Free",
                ),
                "billing_cycle": str(r["billing_cycle"] or "none"),
                "billing_status": str(r["billing_status"] or "active"),
                "plates_used_month": int(r["plates_used_month"] or 0),
                "last_invoice_no": str(r["last_invoice_no"] or ""),
                "last_invoice_status": str(r["last_invoice_status"] or ""),
            }
            for r in rows
        ]

    def generate_activation_otp(self, user_id: int, ttl_minutes: int = 15) -> str:
        """Generate a 6-digit OTP, store its SHA-256 hash and expiry on the user, and return the plain OTP."""
        otp = f"{secrets.randbelow(1_000_000):06d}"
        otp_hash = hashlib.sha256(otp.encode("utf-8")).hexdigest()
        expires_at = _utc_iso(_utc_now() + timedelta(minutes=ttl_minutes))
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE users
                SET activation_otp_hash = ?, activation_otp_expires_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (otp_hash, expires_at, _utc_iso(), user_id),
            )
        return otp

    def verify_activation_otp(self, email: str, otp: str, ip_address: str = "") -> dict[str, Any]:
        """Verify 6-digit activation OTP, mark account active, and clear OTP hash."""
        norm_email = email.strip().lower()
        clean_otp = otp.strip()
        user = self.get_user_by_email(norm_email)
        if not user:
            raise ValueError("Account not found.")
        if int(user.get("is_active", 1)) == 1:
            return user

        saved_hash = str(user.get("activation_otp_hash") or "")
        exp_str = str(user.get("activation_otp_expires_at") or "")
        if not saved_hash or not exp_str:
            raise ValueError("No activation OTP found. Please click Resend OTP.")
        if datetime.fromisoformat(exp_str) < _utc_now():
            raise ValueError("Activation OTP has expired. Please click Resend OTP.")

        cand_hash = hashlib.sha256(clean_otp.encode("utf-8")).hexdigest()
        if not secrets.compare_digest(cand_hash.encode("utf-8"), saved_hash.encode("utf-8")):
            self.log_event(
                "otp_verify_failed",
                email=norm_email,
                user_id=int(user["id"]),
                ip_address=ip_address,
                detail="Invalid activation OTP",
            )
            raise ValueError("Invalid 6-digit OTP code.")

        now = _utc_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE users
                SET is_active = 1, activation_otp_hash = '', activation_otp_expires_at = '',
                    last_login_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (now, now, int(user["id"])),
            )
        self.log_event(
            "account_activated",
            email=norm_email,
            user_id=int(user["id"]),
            ip_address=ip_address,
            detail="Activated via email OTP",
        )
        updated = self.get_user_by_id(int(user["id"]))
        assert updated is not None
        return updated

    def activate_user_by_admin(
        self,
        user_id: int,
        actor_email: str = "",
        ip_address: str = "",
    ) -> dict[str, Any]:
        """Manually activate a pending user account (Admin action)."""
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User account not found.")
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE users
                SET is_active = 1, activation_otp_hash = '', activation_otp_expires_at = '', updated_at = ?
                WHERE id = ?
                """,
                (_utc_iso(), user_id),
            )
        self.log_event(
            "admin_user_activated",
            email=user["email"],
            user_id=user_id,
            ip_address=ip_address,
            detail=f"Manually activated by {actor_email or 'admin'}",
        )
        updated = self.get_user_by_id(user_id)
        assert updated is not None
        return updated

    def set_user_role(
        self,
        user_id: int,
        role: str,
        actor_email: str = "",
        ip_address: str = "",
    ) -> dict[str, Any]:
        """Update a user's role (admin, free, standard, pro, advanced)."""
        norm_role = role.strip().lower()
        if norm_role not in VALID_ROLES:
            raise ValueError(f"Invalid role '{role}'. Must be one of: {sorted(VALID_ROLES.keys())}")
        if int(user_id) == 1 and norm_role != "admin":
            raise ValueError("Cannot downgrade the primary Admin account (#1).")
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User account not found.")
        with self._connect() as conn:
            conn.execute(
                "UPDATE users SET role = ?, updated_at = ? WHERE id = ?",
                (norm_role, _utc_iso(), user_id),
            )
        self.log_event(
            "admin_role_updated",
            email=user["email"],
            user_id=user_id,
            ip_address=ip_address,
            detail=f"Plan/role set to {VALID_ROLES[norm_role]} by {actor_email or 'admin'}",
        )
        updated = self.get_user_by_id(user_id)
        assert updated is not None
        return updated

    @staticmethod
    def _car_usage_hash(car_id: str) -> str:
        """Hash car_id for monthly quota tracking without storing plate text."""
        return hashlib.sha256(car_id.strip().upper().encode("utf-8")).hexdigest()[:24]

    def get_monthly_plates_used(self, user_id: int, year_month: str | None = None) -> int:
        """Return count of distinct car/plate groups processed by user in the given YYYY-MM month."""
        ym = year_month or _utc_now().strftime("%Y-%m")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM monthly_usage WHERE user_id = ? AND year_month = ?",
                (user_id, ym),
            ).fetchone()
        return int(row["cnt"]) if row else 0

    def has_used_plate_this_month(
        self, user_id: int, car_id: str, year_month: str | None = None
    ) -> bool:
        """Return True if this car_id has already been counted toward the user's monthly quota."""
        ym = year_month or _utc_now().strftime("%Y-%m")
        ch = self._car_usage_hash(car_id)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM monthly_usage WHERE user_id = ? AND year_month = ? AND car_hash = ?",
                (user_id, ym, ch),
            ).fetchone()
        return row is not None

    def record_plate_usage(
        self, user_id: int, car_id: str, year_month: str | None = None
    ) -> int:
        """Record a car_id in monthly_usage (idempotent) and return updated monthly count."""
        ym = year_month or _utc_now().strftime("%Y-%m")
        ch = self._car_usage_hash(car_id)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO monthly_usage (user_id, year_month, car_hash, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (user_id, ym, ch, _utc_iso()),
            )
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM monthly_usage WHERE user_id = ? AND year_month = ?",
                (user_id, ym),
            ).fetchone()
        return int(row["cnt"]) if row else 0

    def reset_monthly_usage(
        self,
        user_id: int,
        year_month: str | None = None,
        actor_email: str = "",
        ip_address: str = "",
    ) -> int:
        """Admin action: reset a user's monthly plate usage counter."""
        ym = year_month or _utc_now().strftime("%Y-%m")
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User account not found.")
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM monthly_usage WHERE user_id = ? AND year_month = ?",
                (user_id, ym),
            )
            deleted = int(cur.rowcount or 0)
        self.log_event(
            "admin_usage_reset",
            email=user["email"],
            user_id=user_id,
            ip_address=ip_address,
            detail=f"Monthly usage ({ym}) reset ({deleted} entries) by {actor_email or 'admin'}",
        )
        return deleted

    def update_user_subscription(
        self,
        user_id: int,
        role: str,
        billing_cycle: str = "none",
        billing_status: str = "active",
        actor_email: str = "",
        ip_address: str = "",
    ) -> dict[str, Any]:
        """Admin action: update a user's plan tier, billing cycle, and billing status."""
        norm_role = role.strip().lower()
        if norm_role not in VALID_ROLES:
            raise ValueError(f"Invalid role '{role}'. Must be one of: {sorted(VALID_ROLES.keys())}")
        if int(user_id) == 1 and norm_role != "admin":
            raise ValueError("Cannot downgrade the primary Admin account (#1).")
        norm_cycle = billing_cycle.strip().lower()
        if norm_cycle not in {"none", "monthly", "annual"}:
            raise ValueError("Invalid billing_cycle. Must be 'none', 'monthly', or 'annual'.")
        norm_status = billing_status.strip().lower()
        if norm_status not in {"active", "past_due", "suspended"}:
            raise ValueError("Invalid billing_status. Must be 'active', 'past_due', or 'suspended'.")
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User account not found.")
        with self._connect() as conn:
            conn.execute(
                "UPDATE users SET role = ?, billing_cycle = ?, billing_status = ?, updated_at = ? WHERE id = ?",
                (norm_role, norm_cycle, norm_status, _utc_iso(), user_id),
            )
        self.log_event(
            "admin_subscription_updated",
            email=user["email"],
            user_id=user_id,
            ip_address=ip_address,
            detail=f"Plan={VALID_ROLES[norm_role]}, cycle={norm_cycle}, status={norm_status} by {actor_email or 'admin'}",
        )
        updated = self.get_user_by_id(user_id)
        assert updated is not None
        return updated

    def create_invoice(
        self,
        user_id: int,
        plan_tier: str,
        billing_cycle: str,
        amount_sgd: float,
        due_days: int = 14,
        actor_email: str = "",
        ip_address: str = "",
    ) -> dict[str, Any]:
        """Create and persist a dealership billing invoice."""
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError("User account not found.")
        norm_tier = plan_tier.strip().lower()
        if norm_tier not in VALID_ROLES or norm_tier in {"admin", "free"}:
            raise ValueError("Invoice plan_tier must be 'standard', 'pro', or 'advanced'.")
        norm_cycle = billing_cycle.strip().lower()
        if norm_cycle not in {"monthly", "annual"}:
            raise ValueError("Invoice billing_cycle must be 'monthly' or 'annual'.")

        now_dt = _utc_now()
        due_dt = now_dt + timedelta(days=max(1, int(due_days)))
        with self._connect() as conn:
            seq = int(conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM invoices").fetchone()[0])
            inv_no = f"INV-{now_dt.strftime('%Y')}-{seq:04d}"
            cur = conn.execute(
                """
                INSERT INTO invoices (invoice_no, user_id, email, plan_tier, billing_cycle, amount_sgd, status, issued_at, due_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    inv_no,
                    user_id,
                    str(user["email"]),
                    norm_tier,
                    norm_cycle,
                    float(amount_sgd),
                    _utc_iso(now_dt),
                    _utc_iso(due_dt),
                ),
            )
            inv_id = int(cur.lastrowid)
            row = conn.execute("SELECT * FROM invoices WHERE id = ?", (inv_id,)).fetchone()
        self.log_event(
            "admin_invoice_issued",
            email=str(user["email"]),
            user_id=user_id,
            ip_address=ip_address,
            detail=f"Issued {inv_no} ({norm_tier}/{norm_cycle}, S${amount_sgd:.2f}) by {actor_email or 'admin'}",
        )
        return dict(row) if row else {}

    def list_invoices(self, limit: int = 100) -> list[dict[str, Any]]:
        """Return recent generated invoices newest first."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM invoices ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
        return [dict(r) for r in rows]

    def update_invoice_status(
        self,
        invoice_id: int,
        status: str,
        actor_email: str = "",
        ip_address: str = "",
    ) -> dict[str, Any]:
        """Update an invoice status ('paid', 'pending', 'void')."""
        norm_status = status.strip().lower()
        if norm_status not in {"paid", "pending", "void"}:
            raise ValueError("Invalid invoice status. Must be 'paid', 'pending', or 'void'.")
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
            if not row:
                raise ValueError("Invoice not found.")
            paid_at = _utc_iso() if norm_status == "paid" else ""
            conn.execute(
                "UPDATE invoices SET status = ?, paid_at = ? WHERE id = ?",
                (norm_status, paid_at, invoice_id),
            )
            updated = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
        self.log_event(
            "admin_invoice_updated",
            email=str(row["email"]),
            user_id=int(row["user_id"]),
            ip_address=ip_address,
            detail=f"Invoice {row['invoice_no']} marked {norm_status} by {actor_email or 'admin'}",
        )
        return dict(updated) if updated else {}

    def list_recent_audit_logs(self, limit: int = 40) -> list[dict[str, Any]]:
        """Return the most recent site-wide security audit events."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT user_id, event_type, email, ip_address, detail, created_at
                FROM security_audit_log
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def revoke_all_user_sessions(self, user_id: int, ip_address: str = "") -> int:
        """Revoke all active sessions for a user (Admin action)."""
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM user_sessions WHERE user_id = ?", (user_id,))
            deleted = int(cur.rowcount or 0)
        user = self.get_user_by_id(user_id)
        if user:
            self.log_event(
                "admin_sessions_revoked",
                email=user["email"],
                user_id=user_id,
                ip_address=ip_address,
                detail=f"Admin revoked {deleted} session(s)",
            )
        return deleted

    def delete_user_account(self, user_id: int, ip_address: str = "") -> bool:
        """Delete a non-admin user account and its sessions."""
        if int(user_id) == 1:
            raise ValueError("Cannot delete the primary Admin account (#1).")
        user = self.get_user_by_id(user_id)
        if not user:
            return False
        with self._connect() as conn:
            conn.execute("DELETE FROM user_sessions WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        self.log_event(
            "admin_user_deleted",
            email=user["email"],
            user_id=None,
            ip_address=ip_address,
            detail=f"Admin deleted account #{user_id} ({user['email']})",
        )
        return True

    def get_pricing_settings(self) -> dict[str, Any]:
        """Return persisted tier pricing overrides and public promo banner settings."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM pricing_settings WHERE id = 1").fetchone()
        if not row:
            return {
                "plans_overrides": {},
                "banner_enabled": False,
                "banner_title": "Year-End Drive",
                "banner_subtitle": "Switch to Annual to get 2 months free across Standard, Pro & Advanced.",
                "banner_ends_at": "Dec 31, 2026",
                "updated_at": "",
            }
        try:
            overrides = json.loads(str(row["plans_json"] or "{}"))
            if not isinstance(overrides, dict):
                overrides = {}
        except Exception:  # noqa: BLE001
            overrides = {}
        return {
            "plans_overrides": overrides,
            "banner_enabled": bool(int(row["banner_enabled"] or 0)),
            "banner_title": str(row["banner_title"] or "Year-End Drive"),
            "banner_subtitle": str(row["banner_subtitle"] or ""),
            "banner_ends_at": str(row["banner_ends_at"] or ""),
            "updated_at": str(row["updated_at"] or ""),
        }

    def save_pricing_settings(
        self,
        plans_overrides: dict[str, Any],
        banner_enabled: bool,
        banner_title: str,
        banner_subtitle: str,
        banner_ends_at: str,
        actor_email: str = "",
        ip_address: str = "",
    ) -> dict[str, Any]:
        """Persist tier pricing overrides and public promo banner configuration."""
        now = _utc_iso()
        plans_json = json.dumps(plans_overrides or {})
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pricing_settings (id, plans_json, banner_enabled, banner_title, banner_subtitle, banner_ends_at, updated_at)
                VALUES (1, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    plans_json = excluded.plans_json,
                    banner_enabled = excluded.banner_enabled,
                    banner_title = excluded.banner_title,
                    banner_subtitle = excluded.banner_subtitle,
                    banner_ends_at = excluded.banner_ends_at,
                    updated_at = excluded.updated_at
                """,
                (
                    plans_json,
                    1 if banner_enabled else 0,
                    banner_title.strip() or "Year-End Drive",
                    banner_subtitle.strip(),
                    banner_ends_at.strip(),
                    now,
                ),
            )
        self.log_event(
            "admin_pricing_published",
            email=actor_email,
            ip_address=ip_address,
            detail=f"Published tier pricing & banner (live={banner_enabled})",
        )
        return self.get_pricing_settings()

    def list_promo_campaigns(self) -> list[dict[str, Any]]:
        """Return all promotional campaigns and promo codes newest first."""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM promo_campaigns ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]

    def create_promo_campaign(
        self,
        name: str,
        promo_code: str,
        discount_offer: str,
        eligible_tiers: str = "Pro (Hero Tier)",
        max_redemptions: int = 100,
        schedule_window: str = "",
        actor_email: str = "",
        ip_address: str = "",
    ) -> dict[str, Any]:
        """Create a new promotional campaign / promo code."""
        clean_name = name.strip()
        clean_code = promo_code.strip().upper()
        clean_offer = discount_offer.strip()
        if not clean_name or not clean_code or not clean_offer:
            raise ValueError("Campaign name, promo code, and discount offer are required.")
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM promo_campaigns WHERE promo_code = ?", (clean_code,)
            ).fetchone()
            if existing:
                raise ValueError(f"Promo code '{clean_code}' already exists.")
            cur = conn.execute(
                """
                INSERT INTO promo_campaigns (name, promo_code, discount_offer, eligible_tiers, max_redemptions, schedule_window, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'active', ?)
                """,
                (
                    clean_name,
                    clean_code,
                    clean_offer,
                    eligible_tiers.strip() or "Pro (Hero Tier)",
                    max(1, int(max_redemptions or 100)),
                    schedule_window.strip() or "Ongoing",
                    _utc_iso(),
                ),
            )
            cid = int(cur.lastrowid)
            row = conn.execute("SELECT * FROM promo_campaigns WHERE id = ?", (cid,)).fetchone()
        self.log_event(
            "admin_promo_created",
            email=actor_email,
            ip_address=ip_address,
            detail=f"Launched campaign '{clean_name}' ({clean_code}: {clean_offer})",
        )
        return dict(row) if row else {}

    def update_promo_campaign_status(
        self,
        campaign_id: int,
        status: str,
        actor_email: str = "",
        ip_address: str = "",
    ) -> dict[str, Any]:
        """Pause, activate, or expire a promo campaign."""
        norm = status.strip().lower()
        if norm not in {"active", "paused", "expired"}:
            raise ValueError("Status must be 'active', 'paused', or 'expired'.")
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM promo_campaigns WHERE id = ?", (campaign_id,)).fetchone()
            if not row:
                raise ValueError("Campaign not found.")
            conn.execute("UPDATE promo_campaigns SET status = ? WHERE id = ?", (norm, campaign_id))
            updated = conn.execute("SELECT * FROM promo_campaigns WHERE id = ?", (campaign_id,)).fetchone()
        self.log_event(
            "admin_promo_updated",
            email=actor_email,
            ip_address=ip_address,
            detail=f"Campaign {row['promo_code']} set to {norm}",
        )
        return dict(updated) if updated else {}

    def delete_promo_campaign(
        self,
        campaign_id: int,
        actor_email: str = "",
        ip_address: str = "",
    ) -> bool:
        """Delete a promotional campaign."""
        with self._connect() as conn:
            row = conn.execute("SELECT promo_code FROM promo_campaigns WHERE id = ?", (campaign_id,)).fetchone()
            if not row:
                return False
            conn.execute("DELETE FROM promo_campaigns WHERE id = ?", (campaign_id,))
        self.log_event(
            "admin_promo_deleted",
            email=actor_email,
            ip_address=ip_address,
            detail=f"Deleted campaign {row['promo_code']}",
        )
        return True


def verify_google_id_token(id_token: str, expected_client_id: str = "") -> dict[str, str]:
    """Cryptographically verify a Google ID token via Google's tokeninfo endpoint."""
    url = f"https://oauth2.googleapis.com/tokeninfo?id_token={urllib.parse.quote(id_token)}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise ValueError("Google ID token verification failed or token expired.") from exc
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Could not reach Google OAuth verification server: {exc}") from exc

    if expected_client_id and data.get("aud") != expected_client_id:
        raise ValueError("Google ID token audience does not match configured Google Client ID.")
    if str(data.get("email_verified")).lower() != "true":
        raise ValueError("Google email address is not verified.")

    sub = str(data.get("sub") or "").strip()
    email = str(data.get("email") or "").strip().lower()
    if not sub or not email:
        raise ValueError("Google token did not contain a valid email and subject ID.")

    return {
        "sub": sub,
        "email": email,
        "name": str(data.get("name") or email.split("@")[0]),
        "picture": str(data.get("picture") or ""),
    }


def send_activation_otp_email(
    smtp_cfg: dict[str, Any],
    to_email: str,
    otp_code: str,
    app_name: str = "Forest Wheel Plate Studio",
) -> None:
    """Send a 6-digit account activation OTP email via SMTP (STARTTLS or SSL)."""
    host = str(smtp_cfg.get("smtp_host") or "").strip()
    port = int(smtp_cfg.get("smtp_port") or 587)
    user = str(smtp_cfg.get("smtp_user") or "").strip()
    password = str(smtp_cfg.get("smtp_password") or "").strip()
    from_addr = str(smtp_cfg.get("smtp_from_email") or user).strip()

    if not host or not user or not password:
        raise ValueError("SMTP email server is not configured. Ask Admin to configure SMTP in /admin -> Settings.")

    msg = EmailMessage()
    msg["Subject"] = f"[{app_name}] Your Account Activation OTP: {otp_code}"
    msg["From"] = from_addr
    msg["To"] = to_email
    msg["Date"] = formatdate(localtime=True)
    domain_part = from_addr.split("@")[-1] if "@" in from_addr else "forestwheel.com"
    msg["Message-ID"] = make_msgid(domain=domain_part)
    msg.set_content(
        f"Welcome to {app_name}!\n\n"
        f"Your 6-digit account activation code is:\n\n"
        f"    {otp_code}\n\n"
        f"This code expires in 15 minutes.\n"
        f"If you did not request this account, you can ignore this email.\n"
    )

    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=15) as server:
            server.login(user, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(user, password)
            server.send_message(msg)


def exchange_google_oauth_code(
    code: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
) -> dict[str, str]:
    """Exchange an OAuth 2.0 authorization code at Google's token endpoint and fetch verified userinfo."""
    token_data = urllib.parse.urlencode(
        {
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
    ).encode("utf-8")
    token_req = urllib.request.Request(
        "https://oauth2.googleapis.com/token",
        data=token_data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(token_req, timeout=10) as resp:  # noqa: S310
            tok_json = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="ignore")
        raise ValueError(f"Google OAuth token exchange failed: {err_body}") from exc
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Could not connect to Google token endpoint: {exc}") from exc

    access_token = str(tok_json.get("access_token") or "")
    id_token = str(tok_json.get("id_token") or "")

    if access_token:
        info_req = urllib.request.Request(
            "https://openidconnect.googleapis.com/v1/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        try:
            with urllib.request.urlopen(info_req, timeout=10) as resp:  # noqa: S310
                uinfo = json.loads(resp.read().decode("utf-8"))
            sub = str(uinfo.get("sub") or "").strip()
            email = str(uinfo.get("email") or "").strip().lower()
            if sub and email:
                return {
                    "sub": sub,
                    "email": email,
                    "name": str(uinfo.get("name") or email.split("@")[0]),
                    "picture": str(uinfo.get("picture") or ""),
                }
        except Exception:  # noqa: BLE001
            pass

    if id_token:
        return verify_google_id_token(id_token, expected_client_id=client_id)

    raise ValueError("Google OAuth response did not include valid user identity.")

