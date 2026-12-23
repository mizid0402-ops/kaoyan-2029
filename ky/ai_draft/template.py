"""M74 shared task instructions (contracts/ai_draft.md); internal rendering only."""

import json
from dataclasses import asdict
from pathlib import Path

from .models import Pack, Problem

_TASK = """## 输入与格式

{sources}

## 交件要求

只交一个 JSON 对象，不要解释文字；做不了就交 {{"stop": "原因"}}。
{correction}

## 交件方式

{delivery}
"""
_SOURCES = (
    "输入在 `input.json`；输出必须符合 `output.schema.json`；"
    "`example.json` 是一个完整合法的例子。"
)
_CORRECTION = "\n上一次回件的问题在 `error.json`，按其中 `hint` 修改后重交。"


def json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def file_task(pack: Pack, reply: Path, problems: tuple[Problem, ...]) -> str:
    delivery = f"把结果写到 `{reply}`，只写这一个文件，不要改别的文件，不要运行其他命令。"
    tail = _TASK.format(sources=_SOURCES, correction=_CORRECTION if problems else "",
                        delivery=delivery)
    return f"## 你要做什么\n\n{pack.spec.instructions}\n\n{tail}"


def dialogue_task(pack: Pack, problems: tuple[Problem, ...]) -> tuple[str, str]:
    sources = (
        "以下是输入、必须符合的输出格式和完整合法的例子。\n\n"
        f"输入：\n{json_text(dict(pack.payload))}\n\n"
        f"输出格式：\n{json_text(dict(pack.spec.schema))}\n\n"
        f"例子：\n{json_text(dict(pack.spec.example))}"
    )
    correction = ""
    if problems:
        correction = ("\n按上一次回件问题中的 `hint` 修改后重交：\n"
                      + json_text([asdict(problem) for problem in problems]))
    return pack.spec.instructions, _TASK.format(
        sources=sources, correction=correction, delivery="直接回复这个 JSON 对象。",
    )
