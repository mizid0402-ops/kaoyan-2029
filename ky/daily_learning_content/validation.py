"""M36 teaching task contracts; see contracts/daily_learning_content.md.

Public port: validate_teaching_citations. Internal ports: validate_saved_tasks
and validate_tasks. SW-LC01 checks headings; this adapter validates task scope,
budgets and actual source locators. The optional slider_seq is checked against the
M54 slider plan (ky.slider_stage.load_slider_plan, read once per validation) only when
a task carries it.
"""

import re
from collections import defaultdict
from datetime import date
from pathlib import Path

from ky.lesson_blocks import check_saved_blocks, fill_blocks, task_blocks
from ky.models import ContractError
from ky.slider_stage import effective_block, load_slider_plan, plan_card_subjects
from ky.workspace import Workspace

from .common import integer, object_fields, text
from .core import heading_violations
from .storage import load_daily_content


SECTIONS = ("学习目标", "知识讲解", "最小例子", "练习", "完成标准")
TASK_FIELDS = {"title", "subject_id", "knowledge_point_ids", "stage_item_index",
               "quantity", "minutes", "citations"}
# 正文、词汇字段和滑块块序号可选；重学任务须与源任务的字段存在性、值一致。
OPTIONAL_TASK_FIELDS = {
    "body", "vocabulary_words", "vocabulary_cards", "lesson_blocks", "slider_seq",
}
REISSUE_FIELDS = {"date", "task_index"}
REISSUE_EQUAL_FIELDS = ("title", "subject_id", "knowledge_point_ids", "stage_item_index",
                        "quantity", "citations")
# §3.5 supplement_of：补缺任务指向来源正式任务；与 reissue_of 互斥。
SUPPLEMENT_FIELDS = {"date", "task_index"}


def validate_body(body: object, path: str) -> None:
    content = text(body, path)
    template = "\n".join("## " + heading for heading in SECTIONS)
    top_level = re.sub(r"(?m)^#{3,6}\s+.*$", "", content)
    unknown, missing = heading_violations(template, top_level, SECTIONS)
    matches = list(re.finditer(r"(?m)^##\s+(.+?)\s*$", content))
    if unknown or missing or [match.group(1) for match in matches] != list(SECTIONS):
        raise ContractError("expected ordered teaching sections", path)
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(content)
        section = content[match.end():end].strip()
        if not section or section == "待确认" or "{{" in section:
            raise ContractError("teaching section must contain actual content", path)


def validate_saved_tasks(tasks: object, *, with_display_names: bool = True) -> None:
    """Validate stored shape without re-reading teaching files on each page view."""
    if not isinstance(tasks, list) or not tasks:
        raise ContractError("expected non-empty tasks", "tasks")
    for index, value in enumerate(tasks):
        field = f"tasks[{index}]"
        required = TASK_FIELDS | ({"knowledge_point_names"} if with_display_names else set())
        fields = required | OPTIONAL_TASK_FIELDS | {"reissue_of", "supplement_of"}
        if not isinstance(value, dict) or not required.issubset(value) or not set(value) <= fields:
            raise ContractError("invalid object fields", field)
        row = value
        if "reissue_of" in row and "supplement_of" in row:
            raise ContractError("reissue_of and supplement_of are mutually exclusive", field)
        if "reissue_of" in row:
            _validate_reissue_of(row["reissue_of"], field + ".reissue_of")
        if "supplement_of" in row:
            _validate_reference(row["supplement_of"], field + ".supplement_of",
                                SUPPLEMENT_FIELDS)
        text(row["title"], field + ".title")
        text(row["subject_id"], field + ".subject_id")
        integer(row["stage_item_index"], field + ".stage_item_index", 0)
        integer(row["quantity"], field + ".quantity")
        integer(row["minutes"], field + ".minutes")
        points = row["knowledge_point_ids"]
        if not isinstance(points, list) or not points:
            raise ContractError("expected knowledge point IDs", field)
        for point in points:
            text(point, field + ".knowledge_point_ids")
        if with_display_names:
            names = row["knowledge_point_names"]
            if not isinstance(names, list) or len(names) != len(points):
                raise ContractError("expected readable knowledge point names", field)
            for name in names:
                text(name, field + ".knowledge_point_names")
        if len(set(points)) != len(points):
            raise ContractError("repeated knowledge point", field)
        if "slider_seq" in row:
            integer(row["slider_seq"], field + ".slider_seq", 0)
        if "vocabulary_words" in row:
            _validate_vocabulary_words(row["vocabulary_words"], field + ".vocabulary_words")
        _validate_saved_content(row, field)
        if not isinstance(row["citations"], list) or not row["citations"]:
            raise ContractError("expected source citations", field + ".citations")
        for citation in row["citations"]:
            citation_fields = {"resource_id", "locator"}
            if with_display_names:
                citation_fields.add("source_title")
            reference = object_fields(citation, citation_fields, field + ".citations")
            text(reference["resource_id"], field + ".citations.resource_id")
            if with_display_names:
                text(reference["source_title"], field + ".citations.source_title")
            validate_locator(reference["locator"], field + ".citations.locator")


def _check_content_exclusivity(task: dict, path: str) -> None:
    if {"body", "vocabulary_cards"} & task.keys():
        raise ContractError("lesson_blocks exclude body and vocabulary_cards", path)


def _validate_saved_content(task: dict, field: str) -> None:
    if "lesson_blocks" in task:
        path = field + ".lesson_blocks"
        _check_content_exclusivity(task, path)
        check_saved_blocks(task["lesson_blocks"], path)
        for entry in task_blocks(task):
            if entry["kind"] != "cards":
                continue
            if entry["card_format"] == "vocabulary_v1":
                _check_card_words(task, entry["payload"]["cards"], path)
            elif "vocabulary_words" in task:
                raise ContractError("non-vocabulary cards exclude vocabulary_words",
                                    field + ".vocabulary_words")
        return
    if "vocabulary_cards" in task:
        _validate_vocabulary_cards(task, field)
    if "body" in task:
        validate_body(task["body"], field + ".body")
    elif "vocabulary_cards" not in task:
        raise ContractError("expected body, cards or lesson_blocks", field)


def _fill_proposal_blocks(tasks: object, context: dict) -> object:
    if not isinstance(tasks, list):
        return tasks  # validate_saved_tasks reports the usual task shape error.
    filled = []
    for index, task in enumerate(tasks):
        if isinstance(task, dict) and "lesson_blocks" in task and "reissue_of" not in task:
            field = f"tasks[{index}]"
            path = field + ".lesson_blocks"
            _check_content_exclusivity(task, path)
            subject = text(task.get("subject_id"), field + ".subject_id")
            layout = context.get("lesson_layouts", {}).get(subject)
            if layout is None:
                raise ContractError("no frozen lesson block layout for this subject", path)
            blocks = object_fields(task["lesson_blocks"], {"schema_version", "entries"}, path)
            if type(blocks["schema_version"]) is not int or blocks["schema_version"] != 1:
                raise ContractError("expected schema_version 1", path + ".schema_version")
            task = {**task, "lesson_blocks": fill_blocks(blocks["entries"], layout, path)}
        filled.append(task)
    return filled


def validate_locator(value: object, path: str) -> dict:
    if not isinstance(value, dict):
        raise ContractError("expected locator", path)
    if value.get("type") == "quote":
        locator = object_fields(value, {"type", "quote"}, path)
        text(locator["quote"], path + ".quote")
    elif value.get("type") == "pages":
        locator = object_fields(value, {"type", "start", "end"}, path)
        start = integer(locator["start"], path + ".start")
        if integer(locator["end"], path + ".end") < start:
            raise ContractError("invalid page interval", path)
    else:
        raise ContractError("expected quote or pages", path)
    return locator


def _validate_reissue_of(value: object, path: str) -> dict:
    """Check the exact reference shape; extra or missing keys are contract errors (§3.5)."""
    return _validate_reference(value, path, REISSUE_FIELDS)


def _validate_reference(value: object, path: str, fields: set[str]) -> dict:
    """Validate one ``{date, task_index}`` reference and return it unchanged."""
    reference = object_fields(value, fields, path)
    raw_date = text(reference["date"], path + ".date")
    try:
        day = date.fromisoformat(raw_date)
    except ValueError as exc:
        raise ContractError("expected ISO date", path + ".date") from exc
    if day.isoformat() != raw_date:
        raise ContractError("expected ISO date", path + ".date")
    integer(reference["task_index"], path + ".task_index", 0)
    return reference


def _proposal_task(task: dict) -> dict:
    """Restore a saved task to its proposal shape for literal comparison.

    Saved records add display-only knowledge_point_names and citation source_title
    (port._add_display_names), so comparing the saved rows directly would report a
    difference even for a verbatim copy. Only those display fields are removed; the
    compared values stay the original Python values, never stringified (§3.5).
    """
    row = {key: value for key, value in task.items() if key != "knowledge_point_names"}
    row["citations"] = [
        {key: value for key, value in citation.items() if key != "source_title"}
        for citation in task["citations"]
    ]
    return row


def _continuation_index(context: dict, source_key: str, reference: dict, path: str) -> int:
    """stage_item_index the alignment table gives a source task of an absorbed stage.

    The table comes from the input snapshot (M37 continuation records, read once), so the
    check uses the same relation the input was built from. A source stage that the current
    stage does not continue keeps the plain "stage differs" rejection.
    """
    relation = context.get("stage_continuation")
    if relation is None or relation["root_key"] != context["stage_key"]:
        raise ContractError("reissue task stage differs from source", path)
    entry = next((row for row in relation["absorbs"] if row["stage_key"] == source_key), None)
    if entry is None:
        raise ContractError("reissue task stage differs from source", path)
    lesson = next((row for row in entry["lessons"]
                   if row["date"] == reference["date"]
                   and row["task_index"] == reference["task_index"]), None)
    if lesson is None:
        raise ContractError("reissue source task has no alignment entry", path)
    return lesson["stage_item_index"]


def _validate_reissue_task(workspace: Workspace, task: dict, context: dict,
                           field: str, contents: dict) -> None:
    """Check a copied task against the referenced day's current effective content (§3.5)."""
    reference = task["reissue_of"]
    path = field + ".reissue_of"
    day = date.fromisoformat(reference["date"])
    if day not in contents:
        contents[day] = load_daily_content(workspace, day)
    content = contents[day]
    if content is None:
        raise ContractError("reissue source day has no formal content", path + ".date")
    index = reference["task_index"]
    if index >= len(content["tasks"]):
        raise ContractError("reissue source task does not exist", path + ".task_index")
    original = _proposal_task(content["tasks"][index])
    if original["subject_id"] != task["subject_id"]:
        raise ContractError("reissue task subject differs from source", path)
    aligned_index = None
    if content["stage_key"] != context["stage_key"]:
        aligned_index = _continuation_index(context, content["stage_key"], reference, path)
        if task["stage_item_index"] != aligned_index:
            raise ContractError("reissue task differs from source",
                                field + ".stage_item_index")
    for name in REISSUE_EQUAL_FIELDS:
        if aligned_index is not None and name == "stage_item_index":
            continue
        if task[name] != original[name]:
            raise ContractError("reissue task differs from source", field + "." + name)
    for name in OPTIONAL_TASK_FIELDS:
        if (name in task) != (name in original):
            raise ContractError("reissue task differs from source", field + "." + name)
        if name in task and task[name] != original[name]:
            raise ContractError("reissue task differs from source", field + "." + name)
    if task["minutes"] > original["minutes"]:
        raise ContractError("reissue minutes exceed source", field + ".minutes")


def _validate_supplement_task(workspace: Workspace, task: dict, context: dict,
                              field: str, day: date | None,
                              contents: dict) -> None:
    """Check a supplement against its source formal task (§3.5).

    The source may live in an ended stage: only its subject and knowledge points
    are reused, the new task is grouped under the current stage item, and it does
    not consume the stage's remaining quantity again.
    """
    reference = task["supplement_of"]
    path = field + ".supplement_of"
    source_day = date.fromisoformat(reference["date"])
    if day is None:
        raise ContractError("supplement tasks need the proposal date", path)
    if source_day > day:
        raise ContractError("supplement source date is after the proposal date",
                            path + ".date")
    if source_day not in contents:
        contents[source_day] = load_daily_content(workspace, source_day)
    content = contents[source_day]
    if content is None:
        raise ContractError("supplement source day has no formal content", path + ".date")
    index = reference["task_index"]
    if index >= len(content["tasks"]):
        raise ContractError("supplement source task does not exist", path + ".task_index")
    original = content["tasks"][index]
    if original["subject_id"] != task["subject_id"]:
        raise ContractError("supplement task subject differs from source", path)
    source_points = set(original["knowledge_point_ids"])
    if not set(task["knowledge_point_ids"]) <= source_points:
        raise ContractError("supplement points are not a subset of the source",
                            field + ".knowledge_point_ids")


def _slider_block(plan: dict, subject_id: str, seq: int, path: str) -> dict:
    """The block ``seq`` of one subject, read from the public plan shape (M54 spec)."""
    for entry in plan["subjects"]:
        if entry["subject_id"] != subject_id:
            continue
        for block in entry["blocks"]:
            if block["seq"] == seq:
                return block
        raise ContractError("slider_seq is outside the subject's blocks", path)
    raise ContractError("subject is not in the slider plan", path)


def _validate_slider_seq(workspace: Workspace, task: dict, context: dict, field: str,
                         plans: dict) -> int:
    """Check a block number against the stage's slider plan (细则 §2.5).

    Only tasks that carry the key get here, so stages without a plan never read M54.
    The plan is read once per validation and shared through ``plans`` (已知缺陷第 2 条).
    Whether the plan is already in effect is M45's question, not M36's (no M53 import).
    """
    path = field + ".slider_seq"
    if "supplement_of" in task:
        raise ContractError("supplement tasks must not carry slider_seq", path)
    stage_key = context["stage_key"]
    if stage_key not in plans:
        plans[stage_key] = load_slider_plan(workspace, stage_key)
    plan = plans[stage_key]
    if plan is None:
        raise ContractError("stage has no slider plan but the task carries slider_seq", path)
    block = _slider_block(plan, task["subject_id"], task["slider_seq"], path)
    if block["stage_item_index"] != task["stage_item_index"]:
        raise ContractError("task stage_item_index differs from the slider block",
                            field + ".stage_item_index")
    # A revision retaining an old no-batch review keeps that task's original scope.
    if ("vocabulary_words" in task
            and task["subject_id"] in plan_card_subjects(plan, workspace.subject_profiles)):
        block = effective_block(plan, task["subject_id"], task["slider_seq"], cards=True)
    return block.get("teaching_item_index", block["stage_item_index"])


def validate_tasks(workspace: Workspace, tasks: object, context: dict,
                   source_texts: dict[str, str], *, day: date | None = None) -> list[dict]:
    tasks = _fill_proposal_blocks(tasks, context)
    validate_saved_tasks(tasks, with_display_names=False)
    if context["blockers"]:
        raise ContractError("; ".join(context["blockers"]), "context.blockers")
    catalog = {point["knowledge_point_id"]: point for point in context["knowledge_points"]}
    sources = {row["resource_id"]: row for row in context["materials"]}
    minutes = defaultdict(int)
    quantities = defaultdict(int)
    reissue_contents: dict[date, dict | None] = {}
    supplement_contents: dict[date, dict | None] = {}
    slider_plans: dict[str, dict | None] = {}
    for index, task in enumerate(tasks):
        field = f"tasks[{index}]"
        item_index = task["stage_item_index"]
        if item_index >= len(context["stage_items"]):
            raise ContractError("unknown stage item", field + ".stage_item_index")
        item = context["stage_items"][item_index]
        subject = task["subject_id"]
        if subject != item["subject_id"] or subject not in context["budget"]:
            raise ContractError("task subject does not match stage", field + ".subject_id")
        if "vocabulary_words" in task:
            profile = workspace.subject_profiles.get(subject)
            if profile is None or "vocabulary" not in profile.features:
                raise ContractError("vocabulary_words require vocabulary feature",
                                    field + ".vocabulary_words")
        if "reissue_of" in task:
            _validate_reissue_task(workspace, task, context, field, reissue_contents)
        if "supplement_of" in task:
            _validate_supplement_task(workspace, task, context, field, day,
                                      supplement_contents)
        if "slider_seq" in task:
            teaching_index = _validate_slider_seq(workspace, task, context, field, slider_plans)
            item = context["stage_items"][teaching_index]
        _validate_points(task, item, catalog, field,
                         require_scope="supplement_of" not in task)
        for citation in task["citations"]:
            _validate_citation(subject, citation, sources, source_texts, field)
        minutes[subject] += task["minutes"]
        if "reissue_of" not in task and "supplement_of" not in task:
            # Reissued and supplement tasks copy a quantity already allocated by
            # the source day; counting them here would double-subtract it.
            # input.stage_context skips the same tasks when it derives
            # remaining_quantity, so the two checks must stay in step (§3.5).
            quantities[item_index] += task["quantity"]
    for subject, used in minutes.items():
        if used > context["budget"][subject]:
            raise ContractError("tasks exceed daily subject budget", f"tasks.{subject}.minutes")
    for index, used in quantities.items():
        if used > context["stage_items"][index]["remaining_quantity"]:
            raise ContractError("tasks exceed remaining stage quantity", f"tasks.{index}.quantity")
    return tasks


def validate_preview_tasks(tasks: object, context: dict,
                           source_texts: dict[str, str], *,
                           with_display_names: bool = False,
                           validate_context: bool = True) -> None:
    """Check a one-day preview without binding its tasks to a confirmed stage."""
    if not isinstance(tasks, list) or not tasks:
        raise ContractError("expected non-empty tasks", "tasks")
    if validate_context and context["blockers"]:
        raise ContractError("; ".join(context["blockers"]), "context.blockers")
    points = ({row["knowledge_point_id"]: row for row in context["knowledge_points"]}
              if validate_context else {})
    sources = ({row["resource_id"]: row for row in context["materials"]}
               if validate_context else {})
    minutes = defaultdict(int)
    for index, value in enumerate(tasks):
        subject, task_minutes = _validate_preview_task(
            value, index, points, sources, source_texts,
            with_display_names=with_display_names, validate_context=validate_context,
        )
        minutes[subject] += task_minutes
    if validate_context:
        for subject, used in minutes.items():
            if subject not in context["budget"] or used > context["budget"][subject]:
                raise ContractError("tasks exceed daily subject budget",
                                    f"tasks.{subject}.minutes")


def _validate_preview_task(value, index, points, sources, source_texts, *,
                           with_display_names, validate_context):
    field = f"tasks[{index}]"
    fields = {"title", "subject_id", "knowledge_point_ids", "minutes", "body", "citations"}
    if with_display_names:
        fields.add("knowledge_point_names")
    task = object_fields(value, fields, field)
    text(task["title"], field + ".title")
    subject = text(task["subject_id"], field + ".subject_id")
    task_minutes = integer(task["minutes"], field + ".minutes")
    identifiers = _validate_preview_points(
        task["knowledge_point_ids"], subject, points, field,
        validate_context=validate_context,
    )
    if with_display_names:
        names = task["knowledge_point_names"]
        if not isinstance(names, list) or len(names) != len(identifiers):
            raise ContractError("expected readable knowledge point names", field)
        for name in names:
            text(name, field + ".knowledge_point_names")
    validate_body(task["body"], field + ".body")
    _validate_preview_citations(
        task["citations"], subject, sources, source_texts, field,
        with_display_names=with_display_names, validate_context=validate_context,
    )
    return subject, task_minutes


def _validate_preview_points(value, subject, points, field, *, validate_context):
    if not isinstance(value, list) or not value:
        raise ContractError("expected knowledge point IDs", field)
    for identifier in value:
        text(identifier, field + ".knowledge_point_ids")
        point = points.get(identifier)
        if (validate_context and (point is None or point["subject_id"] != subject
                                  or not point["day_assessable"])):
            raise ContractError("unknown or non-daily knowledge point",
                                field + ".knowledge_point_ids")
    if len(set(value)) != len(value):
        raise ContractError("repeated knowledge point", field)
    return value


def _validate_preview_citations(value, subject, sources, source_texts, field, *,
                                with_display_names, validate_context):
    if not isinstance(value, list) or not value:
        raise ContractError("expected source citations", field + ".citations")
    for citation in value:
        citation_fields = {"resource_id", "locator"}
        if with_display_names:
            citation_fields.add("source_title")
        reference = object_fields(citation, citation_fields, field + ".citations")
        text(reference["resource_id"], field + ".citations.resource_id")
        if with_display_names:
            text(reference["source_title"], field + ".citations.source_title")
        reference["locator"] = validate_locator(
            reference["locator"], field + ".citations.locator",
        )
        if validate_context:
            _validate_citation(subject, reference, sources, source_texts, field)


def _validate_points(task, item, catalog, field, *, require_scope: bool = True) -> None:
    allowed = item.get("knowledge_point_ids", [])
    for identifier in task["knowledge_point_ids"]:
        point = catalog.get(identifier)
        if (point is None or point["subject_id"] != task["subject_id"]
                or not point["day_assessable"]):
            raise ContractError("unknown or non-daily knowledge point",
                                field + ".knowledge_point_ids")
        if require_scope and allowed and not (
                set([identifier, *point["ancestors"]]) & set(allowed)):
            raise ContractError("knowledge point outside stage scope",
                                field + ".knowledge_point_ids")


def _validate_vocabulary_words(value: object, path: str) -> None:
    if not isinstance(value, list) or not value:
        raise ContractError("expected non-empty vocabulary words", path)
    for word in value:
        text(word, path)
    if len(set(value)) != len(value):
        raise ContractError("repeated vocabulary word", path)


def _validate_vocabulary_cards(task: dict, field: str) -> None:
    if "vocabulary_words" not in task:
        raise ContractError("vocabulary_cards require vocabulary_words",
                            field + ".vocabulary_cards")
    from ky.vocabulary_practice import validate_vocabulary_cards

    validate_vocabulary_cards(task["vocabulary_cards"])
    _check_card_words(task, task["vocabulary_cards"], field + ".vocabulary_cards")


def _check_card_words(task: dict, cards: list[dict], path: str) -> None:
    if "vocabulary_words" not in task:
        raise ContractError("vocabulary cards require vocabulary_words", path)
    words = [card["word"] for card in cards]
    if words != task["vocabulary_words"]:
        raise ContractError("vocabulary cards must match vocabulary_words in order", path)


def _validate_citation(subject, citation, sources, source_texts, field) -> None:
    source = sources.get(citation["resource_id"])
    path = field + ".citations"
    if source is None or not ({subject, "general"} & set(source["subjects"])):
        raise ContractError("unknown or unsuitable teaching source", path)
    locator = citation["locator"]
    if locator["type"] == "pages":
        if source["format"] != "pdf" or locator["end"] > source["page_count"]:
            raise ContractError("page locator outside teaching PDF", path)
        return
    if source["format"] != "text":
        raise ContractError("text quote requires text teaching source", path)
    identifier = citation["resource_id"]
    if identifier not in source_texts:
        raise ContractError("teaching source text unavailable", path)
    if locator["quote"] not in source_texts[identifier]:
        raise ContractError("quote does not occur in teaching source", path)


def validate_teaching_citations(entries: object, sources: object,
                                source_texts: object) -> None:
    """Validate source locations against one M36 catalog snapshot."""
    if not isinstance(entries, list):
        raise ContractError("expected citation entries", "entries")
    if not isinstance(sources, list) or not isinstance(source_texts, dict):
        raise ContractError("expected teaching-source snapshot", "sources")
    catalog = {row["resource_id"]: row for row in sources}
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict) or set(entry) != {"subject_id", "citations"}:
            raise ContractError("invalid citation entry", f"entries[{index}]")
        if not isinstance(entry["citations"], list):
            raise ContractError("expected citations", f"entries[{index}].citations")
        for cite_index, citation in enumerate(entry["citations"]):
            if not isinstance(citation, dict) or set(citation) != {"resource_id", "locator"}:
                raise ContractError("invalid citation", f"entries[{index}].citations[{cite_index}]")
            locator = validate_locator(citation["locator"],
                                       f"entries[{index}].citations[{cite_index}].locator")
            reference = {**citation, "locator": locator}
            _validate_citation(entry["subject_id"], reference, catalog, source_texts,
                               f"entries[{index}]")
