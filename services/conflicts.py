"""Comparing a record's unsent edits with what REDCap holds now.

A record is "in conflict" when it was changed in REDCap after this computer last synced it
while edits made here still wait to be sent. The sync leaves such a record alone; this module
sorts its values for the user:

- both:   edited here and changed in REDCap since, to different values: the user chooses
- mine:   edited here only: sent as they are
- server: changed in REDCap only: taken over
- same:   edited here and in REDCap to the same value: nothing to send
"""

from __future__ import annotations

from typing import Any, Iterable

Key = tuple[str, str, str, str]  # event, field, repeat instrument, instance


def value_key(event_id: Any, field_name: Any, repeat_instrument: Any, instance: Any) -> Key:
    return (str(event_id or ""), str(field_name or ""), str(repeat_instrument or ""), str(instance or ""))


def key_text(key: Key) -> str:
    return "|".join(key)


def compare_with_server(
    pending: Iterable[dict[str, Any]],
    local_rows: Iterable[dict[str, Any]],
    server_values: Iterable[Any],
) -> dict[str, list[dict[str, Any]]]:
    """Sort a record's values; each item has key, base (as last synced), server and local.

    A value REDCap does not list counts as empty, as REDCap exports blanks.
    """
    edits: dict[Key, dict[str, str]] = {}
    for change in pending:  # oldest first
        key = value_key(change.get("event_id"), change.get("field_name"), change.get("repeat_instrument"), change.get("instance"))
        entry = edits.setdefault(key, {"base": str(change.get("old_value") or "")})
        entry["local"] = str(change.get("new_value") or "")
    cached = {
        value_key(row.get("event_id"), row.get("field_name"), row.get("repeat_instrument"), row.get("instance")): str(row.get("value") or "")
        for row in local_rows
    }
    server = {
        value_key(item.event_id, item.field_name, item.repeat_instrument, item.instance): str(item.value or "")
        for item in server_values
    }
    sorted_values: dict[str, list[dict[str, Any]]] = {"both": [], "mine": [], "server": [], "same": []}
    for key, entry in edits.items():
        now = server.get(key, "")
        kind = "same" if now == entry["local"] else "mine" if now == entry["base"] else "both"
        sorted_values[kind].append({"key": key, "base": entry["base"], "server": now, "local": entry["local"]})
    for key, now in server.items():
        if key not in edits and now != cached.get(key, ""):
            sorted_values["server"].append({"key": key, "base": cached.get(key, ""), "server": now, "local": None})
    return sorted_values
