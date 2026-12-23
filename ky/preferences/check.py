"""M63 configuration check (``contracts/preferences.md``).

Public interfaces: ``ConfigFinding``, ``check_config``.
"""

from __future__ import annotations

from dataclasses import dataclass

from ky.models import ContractError
from ky.workspace import Workspace

from .port import load_preferences


@dataclass(frozen=True)
class ConfigFinding:
    field: str
    problem: str


def check_config(workspace: Workspace) -> tuple[ConfigFinding, ...]:
    """Collect preference and missing reference registrations in checklist order."""
    findings: list[ConfigFinding] = []
    if workspace.preferences is None:
        findings.append(ConfigFinding(
            "settings.preferences",
            "没有登记个人偏好文件；复制 `examples/preferences.yaml` 改好后"
            "在注册表 `settings.preferences` 登记",
        ))
    else:
        try:
            load_preferences(workspace)
        except ContractError as exc:
            findings.append(ConfigFinding(exc.path, f"个人偏好无效，请修正：{exc.message}"))

    lessons = {
        subject: profile for subject, profile in workspace.subject_profiles.items()
        if profile.study_mode == "lesson"
    }
    for subject in lessons:
        if subject not in workspace.knowledge_trees:
            findings.append(ConfigFinding(
                f"reference.knowledge_trees.{subject}", "缺少知识树；请在注册表登记该科知识树",
            ))
    for subject, profile in lessons.items():
        if profile.question_source == "full_exam" and subject not in workspace.exam_indexes:
            findings.append(ConfigFinding(
                f"reference.exam_indexes.{subject}",
                "缺少真题索引；请登记该科索引，没有真题就把 `question_source` 改成 "
                "`partial_recall` 或 `textbook_only`",
            ))
    return tuple(findings)
