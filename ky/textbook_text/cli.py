"""M48 textbook-text CLI; see contracts/textbook_text.md ("CLI 与退出码").

Public entry: ``textbook_text_main``. ``ky textbook-text <command> [--workspace P]`` with the
commands ``outline``, ``search``, ``seed``, ``ensure`` and ``show``. Success prints one JSON
line (``show`` prints the page text). Exit codes: 0 done, 4 some pages missing (run again to
continue), 2 contract error, 3 lock wait timed out. Error text names only resource ids, page
numbers and problem types: no textbook text, no absolute paths of M48's own.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Callable

from ky.models import ContractError
from ky.workspace import Workspace, load_workspace

from .citations import format_pages
from .errors import CODE_BAD_INPUT, LockTimeoutError, TextbookTextError
from .locate import outline_entries, search_pages
from .model import METHOD_OCR, METHOD_TEXT_LAYER, PageResult
from .pages import describe_pages
from .plan import seed_ranges
from .reader import cached_pages, read_page_ranges

EXIT_DONE = 0
EXIT_CONTRACT_ERROR = 2
EXIT_LOCK_TIMEOUT = 3
EXIT_MISSING = 4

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


def _span(interval: tuple[int, int]) -> str:
    return f"{interval[0]}-{interval[1]}"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ky textbook-text")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name: str, *, needs_resource: bool = True) -> argparse.ArgumentParser:
        sub = commands.add_parser(name)
        sub.add_argument("--workspace")
        if needs_resource:
            sub.add_argument("--resource", required=True)
        return sub

    command("outline")
    search = command("search")
    search.add_argument("--phrase", action="append", required=True)
    search.add_argument("--limit", type=int, default=20)
    seed = command("seed", needs_resource=False)
    seed.add_argument("--from-input", required=True, help="a saved M36 input package (JSON)")
    ensure = command("ensure")
    ensure.add_argument("--pages", type=_page_spec, action="append", required=True)
    ensure.add_argument("--max-seconds", type=float, default=None)
    ensure.add_argument("--refresh", action="store_true")
    show = command("show")
    show.add_argument("--pages", type=_page_spec, action="append", required=True)
    return parser


def _print_json(payload: object) -> None:
    print(json.dumps(payload, ensure_ascii=False))


def _workspace(args: argparse.Namespace) -> Workspace:
    return load_workspace(args.workspace)


def _run_outline(args: argparse.Namespace) -> int:
    entries = outline_entries(_workspace(args), args.resource)
    _print_json({
        "resource_id": args.resource,
        "entries": [{"title": e.title, "page": e.page, "depth": e.depth} for e in entries],
    })
    return EXIT_DONE


def _run_search(args: argparse.Namespace) -> int:
    matches = search_pages(_workspace(args), args.resource, args.phrase, limit=args.limit)
    _print_json({
        "resource_id": args.resource,
        "matches": {phrase: list(pages) for phrase, pages in matches.items()},
    })
    return EXIT_DONE


def _read_input_package(path: str) -> object:
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise TextbookTextError(
            f"cannot read the input package ({type(exc).__name__})", "--from-input",
            CODE_BAD_INPUT,
        ) from exc
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise TextbookTextError(
            "the input package is not valid JSON", "--from-input", CODE_BAD_INPUT,
        ) from exc


def _run_seed(args: argparse.Namespace) -> int:
    # The file is read once here; the port gets the loaded object and never touches a file.
    plan = seed_ranges(_read_input_package(args.from_input))
    _print_json({
        "ranges": {
            resource_id: [list(row) for row in rows] for resource_id, rows in plan.ranges.items()
        },
        "skipped": list(plan.skipped),
        "truncated": [list(row) for row in plan.truncated],
        "subject_resources": {
            subject: list(resources) for subject, resources in plan.subject_resources.items()
        },
    })
    return EXIT_DONE


def _ensure_payload(
    args: argparse.Namespace, result: PageResult, seconds: float,
) -> dict[str, object]:
    return {
        "resource_id": args.resource,
        "requested": [_span(interval) for interval in args.pages],
        "done": [page.page for page in result.pages],
        "missing": list(result.missing),
        "failures": [
            {"page": f.page, "reason": f.reason, "detail": f.detail} for f in result.failures
        ],
        "warnings": list(result.warnings),
        "ocr_pages": [p.page for p in result.pages if p.method == METHOD_OCR],
        "text_layer_pages": [p.page for p in result.pages if p.method == METHOD_TEXT_LAYER],
        "seconds": round(seconds, 1),
    }


def _run_ensure(args: argparse.Namespace) -> int:
    started = time.monotonic()
    result = read_page_ranges(
        _workspace(args), args.resource, args.pages,
        max_seconds=args.max_seconds, refresh=args.refresh,
    )
    _print_json(_ensure_payload(args, result, time.monotonic() - started))
    return EXIT_MISSING if result.missing else EXIT_DONE


def _run_show(args: argparse.Namespace) -> int:
    result = cached_pages(_workspace(args), args.resource, args.pages)
    print(format_pages(result.pages))
    if result.missing:
        print(f"not cached: {args.resource} pages {describe_pages(result.missing)}",
              file=sys.stderr)
    return EXIT_MISSING if result.missing else EXIT_DONE


_HANDLERS: dict[str, Handler] = {
    "outline": _run_outline, "search": _run_search, "seed": _run_seed,
    "ensure": _run_ensure, "show": _run_show,
}


def _reconfigure_streams_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def textbook_text_main(argv=None) -> int:
    _reconfigure_streams_utf8()
    try:
        args = _build_parser().parse_args(argv)
    except SystemExit as exc:
        return EXIT_DONE if exc.code == 0 else EXIT_CONTRACT_ERROR
    try:
        return _HANDLERS[args.command](args)
    except LockTimeoutError as exc:
        print(f"textbook-text lock timeout: {exc}", file=sys.stderr)
        return EXIT_LOCK_TIMEOUT
    except ContractError as exc:
        print(f"textbook-text violation: {exc}", file=sys.stderr)
        return EXIT_CONTRACT_ERROR
