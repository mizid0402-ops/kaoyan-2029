"""M74 executor configuration (contracts/ai_draft.md); load_profiles, resolve_executor."""

import re
from typing import Mapping

from ky.models import ContractError, load_yaml_text
from ky.preferences import load_preferences
from ky.workspace import Workspace

from .models import AiDraftProblems, Executor, Profiles

_SETTING = "settings.ai_draft_profiles"
_COMMON = {"type", "processing", "timeout_seconds"}
_HTTP = {"base_url", "model"}
_PLACEHOLDERS = {"{task_dir}", "{task_file}", "{reply_file}", "{error_file}"}


def _mapping(value: object, path: str) -> Mapping:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise ContractError("expected a mapping with string keys", path)
    return value


def _keys(node: Mapping, required: set[str], optional: set[str], path: str = "") -> None:
    unknown = node.keys() - required - optional
    missing = required - node.keys()
    prefix = f"{path}." if path else ""
    if unknown:
        raise ContractError("unknown field", f"{prefix}{min(unknown)}")
    if missing:
        raise ContractError("required field is missing", f"{prefix}{min(missing)}")


def _text(value: object, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError("expected non-empty text", path)
    return value


def _positive_int(value: object, path: str) -> None:
    if type(value) is not int or value < 1:
        raise ContractError("expected a positive integer", path)


def _validate_argv(argv: object, path: str) -> None:
    if not isinstance(argv, list) or not argv:
        raise ContractError("expected a non-empty list of strings", path)
    for index, arg in enumerate(argv):
        field = f"{path}[{index}]"
        if not isinstance(arg, str) or (index == 0 and not arg.strip()):
            raise ContractError("expected an executable or argument string", field)
        if set(re.findall(r"\{[^{}]*\}", arg)) - _PLACEHOLDERS:
            raise ContractError("unknown command placeholder", field)


def _profile(raw: object, path: str) -> Mapping:
    profile = _mapping(raw, path)
    kind = profile.get("type")
    if kind == "command":
        _keys(profile, _COMMON | {"argv"}, set(), path)
        _validate_argv(profile["argv"], f"{path}.argv")
    elif kind in ("openai_chat", "anthropic_messages"):
        required = _COMMON | _HTTP
        optional = {"api_key_env", "max_tokens"}
        if kind == "anthropic_messages":
            required.add("max_tokens")
            optional.remove("max_tokens")
        _keys(profile, required, optional, path)
        for field in sorted(_HTTP):
            _text(profile[field], f"{path}.{field}")
        if "max_tokens" in profile:
            _positive_int(profile["max_tokens"], f"{path}.max_tokens")
        if "api_key_env" in profile:
            _text(profile["api_key_env"], f"{path}.api_key_env")
    else:
        raise ContractError("expected command, openai_chat or anthropic_messages", f"{path}.type")
    if profile["processing"] not in ("local", "remote"):
        raise ContractError("expected local or remote", f"{path}.processing")
    _positive_int(profile["timeout_seconds"], f"{path}.timeout_seconds")
    return profile


def load_profiles(ws: Workspace) -> Profiles:
    """Load the registered profile file, or return empty when it is not registered."""
    if ws.ai_draft_profiles is None:
        return Profiles(None, {})
    path = ws.require(_SETTING)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ContractError("cannot read a UTF-8 executor profile file", str(path)) from exc
    root = _mapping(load_yaml_text(text, source=str(path)), str(path))
    _keys(root, {"schema_version", "profiles"}, {"default"})
    version = root["schema_version"]
    if type(version) is not int or version != 1:
        raise ContractError("expected integer 1", "schema_version")
    profiles = {}
    for name, raw in _mapping(root["profiles"], "profiles").items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name) or name in ("manual", "default"):
            raise ContractError("invalid executor profile name", f"profiles.{name}")
        profiles[name] = _profile(raw, f"profiles.{name}")
    default = _text(root["default"], "default") if "default" in root else None
    if default is not None and default not in profiles:
        raise ContractError("unknown default profile", "default")
    return Profiles(default, profiles)


def select_executor(
    ws: Workspace, task_kind: str, override: str | None, profiles: Profiles | None = None,
) -> Executor:
    """Internal selector shared with show, which has already loaded the profiles."""
    choice = load_preferences(ws).ai_draft.get(task_kind) if ws.preferences is not None else None
    name = override if override is not None else (choice.executor if choice else "default")
    if name == "manual":
        return Executor("manual", "manual", "local", {})
    if profiles is None:
        profiles = load_profiles(ws)
    if override is None and name == "default":
        name = profiles.default
    if name is None:
        return Executor("manual", "manual", "local", {}, unconfigured=True)
    if name not in profiles.profiles:
        raise AiDraftProblems(f"任务 {task_kind} 的执行档 {name} 不存在")
    profile = profiles.profiles[name]
    if choice is not None and choice.local_only and profile["processing"] == "remote":
        raise AiDraftProblems(f"任务 {task_kind} 设为只许本机，执行档 {name} 标为外发；"
                              "请换执行档或改偏好")
    return Executor(name, profile["type"], profile["processing"], profile)


def resolve_executor(ws: Workspace, task_kind: str, *, override: str | None = None) -> Executor:
    """Resolve one executor without falling back across profiles."""
    return select_executor(ws, task_kind, override)
