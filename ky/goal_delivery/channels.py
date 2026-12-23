"""goal_delivery read-only study channels (contracts/goal_delivery.md).

Public port: load_channel_candidates.
"""

from datetime import date

from ky.goal_daily import ChannelItem
from ky.models import ContractError
from ky.storage.review_shards import ReviewShardStore
from ky.vocabulary_review import review_candidates
from ky.workspace import Workspace


def load_channel_candidates(
    workspace: Workspace, *, subject_id: str, as_of: date,
    card_subject_id: str | None = None, card_minutes: int = 10,
) -> tuple[tuple[ChannelItem, ...], tuple[ChannelItem, ...]]:
    """Read due review and card candidates without changing either source."""
    if not isinstance(workspace, Workspace):
        raise ContractError("expected a Workspace", "workspace")
    if not isinstance(subject_id, str) or not subject_id.strip():
        raise ContractError("expected non-empty text", "subject_id")
    if type(as_of) is not date:
        raise ContractError("expected a date", "as_of")
    if card_subject_id is not None and (
        not isinstance(card_subject_id, str) or not card_subject_id.strip()
    ):
        raise ContractError("expected non-empty text or None", "card_subject_id")
    if type(card_minutes) is not int or card_minutes < 1:
        raise ContractError("expected an integer >= 1", "card_minutes")

    review_items = ()
    if workspace.review_queue is not None:
        store = ReviewShardStore(workspace.write_target("state.review_queue"))
        if store.root.exists() and not store.root.is_dir():
            raise ContractError("review queue path is not a directory", store.root.as_posix())
        if store.manifest_path.exists():
            items = store.load()
            review_items = tuple(
                ChannelItem(item.review_id, "fsrs_review", item.estimated_minutes)
                for item in sorted(items, key=lambda row: (row.due_date, row.review_id))
                if item.subject_id == subject_id and item.state == "queued" and item.due_date <= as_of
            )

    target_subject = card_subject_id if card_subject_id is not None else subject_id
    card_items = ()
    if workspace.vocabulary_review is not None and target_subject in workspace.subject_profiles:
        candidates = review_candidates(workspace, target_subject, day=as_of)
        if candidates:
            card_items = (ChannelItem(
                f"cards:{target_subject}:{as_of.isoformat()}", "card_review", card_minutes,
            ),)
    return review_items, card_items
