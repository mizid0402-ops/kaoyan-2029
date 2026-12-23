"""M36 knowledge and teaching-source adapter; see contracts/daily_learning_content.md.

Public ports: teaching_source_snapshot. Internal adapters: knowledge_catalog and
material_catalog. SW-LC01 assembles readable sources separately from structured state.
"""

from pathlib import Path
from typing import Any

from ky.knowledge import KnowledgePointError, load_knowledge_points, tree_parent
from ky.ledger import LedgerError, load_ledger
from ky.models import ContractError
from ky.workspace import Workspace

from .core import collect_sources


def knowledge_catalog(workspace: Workspace, subjects: list[str]) -> list[dict[str, Any]]:
    result = []
    for subject in subjects:
        if subject not in workspace.knowledge_trees:
            continue
        profile = workspace.subject_profiles[subject]
        path = workspace.require(f"reference.knowledge_trees.{subject}")
        try:
            points = load_knowledge_points(path)
            by_id = {point.knowledge_point_id: point for point in points}
            for point in points:
                current = point.knowledge_point_id
                ancestors = []
                parent = tree_parent(current, by_id, profile.tree_grammar)
                while parent is not None:
                    ancestors.append(parent)
                    parent = tree_parent(parent, by_id, profile.tree_grammar)
                result.append({
                    "knowledge_point_id": current, "title": point.title,
                    "subject_id": subject, "day_assessable": point.is_day_assessable(),
                    "ancestors": ancestors,
                })
        except (KnowledgePointError, OSError, TypeError, ValueError) as exc:
            raise ContractError(str(exc), path.as_posix()) from exc
    return result


def readable_material(path: Path) -> dict[str, Any]:
    """Read text once, or expose verified PDF page bounds for model page reading."""
    if path.suffix.lower() in {".md", ".txt"}:
        try:
            content = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            raise ContractError(f"cannot read teaching material: {exc}", path.as_posix()) from exc
        return {"format": "text", "excerpt": content[:16000], "content": content}
    if path.suffix.lower() == ".pdf":
        try:
            from pypdf import PdfReader
            from pypdf.errors import PyPdfError
        except ImportError as exc:
            raise ContractError("PDF teaching sources require pypdf", path.as_posix()) from exc
        try:
            return {"format": "pdf", "page_count": len(PdfReader(path).pages)}
        except (OSError, ValueError, PyPdfError) as exc:
            raise ContractError(f"cannot read teaching PDF: {exc}", path.as_posix()) from exc
    return {"format": "unsupported"}


def material_catalog(
    workspace: Workspace, subjects: list[str],
) -> tuple[list[dict], list[dict], dict[str, str]]:
    try:
        materials = load_ledger(
            workspace.require("reference.ledger"),
            subject_ids=frozenset(workspace.subjects) | {"general"},
        )
    except LedgerError as exc:
        raise ContractError(str(exc), "reference.ledger") from exc
    rows = []
    source_texts = {}
    for material in materials:
        if (material.material_kind not in {"textbook", "reference_notes", "ai_generated"}
                or not material.may_be_structured()
                or not (set(material.subjects) & (set(subjects) | {"general"}))):
            continue
        path = workspace.root / material.storage.path
        try:
            path.resolve().relative_to(workspace.root.resolve())
        except (ValueError, OSError, RuntimeError) as exc:
            raise ContractError("teaching source escapes workspace", material.resource_id) from exc
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise ContractError(f"cannot inspect teaching material: {exc}",
                                path.as_posix()) from exc
        if not path.is_file():
            continue
        readable = readable_material(path)
        if readable["format"] == "unsupported":
            continue
        if readable["format"] == "text":
            source_texts[material.resource_id] = readable.pop("content")
        rows.append({
            "resource_id": material.resource_id, "title": material.title,
            "subjects": list(material.subjects), "kind": material.material_kind,
            "path": path.relative_to(workspace.root).as_posix(),
            "modified_ns": info.st_mtime_ns, **readable,
        })
    sources, _, _ = collect_sources(
        workspace.root, subjects,
        select_paths=lambda subject: [
            workspace.root / row["path"] for row in rows
            if subject in row["subjects"] or "general" in row["subjects"]
        ],
        structured_fields={}, select_structured=lambda selector: [],
        reason_for=lambda selector, path: f"registered teaching material for {selector}",
    )
    return rows, sources, source_texts


def teaching_source_snapshot(workspace: Workspace, subjects: list[str]):
    """Expose the validated M2 teaching-source snapshot to cooperating ports."""
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    if not isinstance(subjects, list) or any(not isinstance(item, str) for item in subjects):
        raise ContractError("expected subject ID list", "subjects")
    materials, _sources, source_texts = material_catalog(workspace, subjects)
    return materials, source_texts
