"""Password hashing with scrypt (memory-hard; Python standard library)."""

import base64
import hashlib
import hmac
import os

N, R, P = 2 ** 15, 8, 1
MIN_LENGTH = 12


def _b64(raw):
    return base64.b64encode(raw).decode()


def _derive(password, salt, n, r, p):
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=128 * 1024 * 1024, dklen=32)


def check_strength(password):
    if not isinstance(password, str) or len(password) < MIN_LENGTH:
        raise ValueError(f"A password needs at least {MIN_LENGTH} characters")
    if len(password) > 1024:
        raise ValueError("A password can have at most 1024 characters")


def hash_password(password):
    check_strength(password)
    salt = os.urandom(16)
    return f"scrypt${N}${R}${P}${_b64(salt)}${_b64(_derive(password, salt, N, R, P))}"


# a fixed hash to compare against when the user does not exist, so both paths take the same time
_DUMMY = f"scrypt${N}${R}${P}${_b64(bytes(16))}${_b64(bytes(32))}"


def verify_password(password, stored):
    try:
        kind, n, r, p, salt, digest = (stored or _DUMMY).split("$")
        if kind != "scrypt":
            return False
        actual = _derive(password if isinstance(password, str) else "", base64.b64decode(salt), int(n), int(r), int(p))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, base64.b64decode(digest)) and stored is not None
