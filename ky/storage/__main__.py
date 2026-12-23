"""M65 复习队列存储（复习与掌握·复习排程）。

Review queue CLI; see ``contracts/state_sources.md``.

Public entry point: ``python -m ky.storage``.
"""

from .review_shards import _main


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
