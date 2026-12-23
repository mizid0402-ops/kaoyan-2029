"""M73 tree checks (contracts/textbook_tree_intake.md); internal, no public ports."""

from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from ky.knowledge import KnowledgePoint, KnowledgePointError, load_knowledge_points_from_text
from ky.knowledge.hierarchy import learnable_tree
from ky.knowledge.tree_grammar import (
    TreeGrammarError, chapter_scope_failures, check_namespace, check_syntax, select_tree_grammar,
)
from ky.ledger import Material, check_knowledge_point_citations
from ky.models import ContractError
from ky.workspace import Workspace


def parse_points(data: bytes, source: str) -> tuple[KnowledgePoint, ...]:
    try:
        return load_knowledge_points_from_text(data.decode("utf-8"), source=source)
    except (KnowledgePointError, UnicodeError) as exc:
        raise ContractError(str(exc), source) from exc


def duplicate_ids(points: tuple[KnowledgePoint, ...]) -> list[str]:
    seen, duplicates = set(), set()
    for point in points:
        node_id = point.knowledge_point_id
        if node_id in seen:
            duplicates.add(node_id)
        seen.add(node_id)
    return [f"知识点 ID 重复：{node_id}" for node_id in sorted(duplicates)]


def tree_problems(points: tuple[KnowledgePoint, ...], subject: str, grammar_name: str) -> list[str]:
    problems = duplicate_ids(points)
    if problems:
        return problems
    grammar = select_tree_grammar(grammar_name)
    try:
        check_namespace(points, subject)
        check_syntax(points, grammar)
    except TreeGrammarError as exc:
        return [str(exc)]
    problems = chapter_scope_failures(points, grammar)
    problems.extend(f"{point.knowledge_point_id}: ID 须为 <科目>.<...>"
                    for point in points if "." not in point.knowledge_point_id)
    problems.extend(grammar.structural_failures(points))
    return problems


def citation_problems(
    ws: Workspace, points: tuple[KnowledgePoint, ...], ledger: tuple[Material, ...],
) -> list[str]:
    report = check_knowledge_point_citations(points, ledger, root=ws.root, strict=True)
    return [f"{p.knowledge_point_id}.sources[{p.source_index}] ({p.path}): {p.reason}"
            for p in report.problems]


def page_problems(
    ws: Workspace, points: tuple[KnowledgePoint, ...], material: Material,
) -> list[str]:
    relative = material.storage.path
    if relative is None:
        raise ContractError("教材未在本地存储", material.resource_id)
    path = ws.root / relative
    try:
        with path.open("rb") as stream:
            page_count = len(PdfReader(stream).pages)
    except (OSError, ValueError, PyPdfError) as exc:
        raise ContractError(f"无法读取 PDF 页数：{exc}", str(path)) from exc
    problems = []
    for point in points:
        for index, citation in enumerate(point.sources):
            if Path(citation["path"].replace("\\", "/")) != Path(relative):
                continue
            page = citation["locator"].get("page")
            if type(page) is not int or not 1 <= page <= page_count:
                field = f"{point.knowledge_point_id}.sources[{index}].locator.page"
                problems.append(f"{field}: 应为 1..{page_count} 的整数，得到 {page!r}")
    return problems


def old_node_problems(
    points: tuple[KnowledgePoint, ...], old_points: tuple[KnowledgePoint, ...], grammar: str,
) -> list[str]:
    if not old_points:
        return []
    by_id = {point.knowledge_point_id: point for point in points}
    problems = [f"已有节点不得删除或修改：{old.knowledge_point_id}"
                for old in old_points if by_id.get(old.knowledge_point_id) != old]
    if len(by_id) != len(points):
        return problems  # 重复 ID 已由 tree_problems 报出，M4 建不了可学树
    # 按 M4 实际挂法比较叶子：除最长前缀外还有 <科>.<域>.subject 兜底（Astra J4-2 第 2 轮）。
    old_leaves = set(learnable_tree(old_points, grammar).leaves)
    new_leaves = set(learnable_tree(points, grammar).leaves)
    lost = sorted(node_id for node_id in old_leaves - new_leaves if node_id in by_id)
    problems.extend(f"已有叶子不得成为父节点：{node_id}" for node_id in lost)
    return problems
