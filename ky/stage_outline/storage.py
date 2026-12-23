"""M42 immutable outline storage; see contracts/stage_outline.md.

Internal file operations use the registered write root and write-once publication.
"""

import json
import os
import tempfile
from pathlib import Path

from ky.models import ContractError
from ky.workspace import Workspace


def outline_root(workspace: Workspace, *, writing: bool = False) -> Path | None:
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if workspace.stage_outlines is None and not writing:
        return None
    return workspace.write_target("state.stage_outlines")


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ContractError(f"cannot read outline: {exc}", path.as_posix()) from exc
    if not isinstance(value, dict):
        raise ContractError("expected outline object", path.as_posix())
    return value


def write_once(path: Path, value: dict) -> None:
    payload = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(payload)
        if temporary.read_bytes() != payload:
            raise OSError("temporary outline verification failed")
        os.link(temporary, path)
    except OSError as exc:
        raise ContractError(f"cannot publish outline: {exc}", path.as_posix()) from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
