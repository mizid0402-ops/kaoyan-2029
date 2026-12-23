"""M74 OpenAI-compatible executor (contracts/ai_draft.md); internal, no public ports."""

from .http import post
from .models import Executor, Pack, Problem, TransportFailure
from .template import dialogue_task


def run(executor: Executor, pack: Pack, problems: tuple[Problem, ...], key: str | None) -> str:
    system, user = dialogue_task(pack, problems)
    body = {
        "model": executor.profile["model"],
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    if "max_tokens" in executor.profile:
        body["max_tokens"] = executor.profile["max_tokens"]
    headers = {"Authorization": f"Bearer {key}"} if key is not None else {}
    data = post(executor, "/chat/completions", body, headers)
    try:
        choice = data["choices"][0]
        if choice.get("finish_reason") == "length":
            raise TransportFailure("truncated")
        text = choice["message"]["content"]
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise TransportFailure("no_result") from exc
    if not isinstance(text, str) or not text:
        raise TransportFailure("no_result")
    return text
