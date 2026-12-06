from __future__ import annotations

from typing import Any

OPENAI_COMPATIBLE_PROVIDER_NAMES = {"openai", "openai_compatible", "openrouter"}
GATEWAY_PROVIDER_NAMES = {"llm_gateway", "managed_gateway"}
REMOTE_CHAT_PROVIDER_NAMES = OPENAI_COMPATIBLE_PROVIDER_NAMES | GATEWAY_PROVIDER_NAMES
DIRECT_SECRET_KEYS = {"api_key", "gateway_client_token"}
DEFAULT_OPENROUTER_MODEL = "deepseek/deepseek-v4-flash"


def is_ollama_base_url(base_url: str) -> bool:
    normalized = base_url.strip().rstrip("/")
    return normalized.endswith(":11434") or normalized in {"http://localhost", "http://127.0.0.1"}


def managed_llm_settings_from_config(app_config: dict[str, Any] | None) -> dict[str, Any] | None:
    config = app_config or {}
    llm = config.get("llm", {})
    if not isinstance(llm, dict):
        return None
    provider = normalize_provider_name(llm.get("provider"))
    if provider not in REMOTE_CHAT_PROVIDER_NAMES:
        return None
    base_url = str(llm.get("base_url") or "").strip()
    model = str(llm.get("model") or "").strip()
    if not base_url or not model:
        return None
    return sanitize_llm_settings(llm)


def sanitize_llm_settings(settings: dict[str, Any]) -> dict[str, Any]:
    return {
        str(key): value
        for key, value in dict(settings or {}).items()
        if str(key) not in DIRECT_SECRET_KEYS
    }


def normalize_provider_name(value: Any) -> str:
    return str(value or "").strip().lower()


def default_llm_settings(runtime: Any) -> dict[str, Any]:
    """The AI settings a newly connected project starts with."""
    managed_settings = managed_llm_settings_from_config(getattr(runtime, "app_config", None))
    if managed_settings is not None:
        return managed_settings
    inference = runtime.settings.inference
    provider = inference.selected_provider or runtime.inference_recommendation.mode
    if provider == "openai_compatible":
        return {
            "provider": "openai_compatible",
            "base_url": inference.openai_compatible_base_url or "",
            "model": inference.openai_compatible_model or DEFAULT_OPENROUTER_MODEL,
            "temperature": 0,
            "max_tokens": 8192,
            "timeout_seconds": int(inference.timeout_seconds),
            "api_key_secret_name": inference.api_key_secret_name,
            "use_json_schema": True,
        }
    base_url = inference.local_ollama_base_url
    if provider == "remote_ollama" and inference.remote_ollama_base_url:
        base_url = inference.remote_ollama_base_url
    return {
        "provider": "ollama",
        "base_url": base_url,
        "model": "qwen3.5:9b",
        "temperature": 0,
        "max_tokens": 8192,
        "timeout_seconds": 600,
        "stream": True,
        "think": False,
        "options": {"num_ctx": 32768},
    }
