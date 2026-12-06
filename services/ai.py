"""The AI service the app sends document text to: where it is set and how it is reached.

Patient text goes to this service, so the app does not choose it on its own. In order:

1. an app administrator's own service on this computer, to try a model or a server, when
   switched on (and only while the server still says the user is an app administrator);
2. the service the REDCap module sets, system-wide or for the project; it comes with the
   user context, so a new model or server reaches every computer without a new release;
3. the app's built-in default, only while the module has said nothing about AI (an older
   module). Once the module says that no service is set, AI stays off.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit

from llm_provider import ProviderHTTPError, ProviderResponseError, create_provider
from llm_settings import ai_service_llm_settings
from services.errors import ServiceError
from services.projects import ai_key_secret_name, current_project
from settings_store import AiOverrideSettings, RedcapProjectToken

OVERRIDE_KEY_SECRET = "llm_ai_override_key"
TEST_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}
TEST_MESSAGES = [
    {"role": "system", "content": "You answer only with JSON."},
    {"role": "user", "content": 'Answer with {"ok": true}.'},
]
TEST_TIMEOUT_SECONDS = 120
PROTOCOL_TEXT = {"openai_compatible": "OpenAI uyumlu", "ollama": "Ollama"}
NOT_CONFIGURED_TEXT = (
    "Yapay zekâ sunucusu ayarlanmamış. REDCap yöneticiniz TC Identity Guard modülünün "
    "ayarlarından sunucuyu tanımlamalı."
)


@dataclass
class ResolvedAi:
    source: str  # override, module, app or none
    settings: dict[str, Any] | None  # provider settings; None when AI is off
    service: dict[str, Any] = field(default_factory=dict)  # what is shown: protocol, base_url, model, ...

    @property
    def ready(self) -> bool:
        return self.settings is not None


def override_service(override: AiOverrideSettings) -> dict[str, Any]:
    service = asdict(override)
    service.pop("enabled", None)
    return service


def resolve_ai(runtime: Any, project: RedcapProjectToken | None = None) -> ResolvedAi:
    project = project or current_project(runtime.settings)
    override = runtime.settings.ai_override
    if override.enabled and override.base_url and override.model and project is not None and project.app_admin:
        key = OVERRIDE_KEY_SECRET if bool(runtime.secrets_store.get(OVERRIDE_KEY_SECRET)) else None
        service = override_service(override)
        return ResolvedAi("override", ai_service_llm_settings(service, key_secret_name=key), service)
    service = project.ai_service if project is not None else None
    if service is not None:
        if not service.get("configured"):
            return ResolvedAi("none", None, dict(service))
        key = ai_key_secret_name(project.project_id) if service.get("has_key") else None
        return ResolvedAi("module", ai_service_llm_settings(service, key_secret_name=key), dict(service))
    app_llm = dict((runtime.app_config or {}).get("llm", {}) or {})
    if app_llm.get("model") and app_llm.get("base_url"):
        return ResolvedAi(
            "app",
            app_llm,
            {"protocol": app_llm.get("provider"), "base_url": app_llm.get("base_url"), "model": app_llm.get("model")},
        )
    return ResolvedAi("none", None, {})


def require_ai_settings(runtime: Any, project: RedcapProjectToken | None = None) -> dict[str, Any]:
    resolved = resolve_ai(runtime, project)
    if resolved.settings is None:
        raise ServiceError(NOT_CONFIGURED_TEXT, code="ai_not_configured")
    return dict(resolved.settings)


def server_text(base_url: Any) -> str:
    """Where the server is, for people: its host and port, without any path."""
    parts = urlsplit(str(base_url or ""))
    return parts.netloc or str(base_url or "")


def ai_error_text(exc: BaseException) -> str:
    """What went wrong talking to the AI service, without document text or keys."""
    if isinstance(exc, ProviderHTTPError):
        status = exc.status_code
        if status in {401, 403}:
            return "Sunucu erişim anahtarını kabul etmedi."
        if status == 404:
            return "Sunucu bu adreste ya da bu model adıyla bulunamadı. Adresi ve model adını kontrol edin."
        if status == 429:
            return "Sunucu şu anda çok yoğun; biraz sonra yeniden deneyin."
        if status is not None and status >= 500:
            return f"Sunucu bir hata verdi (HTTP {status})."
        if status is not None:
            return f"Sunucu isteği reddetti (HTTP {status})."
        if "timed out" in str(exc):
            return "Sunucu zamanında yanıt vermedi."
        return "Sunucuya ulaşılamadı. Adresi ve ağ bağlantısını kontrol edin."
    if isinstance(exc, ProviderResponseError):
        return "Sunucu yanıtı tamamlayamadı."
    if isinstance(exc, ValueError) and "Missing API key" in str(exc):
        return "Bu sunucu için erişim anahtarı kayıtlı değil."
    if isinstance(exc, (TimeoutError, OSError)):
        return "Sunucuya ulaşılamadı. Adresi ve ağ bağlantısını kontrol edin."
    return f"Sunucu yanıtı okunamadı ({type(exc).__name__})."


def override_problem(draft: dict[str, Any]) -> str | None:
    """Why an administrator's AI service cannot be saved, in words; None when it can."""
    url = str(draft.get("base_url") or "").strip()
    parts = urlsplit(url)
    if not url:
        return "Sunucu adresini yazın."
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment or " " in url:
        return "Sunucu adresi kullanıcı adı, parola veya sorgu içermeyen bir http:// ya da https:// adresi olmalı."
    if not str(draft.get("model") or "").strip():
        return "Model adını yazın."
    for name, label in (("max_tokens", "En uzun yanıt"), ("timeout_seconds", "Bekleme süresi"), ("context_window", "Bağlam penceresi")):
        value = draft.get(name)
        if value in (None, ""):
            continue
        if isinstance(value, bool) or not str(value).strip().isdigit() or int(str(value).strip()) < 1:
            return f"{label} 0'dan büyük bir tam sayı olmalı."
    temperature = draft.get("temperature")
    if temperature not in (None, ""):
        try:
            number = float(temperature)
        except (TypeError, ValueError):
            number = -1
        if not 0 <= number <= 2:
            return "Sıcaklık 0 ile 2 arasında bir sayı olmalı."
    options = draft.get("request_options")
    if isinstance(options, str) and options.strip():
        try:
            parsed = json.loads(options)
        except json.JSONDecodeError:
            parsed = None
        if not isinstance(parsed, dict):
            return 'İsteğe eklenecek alanlar bir JSON nesnesi olmalı, örneğin {"chat_template_kwargs": {"enable_thinking": false}}.'
    return None


def override_from_draft(draft: dict[str, Any], *, enabled: bool) -> AiOverrideSettings:
    options = draft.get("request_options")
    if isinstance(options, str):
        options = json.loads(options) if options.strip() else None
    return AiOverrideSettings.from_dict(
        {
            "enabled": enabled,
            "protocol": draft.get("protocol"),
            "base_url": str(draft.get("base_url") or "").strip().rstrip("/"),
            "model": str(draft.get("model") or "").strip(),
            "max_tokens": draft.get("max_tokens"),
            "timeout_seconds": draft.get("timeout_seconds"),
            "context_window": draft.get("context_window"),
            "temperature": draft.get("temperature"),
            "thinking": draft.get("thinking") or None,
            "structured_output": draft.get("structured_output", True),
            "request_options": options,
        }
    )


class AiService:
    def __init__(
        self,
        runtime: Any,
        *,
        projects: Any,
        provider_factory: Callable[[dict[str, Any]], Any] = create_provider,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.runtime = runtime
        self.projects = projects
        self.provider_factory = provider_factory
        self.clock = clock

    def resolve(self) -> ResolvedAi:
        return resolve_ai(self.runtime, self.projects.current())

    def status(self) -> dict[str, Any]:
        project = self.projects.current()
        resolved = resolve_ai(self.runtime, project)
        is_admin = bool(project is not None and project.app_admin)
        service = resolved.service
        status: dict[str, Any] = {
            "source": resolved.source,
            "ready": resolved.ready,
            "scope": service.get("source") if resolved.source in {"module", "none"} else None,
            "protocol": PROTOCOL_TEXT.get(str(service.get("protocol") or ""), "Uygulama ağ geçidi") if resolved.ready else None,
            "server": server_text(service.get("base_url")) if resolved.ready else None,
            "model": service.get("model") if resolved.ready else None,
            "message": None if resolved.ready else (NOT_CONFIGURED_TEXT if project is not None else "Önce bir REDCap projesi bağlayın."),
            "isAdmin": is_admin,
            "override": None,
        }
        if is_admin:
            override = self.runtime.settings.ai_override
            status["override"] = {
                "enabled": override.enabled,
                "protocol": override.protocol,
                "baseUrl": override.base_url or "",
                "model": override.model or "",
                "maxTokens": override.max_tokens,
                "timeoutSeconds": override.timeout_seconds,
                "contextWindow": override.context_window,
                "temperature": override.temperature,
                "thinking": override.thinking or "",
                "structuredOutput": override.structured_output,
                "requestOptions": json.dumps(override.request_options, ensure_ascii=False) if override.request_options else "",
                "hasKey": bool(self.runtime.secrets_store.get(OVERRIDE_KEY_SECRET)),
            }
        return status

    # ---------- an administrator's own service ----------

    def _require_admin(self) -> None:
        project = self.projects.current()
        if project is None or not project.app_admin:
            raise ServiceError("Bu ayarı yalnızca uygulama yöneticileri değiştirebilir.", code="admin_only")

    def save_override(self, draft: dict[str, Any]) -> dict[str, Any]:
        """Save (and switch on) the administrator's own AI service on this computer.

        ``draft["key"]``: a new access key; empty keeps the saved one; ``clear_key`` drops it.
        """
        self._require_admin()
        draft = dict(draft or {})
        problem = override_problem(draft)
        if problem:
            raise ServiceError(problem, code="ai_override_invalid")
        self.runtime.settings.ai_override = override_from_draft(draft, enabled=bool(draft.get("enabled", True)))
        key = str(draft.get("key") or "").strip()
        if key:
            self.runtime.secrets_store.set(OVERRIDE_KEY_SECRET, key)
        elif draft.get("clear_key"):
            self.runtime.secrets_store.delete(OVERRIDE_KEY_SECRET)
        self.runtime.settings_store.save(self.runtime.settings)
        return self.status()

    def set_override_enabled(self, enabled: bool) -> dict[str, Any]:
        self._require_admin()
        override = self.runtime.settings.ai_override
        if enabled and not (override.base_url and override.model):
            raise ServiceError("Önce sunucu adresini ve model adını kaydedin.", code="ai_override_invalid")
        override.enabled = bool(enabled)
        self.runtime.settings_store.save(self.runtime.settings)
        return self.status()

    # ---------- trying the service ----------

    def test(self, draft: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send a tiny request, with no patient data, and time the answer.

        With ``draft`` (administrators), the service in the form is tried before it is saved.
        """
        if draft is not None:
            self._require_admin()
            draft = dict(draft)
            problem = override_problem(draft)
            if problem:
                raise ServiceError(problem, code="ai_override_invalid")
            service = override_service(override_from_draft(draft, enabled=True))
            key = str(draft.get("key") or "").strip()
            saved_key = None if draft.get("clear_key") else self.runtime.secrets_store.get(OVERRIDE_KEY_SECRET)
            settings = ai_service_llm_settings(service, key_secret_name=None)
            if key or saved_key:
                settings.pop("auth", None)
                settings["api_key"] = key or saved_key
        else:
            resolved = self.resolve()
            if resolved.settings is None:
                raise ServiceError(NOT_CONFIGURED_TEXT, code="ai_not_configured")
            settings = dict(resolved.settings)
            service = resolved.service
        settings["timeout_seconds"] = min(int(settings.get("timeout_seconds") or TEST_TIMEOUT_SECONDS), TEST_TIMEOUT_SECONDS)
        started = self.clock()
        try:
            response = self.provider_factory(settings).generate(list(TEST_MESSAGES), TEST_SCHEMA, settings)
        except Exception as exc:  # noqa: BLE001 - every failure is told in words
            logging.info("AI service test failed: %s", type(exc).__name__)
            raise ServiceError(ai_error_text(exc), code="ai_test_failed") from exc
        latency_ms = int(round((self.clock() - started) * 1000))
        answered = False
        try:
            answered = json.loads(response.content or "").get("ok") is True
        except (AttributeError, ValueError):
            answered = False
        return {
            "latencyMs": latency_ms,
            "model": getattr(response, "model", None) or service.get("model"),
            "server": server_text(service.get("base_url")),
            "answered": answered,
        }
