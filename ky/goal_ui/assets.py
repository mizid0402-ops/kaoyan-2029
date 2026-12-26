"""goal_ui controlled static asset reader and offline HTML bundler (contracts/goal_ui.md).

Public ports: list_assets, read_asset, asset_content_type, render_inline_html.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ky.models import ContractError

_UI_ROOT = Path(__file__).resolve().parent

_SCRIPT_FILES: tuple[str, ...] = (
    "scripts/data_source.js",
    "scripts/marks.js",
    "scripts/views.js",
    "scripts/app.js",
)

_ASSETS: dict[str, str] = {
    "index.html": "text/html; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    "scripts/data_source.js": "application/javascript; charset=utf-8",
    "scripts/marks.js": "application/javascript; charset=utf-8",
    "scripts/views.js": "application/javascript; charset=utf-8",
    "scripts/app.js": "application/javascript; charset=utf-8",
}


def list_assets() -> tuple[str, ...]:
    """Return the fixed list of public frontend asset names."""
    return tuple(_ASSETS.keys())


def asset_content_type(name: str) -> str:
    """Return the UTF-8 MIME Content-Type for a registered frontend asset."""
    if not isinstance(name, str) or name not in _ASSETS:
        raise ContractError("unknown frontend asset", f"goal_ui:{name}")
    return _ASSETS[name]


def read_asset(name: str) -> bytes:
    """Read raw UTF-8 bytes of one registered frontend asset."""
    if not isinstance(name, str) or name not in _ASSETS:
        raise ContractError("unknown frontend asset", f"goal_ui:{name}")
    target = _UI_ROOT / name
    try:
        return target.read_bytes()
    except OSError as exc:
        raise ContractError(f"cannot read frontend asset: {exc}", target.as_posix()) from exc


def _safe_inline_json(payload: Any) -> str:
    """Serialize JSON safely for embedding inside an HTML <script> tag."""
    return (
        json.dumps(payload, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def _safe_inline_script(source: str) -> str:
    """Prevent accidental </script> termination when inlining JS."""
    return source.replace("</script", "<\\/script")


def render_inline_html(
    *,
    context: dict[str, object],
    days_payload: dict[str, object],
    day_payload: dict[str, object],
    day_payloads: dict[str, dict[str, object]] | None = None,
) -> str:
    """Bundle the shared goal_ui shell, CSS, JS and embedded JSON into one offline HTML file."""
    css_text = read_asset("style.css").decode("utf-8")
    scripts_html = "\n".join(
        f"<script>\n{_safe_inline_script(read_asset(path).decode('utf-8'))}\n</script>"
        for path in _SCRIPT_FILES
    )
    is_demo = day_payloads is not None
    embedded: dict[str, object] = {
        "mode": "demo" if is_demo else "offline",
        "context": context,
        "days": days_payload,
        "day_payload": day_payload,
    }
    if day_payloads is not None:
        embedded["day_payloads"] = day_payloads
    subject = str(context.get("subject_id", ""))
    day_str = str(day_payload.get("day", ""))
    if is_demo:
        title = f"TELOS · {subject} 在线演示" if subject else "TELOS · 在线演示"
    else:
        title = f"{subject} · {day_str} · 学习记录" if subject and day_str else "学习记录"
    return (
        "<!doctype html>\n"
        "<html lang='zh-CN'>\n"
        "<head>\n"
        "  <meta charset='utf-8'>\n"
        "  <meta name='viewport' content='width=device-width, initial-scale=1'>\n"
        f"  <title>{title}</title>\n"
        f"  <style>\n{css_text}\n  </style>\n"
        "</head>\n"
        "<body>\n"
        "  <div id='app'></div>\n"
        f"  <script>window.__GOAL_EMBEDDED__ = {_safe_inline_json(embedded)};</script>\n"
        f"{scripts_html}\n"
        "</body>\n"
        "</html>\n"
    )
