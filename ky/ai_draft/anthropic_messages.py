"""M74 Anthropic-compatible executor (contracts/ai_draft.md); internal, no public ports."""

from .http import post
from .models import Executor, Pack, Problem, TransportFailure
from .template import dialogue_task


def run(executor: Executor, pack: Pack, problems: tuple[Problem, ...], key: str | None) -> str:
    system, user = dialogue_task(pack, problems)
    body = {
        "model": executor.profile["model"],
        "max_tokens": executor.profile["max_tokens"],
        "system": system,
        "messages": [{"role": "user", "content": user}],
    }
    headers = {"anthropic-version": "2023-06-01"}
    if key is not None:
        headers["x-api-key"] = key
    data = post(executor, "/messages", body, headers)
    if data.get("stop_reason") == "max_tokens":
        raise TransportFailure("truncated")
    try:
        text = "".join(block["text"] for block in data["content"] if block["type"] == "text")
    except (KeyError, TypeError) as exc:
        raise TransportFailure("no_result") from exc
    if not text:
        raise TransportFailure("no_result")
    return text
