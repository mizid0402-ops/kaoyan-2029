"""SW-LC01 context assembly; see learning-content-port.md in the host contracts.

Public port: collect_sources. Selection callbacks retain host-specific policy.
"""

from pathlib import Path
from typing import Any, Callable, Iterable, Mapping


def collect_sources(
    root: Path,
    selectors: Iterable[str],
    *,
    select_paths: Callable[[str], Iterable[Path]],
    structured_fields: Mapping[str, str],
    select_structured: Callable[[str], list[Any]],
    reason_for: Callable[[str, Path], str],
) -> tuple[list[dict[str, str]], dict[str, int], dict[str, list[Any]]]:
    """Keep selector order, pre-dedup counts and the first reason for each path.

    Hosts filter eligible files before returning paths. Structured values stay
    separate from readable files so they cannot masquerade as source evidence.
    """
    root = root.resolve()
    sources: list[dict[str, str]] = []
    seen: set[Path] = set()
    counts: dict[str, int] = {}
    structured: dict[str, list[Any]] = {}
    for selector in selectors:
        if selector in structured_fields:
            values = select_structured(selector)
            structured[structured_fields[selector]] = values
            counts[selector] = len(values)
            continue
        selected = list(select_paths(selector))
        counts[selector] = len(selected)
        for path in selected:
            resolved = path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            sources.append({
                "path": resolved.relative_to(root).as_posix(),
                "reason": reason_for(selector, path),
            })
    return sources, counts, structured
