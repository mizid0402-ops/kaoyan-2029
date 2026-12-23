"""M49 textbook-toc CLI; see contracts/textbook_toc.md ("CLI 与退出码").

Public entry: ``textbook_toc_main``. ``ky textbook-toc <command> [--workspace P]`` with the
commands ``build`` and ``show``. Success prints one JSON line. Exit codes: 0 verified, 4 not
usable yet (``unverified`` / ``no_toc`` / ``incomplete``, or ``show`` with no index; change the
arguments or run again), 2 contract error, 3 lock wait timed out. Error text names only
resource ids, page numbers and problem types: no textbook text, no absolute paths of M49's own.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Callable

from ky.models import ContractError
from ky.textbook_text import LockTimeoutError as TextLockTimeoutError
from ky.workspace import Workspace, load_workspace

from .errors import LockTimeoutError
from .model import STATUS_VERIFIED, TocBuildResult
from .port import build_toc, read_toc

EXIT_DONE = 0
EXIT_CONTRACT_ERROR = 2
EXIT_LOCK_TIMEOUT = 3
EXIT_NOT_USABLE = 4

Handler = Callable[[argparse.Namespace], int]


def _page_spec(text: str) -> tuple[int, int]:
    """``A-B`` or ``N`` into an inclusive interval; range rules are checked by the port."""
    first_text, _, last_text = text.partition("-")
    try:
        first = int(first_text)
        last = int(last_text) if last_text else first
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected A-B or N, got {text!r}") from exc
    return first, last


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ky textbook-toc")
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build")
    show = commands.add_parser("show")
    for sub in (build, show):
        sub.add_argument("--workspace")
        sub.add_argument("--resource", required=True)
    build.add_argument("--toc-pages", type=_page_spec, default=None)
    build.add_argument("--offset", type=int, default=None)
    build.add_argument("--max-seconds", type=float, default=None)
    return parser


def _print_json(payload: object) -> None:
    print(json.dumps(payload, ensure_ascii=False))


def _workspace(args: argparse.Namespace) -> Workspace:
    return load_workspace(args.workspace)


def _check_rows(checks) -> list[dict[str, object]]:
    return [{"title": c.title, "page": c.page, "similarity": c.similarity, "passed": c.passed}
            for c in checks]


def _build_payload(resource_id: str, result: TocBuildResult) -> dict[str, object]:
    index = result.index
    return {
        "resource_id": resource_id,
        "status": result.status,
        "toc_pages": list(index.toc_pages) if index is not None else None,
        "offset": index.offset if index is not None else None,
        "entries": len(index.entries) if index is not None else 0,
        "unresolved": len(index.unresolved) if index is not None else 0,
        "dropped": len(index.dropped) if index is not None else 0,
        "verified": index.verified if index is not None else False,
        "checks": _check_rows(index.checks) if index is not None else [],
        "notes": list(result.notes),
    }


def _run_build(args: argparse.Namespace) -> int:
    result = build_toc(
        _workspace(args), args.resource, toc_pages=args.toc_pages, offset=args.offset,
        max_seconds=args.max_seconds,
    )
    _print_json(_build_payload(args.resource, result))
    return EXIT_DONE if result.status == STATUS_VERIFIED else EXIT_NOT_USABLE


def _run_show(args: argparse.Namespace) -> int:
    index = read_toc(_workspace(args), args.resource)
    if index is None:
        print(f"no index: {args.resource}", file=sys.stderr)
        return EXIT_NOT_USABLE
    _print_json({
        "resource_id": index.resource_id,
        "toc_pages": list(index.toc_pages),
        "offset": index.offset,
        "verified": index.verified,
        "built_at": index.built_at,
        "unresolved": len(index.unresolved),
        "dropped": len(index.dropped),
        "checks": _check_rows(index.checks),
        "entries": [{"title": e.title, "page": e.page, "depth": e.depth} for e in index.entries],
    })
    return EXIT_DONE


_HANDLERS: dict[str, Handler] = {"build": _run_build, "show": _run_show}


def _reconfigure_streams_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def textbook_toc_main(argv=None) -> int:
    _reconfigure_streams_utf8()
    try:
        args = _build_parser().parse_args(argv)
    except SystemExit as exc:
        return EXIT_DONE if exc.code == 0 else EXIT_CONTRACT_ERROR
    try:
        return _HANDLERS[args.command](args)
    except (LockTimeoutError, TextLockTimeoutError) as exc:
        # M48's own recognition lock can time out while a page is being read; same exit code.
        print(f"textbook-toc lock timeout: {exc}", file=sys.stderr)
        return EXIT_LOCK_TIMEOUT
    except ContractError as exc:
        print(f"textbook-toc violation: {exc}", file=sys.stderr)
        return EXIT_CONTRACT_ERROR
