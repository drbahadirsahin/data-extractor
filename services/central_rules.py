"""Central AI instructions from the REDCap module (TC Identity Guard), over the project's own.

REDCap administrators set them in the module: general lines for every project and project
rules for a form or a field, such as "do not return the T.C. number in this field", or a field
kept away from the AI. They come with the user context, so every computer gets them, and a
user cannot change or remove them; the project's own instructions on this computer only add
to them (a central instruction comes first, a central choice wins).

They are never written to the project file: each scan's config carries them
(``ProjectConfig.central_rules``), the prompt puts the general lines first
(``run_extraction.build_prompt``) and the dictionary applies the form and field rules
(``dictionary_parser.apply_central_rules``).
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from services.projects import current_project
from settings_store import RedcapProjectToken

EMPTY: dict[str, Any] = {"instructions": [], "forms": {}, "fields": {}}


def project_rules(runtime: Any, project: RedcapProjectToken | None = None) -> dict[str, Any]:
    """The central rules of the project (the current one unless given); empty when there are none."""
    project = project or current_project(runtime.settings)
    rules = getattr(project, "ai_rules", None) if project is not None else None
    return deepcopy(rules) if rules else deepcopy(EMPTY)


def use_central_rules(config: Any, runtime: Any, project: RedcapProjectToken | None = None) -> Any:
    """The scan config with the project's central rules attached; returns the same config."""
    config.central_rules = project_rules(runtime, project)
    return config


def excluded_fields(rules: dict[str, Any] | None) -> set[str]:
    """Fields the module keeps away from the AI."""
    return {name for name, rule in ((rules or {}).get("fields") or {}).items() if (rule or {}).get("exclude")}


def rule_for_page(rule: dict[str, Any] | None) -> dict[str, Any] | None:
    """A central rule in the words the settings page shows (as ``project_rules.rule_to_page``)."""
    rule = {key: value for key, value in (rule or {}).items() if key != "exclude" and value not in (None, "")}
    return rule or None


def central_view(rules: dict[str, Any] | None, form_labels: dict[str, str], field_labels: dict[str, str]) -> dict[str, Any]:
    """The central rules as the settings page lists them (read only)."""
    rules = rules or EMPTY
    return {
        "instructions": list(rules.get("instructions") or []),
        "forms": [
            {"name": name, "label": form_labels.get(name, name), "rule": rule_for_page(rule)}
            for name, rule in sorted((rules.get("forms") or {}).items())
        ],
        "fields": [
            {
                "name": name,
                "label": field_labels.get(name, name),
                "exclude": bool((rule or {}).get("exclude")),
                "rule": rule_for_page(rule),
            }
            for name, rule in sorted((rules.get("fields") or {}).items())
        ],
    }
