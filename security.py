"""Security utilities: CSRF protection, rate limiting, input validation, and HMAC verification."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from typing import Any

from flask import Request, jsonify, session
from werkzeug.security import check_password_hash, generate_password_hash

SECRET_FILE = os.path.join(os.path.dirname(__file__), ".secret_key")


def load_or_create_secret_key() -> str:
    """Return a stable cryptographic secret key for Flask sessions and HMAC signing."""
    for env_key_name in ("SHOP_SECRET_KEY", "SECRET_KEY"):
        env_key = os.environ.get(env_key_name, "").strip()
        if env_key:
            return env_key

    # On Vercel serverless, derive a consistent key across instances from DB URL if unset
    db_seed = (
        os.environ.get("DATABASE_URL")
        or os.environ.get("POSTGRES_URL")
        or os.environ.get("VERCEL_PROJECT_ID")
        or ""
    ).strip()
    if os.environ.get("VERCEL") and db_seed:
        return hmac.new(b"freshmart-vercel-session", db_seed.encode("utf-8"), hashlib.sha256).hexdigest()

    if os.path.exists(SECRET_FILE):
        with open(SECRET_FILE, "r", encoding="utf-8") as fh:
            stored = fh.read().strip()
            if len(stored) >= 32:
                return stored

    generated = secrets.token_hex(32)
    try:
        with open(SECRET_FILE, "w", encoding="utf-8") as fh:
            fh.write(generated)
    except OSError:
        tmp_path = os.path.join("/tmp", ".freshmart_secret_key")
        if os.path.exists(tmp_path):
            with open(tmp_path, "r", encoding="utf-8") as fh:
                stored_tmp = fh.read().strip()
                if len(stored_tmp) >= 32:
                    return stored_tmp
        try:
            with open(tmp_path, "w", encoding="utf-8") as fh:
                fh.write(generated)
        except OSError:
            pass
    return generated


class RateLimiter:
    """Thread-safe in-memory sliding window rate limiter keyed by client IP and bucket."""

    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, client_ip: str, bucket: str, limit: int, window_seconds: int) -> bool:
        now = time.monotonic()
        key = (client_ip or "unknown", bucket)
        with self._lock:
            q = self._hits[key]
            cutoff = now - window_seconds
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            return True


rate_limiter = RateLimiter()


def get_client_ip(req: Request) -> str:
    """Extract client IP safely."""
    forwarded = req.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return forwarded or req.remote_addr or "127.0.0.1"


def get_csrf_token() -> str:
    """Get or create a CSRF token bound to the current Flask session."""
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def verify_csrf(req: Request) -> bool:
    """Verify the X-CSRF-Token header matches the session CSRF token."""
    expected = session.get("_csrf_token", "")
    provided = req.headers.get("X-CSRF-Token", "")
    if not expected or not provided:
        return False
    return hmac.compare_digest(expected, provided)


def sanitize_text(value: Any, max_len: int = 200) -> str:
    """Trim whitespace, strip ASCII control characters, and enforce max length."""
    if value is None:
        return ""
    text = str(value).strip()
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    return text[:max_len]


def normalize_phone(raw: Any) -> str:
    """Normalize a phone number to its trailing 10 digits if valid, else return empty string."""
    digits = re.sub(r"\D", "", str(raw or ""))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10 and digits[0] in "6789012345":
        return digits
    if 8 <= len(digits) <= 15:
        return digits
    return ""


def verify_razorpay_signature(order_id: str, payment_id: str, signature: str, secret: str) -> bool:
    """Verify Razorpay Checkout payment signature using HMAC-SHA256."""
    if not (order_id and payment_id and signature and secret):
        return False
    payload = f"{order_id}|{payment_id}".encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def sign_demo_payment_token(app_secret: str, order_code: str, razorpay_order_id: str, total_paise: int) -> str:
    """Create a server-signed token for free local Razorpay Demo mode verification."""
    payload = f"demo|{order_code}|{razorpay_order_id}|{total_paise}".encode("utf-8")
    return hmac.new(app_secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def verify_demo_payment_token(
    app_secret: str, order_code: str, razorpay_order_id: str, total_paise: int, provided: str
) -> bool:
    """Verify a server-issued demo payment token."""
    expected = sign_demo_payment_token(app_secret, order_code, razorpay_order_id, total_paise)
    return hmac.compare_digest(expected, provided or "")


def hash_pin(pin: str) -> str:
    """Hash an optional shopkeeper PIN using Werkzeug PBKDF2/scrypt."""
    return generate_password_hash(pin)


def verify_pin(pin: str, stored_hash: str) -> bool:
    """Verify an optional shopkeeper PIN."""
    if not stored_hash:
        return False
    return check_password_hash(stored_hash, pin)


def apply_security_headers(response):
    """Attach standard security headers to every HTTP response."""
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' https://checkout.razorpay.com; "
        "frame-src 'self' https://api.razorpay.com https://checkout.razorpay.com; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; "
        "img-src 'self' data: blob: https:; "
        "connect-src 'self' https://api.razorpay.com https://lumberjack.razorpay.com;"
    )
    return response


def rate_limit_error():
    return jsonify({"error": "Too many requests. Please wait a moment and try again."}), 429
