"""Calls to the TC Identity Guard module's identity actions on the REDCap API.

No T.C. kimlik no ever passes through here: callers send the identity key sealed to the
server (see identity_crypto.py). The higher-level rules live in services/identity.py.
"""

from __future__ import annotations

import json
import socket
from dataclasses import dataclass
from typing import Any, Iterable
from urllib import error, parse, request

from http_client import urlopen
from redcap_client import build_redcap_api_url_candidates, extract_xml_error_message


class IdentityRegistryError(RuntimeError):
    """A refusal or failure of an identity action.

    ``code`` is the module's stable reason (``device_revoked``, ``rate_limited``, ...);
    ``offline`` is true when the server could not be reached at all.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str = "",
        status: int | None = None,
        extra: dict[str, Any] | None = None,
        offline: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.extra = extra or {}
        self.offline = offline


@dataclass
class IdentityRegistryConfig:
    api_url: str
    prefix: str = "tc_hash"
    timeout_seconds: int = 30

    @property
    def enabled(self) -> bool:
        return bool(self.api_url.strip() and self.prefix.strip())


class IdentityRegistryClient:
    def __init__(self, config: IdentityRegistryConfig, api_token: str) -> None:
        self.config = config
        self.api_token = api_token.strip()
        self.api_urls = build_redcap_api_url_candidates(config.api_url)

    def register_device(self, device_id: str | None, label: str) -> dict[str, Any]:
        return self._call("register-device", {"device_id": device_id or "", "device_label": label})

    def identity_index(self, device_id: str) -> dict[str, Any]:
        return self._call("get-identity-index", {"device_id": device_id})

    def resolve(self, device_id: str, items: Iterable[dict[str, str]], *, create: bool) -> list[dict[str, Any]]:
        payload = self._call(
            "resolve-identity",
            {
                "device_id": device_id,
                "create": "1" if create else "0",
                "items": json.dumps([{"ref": str(item["ref"]), "sealed": str(item["sealed"])} for item in items]),
            },
        )
        results = payload.get("results")
        if not isinstance(results, list):
            raise IdentityRegistryError("The identity server sent an unexpected answer.", code="bad_response")
        return [item for item in results if isinstance(item, dict)]

    def link(self, device_id: str, record: str, sealed: str, *, replace: bool = False) -> dict[str, Any]:
        return self._call(
            "link-identity",
            {"device_id": device_id, "record": record, "sealed": sealed, "replace": "1" if replace else "0"},
        )

    def bulk_link(self, device_id: str, items: Iterable[dict[str, str]]) -> list[dict[str, Any]]:
        """Administrators: bind sealed identities to existing records, ``[{ref, record, sealed}]``."""
        payload = self._call(
            "bulk-link-identity",
            {
                "device_id": device_id,
                "items": json.dumps(
                    [{"ref": str(item["ref"]), "record": str(item["record"]), "sealed": str(item["sealed"])} for item in items]
                ),
            },
        )
        results = payload.get("results")
        if not isinstance(results, list):
            raise IdentityRegistryError("The identity server sent an unexpected answer.", code="bad_response")
        return [item for item in results if isinstance(item, dict)]

    # ---- transport

    def _call(self, action: str, fields: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "token": self.api_token,
            "content": "externalModule",
            "prefix": self.config.prefix,
            "action": action,
            "format": "json",
            "returnFormat": "json",
            **fields,
        }
        last_missing: error.HTTPError | None = None
        for api_url in self.api_urls:
            try:
                answer = self._post_form_once(api_url, payload)
            except error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")
                if exc.code in {404, 405, 501} and not _module_answer(body):
                    last_missing = exc
                    continue
                raise _http_error(exc.code, body) from exc
            except (error.URLError, socket.timeout, TimeoutError, ConnectionError) as exc:
                reason = getattr(exc, "reason", exc)
                raise IdentityRegistryError(f"The REDCap server could not be reached: {reason}", code="offline", offline=True) from exc
            if not isinstance(answer, dict):
                raise IdentityRegistryError("The identity server sent an unexpected answer.", code="bad_response")
            if answer.get("ok") is False:
                raise IdentityRegistryError(str(answer.get("error") or "Identity request refused."), code=str(answer.get("code") or ""), extra=answer)
            return answer
        raise IdentityRegistryError(
            "The TC Identity Guard module did not answer. Is it installed and enabled for this project?",
            code="module_missing",
            status=last_missing.code if last_missing else None,
        )

    def _post_form_once(self, api_url: str, payload: dict[str, Any]) -> Any:
        body = parse.urlencode(payload).encode("utf-8")
        http_request = request.Request(
            url=api_url,
            data=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "User-Agent": "llm-extractor/1.0",
            },
            method="POST",
        )
        with urlopen(http_request, timeout=self.config.timeout_seconds) as response:
            raw = response.read().decode("utf-8")
        stripped = raw.strip()
        if not stripped:
            return {}
        if "<error>" in stripped.lower():
            raise IdentityRegistryError(extract_xml_error_message(stripped))
        try:
            return json.loads(stripped)
        except ValueError as exc:
            raise IdentityRegistryError("The identity server sent an unexpected answer.", code="bad_response") from exc


def _module_answer(body: str) -> dict[str, Any] | None:
    try:
        payload = json.loads(body)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    # REDCap sends a module's answer with any status but 200 inside its own {"error": "<answer>"}.
    inner = payload.get("error")
    if isinstance(inner, str) and inner.lstrip().startswith("{"):
        try:
            unwrapped = json.loads(inner)
        except ValueError:
            unwrapped = None
        if isinstance(unwrapped, dict):
            payload = unwrapped
    return payload if "code" in payload or "error" in payload else None


def _http_error(status: int, body: str) -> IdentityRegistryError:
    payload = _module_answer(body) or {}
    message = str(payload.get("error") or body[:300] or f"HTTP {status}")
    return IdentityRegistryError(message, code=str(payload.get("code") or ""), status=status, extra=payload)


def load_identity_registry_config(app_config: dict[str, Any], *, api_url: str = "") -> IdentityRegistryConfig:
    payload = app_config.get("identity_registry", {}) if isinstance(app_config, dict) else {}
    if not isinstance(payload, dict):
        payload = {}
    return IdentityRegistryConfig(
        api_url=str(payload.get("api_url") or payload.get("base_url") or api_url or ""),
        prefix=str(payload.get("prefix", "tc_hash") or "tc_hash"),
        timeout_seconds=int(payload.get("timeout_seconds", 30) or 30),
    )
