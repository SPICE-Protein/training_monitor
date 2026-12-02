# SPDX-License-Identifier: AGPL-3.0-or-later

"""Password hashing with stdlib scrypt, so the server needs no extra package.

Format: `scrypt$<n>$<r>$<p>$<salt_hex>$<hash_hex>`. Parameters travel with the
hash, which lets a future change in cost still verify old passwords.
"""
from __future__ import annotations

import hashlib
import hmac
import os

N, R, P = 2 ** 14, 8, 1
DK = 32


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt,
                            n=N, r=R, p=P, dklen=DK, maxmem=64 * 1024 * 1024)
    return f"scrypt${N}${R}${P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_hex, hash_hex = stored.split("$")
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    salt = bytes.fromhex(salt_hex)
    expected = bytes.fromhex(hash_hex)
    try:
        digest = hashlib.scrypt(password.encode("utf-8"), salt=salt,
                                n=int(n), r=int(r), p=int(p), dklen=len(expected),
                                maxmem=64 * 1024 * 1024)
    except (ValueError, MemoryError):
        return False
    return hmac.compare_digest(digest, expected)