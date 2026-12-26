from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import bcrypt
from fastapi import HTTPException, Request

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env", override=False)
except ImportError:
    pass


SESSION_COOKIE_NAME = "actionlens_session"
SESSION_TTL_DAYS = 7
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

# Sliding-window rate limiter for auth endpoints (per IP + identifier)
_AUTH_ATTEMPTS: Dict[str, list[float]] = defaultdict(list)
AUTH_WINDOW_SECONDS = 300  # 5 minutes
AUTH_MAX_ATTEMPTS = 8


def _get_auth_secret() -> bytes:
    secret = os.getenv("AUTH_SECRET", "").strip()
    if not secret:
        # Process-scoped fallback if AUTH_SECRET was omitted (backend/.env sets a persistent one)
        secret = os.environ.setdefault("AUTH_SECRET", secrets.token_hex(32))
    return secret.encode("utf-8")


def hash_password(password: str) -> str:
    hashed = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12))
    return hashed.decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except Exception:
        return False


def validate_signup_fields(username: str, email: str, password: str) -> tuple[str, str]:
    clean_user = (username or "").strip()
    clean_email = (email or "").strip().lower()

    if not USERNAME_RE.match(clean_user):
        raise HTTPException(
            status_code=400,
            detail="Username must be 3–32 characters and use only letters, numbers, '.', '_' or '-'.",
        )
    if not EMAIL_RE.match(clean_email) or len(clean_email) > 160:
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")
    if not password or len(password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters long.")
    if len(password) > 128:
        raise HTTPException(status_code=400, detail="Password must be 128 characters or fewer.")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        raise HTTPException(
            status_code=400,
            detail="Password must include at least one letter and one number.",
        )
    return clean_user, clean_email


def check_rate_limit(key: str) -> None:
    now = time.monotonic()
    cutoff = now - AUTH_WINDOW_SECONDS
    recent = [ts for ts in _AUTH_ATTEMPTS[key] if ts > cutoff]
    _AUTH_ATTEMPTS[key] = recent
    if len(recent) >= AUTH_MAX_ATTEMPTS:
        raise HTTPException(
            status_code=429,
            detail="Too many authentication attempts. Please wait a few minutes and try again.",
        )


def record_auth_failure(key: str) -> None:
    _AUTH_ATTEMPTS[key].append(time.monotonic())


def clear_auth_failures(key: str) -> None:
    _AUTH_ATTEMPTS.pop(key, None)


def issue_session_token() -> tuple[str, str, str]:
    """Return (raw_token, token_hash_for_db, expires_at_iso)."""
    raw = secrets.token_urlsafe(32)
    sig = hmac.new(_get_auth_secret(), raw.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    token = f"{raw}.{sig}"
    token_hash = hash_session_token(token)
    expires_at = (datetime.now(timezone.utc) + timedelta(days=SESSION_TTL_DAYS)).isoformat()
    return token, token_hash, expires_at


def hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_token_signature(token: str) -> bool:
    if "." not in token:
        return False
    raw, sig = token.rsplit(".", 1)
    expected = hmac.new(_get_auth_secret(), raw.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return hmac.compare_digest(sig, expected)


def extract_token_from_request(request: Request) -> Optional[str]:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        candidate = auth_header[7:].strip()
        if candidate:
            return candidate
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_token:
        return cookie_token.strip()
    return None
