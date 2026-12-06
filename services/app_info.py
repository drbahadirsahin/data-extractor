"""The app itself: its version, where it keeps its data, and updates."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from release_profile import app_version, update_settings
from services.errors import ServiceError
from updater import check_for_update, is_frozen_app


def updates_here(app_config: dict[str, Any] | None) -> bool:
    """Whether this copy can update itself: an installed build with an update source."""
    return bool(update_settings(app_config).get("enabled")) and is_frozen_app()


def log_file(runtime: Any) -> Path:
    for handler in logging.getLogger().handlers:
        if isinstance(handler, logging.FileHandler):
            return Path(handler.baseFilename)
    return Path(runtime.app_home) / "llm_extractor.log"


def app_info(runtime: Any) -> dict[str, Any]:
    return {
        "version": app_version(runtime.app_config),
        "dataDir": str(Path(runtime.app_home).expanduser()),
        "logFile": str(log_file(runtime)),
        "updates": updates_here(runtime.app_config),
        "installed": is_frozen_app(),
    }


def check_updates(app_config: dict[str, Any] | None) -> dict[str, Any]:
    if not updates_here(app_config):
        raise ServiceError("Bu kopya kendini güncellemiyor.", code="updates_off")
    try:
        update = check_for_update(app_config or {})
    except Exception as exc:  # noqa: BLE001
        logging.info("Manual update check failed: %s", type(exc).__name__)
        raise ServiceError(
            "Güncelleme sunucusuna ulaşılamadı. İnternet bağlantınızı kontrol edip yeniden deneyin.",
            code="update_check_failed",
        ) from exc
    return {
        "current": app_version(app_config),
        "newer": bool(update),
        "version": str(update.get("version") or "") if update else None,
        "notes": str(update.get("notes") or "") if update else "",
    }
