"""The only channel between the web page and Python.

The page calls ``bridge.call(id, method, argsJson)``; the answer comes back on the
``reply`` signal with the same id. Calls never run on the UI thread unless they must
(native dialogs), so a slow REDCap server or model never freezes the window:

* ``serial`` (default): one worker thread, in call order. Reads and saves.
* ``job``: long-running work (sync, AI fill) on its own threads. The method receives
  ``progress(...)`` to report progress and ``cancelled()`` to check for a stop request.
* ``main``: runs on the UI thread. Only for native dialogs.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, Signal, Slot

from services.errors import ServiceError


# An error whose message is written for the user and shown as is. Services raise
# the same class, so their messages reach the page unchanged and are not logged.
ApiError = ServiceError


def expose(name: str | None = None, *, kind: str = "serial") -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Mark a method of the API object as callable from the page."""
    if kind not in {"serial", "job", "main"}:
        raise ValueError(f"unknown call kind: {kind}")

    def mark(fn: Callable[..., Any]) -> Callable[..., Any]:
        fn.__bridge_name__ = name or fn.__name__
        fn.__bridge_kind__ = kind
        return fn

    return mark


def exposed_methods(api: Any) -> dict[str, tuple[Callable[..., Any], str]]:
    methods: dict[str, tuple[Callable[..., Any], str]] = {}
    for attr in dir(type(api)):
        fn = getattr(type(api), attr, None)
        name = getattr(fn, "__bridge_name__", None)
        if name:
            methods[name] = (getattr(api, attr), fn.__bridge_kind__)
    return methods


def to_jsonable(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (set, frozenset, tuple)):
        return list(value)
    raise TypeError(f"Not JSON serialisable: {type(value).__name__}")


def encode(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, default=to_jsonable)


class Bridge(QObject):
    reply = Signal(str, str)
    event = Signal(str, str)
    # Emitted on the page's first call: its scripts run and the channel works.
    connected = Signal()
    # Worker threads emit these; queued connections hand them to the UI thread.
    _reply_from_worker = Signal(str, str)
    _event_from_worker = Signal(str, str)

    def __init__(self, api: Any, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.api = api
        self.methods = exposed_methods(api)
        self._serial = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bridge-call")
        self._jobs = ThreadPoolExecutor(max_workers=3, thread_name_prefix="bridge-job")
        self._cancelled: set[str] = set()
        self._lock = threading.Lock()
        self._page_connected = False
        self._reply_from_worker.connect(self.reply, Qt.ConnectionType.QueuedConnection)
        self._event_from_worker.connect(self.event, Qt.ConnectionType.QueuedConnection)
        if hasattr(api, "attach_events"):
            api.attach_events(self.push_event)

    def push_event(self, name: str, payload: Any = None) -> None:
        """Send an unsolicited event to the page (from any thread)."""
        self._event_from_worker.emit(name, encode(payload))

    @Slot(str, str, str)
    def call(self, request_id: str, method: str, args_json: str) -> None:
        if not self._page_connected:
            self._page_connected = True
            self.connected.emit()
        entry = self.methods.get(method)
        if entry is None:
            self._send(request_id, error=ApiError(f"Bilinmeyen işlem: {method}", code="unknown_method"), method=method)
            return
        fn, kind = entry
        try:
            args = json.loads(args_json or "[]")
            if not isinstance(args, list):
                raise ValueError("arguments must be a list")
        except ValueError as exc:
            self._send(request_id, error=ApiError(f"Geçersiz istek: {exc}", code="bad_request"), method=method)
            return

        if kind == "main":
            self._run(request_id, method, fn, args, {})
            return
        if kind == "job":
            kwargs = {
                "progress": lambda *values: self.push_event("progress", {"id": request_id, "values": list(values)}),
                "cancelled": lambda: self._is_cancelled(request_id),
            }
            self._jobs.submit(self._run, request_id, method, fn, args, kwargs)
            return
        self._serial.submit(self._run, request_id, method, fn, args, {})

    @Slot(str)
    def cancel(self, request_id: str) -> None:
        with self._lock:
            self._cancelled.add(request_id)

    def _is_cancelled(self, request_id: str) -> bool:
        with self._lock:
            return request_id in self._cancelled

    def _run(self, request_id: str, method: str, fn: Callable[..., Any], args: list[Any], kwargs: dict[str, Any]) -> None:
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - every failure must reach the page
            self._send(request_id, error=exc, method=method)
        else:
            self._send(request_id, result=result, method=method)
        finally:
            with self._lock:
                self._cancelled.discard(request_id)

    def _send(self, request_id: str, *, result: Any = None, error: Exception | None = None, method: str = "") -> None:
        if error is None:
            try:
                payload = encode({"ok": True, "result": result})
            except TypeError as exc:
                error = exc
        if error is not None:
            if not isinstance(error, ApiError):
                # Exception messages can quote record values or document text. Keep them
                # out of the log; the user still sees the message on screen.
                logging.error(
                    "Bridge call failed: method=%s error=%s\n%s",
                    method,
                    type(error).__name__,
                    "".join(traceback.format_tb(error.__traceback__)),
                )
            payload = encode({"ok": False, "error": {"message": str(error) or type(error).__name__, "code": getattr(error, "code", None)}})
        if threading.current_thread() is threading.main_thread():
            self.reply.emit(request_id, payload)
        else:
            self._reply_from_worker.emit(request_id, payload)

    def shutdown(self) -> None:
        self._serial.shutdown(wait=False, cancel_futures=True)
        self._jobs.shutdown(wait=False, cancel_futures=True)
