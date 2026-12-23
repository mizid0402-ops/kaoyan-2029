"""M64 file target; see ``contracts/unit_landing.md``.

Public interfaces: FileTarget and file_item.
"""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from typing import Any, Callable, Literal, Mapping

from ky.file_io.atomic import replace_bytes, write_once_checked
from ky.models import ContractError


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_item(key: str, name: str, data: bytes, *, previous: bytes | None) -> dict[str, Any]:
    """Freeze the before digest and the exact bytes to publish."""
    return {
        "target": {"kind": "file", "key": key, "name": name},
        "before": None if previous is None else {"sha256": _sha256(previous)},
        "after": {"sha256": _sha256(data), "bytes_b64": base64.b64encode(data).decode("ascii")},
    }


class FileTarget:
    """Observe and publish one file using the caller's path resolver."""

    def __init__(self, resolve: Callable[[Mapping[str, Any]], Path]) -> None:
        self._resolve = resolve

    def observe(self, item: Mapping[str, Any]) -> Literal["before", "after", "other"]:
        path = self._resolve(item["target"])
        try:
            current = _sha256(path.read_bytes())
        except FileNotFoundError:
            current = None
        if current == item["after"]["sha256"]:
            return "after"
        before = item["before"]
        if current == (None if before is None else before["sha256"]):
            return "before"
        return "other"

    def apply(self, item: Mapping[str, Any]) -> None:
        path = self._resolve(item["target"])
        data = base64.b64decode(item["after"]["bytes_b64"], validate=True)
        if item["before"] is None:
            def check(temporary: Path) -> None:
                if temporary.read_bytes() != data:
                    raise ContractError("文件重读不匹配", str(path))

            write_once_checked(path, data, reread_check=check)
        else:
            replace_bytes(path, data)

    def describe(self, item: Mapping[str, Any]) -> str:
        target = item["target"]
        return f"file {target['key']!r}/{target['name']!r}"
