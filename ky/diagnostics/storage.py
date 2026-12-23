"""M35 internal storage helpers; see ``contracts/diagnostics.md`` section 7.

Provides registered-root lookup and atomic session/artifact persistence.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any, Mapping

import yaml

from ky.models import ContractError, load_yaml_text
from ky.file_io.atomic import replace_bytes
from ky.workspace import Workspace


def diagnostics_root(workspace: Workspace, *, writing: bool = False) -> Path | None:
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if writing:
        return workspace.write_target("state.diagnostics")
    if workspace.diagnostics is None:
        return None
    return workspace.write_target("state.diagnostics")


def session_path(root: Path, session_id: str) -> Path:
    return root / f"session--{session_id}.yaml"


def read_session(path: Path) -> dict[str, Any]:
    try:
        raw = load_yaml_text(path.read_text(encoding="utf-8"), source=path.as_posix())
    except (OSError, UnicodeError) as exc:
        raise ContractError(f"cannot read diagnostic session: {exc}", path.as_posix()) from exc
    if not isinstance(raw, Mapping) or raw.get("schema_version") != 1:
        raise ContractError("invalid diagnostic session", path.as_posix())
    if raw.get("session_id") != path.stem.removeprefix("session--"):
        raise ContractError("session id does not match filename", path.as_posix())
    return dict(raw)


def write_session(path: Path, session: Mapping[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = yaml.safe_dump(dict(session), allow_unicode=True, sort_keys=False).encode("utf-8")
        replace_bytes(path, payload)
    except OSError as exc:
        raise ContractError(f"cannot write diagnostic session: {exc}", path.as_posix()) from exc


def write_once(path: Path, payload: bytes) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with temporary.open("xb") as stream:
            stream.write(payload)
        if temporary.read_bytes() != payload:
            raise ContractError("temporary artifact verification failed", temporary.as_posix())
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.read_bytes() != payload:
                raise ContractError("stored revision already exists with different content",
                                    path.as_posix())
    except OSError as exc:
        raise ContractError(f"cannot publish diagnostic artifact: {exc}", path.as_posix()) from exc
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError as exc:
            raise ContractError(f"cannot clean temporary artifact: {exc}",
                                temporary.as_posix()) from exc


def read_mapping(path: Path) -> dict[str, Any]:
    try:
        raw = load_yaml_text(path.read_text(encoding="utf-8"), source=path.as_posix())
    except (OSError, UnicodeError) as exc:
        raise ContractError(f"cannot read diagnostic artifact: {exc}", path.as_posix()) from exc
    if not isinstance(raw, Mapping):
        raise ContractError("expected a mapping", path.as_posix())
    return dict(raw)


def read_yaml_artifact(path: Path) -> object:
    try:
        return load_yaml_text(path.read_text(encoding="utf-8"), source=path.as_posix())
    except (OSError, UnicodeError) as exc:
        raise ContractError(f"cannot read staged YAML: {exc}", path.as_posix()) from exc


def replace_yaml(path: Path, value: Mapping[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = yaml.safe_dump(dict(value), allow_unicode=True, sort_keys=False).encode("utf-8")
        replace_bytes(path, payload)
    except OSError as exc:
        raise ContractError(f"cannot write diagnostic artifact: {exc}", path.as_posix()) from exc
