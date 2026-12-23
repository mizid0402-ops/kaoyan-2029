"""M74 HTTP transport (contracts/ai_draft.md); internal, no public ports."""

import os

from ky.models import ContractError

from .models import Executor, TransportFailure


def api_key(executor: Executor) -> str | None:
    env = executor.profile.get("api_key_env")
    if env is None:
        return None
    key = os.environ.get(env)
    if key is None:
        raise ContractError(f"环境变量 {env} 未设置", f"profiles.{executor.name}.api_key_env")
    return key


def post(executor: Executor, endpoint: str, body: dict, headers: dict) -> dict:
    # Imported here: every `ky` command loads this module, and importing requests can print
    # a dependency warning to stderr that baseline-output CLI tests compare byte for byte.
    import requests

    profile = executor.profile
    url = profile["base_url"].rstrip("/") + endpoint
    try:
        # A redirect can resend the input, so D13 treats it as a non-2xx failure.
        response = requests.post(url, json=body, headers=headers,
                                 timeout=profile["timeout_seconds"], allow_redirects=False)
    except requests.Timeout as exc:
        raise TransportFailure("timeout") from exc
    except (requests.ConnectionError, requests.exceptions.ChunkedEncodingError) as exc:
        raise TransportFailure("connection") from exc
    except requests.RequestException as exc:
        raise ContractError("HTTP 请求配置无效", f"profiles.{executor.name}") from exc
    if not 200 <= response.status_code < 300:
        raise TransportFailure(f"http_{response.status_code}")
    try:
        data = response.json()
    except requests.exceptions.JSONDecodeError as exc:
        raise TransportFailure("no_result") from exc
    if not isinstance(data, dict):
        raise TransportFailure("no_result")
    return data
