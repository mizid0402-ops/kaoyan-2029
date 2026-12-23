"""M48 seed page intervals; see contracts/textbook_text.md ("种子页").

Public to the package: :func:`seed_ranges`. It reads one M36 input package that the caller has
already loaded (it never reads a file and takes no workspace) and answers: which PDF pages
should the model be given for the remaining stage items, per resource?

Stage items cite pages only roughly (often one chapter-head page shared by many items), so the
intervals are padded, merged, flagged ``coarse`` when many items share them, and capped per
subject. Nothing is dropped silently: what the cap cuts is listed in ``truncated``.
"""

from __future__ import annotations

from typing import Mapping, Sequence

from .errors import CODE_BAD_INPUT, TextbookTextError
from .model import SeedPlan, SeedRange

# Seed intervals are padded this many pages on each side: a stage item points at where a topic
# starts, and its explanation usually begins a little earlier or runs a little past.
PAGE_MARGIN = 3

# A page interval cited by this many remaining items of a subject is only a chapter-head
# pointer, not a precise location; callers must not treat it as "we know what to read".
COARSE_SHARE_MIN = 3

# At most this many seed pages per subject: with ~10 s per scanned page, more would not fit in
# the unattended run window. Per subject, so a later subject never loses pages to an earlier one.
SEED_PAGES_PER_SUBJECT = 15

_Segment = tuple[str, int, int, bool]  # resource_id, first, last, coarse


def _bad_input(message: str, path: str) -> TextbookTextError:
    return TextbookTextError(message, path, CODE_BAD_INPUT)


def _mapping(value: object, path: str) -> Mapping:
    if not isinstance(value, Mapping):
        raise _bad_input("expected an object", path)
    return value


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _page_counts(context: Mapping) -> dict[str, int]:
    """``{resource_id: page_count}`` of the PDF materials; other formats are not seeded."""
    materials = context.get("materials")
    if not isinstance(materials, list):
        raise _bad_input("expected a list", "context.materials")
    counts: dict[str, int] = {}
    for index, row in enumerate(materials):
        row = _mapping(row, f"context.materials[{index}]")
        resource_id = row.get("resource_id")
        if not isinstance(resource_id, str):
            raise _bad_input("expected a resource id", f"context.materials[{index}]")
        if row.get("format") != "pdf":
            counts[resource_id] = 0
            continue
        if not _is_int(row.get("page_count")) or row["page_count"] < 1:
            raise _bad_input("expected a positive page_count",
                             f"context.materials[{index}].page_count")
        counts[resource_id] = row["page_count"]
    return counts


def _remaining_items(context: Mapping) -> list[tuple[int, Mapping]]:
    items = context.get("stage_items")
    if not isinstance(items, list):
        raise _bad_input("expected a list", "context.stage_items")
    remaining = []
    for index, item in enumerate(items):
        item = _mapping(item, f"context.stage_items[{index}]")
        quantity = item.get("remaining_quantity")
        if not _is_int(quantity):
            raise _bad_input("expected an integer", f"context.stage_items[{index}]")
        if quantity > 0:
            remaining.append((index, item))
    return remaining


def _page_citations(index: int, item: Mapping) -> list[tuple[str, int, int]]:
    """The ``pages`` citations of one stage item as ``(resource_id, start, end)``."""
    citations = item.get("citations")
    if not isinstance(citations, list):
        raise _bad_input("expected a list", f"context.stage_items[{index}].citations")
    found = []
    for position, citation in enumerate(citations):
        path = f"context.stage_items[{index}].citations[{position}]"
        citation = _mapping(citation, path)
        locator = _mapping(citation.get("locator"), path + ".locator")
        if locator.get("type") != "pages":
            continue
        resource_id = citation.get("resource_id")
        start, end = locator.get("start"), locator.get("end")
        if not isinstance(resource_id, str) or not _is_int(start) or not _is_int(end):
            raise _bad_input("expected resource_id and integer start/end", path)
        if start < 1 or end < start:
            raise _bad_input("invalid page interval", path)
        found.append((resource_id, start, end))
    return found


def _touching(first_a: int, last_a: int, first_b: int, last_b: int) -> bool:
    """Overlapping or adjacent (no page between them)."""
    return first_a <= last_b + 1 and first_b <= last_a + 1


def _merge(segments: Sequence[_Segment]) -> list[_Segment]:
    """Merge touching segments of the same resource; the order of first appearance is kept.

    A merged segment is coarse only if every segment that went into it is coarse.
    """
    merged: list[_Segment] = []
    for current in segments:
        position: int | None = None
        while True:
            resource_id, first, last, coarse = current
            index = next(
                (i for i, other in enumerate(merged)
                 if other[0] == resource_id and _touching(first, last, other[1], other[2])),
                None,
            )
            if index is None:
                break
            other = merged.pop(index)
            current = (resource_id, min(first, other[1]), max(last, other[2]),
                       coarse and other[3])
            position = index if position is None else min(position, index)
        merged.insert(len(merged) if position is None else position, current)
    return merged


def _subject_segments(
    items: list[tuple[int, Mapping]], counts: Mapping[str, int], skipped: list[str],
    outside: list[tuple[str, int, int]],
) -> list[_Segment]:
    """Padded, clamped and merged segments of one subject, in stage-item order.

    A cited interval that starts beyond the PDF's last page cannot be read; it goes to
    ``outside`` (reported as truncated) so one stale citation never blocks the other segments.
    """
    shares: dict[tuple[str, int, int], int] = {}
    cited: list[tuple[str, int, int]] = []
    for index, item in items:
        own = list(dict.fromkeys(_page_citations(index, item)))  # once per item
        for key in own:
            shares[key] = shares.get(key, 0) + 1
        cited.extend(own)
    segments: list[_Segment] = []
    for resource_id, start, end in cited:
        if resource_id not in counts:
            if resource_id not in skipped:
                skipped.append(resource_id)
            continue
        page_count = counts[resource_id]
        if page_count == 0:
            continue  # a text material: quote citations cover it, not page seeds
        if start > page_count:
            outside.append((resource_id, start, end))
            continue
        coarse = shares[(resource_id, start, end)] >= COARSE_SHARE_MIN
        segments.append((resource_id, max(1, start - PAGE_MARGIN),
                         min(page_count, end + PAGE_MARGIN), coarse))
    return _merge(segments)


def _cap(
    segments: Sequence[_Segment],
) -> tuple[list[_Segment], list[tuple[str, int, int]]]:
    """Keep at most SEED_PAGES_PER_SUBJECT pages, front first; list what is cut off."""
    kept: list[_Segment] = []
    truncated: list[tuple[str, int, int]] = []
    used = 0
    for resource_id, first, last, coarse in segments:
        room = SEED_PAGES_PER_SUBJECT - used
        size = last - first + 1
        if room <= 0:
            truncated.append((resource_id, first, last))
        elif size <= room:
            kept.append((resource_id, first, last, coarse))
            used += size
        else:
            cut = first + room - 1
            kept.append((resource_id, first, cut, coarse))
            truncated.append((resource_id, cut + 1, last))
            used = SEED_PAGES_PER_SUBJECT
    return kept, truncated


def seed_ranges(input_package: Mapping) -> SeedPlan:
    """Seed page intervals per resource from a loaded M36 input package (a dict).

    Only ``remaining_quantity > 0`` stage items count, in their original order; only ``pages``
    citations of PDF materials are used. A cited resource missing from ``context.materials``
    is listed in ``skipped``; a cited interval starting beyond the PDF is listed in
    ``truncated`` with the interval as cited.
    """
    package = _mapping(input_package, "input_package")
    context = _mapping(package.get("context"), "context")
    counts = _page_counts(context)
    by_subject: dict[str, list[tuple[int, Mapping]]] = {}
    for index, item in _remaining_items(context):
        subject = item.get("subject_id")
        if not isinstance(subject, str):
            raise _bad_input("expected a subject id", f"context.stage_items[{index}]")
        by_subject.setdefault(subject, []).append((index, item))
    skipped: list[str] = []
    truncated: list[tuple[str, int, int]] = []
    ranges: dict[str, list[SeedRange]] = {}
    subject_resources: dict[str, tuple[str, ...]] = {}
    for subject, items in by_subject.items():
        outside: list[tuple[str, int, int]] = []
        kept, cut = _cap(_subject_segments(items, counts, skipped, outside))
        truncated.extend(cut)
        truncated.extend(outside)
        for resource_id, first, last, coarse in kept:
            ranges.setdefault(resource_id, []).append(SeedRange(first, last, coarse))
        subject_resources[subject] = tuple(dict.fromkeys(row[0] for row in kept))
    return SeedPlan(
        ranges={rid: tuple(rows) for rid, rows in ranges.items()},
        skipped=tuple(skipped), truncated=tuple(truncated),
        subject_resources=subject_resources,
    )
