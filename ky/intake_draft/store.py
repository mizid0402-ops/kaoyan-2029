"""M66 byte storage (contracts/intake_draft.md); used by the draft port only."""

import json
from pathlib import Path

from ky.models import ContractError
from ky.file_io.atomic import replace_bytes


def read_bytes(path: Path, *, missing_ok: bool = False) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError as exc:
        if missing_ok:
            return None
        raise ContractError("文件不存在", str(path)) from exc
    except OSError as exc:
        raise ContractError(f"无法读取文件：{exc}", str(path)) from exc


def read_document(path: Path) -> dict:
    content = read_bytes(path)
    try:
        return json.loads(content)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ContractError(f"无法解析 JSON：{exc}", str(path)) from exc


def document_bytes(document: dict) -> bytes:
    return (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def write_record(path: Path, record: dict) -> None:
    try:
        replace_bytes(path, document_bytes(record))
    except OSError as exc:
        raise ContractError(f"无法保存记录：{exc}", str(path)) from exc


def snapshot(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): read_bytes(path)
        for path in sorted(directory.rglob("*")) if path.is_file()
    }


def write_new_files(directory: Path, files: dict[str, bytes]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for relative, content in files.items():
        path = directory / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(content)
