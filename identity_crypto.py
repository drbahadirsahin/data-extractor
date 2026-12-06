"""The device side of the TC Identity Guard scheme.

A T.C. kimlik no is turned into the identity key x right here and never kept or sent:

    x      = Argon2id(tc, salt, opslimit, memlimit)   parameters from the server, public
    v      = HMAC-SHA256(device_key, x)               this device's own index value
    sealed = crypto_box_seal(x, box_public_key)       what goes to the server instead of x

The server side (the REDCap module) shares tests/data/identity_vectors.json with this
file's tests, so both produce the same values. See the module's docs/architecture.md.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from dataclasses import dataclass
from typing import Any

from nacl import bindings as sodium
from nacl.pwhash import argon2id

IDENTITY_KEY_BYTES = 32
ALG_ARGON2ID13 = "argon2id13"


class InvalidIdentityError(ValueError):
    pass


def normalize_tc(value: Any) -> str:
    return re.sub(r"\D+", "", str(value or ""))


def is_valid_tc(value: Any) -> bool:
    """Eleven digits, no leading zero, both check digits right."""
    tc = normalize_tc(value)
    if not re.fullmatch(r"[1-9]\d{10}", tc):
        return False
    d = [int(ch) for ch in tc]
    digit10 = ((d[0] + d[2] + d[4] + d[6] + d[8]) * 7 - (d[1] + d[3] + d[5] + d[7])) % 10
    digit11 = sum(d[:10]) % 10
    return digit10 == d[9] and digit11 == d[10]


def valid_tc_or_none(value: Any) -> str | None:
    tc = normalize_tc(value)
    return tc if is_valid_tc(tc) else None


@dataclass(frozen=True)
class HashProfile:
    version: int
    opslimit: int
    memlimit: int
    salt: bytes

    @classmethod
    def from_payload(cls, payload: Any) -> "HashProfile":
        if not isinstance(payload, dict) or payload.get("alg") != ALG_ARGON2ID13:
            raise ValueError("unsupported identity hash profile")
        salt = base64.b64decode(str(payload.get("salt") or ""), validate=True)
        profile = cls(
            version=int(payload.get("version") or 0),
            opslimit=int(payload.get("opslimit") or 0),
            memlimit=int(payload.get("memlimit") or 0),
            salt=salt,
        )
        if (
            profile.version < 1
            or len(salt) != argon2id.SALTBYTES
            or profile.opslimit < 1
            or profile.memlimit < 8 * 1024 * 1024
            or int(payload.get("length") or 0) != IDENTITY_KEY_BYTES
        ):
            raise ValueError("invalid identity hash profile")
        return profile

    def to_payload(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "alg": ALG_ARGON2ID13,
            "opslimit": self.opslimit,
            "memlimit": self.memlimit,
            "salt": base64.b64encode(self.salt).decode("ascii"),
            "length": IDENTITY_KEY_BYTES,
        }


def identity_key(tc: Any, profile: HashProfile) -> bytes:
    """x for a T.C. kimlik no. Slow on purpose (tens to hundreds of milliseconds)."""
    number = valid_tc_or_none(tc)
    if number is None:
        raise InvalidIdentityError("not a valid T.C. kimlik no")
    return argon2id.kdf(IDENTITY_KEY_BYTES, number.encode("ascii"), profile.salt, opslimit=profile.opslimit, memlimit=profile.memlimit)


def device_index_value(device_key: bytes, x: bytes) -> str:
    _require_identity_key(x)
    return hmac.new(device_key, x, hashlib.sha256).hexdigest()


def seal(x: bytes, box_public_key: bytes) -> str:
    _require_identity_key(x)
    return base64.b64encode(sodium.crypto_box_seal(x, box_public_key)).decode("ascii")


def _require_identity_key(x: bytes) -> None:
    if not isinstance(x, (bytes, bytearray)) or len(x) != IDENTITY_KEY_BYTES:
        raise InvalidIdentityError("identity key must be 32 bytes")
