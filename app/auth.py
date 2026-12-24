"""Lightweight stdlib authentication & RBAC using scrypt + HMAC-SHA256 tokens.

No external dependencies required. Secret key is read from CLAIMGUARD_SECRET;
if unset, a random per-process key is generated (never a hardcoded secret).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any

from fastapi import Header, HTTPException

ROLES = frozenset({"viewer", "editor", "approver", "admin"})
_SECRET = os.environ.get("CLAIMGUARD_SECRET", "").encode("utf-8") or secrets.token_bytes(32)
TOKEN_TTL_SECONDS = int(os.environ.get("CLAIMGUARD_TOKEN_TTL", str(8 * 3600)))


def hash_password(password: str, salt: bytes | None = None) -> str:
    if not password or len(password) < 6:
        raise ValueError("Password must be at least 6 characters")
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, salt_b64, dk_b64 = stored_hash.split("$", 2)
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def create_token(username: str, role: str, ttl_seconds: int = TOKEN_TTL_SECONDS) -> str:
    if role not in ROLES:
        raise ValueError(f"Invalid role: {role!r}")
    payload = {
        "sub": username,
        "role": role,
        "iat": int(time.time()),
        "exp": int(time.time()) + ttl_seconds,
    }
    raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).rstrip(b"=")
    sig = hmac.new(_SECRET, raw, hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=")
    return f"{raw.decode()}.{sig_b64.decode()}"


def verify_token(token: str) -> dict[str, Any]:
    try:
        raw_part, sig_part = token.split(".", 1)
        expected = hmac.new(_SECRET, raw_part.encode(), hashlib.sha256).digest()
        padded_sig = sig_part + "=" * (-len(sig_part) % 4)
        actual = base64.urlsafe_b64decode(padded_sig)
        if not hmac.compare_digest(actual, expected):
            raise ValueError("Bad token signature")
        padded_raw = raw_part + "=" * (-len(raw_part) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded_raw).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            raise ValueError("Token expired")
        if payload.get("role") not in ROLES or not payload.get("sub"):
            raise ValueError("Invalid token claims")
        return payload
    except Exception as exc:
        raise HTTPException(401, f"Invalid or expired authentication token: {exc}") from exc


def get_current_user(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Missing Bearer authorization token")
    token = authorization.split(" ", 1)[1].strip()
    return verify_token(token)


def require_role(user: dict[str, Any], allowed: set[str] | frozenset[str]) -> dict[str, Any]:
    if user.get("role") not in allowed:
        raise HTTPException(
            403,
            f"Role '{user.get('role')}' is not authorized; requires one of {sorted(allowed)}",
        )
    return user
