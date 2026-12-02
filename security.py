from __future__ import annotations
import hashlib
import hmac
import os
import secrets

PBKDF2_ITERATIONS = 310_000


def hash_password(password: str, *, minimum_length: int = 6) -> str:
    """Hash a password. User-created passwords require at least 6 characters.

    The initial bootstrap password is still forced to change at first login.
    """
    if len(password) < minimum_length:
        raise ValueError(f"Password must be at least {minimum_length} characters long.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, iterations, salt_hex, digest_hex = stored.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations))
        return hmac.compare_digest(actual.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def new_approval_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
