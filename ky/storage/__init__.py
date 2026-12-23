"""M65 复习队列存储（复习与掌握·复习排程）。

Public interface: the review-queue store, shard helpers and diagnostics exported below.
See ``contracts/state_sources.md``. Day plans and events have separate owning modules.

Review queue storage is deliberately separate from :mod:`ky.models`: the latter
continues to own the single-file compatibility format and item semantics,
while this package owns manifests, shards, atomic commits and diagnostics.
"""

from .review_shards import (
    DEFAULT_BUCKET_COUNT,
    DEFAULT_SHARD_SIZE,
    Manifest,
    ReviewShardStore,
    ShardDescriptor,
    StorageDiagnostic,
    StorageError,
    WriteReport,
    diagnose_shards,
    load_review_queue,
    load_sharded_reviews,
    partition_review_items,
    write_review_queue,
)

__all__ = [
    "DEFAULT_BUCKET_COUNT",
    "DEFAULT_SHARD_SIZE",
    "Manifest",
    "ReviewShardStore",
    "ShardDescriptor",
    "StorageDiagnostic",
    "StorageError",
    "WriteReport",
    "diagnose_shards",
    "load_review_queue",
    "load_sharded_reviews",
    "partition_review_items",
    "write_review_queue",
]
