"""M36 / SW-LC01 模块清单（每日学习域·课程内容）。

规格见 ``contracts/workspace.md``（模块清单）和 ``contracts/learning-content-port.md``。
公开接口：``workspace_modules``、``catalog_main``。
"""

import argparse
import json
import sys

from ky.daily_learning_content.core import read_module_catalog
from ky.models import ContractError
from ky.workspace import Workspace, load_workspace


def workspace_modules(workspace: Workspace, module_id: str | None = None) -> list[dict]:
    if not isinstance(workspace, Workspace):
        raise ContractError("expected Workspace", "workspace")
    path = workspace.require("reference.module_catalog")
    try:
        return read_module_catalog(workspace.root, path, module_id)
    except (OSError, ValueError) as exc:
        raise ContractError(str(exc), "reference.module_catalog") from exc


def catalog_main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="ky workspace")
    parser.add_argument("command", choices=["modules"])
    parser.add_argument("--workspace")
    parser.add_argument("--module")
    try:
        args = parser.parse_args(argv)
        result = workspace_modules(load_workspace(args.workspace), args.module)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    except (ContractError, OSError, ValueError) as exc:
        print(f"workspace module violation: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
