"""Admin password hashing and strength checks. Plaintext is never stored."""

from __future__ import annotations

import hashlib
import hmac
import secrets

# hashlib.scrypt avoids a new dependency. n=2**14 is a reasonable interactive cost.
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
MIN_LENGTH = 12

# Small built-in list of very common passwords that also meet the length rule.
COMMON_PASSWORDS = {
    "password1234",
    "password12345",
    "password123456",
    "123456789012",
    "1234567890123",
    "qwertyuiopas",
    "qwertyuiopasdf",
    "letmein12345",
    "welcome12345",
    "adminadmin12",
    "iloveyou1234",
    "changeme1234",
    "passw0rd1234",
    "abcdefghijkl",
    "111111111111",
    "000000000000",
    "idlahadmin12",
    "renofiesta12",
}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return "scrypt${}${}${}${}${}".format(
        SCRYPT_N,
        SCRYPT_R,
        SCRYPT_P,
        salt.hex(),
        digest.hex(),
    )


def verify_password(password: str, stored: str) -> bool:
    if not password or not stored:
        return False
    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n = int(parts[1])
        r = int(parts[2])
        p = int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected = bytes.fromhex(parts[5])
    except ValueError:
        return False
    try:
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected) or SCRYPT_DKLEN,
        )
    except (ValueError, MemoryError):
        return False
    return hmac.compare_digest(digest, expected)


def password_problem(password: str, confirm: str) -> str:
    if password != confirm:
        return "The two passwords do not match."
    if len(password) < MIN_LENGTH:
        return "Use at least 12 characters."
    if password.casefold() in COMMON_PASSWORDS:
        return "That password is too common. Choose a different one."
    if password.strip() != password:
        return "The password cannot start or end with a space."
    return ""
