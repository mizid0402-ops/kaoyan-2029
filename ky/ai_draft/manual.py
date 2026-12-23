"""M74 manual executor (contracts/ai_draft.md); internal, no public ports."""

from .models import DraftOutcome, Pack
from .storage import reply_path, write_attempt


def await_result(pack: Pack, number: int, attempts: int) -> DraftOutcome:
    reply = reply_path(pack, number)
    if not reply.with_name("TASK.md").is_file():
        write_attempt(pack, number)
    return DraftOutcome("awaiting_result", None, (), attempts, "manual", reply)
