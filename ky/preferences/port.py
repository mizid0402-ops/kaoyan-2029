"""M63 personal preferences (``contracts/preferences.md``).

Public interfaces: ``Preferences``, ``AiDraftChoice``, ``parse_preferences``,
``load_preferences``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import time
from types import MappingProxyType
from typing import Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ky.models import ContractError, load_yaml_text
from ky.workspace import Workspace

_SETTINGS_KEY = "settings.preferences"


@dataclass(frozen=True)
class AiDraftChoice:
    executor: str = "default"
    local_only: bool = False


@dataclass(frozen=True)
class Preferences:
    evidence_rule: str
    timezone: str
    run_mode: str
    run_window: tuple[time, time] | None
    sync: str
    gap_new_cards: Mapping[str, bool]
    card_batch_size: Mapping[str, int]
    ai_draft: Mapping[str, AiDraftChoice] = field(default_factory=lambda: MappingProxyType({}))
    run_enabled: bool = False
    step_switches: Mapping[str, bool] = field(default_factory=lambda: MappingProxyType({}))


def _mapping(value: object, path: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise ContractError("expected a mapping with string keys", path)
    return value


def _keys(
    node: Mapping[str, object], required: set[str], optional: set[str], path: str = "",
) -> None:
    unknown = node.keys() - required - optional
    missing = required - node.keys()
    prefix = f"{path}." if path else ""
    if unknown:
        raise ContractError("unknown field", f"{prefix}{min(unknown)}")
    if missing:
        raise ContractError("required field is missing", f"{prefix}{min(missing)}")


def _choice(value: object, choices: set[str], path: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ContractError(f"expected {' or '.join(sorted(choices))}", path)
    return value


def _timezone(value: object) -> str:
    if not isinstance(value, str):
        raise ContractError("unknown timezone", "timezone")
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ContractError("unknown timezone", "timezone") from exc
    return value


def _clock_time(value: object, path: str) -> time:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{2}:[0-9]{2}", value):
        raise ContractError("expected HH:MM", path)
    try:
        return time.fromisoformat(value)
    except ValueError as exc:
        raise ContractError("expected HH:MM", path) from exc


def _run_window(run: Mapping[str, object], mode: str) -> tuple[time, time] | None:
    if mode == "manual":
        if "window" in run:
            raise ContractError("not allowed in manual mode", "run.window")
        return None
    if "window" not in run:
        raise ContractError("required field is missing", "run.window")
    window = _mapping(run["window"], "run.window")
    _keys(window, {"start", "end"}, set(), "run.window")
    start = _clock_time(window["start"], "run.window.start")
    end = _clock_time(window["end"], "run.window.end")
    if start >= end:
        raise ContractError("start must be earlier than end", "run.window")
    return start, end


def _parse_run(value: object) -> tuple[str, tuple[time, time] | None, bool, Mapping[str, bool]]:
    run = _mapping(value, "run")
    _keys(run, {"mode"}, {"window", "enabled", "steps"}, "run")
    mode = _choice(run["mode"], {"manual", "scheduled"}, "run.mode")
    window = _run_window(run, mode)
    enabled = run.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ContractError("expected a boolean", "run.enabled")
    switches = {}
    for step_id, value in _mapping(run.get("steps", {}), "run.steps").items():
        path = f"run.steps.{step_id}"
        if not re.fullmatch(r"[a-z][a-z0-9_.-]*\.v[0-9]+", step_id):
            raise ContractError("expected a versioned step ID", path)
        entry = _mapping(value, path)
        _keys(entry, {"enabled"}, set(), path)
        if not isinstance(entry["enabled"], bool):
            raise ContractError("expected a boolean", f"{path}.enabled")
        switches[step_id] = entry["enabled"]
    return mode, window, enabled, MappingProxyType(switches)


def _gap_cards(value: object, workspace: Workspace) -> Mapping[str, bool]:
    switches = {
        subject: False for subject, profile in workspace.subject_profiles.items()
        if profile.study_mode == "cards"
    }
    for subject, enabled in _mapping(value, "gap_new_cards").items():
        path = f"gap_new_cards.{subject}"
        if subject not in workspace.subject_profiles:
            raise ContractError("unknown subject", path)
        if subject not in switches:
            raise ContractError("not a cards subject", path)
        if not isinstance(enabled, bool):
            raise ContractError("expected a boolean", path)
        switches[subject] = enabled
    return MappingProxyType(switches)


def _batch_sizes(value: object, workspace: Workspace) -> Mapping[str, int]:
    sizes = {
        subject: 15 for subject, profile in workspace.subject_profiles.items()
        if profile.study_mode == "cards"
    }
    for subject, size in _mapping(value, "card_batch_size").items():
        path = f"card_batch_size.{subject}"
        if subject not in workspace.subject_profiles:
            raise ContractError("unknown subject", path)
        if subject not in sizes:
            raise ContractError("not a cards subject", path)
        if type(size) is not int or size <= 0:
            raise ContractError("expected a positive integer", path)
        sizes[subject] = size
    return MappingProxyType(sizes)
def _ai_draft_choices(value: object) -> Mapping[str, AiDraftChoice]:
    block = _mapping(value, "ai_draft")
    _keys(block, {"tasks"}, set(), "ai_draft")
    choices = {}
    for kind, value in _mapping(block["tasks"], "ai_draft.tasks").items():
        path = f"ai_draft.tasks.{kind}"
        task = _mapping(value, path)
        _keys(task, set(), {"executor", "local_only"}, path)
        executor = task.get("executor", "default")
        local_only = task.get("local_only", False)
        if not isinstance(executor, str):
            raise ContractError("expected a string", f"{path}.executor")
        if not isinstance(local_only, bool):
            raise ContractError("expected a boolean", f"{path}.local_only")
        choices[kind] = AiDraftChoice(executor, local_only)
    return MappingProxyType(choices)


def parse_preferences(
    raw: object, workspace: Workspace, *, source: str = _SETTINGS_KEY,
) -> Preferences:
    """Validate preferences; field paths are relative to the preferences document."""
    node = _mapping(raw, source)
    _keys(node, {"schema_version", "evidence_rule", "timezone", "run", "sync"},
          {"gap_new_cards", "card_batch_size", "ai_draft"})
    version = node["schema_version"]
    if type(version) is not int or version != 1:
        raise ContractError("expected integer 1", "schema_version")
    rule = _choice(node["evidence_rule"], {"mentioned_only", "studied_unless_denied"},
                   "evidence_rule")
    timezone = _timezone(node["timezone"])
    mode, window, enabled, step_switches = _parse_run(node["run"])
    sync = _choice(node["sync"], {"local", "site"}, "sync")
    switches = _gap_cards(node.get("gap_new_cards", {}), workspace)
    sizes = _batch_sizes(node.get("card_batch_size", {}), workspace)
    choices = _ai_draft_choices(node.get("ai_draft", {"tasks": {}}))
    return Preferences(rule, timezone, mode, window, sync, switches, sizes, choices,
                       enabled, step_switches)


def load_preferences(workspace: Workspace) -> Preferences:
    """Load the registered UTF-8 YAML file, without falling back to public defaults."""
    path = workspace.require(_SETTINGS_KEY)
    try:
        text = path.read_bytes().decode("utf-8")
    except OSError as exc:
        raise ContractError(f"cannot read preferences: {exc}", _SETTINGS_KEY) from exc
    except UnicodeDecodeError as exc:
        raise ContractError(f"preferences are not UTF-8: {exc}", _SETTINGS_KEY) from exc
    # load_yaml_text rejects duplicate keys and bad syntax at file scope (key and line in the
    # message), the same as every other strict YAML file in the workspace.
    return parse_preferences(load_yaml_text(text, source=_SETTINGS_KEY), workspace)
