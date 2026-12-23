"""M73 outline skeleton (contracts/textbook_tree_intake.md); public port: skeleton_nodes."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
import re

from ky.models import ContractError
from ky.textbook_text import OutlineEntry


@dataclass(frozen=True)
class Skeleton:
    nodes: list[dict]
    chapters: list[dict]
    skipped: list[dict]


def check_selection(book: str, chapters: tuple[int, int] | None) -> None:
    if not isinstance(book, str) or not re.fullmatch(r"[a-z][a-z0-9]*", book):
        raise ContractError("书代号须以小写字母开头，只能含小写字母和数字", "book")
    if chapters is not None and (
        not isinstance(chapters, tuple) or len(chapters) != 2
        or any(type(number) is not int for number in chapters)
        or not 1 <= chapters[0] <= chapters[1]
    ):
        raise ContractError("应为正整数章序号闭区间", "chapters")


def outline_rows(
    entries: Sequence[OutlineEntry], chapters: tuple[int, int] | None,
) -> Iterator[tuple[OutlineEntry, int, str | None]]:
    ordinal = 0
    for entry in entries:
        reason = None
        if entry.depth == 0:
            ordinal += 1
        if entry.depth >= 2:
            reason = "deeper_level"
        elif ordinal == 0:
            reason = "before_first_chapter"
        elif chapters is not None and not chapters[0] <= ordinal <= chapters[1]:
            reason = "outside_chapters"
        yield entry, ordinal, reason


def _node(entry: OutlineEntry, node_id: str, source: dict, opened_at: str) -> dict:
    citation = {**source, "locator": {"page": entry.page, "section": entry.title}}
    return {
        "knowledge_point_id": node_id,
        "title": entry.title,
        "status": "extracted",
        "source_kind": "textbook",
        "sources": [citation],
        "transition_history": [{
            "from": "raw", "to": "extracted", "actor": "human", "at": opened_at,
            "source": {**citation, "locator": dict(citation["locator"])},
        }],
        "scope": "section" if entry.depth == 0 else "item",
    }


def skeleton_nodes(
    entries: Sequence[OutlineEntry], *, subject_id: str, book: str,
    chapters: tuple[int, int] | None, source: dict, opened_at: str,
) -> Skeleton:
    check_selection(book, chapters)
    result = Skeleton([], [], [])
    for entry, ordinal, reason in outline_rows(entries, chapters):
        if reason is not None:
            result.skipped.append({"title": entry.title, "page": entry.page,
                                   "depth": entry.depth, "reason": reason})
            continue
        chapter_id = f"{subject_id}.{book}.ch{ordinal:02d}"
        if entry.depth == 0:
            node_id = chapter_id
            result.chapters.append({"ordinal": ordinal, "id": chapter_id, "title": entry.title,
                                    "page": entry.page, "sections": 0})
        else:
            chapter = result.chapters[-1]
            chapter["sections"] += 1
            node_id = f"{chapter_id}.s{chapter['sections']:02d}"
        result.nodes.append(_node(entry, node_id, source, opened_at))
    return result
