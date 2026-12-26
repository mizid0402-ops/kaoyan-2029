"""goal_web read-only local web viewer (contracts/goal_web.md).

Exports goal_api day loaders, HTML renderer, local HTTP server factory, and CLI entry.
"""

from .cli import goal_web_main
from .loader import DayView, list_subject_days, load_day_view
from .render import render_day_html, render_demo_html
from .server import create_server

__all__ = [
    "DayView", "create_server", "goal_web_main", "list_subject_days",
    "load_day_view", "render_day_html", "render_demo_html",
]
