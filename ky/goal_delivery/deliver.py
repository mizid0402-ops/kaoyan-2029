"""goal_delivery write-once delivery and replay (contracts/goal_delivery.md).

Public ports: deliver_day, resume_delivery and read_daily_sheet.
"""

from collections.abc import Mapping
from datetime import date
import json
from pathlib import Path

from ky.goal_daily import DayPlan
from ky.goal_store import prepare_day_plan, resume_goal_unit
from ky.models import ContractError
from ky.unit_landing import (
    FileTarget, LandingConflict, LandingResult, UnitKey, file_item, prepare_unit, resume_unit,
)

from .draft import validate_draft_reply
from .model import DeliveryPaths, DeliveryResult
from .render import render_daily_markdown, render_response_template


def _day_dir(store_root: Path, subject_id: str, day: date) -> Path:
    if not isinstance(store_root, Path):
        raise ContractError("expected a Path", "store_root")
    if not isinstance(subject_id, str) or not subject_id.strip():
        raise ContractError("expected non-empty text", "subject_id")
    if type(day) is not date:
        raise ContractError("expected a date", "day")
    UnitKey("goal", (subject_id, "delivery", day.isoformat()))
    root = store_root.resolve()
    directory = (root / "subjects" / subject_id / "days" / day.isoformat()).resolve()
    if not directory.is_relative_to(root):
        raise ContractError("day directory is outside store root", "subject_id")
    return directory


def _landing_root(store_root: Path, landing_root: Path | None) -> Path:
    if landing_root is not None and not isinstance(landing_root, Path):
        raise ContractError("expected a Path or None", "landing_root")
    return landing_root if landing_root is not None else store_root / "landings"


def _target(store_root: Path) -> FileTarget:
    def resolve(target):
        name = target.get("name")
        if not isinstance(name, str) or Path(name).is_absolute() or ".." in Path(name).parts:
            raise ContractError("invalid target path", "target.name")
        root = store_root.resolve()
        path = (root / name).resolve()
        if not path.is_relative_to(root):
            raise ContractError("target is outside store root", "target.name")
        return path

    return FileTarget(resolve)


def _check_completed(root: Path, unit: UnitKey, target: FileTarget) -> None:
    # M64 skips observation after done.json. WP3 still requires detecting changed delivery files.
    directory = root.joinpath(unit.namespace, *unit.parts)
    if not (directory / "done.json").is_file():
        return
    path = directory / "plan.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ContractError(f"cannot read landing manifest: {exc}", path.as_posix()) from exc
    for index, item in enumerate(manifest["items"]):
        if target.observe(item) != "after":
            raise LandingConflict(f"{target.describe(item)}: completed target changed",
                                  f"{path}.items[{index}]")


def deliver_day(
    store_root: Path, plan: DayPlan, *, draft: Mapping[str, object] | None = None,
    landing_root: Path | None = None, dry_run: bool = False,
) -> DeliveryResult:
    """Freeze a plan and its rendered files in two recoverable landing units."""
    if not isinstance(plan, DayPlan):
        raise ContractError("expected a DayPlan", "plan")
    if draft is not None:
        problems = validate_draft_reply(draft, plan)
        if problems:
            problem = problems[0]
            raise ContractError(f"{problem.code}: {problem.hint}", f"draft.{problem.field}")
    directory = _day_dir(store_root, plan.subject_id, plan.as_of)
    root = _landing_root(store_root, landing_root)
    paths = DeliveryPaths(directory, directory / "plan.json", directory / "sheet.md",
                          directory / "response_template.yaml",
                          directory / "draft_accepted.json" if draft is not None else None)
    content = [(paths.sheet_path, render_daily_markdown(plan, draft=draft)),
               (paths.template_path, render_response_template(plan, draft=draft))]
    if draft is not None:
        draft_text = json.dumps(dict(draft), ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        content.append((paths.draft_path, draft_text))
    target = _target(store_root)
    plan_unit = prepare_day_plan(store_root, plan, landing_root=landing_root)
    _check_completed(root, plan_unit, target)
    resume_goal_unit(store_root, plan_unit, landing_root=landing_root, dry_run=dry_run)
    unit = UnitKey("goal", (plan.subject_id, "delivery", plan.as_of.isoformat()))
    items = [file_item("store", path.relative_to(store_root.resolve()).as_posix(),
                       text.encode("utf-8"), previous=None) for path, text in content]
    prepare_unit(root, unit, items, {"file": target})
    _check_completed(root, unit, target)
    resume_unit(root, unit, {"file": target}, dry_run=dry_run)
    return DeliveryResult(plan.plan_id, plan.subject_id, plan.as_of, plan_unit, unit, paths,
                          "accepted" if draft is not None else "skipped", ())


def resume_delivery(
    store_root: Path, *, subject_id: str, day: date,
    landing_root: Path | None = None, dry_run: bool = False,
) -> tuple[LandingResult, LandingResult]:
    """Replay the frozen plan first and then the frozen delivery."""
    _day_dir(store_root, subject_id, day)
    root = _landing_root(store_root, landing_root)
    target = _target(store_root)
    results = []
    for kind in ("plan", "delivery"):
        unit = UnitKey("goal", (subject_id, kind, day.isoformat()))
        _check_completed(root, unit, target)
        results.append(resume_goal_unit(store_root, unit, landing_root=landing_root,
                                        dry_run=dry_run))
    return tuple(results)


def read_daily_sheet(store_root: Path, *, subject_id: str, day: date) -> str:
    """Read the published UTF-8 daily sheet."""
    directory = _day_dir(store_root, subject_id, day)
    path = directory / "sheet.md"
    if not path.resolve().is_relative_to(directory):
        raise ContractError("sheet is outside day directory", path.as_posix())
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ContractError(f"cannot read daily sheet: {exc}", path.as_posix()) from exc
