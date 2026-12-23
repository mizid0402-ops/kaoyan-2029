"""SW-LC01 standalone workspace catalog lookup; see learning-content-port.md."""

import argparse
import json
from pathlib import Path

from .catalog import read_module_catalog


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Find reusable workspace modules")
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--module")
    args = parser.parse_args(argv)
    try:
        rows = read_module_catalog(args.workspace, args.workspace / "modules.workspace.json",
                                   args.module)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"module catalog violation: {exc}\n")
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
