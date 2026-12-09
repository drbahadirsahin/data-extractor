from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

CURRENT_SETTINGS_VERSION = 1
APP_HOME_ENV_VAR = "LLM_EXTRACTOR_HOME"
PORTABLE_MARKER = ".llm_extractor_portable"
PORTABLE_DIRNAME = ".llm_extractor_data"


@dataclass
class InferenceSettings:
    mode: str = "auto"
    selected_provider: str | None = None
    local_ollama_base_url: str = "http://127.0.0.1:11434"
    remote_ollama_base_url: str | None = None
    openai_compatible_base_url: str | None = None
    openai_compatible_model: str | None = None
    timeout_seconds: int = 600
    api_key_secret_name: str = "llm_api_key"

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "InferenceSettings":
        payload = payload or {}
        return cls(
            mode=str(payload.get("mode", "auto")),
            selected_provider=coerce_optional_str(payload.get("selected_provider")),
            local_ollama_base_url=str(payload.get("local_ollama_base_url", "http://127.0.0.1:11434")),
            remote_ollama_base_url=coerce_optional_str(payload.get("remote_ollama_base_url")),
            openai_compatible_base_url=coerce_optional_str(payload.get("openai_compatible_base_url")),
            openai_compatible_model=coerce_optional_str(payload.get("openai_compatible_model")),
            timeout_seconds=int(payload.get("timeout_seconds", 600)),
            api_key_secret_name=str(payload.get("api_key_secret_name", "llm_api_key")),
        )


@dataclass
class RedcapProjectToken:
    api_url: str
    project_id: str
    project_name: str
    token_secret_name: str
    username: str | None = None
    data_access_group_id: str | None = None
    data_access_group: str | None = None
    data_access_group_unique_name: str | None = None
    can_switch_data_access_group: bool | None = None
    available_data_access_groups: list[dict[str, Any]] = field(default_factory=list)
    api_import: bool | None = None
    app_admin: bool | None = None  # named in the module's App administrators setting
    # The AI service the module set for the project, without its access key (that is in the
    # secrets file); None when the module has not said (an older module, or no module).
    ai_service: dict[str, Any] | None = None
    # Central AI instructions the module sets (``coerce_ai_rules``); None when it has not said.
    ai_rules: dict[str, Any] | None = None

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "RedcapProjectToken | None":
        payload = payload or {}
        api_url = coerce_optional_str(payload.get("api_url"))
        project_id = coerce_optional_str(payload.get("project_id"))
        project_name = coerce_optional_str(payload.get("project_name"))
        token_secret_name = coerce_optional_str(payload.get("token_secret_name"))
        if not api_url or not project_id or not project_name or not token_secret_name:
            return None
        return cls(
            api_url=api_url,
            project_id=project_id,
            project_name=project_name,
            token_secret_name=token_secret_name,
            username=coerce_optional_str(payload.get("username")),
            data_access_group_id=coerce_optional_str(payload.get("data_access_group_id")),
            data_access_group=coerce_optional_str(payload.get("data_access_group")),
            data_access_group_unique_name=coerce_optional_str(payload.get("data_access_group_unique_name")),
            can_switch_data_access_group=coerce_optional_bool(payload.get("can_switch_data_access_group")),
            available_data_access_groups=coerce_dag_options(payload.get("available_data_access_groups")),
            api_import=coerce_optional_bool(payload.get("api_import")),
            app_admin=coerce_optional_bool(payload.get("app_admin")),
            ai_service=coerce_ai_service(payload.get("ai_service")),
            ai_rules=coerce_ai_rules(payload.get("ai_rules")),
        )


@dataclass
class AiOverrideSettings:
    """An app administrator's own AI service on this computer, to try a model or a server.

    Same fields as the module's AI service; its access key is in the secrets file.
    """

    enabled: bool = False
    protocol: str = "openai_compatible"
    base_url: str | None = None
    model: str | None = None
    max_tokens: int | None = None
    timeout_seconds: int | None = None
    context_window: int | None = None
    temperature: float | None = None
    thinking: str | None = None
    structured_output: bool = True
    request_options: dict[str, Any] | None = None

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "AiOverrideSettings":
        payload = payload if isinstance(payload, dict) else {}
        request_options = payload.get("request_options")
        return cls(
            enabled=bool(payload.get("enabled", False)),
            protocol="ollama" if payload.get("protocol") == "ollama" else "openai_compatible",
            base_url=coerce_optional_str(payload.get("base_url")),
            model=coerce_optional_str(payload.get("model")),
            max_tokens=coerce_optional_positive_int(payload.get("max_tokens")),
            timeout_seconds=coerce_optional_positive_int(payload.get("timeout_seconds")),
            context_window=coerce_optional_positive_int(payload.get("context_window")),
            temperature=coerce_optional_float(payload.get("temperature")),
            thinking=payload.get("thinking") if payload.get("thinking") in {"on", "off"} else None,
            structured_output=bool(payload.get("structured_output", True)),
            request_options=dict(request_options) if isinstance(request_options, dict) else None,
        )


@dataclass
class RedcapSettings:
    api_url: str | None = None
    api_token_secret_name: str = "redcap_api_token"
    selected_project_id: str | None = None
    selected_project_name: str | None = None
    selected_project_token_secret_name: str | None = None
    saved_project_tokens: list[RedcapProjectToken] = field(default_factory=list)

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "RedcapSettings":
        payload = payload or {}
        saved_project_tokens: list[RedcapProjectToken] = []
        for item in payload.get("saved_project_tokens", []):
            parsed = RedcapProjectToken.from_dict(item)
            if parsed is not None:
                saved_project_tokens.append(parsed)
        return cls(
            api_url=coerce_optional_str(payload.get("api_url")),
            api_token_secret_name=str(payload.get("api_token_secret_name", "redcap_api_token")),
            selected_project_id=coerce_optional_str(payload.get("selected_project_id")),
            selected_project_name=coerce_optional_str(payload.get("selected_project_name")),
            selected_project_token_secret_name=coerce_optional_str(payload.get("selected_project_token_secret_name")),
            saved_project_tokens=saved_project_tokens,
        )


@dataclass
class UISettings:
    language: str = "tr"
    last_open_directory: str | None = None
    window_width: int = 1180
    window_height: int = 760
    # The one-time note on the new interface was shown (or this computer started out on it).
    web_intro_seen: bool = False

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "UISettings":
        payload = payload or {}
        return cls(
            language=str(payload.get("language", "tr")),
            last_open_directory=coerce_optional_str(payload.get("last_open_directory")),
            window_width=int(payload.get("window_width", 1180)),
            window_height=int(payload.get("window_height", 760)),
            web_intro_seen=payload.get("web_intro_seen") is True,
        )


@dataclass
class AppSettings:
    version: int = CURRENT_SETTINGS_VERSION
    first_run_completed: bool = False
    portable_mode: bool = False
    workspace_root: str | None = None
    preferred_project_config_path: str | None = None
    last_system_recommendation: str | None = None
    inference: InferenceSettings = field(default_factory=InferenceSettings)
    redcap: RedcapSettings = field(default_factory=RedcapSettings)
    ui: UISettings = field(default_factory=UISettings)
    ai_override: AiOverrideSettings = field(default_factory=AiOverrideSettings)

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> "AppSettings":
        payload = payload or {}
        return cls(
            version=int(payload.get("version", CURRENT_SETTINGS_VERSION)),
            first_run_completed=bool(payload.get("first_run_completed", False)),
            portable_mode=bool(payload.get("portable_mode", False)),
            workspace_root=coerce_optional_str(payload.get("workspace_root")),
            preferred_project_config_path=coerce_optional_str(payload.get("preferred_project_config_path")),
            last_system_recommendation=coerce_optional_str(payload.get("last_system_recommendation")),
            inference=InferenceSettings.from_dict(payload.get("inference")),
            redcap=RedcapSettings.from_dict(payload.get("redcap")),
            ui=UISettings.from_dict(payload.get("ui")),
            ai_override=AiOverrideSettings.from_dict(payload.get("ai_override")),
        )

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["version"] = CURRENT_SETTINGS_VERSION
        return payload


class SettingsStore:
    def __init__(self, app_home: str | Path | None = None) -> None:
        self.app_home = ensure_app_home(app_home)
        self.settings_path = self.app_home / "settings.json"

    def load(self) -> AppSettings:
        if not self.settings_path.exists():
            return AppSettings(portable_mode=is_portable_mode(self.app_home))
        payload = json.loads(self.settings_path.read_text(encoding="utf-8"))
        settings = AppSettings.from_dict(payload)
        settings.portable_mode = settings.portable_mode or is_portable_mode(self.app_home)
        return settings

    def save(self, settings: AppSettings) -> AppSettings:
        settings.version = CURRENT_SETTINGS_VERSION
        settings.portable_mode = settings.portable_mode or is_portable_mode(self.app_home)
        self.settings_path.write_text(
            json.dumps(settings.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        ensure_private_file_permissions(self.settings_path)
        return settings

    def load_or_create(self) -> AppSettings:
        settings = self.load()
        if not self.settings_path.exists():
            self.save(settings)
        return settings


def resolve_app_home(app_home: str | Path | None = None) -> Path:
    if app_home is not None:
        return Path(app_home).expanduser().resolve()
    env_home = os.getenv(APP_HOME_ENV_VAR)
    if env_home:
        return Path(env_home).expanduser().resolve()
    portable_root = find_portable_root()
    if portable_root is not None:
        return (portable_root / PORTABLE_DIRNAME).resolve()
    if is_frozen_app():
        return fallback_app_home()
    return (Path.cwd().resolve() / PORTABLE_DIRNAME).resolve()


def ensure_app_home(app_home: str | Path | None = None) -> Path:
    resolved = resolve_app_home(app_home)
    try:
        resolved.mkdir(parents=True, exist_ok=True)
        return resolved
    except PermissionError:
        if app_home is not None or os.getenv(APP_HOME_ENV_VAR):
            raise
        fallback = fallback_app_home()
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def find_portable_root() -> Path | None:
    candidates = portable_root_candidates()
    for candidate in candidates:
        if (candidate / PORTABLE_MARKER).exists():
            return candidate
    return None


def fallback_app_home() -> Path:
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "Application Support" / "LLMExtractor").resolve()
    if os.name == "nt":
        appdata = os.getenv("APPDATA")
        if appdata:
            return (Path(appdata) / "LLMExtractor").resolve()
    return (Path.home() / ".llm_extractor_data").resolve()


def portable_root_candidates() -> list[Path]:
    candidates: list[Path] = []
    if is_frozen_app():
        candidates.extend(frozen_app_roots())
    candidates.append(Path.cwd().resolve())
    deduped: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(candidate)
    return deduped


def is_frozen_app() -> bool:
    return bool(getattr(sys, "frozen", False))


def frozen_app_roots() -> list[Path]:
    executable = Path(sys.executable).resolve()
    if sys.platform == "darwin":
        for parent in executable.parents:
            if parent.suffix == ".app":
                return [parent.parent.resolve(), parent.resolve()]
    return [executable.parent.resolve()]


def is_portable_mode(app_home: str | Path) -> bool:
    app_home_path = Path(app_home).resolve()
    portable_root = find_portable_root()
    if portable_root is None:
        return False
    return app_home_path == (portable_root / PORTABLE_DIRNAME).resolve()


def ensure_private_file_permissions(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        path.chmod(0o600)
    except PermissionError:
        pass


def coerce_optional_str(value: Any) -> str | None:
    if value in {None, ""}:
        return None
    return str(value)


def coerce_optional_bool(value: Any) -> bool | None:
    if value in {None, ""}:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y"}:
        return True
    if text in {"0", "false", "no", "n"}:
        return False
    return None


def coerce_dag_options(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    options: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        options.append(
            {
                "data_access_group_id": coerce_optional_str(item.get("data_access_group_id")),
                "data_access_group": coerce_optional_str(item.get("data_access_group")),
                "data_access_group_unique_name": coerce_optional_str(item.get("data_access_group_unique_name")),
                "active": coerce_optional_bool(item.get("active")) is True,
                "switchable": coerce_optional_bool(item.get("switchable")) is True,
                "no_assignment": coerce_optional_bool(item.get("no_assignment")) is True,
            }
        )
    return options


def coerce_optional_positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = int(str(value).strip())
    except ValueError:
        return None
    return number if number > 0 else None


def coerce_optional_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def coerce_ai_service(value: Any) -> dict[str, Any] | None:
    """The module's AI service as kept with a project: known fields only, never the access key."""
    if not isinstance(value, dict):
        return None
    configured = coerce_optional_bool(value.get("configured")) is True
    service: dict[str, Any] = {
        "configured": configured,
        "source": "project" if value.get("source") == "project" else "system",
    }
    if not configured:
        return service
    request_options = value.get("request_options")
    service.update(
        {
            "protocol": "ollama" if value.get("protocol") == "ollama" else "openai_compatible",
            "base_url": coerce_optional_str(value.get("base_url")),
            "model": coerce_optional_str(value.get("model")),
            "structured_output": coerce_optional_bool(value.get("structured_output")) is not False,
            "temperature": coerce_optional_float(value.get("temperature")),
            "max_tokens": coerce_optional_positive_int(value.get("max_tokens")),
            "timeout_seconds": coerce_optional_positive_int(value.get("timeout_seconds")),
            "context_window": coerce_optional_positive_int(value.get("context_window")),
            "thinking": value.get("thinking") if value.get("thinking") in {"on", "off"} else None,
            "request_options": dict(request_options) if isinstance(request_options, dict) else None,
            "has_key": bool(value.get("has_key") or value.get("access_key")),
        }
    )
    if not service["base_url"] or not service["model"]:
        return {"configured": False, "source": service["source"]}
    return service


AI_RULE_SELECTIONS = ("latest", "earliest", "highest", "lowest", "all", "manual_review")
AI_RULE_CARDINALITIES = ("single", "multiple", "repeat_entity")
AI_RULE_MAX_TEXT = 4000


def coerce_bounded_int(value: Any, low: int, high: int) -> int | None:
    number = coerce_optional_positive_int(value)
    return number if number is not None and low <= number <= high else None


def coerce_ai_rule(value: Any, *, field: bool) -> dict[str, Any]:
    """One central rule for a form or a field, in the project file's words; unknown parts dropped."""
    if not isinstance(value, dict):
        return {}
    rule: dict[str, Any] = {}
    prompt = str(value.get("prompt_append") or "").strip()
    if prompt and len(prompt) <= AI_RULE_MAX_TEXT:
        rule["prompt_append"] = prompt
    if value.get("selection_rule") in AI_RULE_SELECTIONS:
        rule["selection_rule"] = value["selection_rule"]
    if value.get("cardinality") in AI_RULE_CARDINALITIES:
        rule["cardinality"] = value["cardinality"]
    if field:
        max_candidates = coerce_bounded_int(value.get("max_candidates"), 1, 50)
        if max_candidates is not None:
            rule["max_candidates"] = max_candidates
        limit = coerce_bounded_int(value.get("limit_output_length"), 1, 5000)
        if limit is not None:
            rule["limit_output_length"] = limit
        if coerce_optional_bool(value.get("exclude")) is True:
            rule["exclude"] = True
    return rule


def coerce_ai_rules(value: Any) -> dict[str, Any] | None:
    """The module's central AI instructions: general lines, and rules by form and by field.

    None when the module has not said (an older module); an empty set when it has none.
    """
    if not isinstance(value, dict):
        return None
    instructions = []
    for text in value.get("instructions") or []:
        text = str(text or "").strip() if isinstance(text, (str, int, float)) else ""
        if text and len(text) <= AI_RULE_MAX_TEXT:
            instructions.append(text)
    rules: dict[str, Any] = {"instructions": instructions, "forms": {}, "fields": {}}
    for kind in ("forms", "fields"):
        entries = value.get(kind)
        if not isinstance(entries, dict):
            continue  # PHP sends an empty object as [] in some versions
        for name, rule in entries.items():
            name = str(name or "").strip()
            rule = coerce_ai_rule(rule, field=kind == "fields")
            if name and rule:
                rules[kind][name] = rule
    return rules
