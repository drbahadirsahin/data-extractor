"""The connected REDCap projects and the user's data access group (DAG).

Shared by the classic Qt screens and the web interface. Network calls go through
``client_factory`` so tests can replace the REDCap client.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Callable

import workspace_flow
from redcap_client import RedcapClient, has_redcap_user_context_value, load_redcap_user_context_module_config
from release_profile import app_version
from services.errors import ServiceError
from services.redcap_errors import redcap_error_text
from settings_store import RedcapProjectToken, coerce_ai_rules, coerce_ai_service

NO_DAG_ID = "__none__"
TOKEN_PATTERN = re.compile(r"[0-9A-Fa-f]{32}")


def build_redcap_token_secret_name(project_id: str | None) -> str:
    suffix = str(project_id or "default").strip() or "default"
    return f"redcap_api_token_{suffix}"


def connection_error(exc: Exception, failed: str = "REDCap bağlantısı kurulamadı", code: str = "connect_failed") -> ServiceError:
    """A failed REDCap call, told in plain words."""
    raw = str(exc)
    low = raw.lower()
    if re.search(r"\bhttp (401|403)\b", low):
        return ServiceError(
            "REDCap bu API anahtarını kabul etmedi. Anahtarı eksiksiz kopyaladığınızdan ve bu sunucuya ait "
            "olduğundan emin olun; anahtar REDCap'te yenilendiyse yenisini kullanın.",
            code="token_refused",
        )
    if "tried these endpoints" in low:
        return ServiceError("Bu adreste REDCap API'si bulunamadı. Sunucu adresini kontrol edin.", code="not_redcap")
    if low.startswith("redcap api request failed:") or isinstance(exc, OSError):
        return ServiceError(
            "REDCap sunucusuna ulaşılamadı. İnternet bağlantınızı ve sunucu adresini kontrol edin.",
            code="unreachable",
        )
    return ServiceError(f"{failed}: {redcap_error_text(raw)}", code=code)


def ai_key_secret_name(project_id: str) -> str:
    """Where the access key of the project's AI service (set in the module) is kept."""
    return f"llm_ai_key_{project_id}"


def store_project_ai_service(project: RedcapProjectToken, ai: Any, secrets_store: Any) -> None:
    """Keep the module's AI service with the project; its access key goes to the secrets file."""
    service = coerce_ai_service(ai)
    project.ai_service = service
    if secrets_store is None:
        return
    secret_name = ai_key_secret_name(project.project_id)
    key = ""
    if isinstance(ai, dict) and service is not None and service.get("configured"):
        key = str(ai.get("access_key") or "").strip()
    if key:
        if secrets_store.get(secret_name) != key:
            secrets_store.set(secret_name, key)
    elif secrets_store.get(secret_name):
        secrets_store.delete(secret_name)


def apply_user_context_to_project_token(project: RedcapProjectToken, context: Any, secrets_store: Any = None) -> None:
    if context is None:
        return
    # Only the module's own answer says anything about AI; REDCap's API (used when the module
    # cannot be reached) does not, and must not undo what the module said before.
    ai = getattr(context, "ai", None)
    if ai is not None:
        store_project_ai_service(project, ai, secrets_store)
    ai_rules = getattr(context, "ai_rules", None)
    if ai_rules is not None:
        project.ai_rules = coerce_ai_rules(ai_rules)
    project.username = getattr(context, "username", None)
    project.data_access_group_id = getattr(context, "data_access_group_id", None)
    project.data_access_group = getattr(context, "data_access_group", None)
    project.data_access_group_unique_name = getattr(context, "data_access_group_unique_name", None)
    project.can_switch_data_access_group = getattr(context, "can_switch_data_access_group", None)
    project.api_import = getattr(context, "api_import", None)
    project.app_admin = getattr(context, "app_admin", None)
    project.available_data_access_groups = [
        redcap_dag_option_to_dict(option)
        for option in (getattr(context, "available_data_access_groups", None) or [])
    ]


def redcap_dag_option_to_dict(option: Any) -> dict[str, Any]:
    return {
        "data_access_group_id": getattr(option, "data_access_group_id", None),
        "data_access_group": getattr(option, "data_access_group", None),
        "data_access_group_unique_name": getattr(option, "data_access_group_unique_name", None),
        "active": bool(getattr(option, "active", False)),
        "switchable": bool(getattr(option, "switchable", False)),
        "no_assignment": bool(getattr(option, "no_assignment", False)),
    }


def normalize_dag_option(option: dict[str, Any], project: RedcapProjectToken | None) -> dict[str, Any]:
    normalized = {
        "data_access_group_id": option.get("data_access_group_id"),
        "data_access_group": option.get("data_access_group"),
        "data_access_group_unique_name": option.get("data_access_group_unique_name"),
        "active": bool(option.get("active")),
        "switchable": bool(option.get("switchable")),
        "no_assignment": bool(option.get("no_assignment")),
    }
    if project is not None and not normalized["active"]:
        normalized["active"] = any(
            [
                normalized["data_access_group_unique_name"]
                and normalized["data_access_group_unique_name"] == project.data_access_group_unique_name,
                normalized["data_access_group_id"] and normalized["data_access_group_id"] == project.data_access_group_id,
                normalized["no_assignment"] and not project.data_access_group_unique_name and not project.data_access_group_id,
            ]
        )
    return normalized


def upsert_project_token(tokens: list[RedcapProjectToken], project: RedcapProjectToken) -> None:
    for index, item in enumerate(tokens):
        if item.project_id == project.project_id:
            tokens[index] = project
            return
    tokens.append(project)


def current_project(settings: Any) -> RedcapProjectToken | None:
    redcap = getattr(settings, "redcap", None)
    selected_project_id = getattr(redcap, "selected_project_id", None)
    if not selected_project_id:
        return None
    for project in getattr(redcap, "saved_project_tokens", []) or []:
        if project.project_id == str(selected_project_id):
            return project
    return None


def dag_option_id(option: dict[str, Any]) -> str:
    if option.get("no_assignment"):
        return NO_DAG_ID
    return str(option.get("data_access_group_unique_name") or option.get("data_access_group_id") or option.get("data_access_group") or "")


def dag_option_name(option: dict[str, Any]) -> str:
    if option.get("no_assignment"):
        return "Grup atanmamış"
    return (
        str(option.get("data_access_group") or "").strip()
        or str(option.get("data_access_group_unique_name") or "").strip()
        or str(option.get("data_access_group_id") or "").strip()
        or "Grup yok"
    )


def project_dag_name(project: RedcapProjectToken) -> str:
    return str(project.data_access_group or project.data_access_group_unique_name or "").strip()


def dag_option_identifiers(option: dict[str, Any]) -> list[str]:
    """Every value under which records of this group may be stored locally."""
    values = [
        option.get("data_access_group_unique_name"),
        option.get("data_access_group_id"),
        option.get("data_access_group"),
    ]
    return [str(value) for value in values if value not in (None, "")]


def dag_options(project: RedcapProjectToken) -> list[dict[str, Any]]:
    return [
        normalize_dag_option(option, project)
        for option in (project.available_data_access_groups or [])
        if isinstance(option, dict)
    ]


class ProjectService:
    def __init__(self, runtime: Any, *, client_factory: Callable[..., Any] = RedcapClient) -> None:
        self.runtime = runtime
        self.client_factory = client_factory
        # The connection last checked in Settings, until it is saved: its token stays here
        # rather than going back and forth through the page.
        self._checked: dict[str, Any] | None = None

    @property
    def settings(self) -> Any:
        return self.runtime.settings

    def current(self) -> RedcapProjectToken | None:
        return current_project(self.settings)

    def require_current(self) -> RedcapProjectToken:
        project = self.current()
        if project is None:
            raise ServiceError("Önce bir REDCap projesi bağlayın.", code="no_project")
        return project

    def token(self, project: RedcapProjectToken) -> str:
        token = self.runtime.secrets_store.get(project.token_secret_name)
        if not token:
            raise ServiceError(
                "Bu projenin REDCap API anahtarı bulunamadı. Ayarlar'dan projeyi yeniden bağlayın.",
                code="no_token",
            )
        return token

    def should_show_intro(self) -> bool:
        """Whether to show the one-time note on the new interface.

        For people who used an earlier release on this computer, the first time they see the
        new interface; not for those who set the app up in it.
        """
        return (
            self.current() is not None
            and bool(self.settings.first_run_completed)
            and not self.settings.ui.web_intro_seen
        )

    def dismiss_intro(self) -> None:
        if not self.settings.ui.web_intro_seen:
            self.settings.ui.web_intro_seen = True
            self.runtime.settings_store.save(self.settings)

    def session_info(self) -> dict[str, Any]:
        project = self.current()
        app_config = self.runtime.app_config or {}
        redcap_config = app_config.get("redcap") if isinstance(app_config.get("redcap"), dict) else {}
        info: dict[str, Any] = {
            "connected": project is not None,
            "project": {"id": project.project_id, "name": project.project_name} if project else None,
            "projects": [
                {
                    "id": item.project_id,
                    "name": item.project_name,
                    "user": item.username,
                    "dagName": project_dag_name(item) or None,
                }
                for item in self.settings.redcap.saved_project_tokens
            ],
            "user": project.username if project else None,
            "dag": None,
            "dagName": None,
            "dags": [],
            "canSwitchDag": False,
            "isAdmin": False,
            "canBulkLink": False,
            "apiUrl": (project.api_url if project else None) or self.settings.redcap.api_url,
            "apiUrlLocked": bool(redcap_config.get("api_url")),
            "version": app_version(app_config),
            "language": self.settings.ui.language,
            "showIntro": self.should_show_intro(),
        }
        if project is not None:
            options = dag_options(project)
            active = next((option for option in options if option.get("active")), None)
            info["dag"] = dag_option_id(active) if active else (project.data_access_group_unique_name or None)
            info["dagName"] = dag_option_name(active) if active else (project_dag_name(project) or None)
            info["dags"] = [
                {
                    "id": dag_option_id(option),
                    "name": dag_option_name(option),
                    "active": bool(option.get("active")),
                    "switchable": bool(option.get("switchable")) or bool(option.get("active")),
                }
                for option in options
            ]
            info["canSwitchDag"] = self.can_switch_dag(project)
            info["isAdmin"] = self.is_app_admin(project)
            info["canBulkLink"] = info["isAdmin"] and project.api_import is not False
        return info

    def is_app_admin(self, project: RedcapProjectToken | None = None) -> bool:
        """Named in the module's App administrators setting, as the server last said.

        Only decides what the app shows; the server checks again on every administrator call.
        """
        project = project or self.current()
        return bool(project is not None and project.app_admin)

    def select_project(self, project_id: str) -> RedcapProjectToken:
        for project in self.settings.redcap.saved_project_tokens:
            if project.project_id != str(project_id):
                continue
            self._select(project)
            self.runtime.settings_store.save(self.settings)
            self.refresh_user_context(project)
            return project
        raise ServiceError("Bu proje kayıtlı projeler arasında yok.", code="unknown_project")

    def refresh_user_context(self, project: RedcapProjectToken | None = None) -> bool:
        """Best effort: update user name and DAG from the server; offline use keeps the saved values."""
        project = project or self.current()
        if project is None:
            return False
        token = self.runtime.secrets_store.get(project.token_secret_name)
        module_config = load_redcap_user_context_module_config(self.runtime.app_config)
        if not token or not module_config.can_request:
            return False
        try:
            client = self.client_factory(api_url=project.api_url, api_token=token)
            context = client.get_external_module_user_context(prefix=module_config.prefix, action=module_config.action)
        except Exception as exc:  # noqa: BLE001 - offline is normal here
            logging.info("Project user context refresh failed: %s", type(exc).__name__)
            return False
        if not has_redcap_user_context_value(context):
            return False
        self._store_user_context(project.project_id, context)
        return True

    # ---------- connecting projects ----------
    def configured_api_url(self) -> str | None:
        """The server address the institution set in app_config, if it set one."""
        app_config = self.runtime.app_config or {}
        redcap_config = app_config.get("redcap") if isinstance(app_config.get("redcap"), dict) else {}
        return str(redcap_config.get("api_url") or "").strip() or None

    def check_connection(self, token: str, api_url: str | None = None) -> dict[str, Any]:
        """Ask REDCap which project and user a token belongs to; nothing is saved yet."""
        self._checked = None
        token = str(token or "").strip()
        url = self.configured_api_url() or str(api_url or "").strip() or str(self.settings.redcap.api_url or "").strip()
        if not url:
            raise ServiceError("REDCap sunucu adresini yazın.", code="no_api_url")
        if not re.match(r"https?://", url, re.I):
            raise ServiceError("Sunucu adresi https:// ile başlamalı.", code="bad_api_url")
        if not TOKEN_PATTERN.fullmatch(token):
            raise ServiceError(
                "Bu bir REDCap API anahtarına benzemiyor: anahtar 32 harf ve rakamdan oluşur. "
                "REDCap'te projenin API sayfasından olduğu gibi kopyalayın.",
                code="bad_token",
            )
        client = self.client_factory(api_url=url, api_token=token)
        try:
            project = client.get_project()
        except Exception as exc:  # noqa: BLE001 - every failure is told to the user
            logging.info("Token check failed: %s", type(exc).__name__)
            raise connection_error(exc) from exc
        if project is None:
            raise ServiceError("Bu anahtarla erişilebilen bir REDCap projesi bulunamadı.", code="no_project_for_token")
        context = self._fetch_user_context(client)
        self._checked = {"api_url": url, "token": token, "project": project, "context": context}
        known = any(item.project_id == str(project.project_id) for item in self.settings.redcap.saved_project_tokens)
        return {
            "projectId": str(project.project_id),
            "projectName": project.project_title,
            "user": getattr(context, "username", None),
            "dagName": getattr(context, "data_access_group", None) or getattr(context, "data_access_group_unique_name", None),
            "apiImport": getattr(context, "api_import", None),
            "apiExport": getattr(context, "api_export", None),
            "known": known,
        }

    def _fetch_user_context(self, client: Any) -> Any:
        """Who the token's user is: from the TC Identity Guard module when it is on, else REDCap's own API."""
        module_config = load_redcap_user_context_module_config(self.runtime.app_config)
        if module_config.can_request:
            try:
                context = client.get_external_module_user_context(prefix=module_config.prefix, action=module_config.action)
                if has_redcap_user_context_value(context):
                    return context
            except Exception as exc:  # noqa: BLE001
                logging.info("External module user context request failed: %s", type(exc).__name__)
        try:
            context = client.get_user_context()
        except Exception:  # noqa: BLE001
            return None
        return context if has_redcap_user_context_value(context) else None

    def save_checked_connection(self) -> dict[str, Any]:
        """Keep the connection last checked and make it the active project.

        Also prepares the project's form definitions on this computer. The connection is
        kept even when that fails; the answer then carries a warning.
        """
        checked = self._checked
        if checked is None:
            raise ServiceError("Önce bağlantıyı kontrol edin.", code="not_checked")
        project = checked["project"]
        project_id = str(project.project_id)
        secret_name = build_redcap_token_secret_name(project_id)
        self.runtime.secrets_store.set(secret_name, checked["token"])
        redcap = self.settings.redcap
        replaced = any(item.project_id == project_id for item in redcap.saved_project_tokens)
        token = RedcapProjectToken(
            api_url=checked["api_url"],
            project_id=project_id,
            project_name=project.project_title,
            token_secret_name=secret_name,
        )
        apply_user_context_to_project_token(token, checked["context"], self.runtime.secrets_store)
        upsert_project_token(redcap.saved_project_tokens, token)
        self._select(token)
        if not self.settings.first_run_completed:
            # Set up in the new interface from the start: nothing to introduce.
            self.settings.ui.web_intro_seen = True
        self.settings.first_run_completed = True
        self.runtime.settings_store.save(self.settings)
        self._checked = None

        warning = None
        try:
            config_path = workspace_flow.ensure_project_config(
                app_home=self.runtime.app_home,
                project_id=project_id,
                project_name=project.project_title,
                api_url=checked["api_url"],
                api_token=checked["token"],
                project_defaults=(self.runtime.app_config or {}).get("project_defaults", {}),
            )
        except Exception as exc:  # noqa: BLE001
            logging.error("Project config could not be prepared: %s", type(exc).__name__)
            warning = (
                "Proje kaydedildi, ancak form tanımları indirilemedi. Bağlantı düzelince Ayarlar'dan "
                f"“Form tanımlarını yenile”yi kullanın. ({redcap_error_text(exc)})"
            )
        else:
            self.settings.preferred_project_config_path = str(config_path)
            self.runtime.settings_store.save(self.settings)
        return {"projectId": project_id, "projectName": project.project_title, "replaced": replaced, "warning": warning}

    def remove_project(self, project_id: str) -> RedcapProjectToken | None:
        """Forget a project and its token on this computer. Returns the project active afterwards.

        The local copies of its records stay, so connecting it again carries on where it was.
        """
        redcap = self.settings.redcap
        project = next((item for item in redcap.saved_project_tokens if item.project_id == str(project_id)), None)
        if project is None:
            raise ServiceError("Bu proje kayıtlı projeler arasında yok.", code="unknown_project")
        redcap.saved_project_tokens = [item for item in redcap.saved_project_tokens if item is not project]
        self.runtime.secrets_store.delete(project.token_secret_name)
        self.runtime.secrets_store.delete(ai_key_secret_name(project.project_id))
        if redcap.selected_project_id == project.project_id:
            replacement = redcap.saved_project_tokens[0] if redcap.saved_project_tokens else None
            if replacement is not None:
                self._select(replacement)
            else:
                redcap.api_url = self.configured_api_url()
                redcap.selected_project_id = None
                redcap.selected_project_name = None
                redcap.selected_project_token_secret_name = None
            self.settings.preferred_project_config_path = None
        self.runtime.settings_store.save(self.settings)
        return self.current()

    def _select(self, project: RedcapProjectToken) -> None:
        redcap = self.settings.redcap
        redcap.api_url = project.api_url
        redcap.selected_project_id = project.project_id
        redcap.selected_project_name = project.project_name
        redcap.selected_project_token_secret_name = project.token_secret_name

    def refresh_metadata(self) -> dict[str, Any]:
        """Download the active project's form definitions again, after a change in REDCap."""
        project = self.require_current()
        token = self.token(project)
        managed_dir = (Path(self.runtime.app_home).expanduser().resolve() / "projects").resolve()
        try:
            config_path = workspace_flow.ensure_project_config(
                app_home=self.runtime.app_home,
                project_id=project.project_id,
                project_name=project.project_name,
                api_url=project.api_url,
                api_token=token,
                project_defaults=(self.runtime.app_config or {}).get("project_defaults", {}),
            )
            if managed_dir not in Path(config_path).resolve().parents:
                raise ServiceError(
                    f"Bu projenin dosyası uygulama klasörünün dışında ({config_path}); form tanımları orada elle güncellenir.",
                    code="config_not_managed",
                )
            counts = workspace_flow.refresh_project_metadata(
                config_path,
                api_url=project.api_url,
                api_token=token,
                module_repeating_setup=lambda: self._module_repeating_setup(project, token),
            )
        except ServiceError:
            raise
        except Exception as exc:  # noqa: BLE001
            logging.error("Form definitions refresh failed: %s", type(exc).__name__)
            raise connection_error(exc, "Form tanımları yenilenemedi", "metadata_refresh_failed") from exc
        self.settings.preferred_project_config_path = str(config_path)
        self.runtime.settings_store.save(self.settings)
        return counts

    def _module_repeating_setup(self, project: RedcapProjectToken, token: str) -> dict[str, Any] | None:
        """Repeating forms and events as the REDCap module gives them; ``None`` without the module."""
        module_config = load_redcap_user_context_module_config(self.runtime.app_config)
        if not module_config.can_request:
            return None
        client = self.client_factory(api_url=project.api_url, api_token=token)
        context = client.get_external_module_user_context(prefix=module_config.prefix, action=module_config.action)
        return getattr(context, "repeating_setup", None)

    def can_switch_dag(self, project: RedcapProjectToken | None = None) -> bool:
        """Whether the server lets this user move between their groups."""
        project = project or self.current()
        if project is None or not project.can_switch_data_access_group or len(dag_options(project)) < 2:
            return False
        return load_redcap_user_context_module_config(self.runtime.app_config).can_set_dag

    def active_dag_id(self, project: RedcapProjectToken | None = None) -> str | None:
        project = project or self.current()
        if project is None:
            return None
        active = next((option for option in dag_options(project) if option.get("active")), None)
        return dag_option_id(active) if active else None

    def switch_dag(self, dag_id: str) -> RedcapProjectToken:
        project = self.require_current()
        option = next((item for item in dag_options(project) if dag_option_id(item) == str(dag_id)), None)
        if option is None:
            raise ServiceError("Bu grup bu proje için tanımlı değil.", code="unknown_dag")
        if option.get("active"):
            return project
        if not option.get("switchable"):
            raise ServiceError("Bu gruba geçme yetkiniz yok.", code="dag_not_switchable")
        module_config = load_redcap_user_context_module_config(self.runtime.app_config)
        if not module_config.can_set_dag:
            raise ServiceError("Grup değiştirme bu sunucuda etkin değil.", code="dag_switch_disabled")
        client = self.client_factory(api_url=project.api_url, api_token=self.token(project))
        try:
            context = client.set_external_module_user_dag(
                prefix=module_config.prefix,
                action=module_config.set_dag_action,
                data_access_group_unique_name=option.get("data_access_group_unique_name"),
                dag_group_id="0" if option.get("no_assignment") else option.get("data_access_group_id"),
                data_access_group=option.get("data_access_group"),
            )
        except Exception as exc:  # noqa: BLE001
            raise ServiceError(f"Grup değiştirilemedi: {exc}", code="dag_switch_failed") from exc
        self._store_user_context(project.project_id, context)
        return self.require_current()

    def _store_user_context(self, project_id: str, context: Any) -> None:
        for item in self.settings.redcap.saved_project_tokens:
            if item.project_id == str(project_id):
                apply_user_context_to_project_token(item, context, self.runtime.secrets_store)
                self.runtime.settings_store.save(self.settings)
                return
