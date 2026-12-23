"""M73 textbook tree intake (contracts/textbook_tree_intake.md).

Public ports: open, preview, approve, show, land and verify a textbook tree intake.
"""

from datetime import UTC, datetime

import yaml

from ky.file_io.atomic import replace_bytes
from ky.intake_draft import ApprovalError, Draft, approve_preview, open_draft, preview_state
from ky.models import ContractError
from ky.textbook_text import OutlineEntry, outline_entries
from ky.textbook_toc import toc_entries
from ky.workspace import Workspace

from .candidate import (
    KIND, TREE, Mode, TextbookIntakeProblems, chapter_range, current_mode, json_bytes, materials,
    read_bytes, read_textbook_draft, textbook, tree_bytes,
)
from .checks import duplicate_ids, parse_points
from .landing import require_unstarted
from .preview import build_preview
from .skeleton import Skeleton, check_selection, outline_rows, skeleton_nodes


def _outline(ws: Workspace, resource: str) -> tuple[str, tuple[OutlineEntry, ...]]:
    entries = toc_entries(ws, resource)
    if entries:
        return "toc", entries
    entries = outline_entries(ws, resource)
    if entries:
        return "outline", entries
    raise TextbookIntakeProblems(
        f"这本书没有可用目录：先跑 `ky textbook-toc build --resource {resource}`"
    )


def _initial_tree(ws: Workspace, mode: Mode, skeleton: Skeleton) -> dict | list:
    if mode.registered is None:
        return {"schema_version": 1, "items": skeleton.nodes}
    path = ws.require(mode.key)
    baseline = read_bytes(path)
    points = parse_points(baseline, str(path))
    if problems := duplicate_ids(points):
        raise ContractError("；".join(problems), str(path))
    old_ids = {point.knowledge_point_id for point in points}
    overlap = set()
    for node in skeleton.nodes:
        node_id = node["knowledge_point_id"]
        if node_id in old_ids:
            chapter_id = node_id.rsplit(".", 1)[0] if node["scope"] == "item" else node_id
            overlap.add(chapter_id)
    if overlap:
        ids = ", ".join(sorted(overlap))
        raise TextbookIntakeProblems(f"已有章：{ids}；请换用不重叠的 --chapters")
    document = yaml.safe_load(baseline)
    rows = document if isinstance(document, list) else document["items"]
    rows.extend(skeleton.nodes)
    return document


def _write_hints(
    draft: Draft, source: str, entries: tuple[OutlineEntry, ...], chapters: tuple[int, int] | None,
) -> None:
    rows = [{"title": entry.title, "page": entry.page, "depth": entry.depth,
             "used": reason is None, "reason": reason}
            for entry, _, reason in outline_rows(entries, chapters)]
    replace_bytes(draft.hints / "toc.json", json_bytes({"source": source, "entries": rows}))


def open_textbook_tree(
    ws: Workspace, *, subject: str, resource: str, book: str,
    chapters: tuple[int, int] | None = None, view: str | None = None, confirm: bool = False,
) -> dict:
    check_selection(book, chapters)
    outline_source, entries = _outline(ws, resource)
    material = textbook(materials(ws), resource)
    mode = current_mode(ws, subject, book, view)
    citation = {"path": material.storage.path, "sha256": material.storage.sha256}
    skeleton = skeleton_nodes(entries, subject_id=subject, book=book, chapters=chapters,
                              source=citation, opened_at=datetime.now(UTC).isoformat())
    if not skeleton.chapters:
        raise TextbookIntakeProblems("所选范围没有可用章，请核对 --chapters 与目录")
    intake_id = f"tree-{subject}-{book}-{chapter_range(chapters)}"
    path = ws.write_target("staging") / "intake" / intake_id
    if path.exists():
        raise TextbookIntakeProblems(f"接入号已有草稿：{path / 'draft'}")
    document = _initial_tree(ws, mode, skeleton)
    target = (mode.registered.relative_to(ws.root).as_posix()
              if mode.registered is not None else mode.default_target)
    result = {"intake_id": intake_id, "mode": mode.name, "resource": {"id": resource,
              "title": material.title}, "outline_source": outline_source,
              "chapters": skeleton.chapters, "skipped": len(skeleton.skipped),
              "target": target, "draft": None}
    if confirm:
        identity = {"subject_id": subject, "resource_id": resource, "book": book,
                    "chapters": list(chapters) if chapters is not None else None, "view": view}
        draft = open_draft(ws, intake_id, kind=KIND, identity=identity,
                           sources={"textbook": resource}, initial_files={
                               TREE: tree_bytes(document), "targets.json": json_bytes({
                                   "tree": target,
                               }),
                           })
        _write_hints(draft, outline_source, entries, chapters)
        result["draft"] = str(draft.path / "draft")
    return result


def preview_textbook_tree(ws: Workspace, intake_id: str) -> dict:
    draft = read_textbook_draft(ws, intake_id)
    require_unstarted(draft)
    return build_preview(draft)


def approve_textbook_tree(ws: Workspace, intake_id: str, preview_id: int) -> None:
    if type(preview_id) is not int or preview_id < 1:
        raise ContractError("应为正整数", "preview_id")
    draft = read_textbook_draft(ws, intake_id)
    require_unstarted(draft)
    try:
        approve_preview(draft, preview_id)
    except ApprovalError as exc:
        raise TextbookIntakeProblems(str(exc)) from exc


def show_textbook_tree(ws: Workspace, intake_id: str) -> dict:
    draft = read_textbook_draft(ws, intake_id)
    state = preview_state(draft)
    return {**draft.record, "approved": state.approved, "stale": bool(state.reasons),
            "stale_reasons": state.reasons}
