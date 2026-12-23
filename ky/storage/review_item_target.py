"""M65 review item landing adapter; see ``contracts/state_sources.md``.

Public interfaces: ReviewItemTarget and review_item.
"""

from __future__ import annotations

from typing import Any, Iterable, Literal, Mapping

from ky.models import ReviewItem, validate_review_item

from .review_shards import ReviewShardStore, _item_mapping


def review_item(
    after: ReviewItem, *, before: ReviewItem | None, completion_ids: Iterable[str] = (),
) -> dict[str, Any]:
    """Freeze one conditional change for the unit plan."""
    return {
        "target": {"kind": "review_item", "review_id": after.review_id},
        "before": None if before is None else _item_mapping(before),
        "after": _item_mapping(after),
        "completion_ids": list(completion_ids),
    }


def _item_values(item: Mapping[str, Any]) -> tuple[ReviewItem, ReviewItem | None]:
    after = validate_review_item(item["after"], source="after")
    raw_before = item["before"]
    before = None if raw_before is None else validate_review_item(raw_before, source="before")
    return after, before


class ReviewItemTarget:
    """Adapt M64 replay to M65's conditional single-item commit."""

    def __init__(self, store: ReviewShardStore) -> None:
        self._store = store

    def observe(self, item: Mapping[str, Any]) -> Literal["before", "after", "other"]:
        after, before = _item_values(item)
        return self._store.observe_item(after, before=before, completion_ids=item["completion_ids"])

    def apply(self, item: Mapping[str, Any]) -> None:
        after, before = _item_values(item)
        self._store.apply_item(after, before=before, completion_ids=item["completion_ids"])

    def describe(self, item: Mapping[str, Any]) -> str:
        return f"review_item {item['target']['review_id']!r}"
