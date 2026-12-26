"""goal_web CLI (contracts/goal_web.md).

Public port: goal_web_main.
"""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path
import sys

from ky.models import ContractError

from .loader import list_subject_days, load_day_view
from .render import render_day_html, render_demo_html
from .server import create_server


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ky goal-web")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve")
    serve.add_argument("--store-root", type=Path, required=True)
    serve.add_argument("--subject", required=True)
    serve.add_argument("--day")
    serve.add_argument("--port", type=int, default=8760)
    render = commands.add_parser("render")
    render.add_argument("--store-root", type=Path, required=True)
    render.add_argument("--subject", required=True)
    render.add_argument("--day", required=True)
    render.add_argument("--out", type=Path, required=True)
    demo = commands.add_parser("render-demo")
    demo.add_argument("--store-root", type=Path, required=True)
    demo.add_argument("--subject", required=True)
    demo.add_argument("--day")
    demo.add_argument("--out", type=Path, required=True)
    return parser


def _parse_day(raw: str) -> date:
    try:
        parsed = date.fromisoformat(raw)
    except ValueError as exc:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", "day") from exc
    if parsed.isoformat() != raw:
        raise ContractError("expected an ISO date (YYYY-MM-DD)", "day")
    return parsed


def goal_web_main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    try:
        if args.command == "render":
            day = _parse_day(args.day)
            days = list_subject_days(args.store_root, subject_id=args.subject)
            view = load_day_view(args.store_root, subject_id=args.subject, day=day)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(render_day_html(view, days=days), encoding="utf-8")
            print(f"已导出 {args.out}")
            return 0
        if args.command == "render-demo":
            days = list_subject_days(args.store_root, subject_id=args.subject)
            if not days:
                raise ContractError("no days found for demo export", args.subject)
            default_day = None if args.day is None else _parse_day(args.day)
            views = [load_day_view(args.store_root, subject_id=args.subject, day=d) for d in days]
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(render_demo_html(views, default_day=default_day), encoding="utf-8")
            print(f"已导出演示站 {args.out}（共 {len(views)} 天）")
            return 0
        day = None if args.day is None else _parse_day(args.day)
        server = create_server(
            args.store_root, subject_id=args.subject, default_day=day, port=args.port,
        )
        host, bound_port = server.server_address[:2]
        print(f"goal-web 只读服务已启动：http://{host}:{bound_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    except ContractError as exc:
        print(str(exc), file=sys.stderr)
        return 2
