"""SW-LC01 module discovery port; see learning-content-port.md.

Public port: read_module_catalog. The host supplies its workspace and catalog
path; records identify contracts, implementation, interfaces and dependencies.
"""

import json
from pathlib import Path


def read_module_catalog(root: Path, path: Path, module_id: str | None = None) -> list[dict]:
    """Read an explicit catalog and verify that module locations are usable."""
    if not isinstance(root, Path) or not isinstance(path, Path):
        raise ValueError("workspace root and catalog path must be Path values")
    if module_id is not None and not isinstance(module_id, str):
        raise ValueError("module ID must be text")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(payload, dict) or set(payload) != {"schema_version", "modules"}
            or type(payload["schema_version"]) is not int or payload["schema_version"] != 1
            or not isinstance(payload["modules"], list)):
        raise ValueError("invalid workspace module catalog")
    seen = set()
    for row in payload["modules"]:
        _validate_record(root, row, seen)
    result = [row for row in payload["modules"] if module_id is None or row["id"] == module_id]
    if module_id is not None and not result:
        raise ValueError(f"module is not registered: {module_id}")
    return result


def _validate_record(root: Path, row: object, seen: set[str]) -> None:
    fields = {"id", "version", "purpose", "contract", "implementation", "interfaces",
              "dependencies", "origin"}
    if not isinstance(row, dict) or set(row) != fields:
        raise ValueError("invalid module record fields")
    for key in ("id", "purpose", "contract", "implementation", "origin"):
        if not isinstance(row[key], str) or not row[key].strip():
            raise ValueError(f"module {key} must be non-empty text")
    if row["id"] in seen or type(row["version"]) is not int or row["version"] < 1:
        raise ValueError("duplicate module ID or invalid version")
    seen.add(row["id"])
    for key in ("interfaces", "dependencies"):
        if not isinstance(row[key], list) or any(
            not isinstance(value, str) or not value.strip() for value in row[key]
        ):
            raise ValueError(f"module {key} must contain text")
    if not row["interfaces"]:
        raise ValueError("module must expose public interfaces")
    for key in ("contract", "implementation"):
        target = root / row[key]
        target.resolve().relative_to(root.resolve())
        if not target.exists():
            raise ValueError(f"module {key} does not exist: {row[key]}")
