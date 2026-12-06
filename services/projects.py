"""The connected REDCap projects and the user's data access group (DAG).

Shared by the classic Qt screens and the web interface. Network calls go through
``client_factory`` so tests can replace the REDCap client.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from redcap_client import RedcapClient, has_redcap_user_context_value, load_redcap_user_context_module_config
from release_profile import app_version
from services.errors import ServiceError
from settings_store import RedcapProjectToken

NO_DAG_ID = "__none__"


def apply_user_context_to_project_token(project: RedcapProjectToken, context: Any) -> None:
    if context is None:
        return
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
            redcap = self.settings.redcap
            redcap.api_url = project.api_url
            redcap.selected_project_id = project.project_id
            redcap.selected_project_name = project.project_name
            redcap.selected_project_token_secret_name = project.token_secret_name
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
                apply_user_context_to_project_token(item, context)
                self.runtime.settings_store.save(self.settings)
                return
