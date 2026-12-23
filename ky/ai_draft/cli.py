"""M74 read-only CLI (contracts/ai_draft.md); public entry point: ai_draft_main."""

import argparse
import os
import sys

from ky.models import ContractError
from ky.workspace import load_workspace

from . import AiDraftProblems, load_profiles
from .profiles import select_executor


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ky ai-draft", description="查看 AI 起草执行档")
    actions = parser.add_subparsers(dest="action", required=True)
    show = actions.add_parser("show")
    show.add_argument("--task", metavar="KIND")
    show.add_argument("--workspace", metavar="REG")
    return parser


def _processing(value: str) -> str:
    return "外发（remote）" if value == "remote" else "本机（local）"


def _show(args: argparse.Namespace) -> None:
    ws = load_workspace(args.workspace)
    profiles = load_profiles(ws)
    print(f"执行档文件：{ws.ai_draft_profiles or '未登记'}")
    print(f"default：{profiles.default or '未配置'}")
    for name, profile in sorted(profiles.profiles.items()):
        description = f"{name}：{profile['type']}；{_processing(profile['processing'])}"
        if env := profile.get("api_key_env"):
            state = "已设置" if env in os.environ else "未设置"
            description += f"；密钥环境变量 {env}：{state}"
        elif profile["type"] != "command":
            description += "；密钥环境变量：未设置（未指定）"
        print(description)
    if args.task is not None:
        executor = select_executor(ws, args.task, None, profiles)
        print(f"任务 {args.task}：{executor.name}；{_processing(executor.processing)}"
              "；未被 local_only 拒绝")
        if executor.unconfigured:
            print("未配置执行档：可以手填，或在执行档文件里配置")


def ai_draft_main(argv: list[str]) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    try:
        _show(args)
    except AiDraftProblems as exc:
        print(exc, file=sys.stderr)
        return 1
    except (ContractError, OSError, UnicodeError) as exc:
        print(exc, file=sys.stderr)
        return 2
    return 0
