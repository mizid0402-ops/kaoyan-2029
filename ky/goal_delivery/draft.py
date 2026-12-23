"""goal_delivery drafting adapter (contracts/goal_delivery.md).

Public ports: build_draft_spec, build_draft_payload, validate_draft_reply,
prepare_draft_pack and run_or_collect_draft.
"""

from collections.abc import Mapping

from ky.ai_draft import (
    DraftOutcome, Pack, Problem, TaskSpec, collect_result, prepare_pack, resolve_executor,
    run_pack,
)
from ky.goal_daily import DayPlan, day_plan_to_mapping
from ky.models import ContractError
from ky.unit_landing import UnitKey
from ky.workspace import Workspace


LESSON_BLOCK_ORDER = ("concept", "principle", "worked_example", "transfer_and_pitfalls")


def build_draft_spec() -> TaskSpec:
    """Describe the reply structure shared by manual and model executors."""
    text = {"type": "string", "minLength": 1}
    fields = {name: text for name in (
        "requirement_id", "variant_id", "prompt", "pass_criterion",
    )}
    fields["lesson_blocks"] = {
        "type": "array", "minItems": 4, "maxItems": 4,
        "items": False,
        "prefixItems": [{
            "type": "object", "required": ["id", "content"], "additionalProperties": False,
            "properties": {"id": {"const": identifier}, "content": text},
        } for identifier in LESSON_BLOCK_ORDER],
    }
    fields["probe_prompts"] = {
        "type": "array", "items": {
            "type": "object", "required": ["requirement_id", "prompt"],
            "properties": {"requirement_id": text, "prompt": text},
        },
    }
    return TaskSpec(
        kind="goal_daily_sheet",
        instructions=(
            "依据只读计划，面向零基础学习者逐项起草自足的中文教学内容，默认未学过对应章节，"
            "禁止要求自行回教材查定义。原样保留 plan_id 与全部 requirement_id，每个要求恰好"
            "一项。每项 lesson_blocks 必须依次提供 concept（从 0 讲清概念、直觉与为什么需要"
            "它）、principle（核心原理与解题步骤，紧扣 practice_spec 的动作、条件和通过锚点）、"
            "worked_example（完整逐步演算的示范例题，不得复用当天练习题，也不可与自测题仅换"
            "个别选项或照搬同一场景）、"
            "transfer_and_pitfalls（不同侧重点的延伸思路与常见易错点）四块，每块仅含 id 和"
            "非空白 content。另提供 variant_id（避开 pass_gap.avoid_variant_ids）、prompt"
            "（变式练习题干，必须换全新业务场景、数据或设问角度以独立检测掌握度）、"
            "pass_criterion（含答案步骤与核对标准），遵守 pass_gap。中文正则优先写 "
            "\\u4e00-\\u9fa5，避免生僻字影响阅读。"
            "diagnostic_split 必须为 probes 中每个 requirement_id 提供 probe_prompts。"
            "仅交一个 JSON 对象。"
        ),
        schema={
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object", "required": ["plan_id", "items"],
            "properties": {"plan_id": text, "items": {"type": "array", "items": {
                "type": "object", "required": [
                    "requirement_id", "lesson_blocks", "variant_id", "prompt", "pass_criterion",
                ], "properties": fields,
            }}},
        },
        example={"plan_id": "<input.plan_id>", "items": [{
            "requirement_id": "<input.training_items[].requirement_id>",
            "lesson_blocks": [
                {"id": "concept", "content": "从 0 解释概念、直觉与用途"},
                {"id": "principle", "content": "结合动作、条件和通过锚点说明原理与步骤"},
                {"id": "worked_example", "content": "使用独立示范例题，完整逐步演算"},
                {"id": "transfer_and_pitfalls", "content": "给出不同侧重点的延伸思路与易错点"},
            ],
            "variant_id": "fresh-variant", "prompt": "给出变式练习题干",
            "pass_criterion": "给出答案步骤与可核对的通过标准",
            "probe_prompts": [{"requirement_id": "<probe.requirement_id>",
                               "prompt": "给出探针题干"}],
        }]},
    )


def build_draft_payload(plan: DayPlan) -> dict[str, object]:
    """Return a detached JSON-ready view of the plan's training requirements."""
    mapping = day_plan_to_mapping(plan)
    keys = ("requirement_id", "knowledge_point_id", "channel", "kind",
            "estimated_minutes", "practice_spec")
    return {
        "plan_id": plan.plan_id, "subject_id": plan.subject_id,
        "as_of": plan.as_of.isoformat(), "current_stage_id": plan.current_stage_id,
        "training_items": [{key: row[key] for key in keys}
                           for row in mapping["training_items"]],
    }


def _rows(
    raw: object, expected: set[str], fields: tuple[str, ...], path: str,
) -> list[Problem]:
    if not isinstance(raw, list):
        return [Problem("not_list", path, "须为列表")]
    problems = []
    seen = set()
    for index, row in enumerate(raw):
        item_path = f"{path}[{index}]"
        if not isinstance(row, Mapping):
            problems.append(Problem("not_mapping", item_path, "须为映射"))
            continue
        for field in fields:
            value = row.get(field)
            if not isinstance(value, str) or not value.strip():
                problems.append(Problem("empty_text", f"{item_path}.{field}", "须为非空白字符串"))
        identifier = row.get("requirement_id")
        if not isinstance(identifier, str) or not identifier.strip():
            continue
        field_path = f"{item_path}.requirement_id"
        if identifier not in expected:
            problems.append(Problem("extra_item", field_path, "计划中没有此要求"))
        if identifier in seen:
            problems.append(Problem("duplicate_item", field_path, "要求不得重复"))
        seen.add(identifier)
    for identifier in sorted(expected - seen):
        problems.append(Problem("missing_item", path, f"缺少要求 {identifier}"))
    if len(raw) != len(expected):
        problems.append(Problem("item_count", path, "条目数必须与计划一致"))
    return problems


def _lesson_blocks(raw: object, path: str) -> list[Problem]:
    if not isinstance(raw, list):
        return [Problem("not_list", path, "须为列表")]
    problems = []
    identifiers = []
    for index, row in enumerate(raw):
        item_path = f"{path}[{index}]"
        if not isinstance(row, Mapping):
            problems.append(Problem("not_mapping", item_path, "须为映射"))
            identifiers.append(None)
            continue
        identifiers.append(row.get("id"))
        for key in row:
            if key not in ("id", "content"):
                problems.append(Problem("unknown_key", f"{item_path}.{key}", "未知字段"))
        for field in ("id", "content"):
            value = row.get(field)
            if not isinstance(value, str) or not value.strip():
                problems.append(Problem("empty_text", f"{item_path}.{field}", "须为非空白字符串"))
    if tuple(identifiers) != LESSON_BLOCK_ORDER:
        problems.append(Problem("lesson_block_order", path, "须按固定顺序提供四个教学板块"))
    return problems


def validate_draft_reply(reply: Mapping[str, object], plan: DayPlan) -> list[Problem]:
    """Validate identities, lesson blocks, variant exclusions and diagnostic probes."""
    if not isinstance(plan, DayPlan):
        raise ContractError("expected a DayPlan", "plan")
    if not isinstance(reply, Mapping):
        return [Problem("not_mapping", "reply", "回件须为映射")]
    problems = []
    if reply.get("plan_id") != plan.plan_id:
        problems.append(Problem("plan_id_mismatch", "plan_id", "必须与计划 ID 严格一致"))
    expected = {item.requirement_id: item for item in plan.training_items}
    raw_items = reply.get("items")
    problems.extend(_rows(
        raw_items, set(expected),
        ("requirement_id", "variant_id", "prompt", "pass_criterion"), "items",
    ))
    if not isinstance(raw_items, list):
        return problems
    for index, row in enumerate(raw_items):
        if not isinstance(row, Mapping):
            continue
        path = f"items[{index}]"
        problems.extend(_lesson_blocks(row.get("lesson_blocks"), f"{path}.lesson_blocks"))
        identifier = row.get("requirement_id")
        if not isinstance(identifier, str) or identifier not in expected:
            continue
        spec = expected[identifier].practice_spec
        variant = row.get("variant_id")
        if isinstance(variant, str) and variant.strip() in spec.pass_gap.avoid_variant_ids:
            problems.append(Problem("reused_avoid_variant", f"{path}.variant_id",
                                    "须使用未列入 avoid_variant_ids 的变式"))
        if spec.mode == "diagnostic_split":
            problems.extend(_rows(
                row.get("probe_prompts"), {probe.requirement_id for probe in spec.probes},
                ("requirement_id", "prompt"), f"{path}.probe_prompts",
            ))
    return problems


def prepare_draft_pack(workspace: Workspace, plan: DayPlan) -> Pack:
    """Prepare a stable subject/day M74 pack."""
    payload = build_draft_payload(plan)
    # UnitKey applies the same safe directory-segment contract as delivery landing.
    UnitKey("goal", (plan.subject_id, plan.as_of.isoformat()))
    if not isinstance(workspace, Workspace):
        raise ContractError("expected a Workspace", "workspace")
    return prepare_pack(
        workspace, pack_id=f"goal-{plan.subject_id}-{plan.as_of.isoformat()}",
        spec=build_draft_spec(), payload=payload,
    )


def run_or_collect_draft(
    workspace: Workspace, plan: DayPlan, *, pack: Pack,
    executor_override: str | None = None, manual_only: bool = False,
) -> DraftOutcome:
    """Collect manual replies or use the workspace-selected M74 executor."""
    if not isinstance(workspace, Workspace):
        raise ContractError("expected a Workspace", "workspace")
    if not isinstance(plan, DayPlan):
        raise ContractError("expected a DayPlan", "plan")
    if not isinstance(pack, Pack):
        raise ContractError("expected a Pack", "pack")
    if manual_only:
        if executor_override is not None:
            raise ContractError("executor_override cannot be combined with manual_only",
                                "executor_override")
        return collect_result(pack, validate=lambda reply: validate_draft_reply(reply, plan))
    executor = resolve_executor(workspace, "goal_daily_sheet", override=executor_override)
    return run_pack(pack, executor, validate=lambda reply: validate_draft_reply(reply, plan))
