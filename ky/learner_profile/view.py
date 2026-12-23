"""learner_profile read-only aggregation (contracts/learner_profile.md).

Public interface: load_profile_view. Sources retain their fact/derived distinction.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from ky.diagnostics import list_sessions
from ky.knowledge import load_knowledge_points
from ky.learning_notes import load_notes
from ky.learning_record_scope import visible_learning_notes
from ky.mastery import subject_mastery
from ky.models import ContractError
from ky.requirement_graph import RequirementGraph
from ky.storage import load_review_queue
from ky.vocabulary_review import confirmed_batches, word_events_between
from ky.workspace import Workspace

from .model import ProfileSourceView, ProfileView, SubjectFacts, _day, _identifier
from .store import load_profile_facts


def _learning_notes(workspace: Workspace, as_of: date) -> ProfileSourceView:
    if workspace.learning_notes is None:
        return ProfileSourceView("learning_notes", "fact", "unavailable", {})
    notes = visible_learning_notes(workspace, load_notes(workspace, through=as_of))
    notes = sorted(notes, key=lambda row: (row["recorded_on"], row["note_id"]), reverse=True)
    return ProfileSourceView("learning_notes", "fact", "available", {
        "visible_count": len(notes),
        "latest_recorded_on": notes[0]["recorded_on"] if notes else None,
        "recent_notes": [
            {key: note[key] for key in ("note_id", "recorded_on", "original_text")}
            for note in notes[:5]
        ],
    })


def _diagnostics(workspace: Workspace, subject_id: str, as_of: date) -> ProfileSourceView:
    if workspace.diagnostics is None:
        return ProfileSourceView("diagnostics", "fact", "unavailable", {})
    sessions = [session for session in list_sessions(workspace, as_of=as_of)
                if subject_id in session["subjects"]]
    latest = sessions[0] if sessions else None
    return ProfileSourceView("diagnostics", "fact", "available", {
        "session_count": len(sessions),
        "latest_session_id": latest["session_id"] if latest else None,
        "latest_status": latest["status"] if latest else None,
        "latest_created_on": latest["created_on"] if latest else None,
    })


def _vocabulary(workspace: Workspace, subject_id: str, as_of: date) -> ProfileSourceView:
    if workspace.vocabulary_review is None:
        return ProfileSourceView("vocabulary_review", "fact", "unavailable", {})
    batches = confirmed_batches(workspace, subject_id)
    batches = [batch for batch in batches if batch["date"] <= as_of.isoformat()]
    events = word_events_between(workspace, subject_id, date.min, as_of)
    return ProfileSourceView("vocabulary_review", "fact", "available", {
        "confirmed_batch_count": len(batches),
        "event_count": len(events),
        "latest_event_on": max((event["date"] for event in events), default=None),
    })


def _mastery(workspace: Workspace, subject_id: str) -> ProfileSourceView:
    queue = workspace.review_queue
    profile = workspace.subject_profiles.get(subject_id)
    if (queue is None or not queue.exists() or profile is None
            or subject_id not in workspace.knowledge_trees):
        return ProfileSourceView("mastery_snapshot", "derived", "unavailable", {})
    items = load_review_queue(queue)
    points = load_knowledge_points(workspace.require(f"reference.knowledge_trees.{subject_id}"))
    mastery = subject_mastery(
        subject_id, points, profile.tree_grammar, items, weights=None, past_question_passed=(),
    )
    return ProfileSourceView("mastery_snapshot", "derived", "available", {
        "level_counts": mastery["counts"],
        "item_count": sum(item.subject_id == subject_id for item in items),
        "derived_notice": "derived_from_review_queue_not_m82_pass",
    })


def load_profile_view(
    workspace: Workspace, *, subject_id: str, as_of: date,
    graph: RequirementGraph | None = None, profile_root: Path | None = None,
) -> ProfileView:
    """Aggregate public read ports without creating files or retaining a cache."""
    if not isinstance(workspace, Workspace):
        raise ContractError("expected a Workspace", "workspace")
    _identifier(subject_id, "subject_id")
    _day(as_of, "as_of")
    if graph is not None:
        if not isinstance(graph, RequirementGraph):
            raise ContractError("expected a RequirementGraph", "graph")
        if graph.subject_id != subject_id:
            raise ContractError("subject does not match subject_id", "graph.subject_id")
    if profile_root is not None and not isinstance(profile_root, Path):
        raise ContractError("expected a Path or None", "profile_root")
    if profile_root is None and workspace.learner_profile is not None:
        profile_root = workspace.write_target("state.learner_profile")
    facts = SubjectFacts(subject_id, as_of, (), ())
    if profile_root is not None:
        facts = load_profile_facts(
            profile_root, subject_id=subject_id, as_of=as_of, graph=graph,
        )
    return ProfileView(subject_id, as_of, facts, (
        _learning_notes(workspace, as_of),
        _diagnostics(workspace, subject_id, as_of),
        _vocabulary(workspace, subject_id, as_of),
        _mastery(workspace, subject_id),
    ))
