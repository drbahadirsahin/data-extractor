"""An in-memory TC Identity Guard module for tests: the module's answers, with real crypto.

The app seals x to this server and the server opens it, as the PHP module does; records
are matched by x. A fast Argon2id profile keeps the tests quick.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from typing import Any, Callable

from nacl import bindings as sodium

from identity_crypto import HashProfile, identity_key
from identity_registry_client import IdentityRegistryError

MASTER_KEY = bytes(range(32))
FAST_PROFILE = {
    "version": 1,
    "alg": "argon2id13",
    "opslimit": 1,
    "memlimit": 8 * 1024 * 1024,
    "salt": base64.b64encode(b"0123456789abcdef").decode("ascii"),
    "length": 32,
}


def derive(label: str, master: bytes = MASTER_KEY) -> bytes:
    return hmac.new(master, label.encode("ascii"), hashlib.sha256).digest()


def valid_tc(nine: str) -> str:
    """A T.C. number with valid check digits, built from nine leading digits."""
    d = [int(ch) for ch in nine]
    d10 = ((d[0] + d[2] + d[4] + d[6] + d[8]) * 7 - (d[1] + d[3] + d[5] + d[7])) % 10
    d11 = (sum(d) + d10) % 10
    return f"{nine}{d10}{d11}"


class FakeIdentityServer:
    def __init__(
        self,
        *,
        active_group: Callable[[], str | None] = lambda: None,
        allowed_groups: set[str | None] | None = None,
    ) -> None:
        self.active_group = active_group
        self.allowed_groups = allowed_groups
        self.links: dict[str, bytes] = {}
        self.groups: dict[str, str | None] = {}
        self.unlinked: dict[str, str | None] = {}  # records with no identity yet, and their group
        self.devices: set[str] = set()
        self.revoked: set[str] = set()
        self.offline = False
        self.admin = False  # the user is a REDCap administrator: may link in bulk
        self.offline_after: int | None = None  # go offline after this many bulk requests
        self.calls: list[str] = []
        self.next_record = 9000
        self.rotate(MASTER_KEY)

    def rotate(self, master: bytes) -> None:
        self.master = master
        self.public, self.secret = sodium.crypto_box_seed_keypair(derive("tcig/v1/box", master))
        self.key_id = derive("tcig/v1/key-id", master).hex()[:16]

    def device_key(self, device_id: str) -> bytes:
        return hmac.new(derive("tcig/v1/device", self.master), device_id.encode("ascii"), hashlib.sha256).digest()

    def add_patient(self, record: str, tc: str, group: str | None = None) -> None:
        self.links[str(record)] = identity_key(tc, HashProfile.from_payload(FAST_PROFILE))
        self.groups[str(record)] = group

    def add_record(self, record: str, group: str | None = None) -> None:
        """A REDCap record that no patient is bound to yet."""
        self.unlinked[str(record)] = group

    def can_see(self, group: str | None) -> bool:
        return self.allowed_groups is None or group in self.allowed_groups

    def factory(self, config: Any, token: str) -> "FakeIdentityClient":
        return FakeIdentityClient(self)

    def record_of(self, tc: str) -> str | None:
        x = identity_key(tc, HashProfile.from_payload(FAST_PROFILE))
        return next((record for record, value in self.links.items() if value == x), None)


class FakeIdentityClient:
    def __init__(self, server: FakeIdentityServer) -> None:
        self.server = server

    def _enter(self, action: str, device_id: str | None = None) -> None:
        self.server.calls.append(action)
        if self.server.offline:
            raise IdentityRegistryError("The REDCap server could not be reached", code="offline", offline=True)
        if device_id is None:
            return
        if device_id in self.server.revoked:
            raise IdentityRegistryError("revoked", code="device_revoked", status=403)
        if device_id not in self.server.devices:
            raise IdentityRegistryError("unknown device", code="device_unknown", status=403)

    def _open(self, sealed: str) -> bytes:
        return sodium.crypto_box_seal_open(base64.b64decode(sealed), self.server.public, self.server.secret)

    def register_device(self, device_id: str | None, label: str) -> dict[str, Any]:
        self._enter("register-device")
        server = self.server
        if device_id and device_id in server.revoked:
            raise IdentityRegistryError("revoked", code="device_revoked", status=403)
        registered = not device_id or device_id not in server.devices
        if registered:
            device_id = secrets.token_hex(16)
            server.devices.add(device_id)
        return {
            "device_id": device_id,
            "registered": registered,
            "device_key": base64.b64encode(server.device_key(device_id)).decode("ascii"),
            "key_id": server.key_id,
            "hash_profile": FAST_PROFILE,
            "box_public_key": base64.b64encode(server.public).decode("ascii"),
            "can_bulk_link": server.admin,
        }

    def identity_index(self, device_id: str) -> dict[str, Any]:
        self._enter("get-identity-index", device_id)
        key = self.server.device_key(device_id)
        return {
            "key_id": self.server.key_id,
            "records": [
                {"record": record, "v": hmac.new(key, x, hashlib.sha256).hexdigest(), "updated_at": "2026-12-06 10:00:00"}
                for record, x in self.server.links.items()
                if self.server.can_see(self.server.groups.get(record))
            ],
        }

    def resolve(self, device_id: str, items: list[dict[str, str]], *, create: bool) -> list[dict[str, Any]]:
        self._enter("resolve-identity", device_id)
        server = self.server
        results = []
        for item in items:
            ref = str(item["ref"])
            try:
                x = self._open(item["sealed"])
            except Exception:  # noqa: BLE001 - sealed to another key
                results.append({"ref": ref, "outcome": "error", "error": "invalid_identity", "message": "bad"})
                continue
            record = next((rec for rec, value in server.links.items() if value == x), None)
            if record is not None:
                group = server.groups.get(record)
                if server.can_see(group):
                    results.append({"ref": ref, "outcome": "accessible", "record": record, "dag_group_id": group})
                else:
                    results.append({"ref": ref, "outcome": "inaccessible", "record": record})
            elif not create:
                results.append({"ref": ref, "outcome": "none"})
            else:
                server.next_record += 1
                record = str(server.next_record)
                group = server.active_group()
                server.links[record] = x
                server.groups[record] = group
                results.append({"ref": ref, "outcome": "created", "record": record, "dag_group_id": group})
        return results

    def bulk_link(self, device_id: str, items: list[dict[str, str]]) -> list[dict[str, Any]]:
        """bulkAttachSealed() of the module: never replaces, not limited by groups."""
        server = self.server
        if server.offline_after is not None:
            if server.offline_after <= 0:
                server.offline = True
            server.offline_after -= 1
        self._enter("bulk-link-identity", device_id)
        if not server.admin:
            raise IdentityRegistryError("admins only", code="admin_only", status=403)
        if len(items) > 200:
            raise IdentityRegistryError("too many", code="batch_too_large")
        results = []
        for item in items:
            ref, record = str(item["ref"]), str(item.get("record") or "").strip()
            if not record:
                results.append({"ref": ref, "outcome": "error", "error": "record_required", "message": "x"})
                continue
            if record not in server.links and record not in server.unlinked:
                results.append({"ref": ref, "outcome": "error", "error": "record_not_found", "message": "x"})
                continue
            try:
                x = self._open(item["sealed"])
            except Exception:  # noqa: BLE001
                results.append({"ref": ref, "outcome": "error", "error": "invalid_identity", "message": "x"})
                continue
            other = next((rec for rec, value in server.links.items() if value == x), None)
            if other is not None and other != record:
                results.append({"ref": ref, "outcome": "error", "error": "duplicate_identity", "message": "x", "record": other, "accessible": True})
            elif other == record:
                results.append({"ref": ref, "outcome": "unchanged", "record": record})
            elif record in server.links:
                results.append({"ref": ref, "outcome": "error", "error": "record_has_other_identity", "message": "x", "record": record})
            else:
                server.links[record] = x
                server.groups[record] = server.unlinked.pop(record, None)
                results.append({"ref": ref, "outcome": "attached", "record": record})
        return results

    def link(self, device_id: str, record: str, sealed: str, *, replace: bool = False) -> dict[str, Any]:
        """attach() of the module: the same checks in the same order."""
        self._enter("link-identity", device_id)
        server = self.server
        if record not in server.links and record not in server.unlinked:
            raise IdentityRegistryError("no record", code="record_not_found", status=404)
        group = server.groups.get(record, server.unlinked.get(record))
        if not server.can_see(group):
            raise IdentityRegistryError("not yours", code="record_not_accessible", status=403)
        x = self._open(sealed)
        other = next((rec for rec, value in server.links.items() if value == x), None)
        if other is not None and other != record:
            visible = server.can_see(server.groups.get(other))
            raise IdentityRegistryError("dup", code="duplicate_identity", status=409, extra={"record": other, "accessible": visible})
        if other == record:
            return {"outcome": "unchanged", "record": record}
        if record in server.links and not replace:
            raise IdentityRegistryError("bound", code="record_has_other_identity", status=409, extra={"record": record, "accessible": True})
        outcome = "replaced" if record in server.links else "attached"
        server.links[record] = x
        server.groups[record] = group
        server.unlinked.pop(record, None)
        return {"outcome": outcome, "record": record}
