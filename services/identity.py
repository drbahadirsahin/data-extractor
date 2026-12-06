"""Patient identity by T.C. kimlik no, through the TC Identity Guard REDCap module.

The number itself is never stored or sent. On this computer it becomes:

* ``value``: this device's index value, kept in the local identity index so that a
  patient can be found offline;
* ``sealed``: the identity key sealed to the server, sent when asking the server.

The device is registered with the module automatically the first time it is online
with an API token; its key and the server's public parameters are kept in the secrets
store next to the API token. See identity_crypto.py and the module's docs.
"""

from __future__ import annotations

import base64
import json
import logging
import platform
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlparse

from data_entry_store import DataEntryStore, IdentityIndexEntry
from identity_crypto import (
    HashProfile,
    InvalidIdentityError,
    device_index_value,
    identity_key,
    seal,
    valid_tc_or_none,
)
from identity_registry_client import IdentityRegistryClient, IdentityRegistryError, load_identity_registry_config
from services.errors import ServiceError

DEVICE_SECRET_PREFIX = "identity_device"

OUTCOME_NONE = "none"
OUTCOME_CREATED = "created"
OUTCOME_ACCESSIBLE = "accessible"
OUTCOME_INACCESSIBLE = "inaccessible"
OUTCOME_ERROR = "error"

# What the user reads for each refusal code of the module.
ERROR_MESSAGES = {
    "offline": "REDCap sunucusuna ulaşılamadı.",
    "device_revoked": "Bu bilgisayarın hasta kimliği yetkisi REDCap yöneticisi tarafından kaldırıldı. Yöneticinize başvurun.",
    "import_rights": "REDCap yetkileriniz bu projede kayıt açmaya veya değiştirmeye izin vermiyor.",
    "export_rights": "REDCap yetkileriniz bu projede veri dışa aktarmaya izin vermiyor.",
    "no_rights": "Bu projede REDCap yetkileriniz okunamadı.",
    "rate_limited": "Kısa sürede çok fazla kimlik sorgusu yapıldı. Bir süre sonra yeniden deneyin.",
    "module_missing": "TC Identity Guard eklentisi bu projede etkin değil. REDCap yöneticinize başvurun.",
    "busy": "Sunucu bu hasta için başka bir işlemi bitiriyor. Birkaç saniye sonra yeniden deneyin.",
    "batch_too_large": "Tek seferde çok fazla hasta gönderildi.",
    "admin_only": "Toplu T.C. yüklemeyi yalnızca TC Identity Guard ayarlarında uygulama yöneticisi olarak yazılı ve bu projede API ile veri aktarma yetkisi olan kullanıcılar yapabilir.",
    "bad_response": "Kimlik sunucusu beklenmeyen bir yanıt verdi.",
}


def identity_error_message(exc: IdentityRegistryError) -> str:
    code = exc.code or ""
    record = str(exc.extra.get("record") or "")
    if code == "duplicate_identity":
        return f"Bu hasta bu projede zaten kayıtlı (kayıt {record})."
    if code == "record_has_other_identity":
        return f"Kayıt {record} başka bir hastaya bağlı."
    if code == "record_not_found":
        return "Kayıt REDCap'te bulunamadı."
    if code == "record_not_accessible":
        return "Bu kayıt erişebildiğiniz gruplarda değil."
    if code.startswith("key_file"):
        return "Kimlik sunucusu henüz yapılandırılmamış (anahtar dosyası). REDCap yöneticinize başvurun."
    return ERROR_MESSAGES.get(code) or str(exc) or "Kimlik isteği başarısız oldu."


def service_error(exc: IdentityRegistryError) -> ServiceError:
    return ServiceError(identity_error_message(exc), code="offline" if exc.offline else (exc.code or "identity_failed"))


@dataclass(frozen=True)
class DeviceCredentials:
    """What the module gave this device at registration. ``device_key`` is secret."""

    device_id: str
    device_key: bytes
    key_id: str
    profile: HashProfile
    box_public_key: bytes
    can_bulk_link: bool = False  # an app administrator's device, with API import

    @classmethod
    def from_payload(cls, payload: Any) -> "DeviceCredentials":
        if not isinstance(payload, dict):
            raise ValueError("invalid device payload")
        device_id = str(payload.get("device_id") or "").strip().lower()
        device_key = base64.b64decode(str(payload.get("device_key") or ""), validate=True)
        box_public_key = base64.b64decode(str(payload.get("box_public_key") or ""), validate=True)
        key_id = str(payload.get("key_id") or "").strip()
        if not device_id or len(device_key) != 32 or len(box_public_key) != 32 or not key_id:
            raise ValueError("invalid device payload")
        return cls(
            device_id,
            device_key,
            key_id,
            HashProfile.from_payload(payload.get("hash_profile")),
            box_public_key,
            payload.get("can_bulk_link") is True,
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "device_key": base64.b64encode(self.device_key).decode("ascii"),
            "key_id": self.key_id,
            "hash_profile": self.profile.to_payload(),
            "box_public_key": base64.b64encode(self.box_public_key).decode("ascii"),
            "can_bulk_link": self.can_bulk_link,
        }


@dataclass(frozen=True)
class IdentityKeys:
    """One patient as this device may keep and send it: never the number, never x."""

    value: str
    sealed: str
    key_id: str


class PatientIdentity:
    """T.C. matching for the projects of one REDCap server, online and offline."""

    def __init__(
        self,
        runtime: Any,
        store: DataEntryStore,
        token_for: Callable[[Any], str],
        *,
        client_factory: Callable[..., Any] = IdentityRegistryClient,
    ) -> None:
        self.runtime = runtime
        self.store = store
        self.token_for = token_for
        self.client_factory = client_factory

    # ---------- device ----------
    @staticmethod
    def secret_name(project: Any) -> str:
        host = (urlparse(str(project.api_url or "")).netloc or str(project.api_url or "")).lower()
        who = str(project.username or "").strip().lower() or f"project-{project.project_id}"
        return f"{DEVICE_SECRET_PREFIX}::{host}::{who}"

    def stored_device(self, project: Any) -> DeviceCredentials | None:
        raw = self.runtime.secrets_store.get(self.secret_name(project))
        if not raw:
            return None
        try:
            return DeviceCredentials.from_payload(json.loads(raw))
        except (ValueError, TypeError):
            logging.warning("Stored identity device credentials are unreadable; the device will register again.")
            return None

    def device(self, project: Any, *, refresh: bool = False) -> DeviceCredentials:
        """This device's credentials, registering it when it has none yet.

        ``refresh`` asks the server again (once per sync), which also picks up a new
        server key: the index made with the old one is then thrown away.
        """
        stored = self.stored_device(project)
        if stored is not None and not refresh:
            return stored
        try:
            payload = self.client(project).register_device(stored.device_id if stored else None, device_label())
            fresh = DeviceCredentials.from_payload(payload)
        except IdentityRegistryError as exc:
            if exc.offline and stored is not None:
                return stored
            if exc.offline:
                raise ServiceError(
                    "Bu bilgisayar hasta kimliği için henüz sunucuya tanıtılmadı. İnternete bağlıyken bir kez eşitleyin.",
                    code="device_unregistered",
                ) from exc
            raise service_error(exc) from exc
        except ValueError as exc:
            raise ServiceError("Kimlik sunucusu beklenmeyen bir yanıt verdi.", code="bad_response") from exc
        if stored is not None and (stored.key_id != fresh.key_id or stored.device_id != fresh.device_id):
            # Values made with the old device key no longer match anything on the server.
            self.store.clear_identity_data(stored.key_id)
        self.runtime.secrets_store.set(self.secret_name(project), json.dumps(fresh.to_payload()))
        return fresh

    def client(self, project: Any) -> Any:
        config = load_identity_registry_config(self.runtime.app_config or {}, api_url=project.api_url)
        return self.client_factory(config, self.token_for(project))

    # ---------- keys ----------
    def keys_for(self, project: Any, tc: Any) -> IdentityKeys:
        number = valid_tc_or_none(tc)
        if number is None:
            raise ServiceError("Geçerli bir T.C. kimlik numarası girin.", code="bad_tc")
        device = self.device(project)
        try:
            x = identity_key(number, device.profile)
        except InvalidIdentityError as exc:
            raise ServiceError("Geçerli bir T.C. kimlik numarası girin.", code="bad_tc") from exc
        return IdentityKeys(
            value=device_index_value(device.device_key, x),
            sealed=seal(x, device.box_public_key),
            key_id=device.key_id,
        )

    def local_value(self, project: Any, tc: Any) -> str | None:
        """The index value of a number, offline, or ``None`` when the device has no key yet."""
        number = valid_tc_or_none(tc)
        device = self.stored_device(project)
        if number is None or device is None:
            return None
        return device_index_value(device.device_key, identity_key(number, device.profile))

    # ---------- local index ----------
    def find_local(self, project: Any, keys: IdentityKeys) -> dict[str, Any] | None:
        record = self.store.record_for_identity_value(project.project_id, keys.value, keys.key_id)
        if record:
            return {"record": record, "provisional": False}
        record = self.store.provisional_record_for_value(project.project_id, keys.value, keys.key_id)
        if record:
            return {"record": record, "provisional": True}
        return None

    def refresh_index(self, project: Any) -> int:
        """Download this device's index of the records the user can reach."""
        device = self.device(project, refresh=True)
        try:
            payload = self.client(project).identity_index(device.device_id)
        except IdentityRegistryError as exc:
            raise service_error(exc) from exc
        key_id = str(payload.get("key_id") or device.key_id)
        if key_id != device.key_id:
            # The server key changed between the two calls; the next sync picks it up.
            raise ServiceError("Kimlik sunucusunun anahtarı değişti. Yeniden eşitleyin.", code="key_changed")
        entries = [
            IdentityIndexEntry(record=str(item["record"]), value=str(item["v"]), updated_at=item.get("updated_at"))
            for item in payload.get("records") or []
            if isinstance(item, dict) and item.get("record") not in (None, "") and item.get("v")
        ]
        return self.store.replace_identity_index(project.project_id, entries, key_id)

    def remember(self, project: Any, record: str, keys: IdentityKeys) -> None:
        self.store.set_identity_value(project.project_id, record, keys.value, keys.key_id)

    # ---------- server ----------
    def resolve(self, project: Any, items: list[dict[str, str]], *, create: bool) -> dict[str, dict[str, Any]]:
        """Ask the server about sealed identities ``[{ref, sealed}]``; results by ref.

        Raises ``IdentityRegistryError`` as is, so callers can tell offline from refused.
        """
        if not items:
            return {}
        device = self.device(project)
        try:
            results = self.client(project).resolve(device.device_id, items, create=create)
        except IdentityRegistryError as exc:
            if exc.code == "device_unknown":
                self._forget_device(project)
                device = self.device(project)
                results = self.client(project).resolve(device.device_id, items, create=create)
            else:
                raise
        return {str(item.get("ref")): item for item in results}

    def resolve_one(self, project: Any, keys: IdentityKeys, *, create: bool) -> dict[str, Any]:
        result = self.resolve(project, [{"ref": "1", "sealed": keys.sealed}], create=create).get("1")
        if result is None:
            raise IdentityRegistryError("The identity server sent an unexpected answer.", code="bad_response")
        return result

    def link(self, project: Any, record: str, keys: IdentityKeys, *, replace: bool = False) -> dict[str, Any]:
        """Bind a patient to an existing record on the server, then in the local index.

        Raises ``IdentityRegistryError`` as is: ``duplicate_identity`` (the patient has
        another record) and ``record_has_other_identity`` are answers the caller shows.
        """
        device = self.device(project)
        try:
            result = self.client(project).link(device.device_id, str(record), keys.sealed, replace=replace)
        except IdentityRegistryError as exc:
            if exc.code != "device_unknown":
                raise
            self._forget_device(project)
            device = self.device(project)
            result = self.client(project).link(device.device_id, str(record), keys.sealed, replace=replace)
        self.remember(project, str(record), keys)
        return result

    def _forget_device(self, project: Any) -> None:
        stored = self.stored_device(project)
        if stored is not None:
            self.store.clear_identity_data(stored.key_id)
        self.runtime.secrets_store.delete(self.secret_name(project))


def device_label() -> str:
    return (platform.node() or "computer")[:80]


def result_error_message(result: dict[str, Any]) -> str:
    """The user's message for one ``error`` outcome of resolve-identity."""
    code = str(result.get("error") or "")
    if code == "invalid_identity":
        return "Kimlik bilgisi sunucuda açılamadı. T.C. kimlik numarasını yeniden girin."
    if code == "link_failed":
        return f"Kayıt {result.get('record')} açıldı ama hastaya bağlanamadı. REDCap yöneticinize başvurun."
    return ERROR_MESSAGES.get(code) or str(result.get("message") or "Kimlik isteği başarısız oldu.")


@dataclass(frozen=True)
class IdentityRecordResult:
    record_id: str | None
    created: bool


class SubmissionIdentity:
    """The two questions submission_service asks, answered by the identity server.

    A document import sends at once, so unlike the data entry screen there is no
    offline path here: without the server it stops with a clear message.
    """

    def __init__(self, identity: PatientIdentity, project: Any) -> None:
        self.identity = identity
        self.project = project

    def lookup_record_id(self, tc: Any) -> str | None:
        keys = self._keys(tc)
        local = self.identity.find_local(self.project, keys)
        if local is not None and not local["provisional"]:
            return str(local["record"])
        return self._record_of(self._resolve(keys, create=False), keys)

    def create_record_by_tc(self, tc: Any) -> IdentityRecordResult:
        keys = self._keys(tc)
        result = self._resolve(keys, create=True)
        if result.get("outcome") == OUTCOME_CREATED and result.get("record"):
            record = str(result["record"])
            self.identity.remember(self.project, record, keys)
            return IdentityRecordResult(record, True)
        return IdentityRecordResult(self._record_of(result, keys), False)

    def _keys(self, tc: Any) -> IdentityKeys:
        try:
            return self.identity.keys_for(self.project, tc)
        except ServiceError as exc:
            raise IdentityRegistryError(str(exc), code=exc.code or "") from exc

    def _resolve(self, keys: IdentityKeys, *, create: bool) -> dict[str, Any]:
        try:
            return self.identity.resolve_one(self.project, keys, create=create)
        except IdentityRegistryError as exc:
            raise IdentityRegistryError(identity_error_message(exc), code=exc.code, extra=exc.extra, offline=exc.offline) from exc

    def _record_of(self, result: dict[str, Any], keys: IdentityKeys) -> str | None:
        outcome = str(result.get("outcome") or "")
        record = str(result.get("record") or "").strip()
        if outcome == OUTCOME_NONE:
            return None
        if outcome == OUTCOME_ACCESSIBLE and record:
            self.identity.remember(self.project, record, keys)
            return record
        if outcome == OUTCOME_INACCESSIBLE and record:
            raise IdentityRegistryError(
                f"Bu hasta bu projede erişiminiz olmayan bir grupta kayıtlı (kayıt {record}).",
                code="inaccessible",
                extra={"record": record},
            )
        raise IdentityRegistryError(result_error_message(result), code=str(result.get("error") or "identity_failed"))
