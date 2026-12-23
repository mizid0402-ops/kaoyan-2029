"""M13 file record helpers; see ``contracts/day_plan_store.md``.

Public interface: ``StorageError``, ``WriteReport``, ``sha256_hex``, ``yaml_bytes``,
``read_yaml``, ``yaml_from_bytes``, ``require_mapping``, and ``reject_unknown``.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from ky.models import ContractError

try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover
    yaml = None  # type: ignore[assignment]

__all__ = [
    "StorageError", "WriteReport", "sha256_hex", "yaml_bytes", "read_yaml",
    "yaml_from_bytes", "require_mapping", "reject_unknown",
]


class StorageError(ContractError):
    """A storage error with a precise, field-oriented path."""


@dataclass(frozen=True)
class WriteReport:
    """What a write actually did. ``version`` is ``None`` for write-once records."""

    path: str
    sha256: str
    version: int | None


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def yaml_bytes(value: Any) -> bytes:
    if yaml is None:  # pragma: no cover
        raise StorageError("PyYAML is required for day-plan storage")
    return yaml.safe_dump(
        value,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    ).encode("utf-8")


def read_yaml(path: Path) -> Any:
    if not path.is_file():
        raise StorageError(f"file does not exist: {path}", path.as_posix())
    if yaml is None:  # pragma: no cover
        raise StorageError("PyYAML is required for day-plan storage", path.as_posix())
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise StorageError(f"invalid YAML: {exc}", path.as_posix()) from exc


def yaml_from_bytes(data: bytes, path: Path) -> Any:
    """Parse bytes already read by a source enumerator without opening the file again."""
    if yaml is None:  # pragma: no cover
        raise StorageError("PyYAML is required for day-plan storage", path.as_posix())
    try:
        return yaml.safe_load(data.decode("utf-8"))
    except (UnicodeError, yaml.YAMLError) as exc:
        raise StorageError(f"invalid YAML: {exc}", path.as_posix()) from exc


def require_mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise StorageError(f"expected a mapping, got {type(value).__name__}", path)
    return value


def reject_unknown(node: Mapping[str, Any], allowed: frozenset[str], path: str) -> None:
    extra = sorted(set(node) - allowed)
    if extra:
        key = extra[0]
        raise StorageError(f"unknown field {key!r}", f"{path}.{key}" if path else key)
