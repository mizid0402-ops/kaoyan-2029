"""M13 canonical JSON bytes, the one serialization that input hashes are taken over.

Public interface: ``canonical_json_bytes(value)``. It lived in M19 (``ky.planner.port``), so every
module that hashes an input depended on the planner; the bytes are unchanged
(``contracts/planner_port.md``).
"""

from __future__ import annotations

import json
from typing import Any, Mapping

__all__ = ["canonical_json_bytes"]


def canonical_json_bytes(value: Mapping[str, Any]) -> bytes:
    """Serialize JSON for input hashing using the M19 byte-level contract."""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
