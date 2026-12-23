"""M65 contract tests for single-item review writes (``contracts/state_sources.md``)."""

from __future__ import annotations

import hashlib
import json
import unittest
from dataclasses import replace
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml

from ky.models import validate_review_item
from ky.storage import ReviewShardStore, StorageError, partition_review_items
from ky.storage.review_item_target import ReviewItemTarget, review_item
from tests.test_storage import item_mapping


def sample(index, subject):
    return validate_review_item(item_mapping(index, subject))


def manifest(store):
    return yaml.safe_load(store.manifest_path.read_bytes())


class ReviewItemWriteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = ReviewShardStore(self.enterContext(TemporaryDirectory()))
        self.item = sample(0, "alpha")

    def test_empty_queue_and_zero_write_replay(self) -> None:
        self.assertEqual(self.store.apply_item(self.item, before=None), "applied")
        original = manifest(self.store)
        with patch("ky.storage.review_shards.os.replace") as publish:
            self.assertEqual(self.store.apply_item(self.item, before=None), "already")
        publish.assert_not_called()
        self.assertEqual(manifest(self.store), original)
        self.assertEqual(self.store.load(), (self.item,))

    def test_independent_inserts_preserve_intervening_whole_queue_write(self) -> None:
        target = ReviewItemTarget(self.store)
        other, third = sample(0, "beta"), sample(0, "gamma")
        first_item = review_item(self.item, before=None)
        other_item = review_item(other, before=None)
        self.assertEqual(target.observe(first_item), "before")
        self.assertEqual(target.observe(other_item), "before")
        target.apply(first_item)
        self.store.write((*self.store.load(), third))
        target.apply(other_item)
        self.assertEqual(target.observe(first_item), "after")
        self.assertEqual(target.observe(other_item), "after")
        self.assertCountEqual(self.store.load(), (self.item, other, third))

    def test_conflict_leaves_queue_unchanged(self) -> None:
        self.store.write((self.item,))
        before = replace(self.item, title="assumed old title")
        after = replace(self.item, title="planned new title")
        original = self.store.manifest_path.read_bytes()
        with self.assertRaisesRegex(StorageError, "observed item present at revision"):
            self.store.apply_item(after, before=before)
        with self.assertRaisesRegex(StorageError, "belongs to subject"):
            self.store.apply_item(replace(after, subject_id="beta"), before=self.item)
        self.assertEqual(self.store.manifest_path.read_bytes(), original)
        self.assertEqual(self.store.load(), (self.item,))

    def test_resplit_preserves_other_subjects_and_buckets(self) -> None:
        bucket_count, shard_size = 2, 2
        store = ReviewShardStore(self.store.root, bucket_count=bucket_count, shard_size=shard_size)
        buckets = {bucket: [] for bucket in range(bucket_count)}
        for index in count():
            item = sample(index, "alpha")
            key, = partition_review_items((item,), bucket_count=bucket_count)
            bucket = int(key.split("--")[1][1:])
            buckets[bucket].append(item)
            if len(buckets[0]) > shard_size * 2 and buckets[1]:
                break
        first, insert, third, fourth, same_bucket = buckets[0][:shard_size * 2 + 1]
        # Match the same bucket under another subject without depending on its ID spelling.
        other_subject = replace(same_bucket, subject_id="beta")
        seed = [first, third, fourth, buckets[1][0], other_subject]
        store.write(seed)

        def untouched(payload):
            return [row for row in payload["shards"]
                    if (row["subject_id"], row["bucket"]) != (insert.subject_id, 0)]

        original = manifest(store)
        unaffected = untouched(original)
        unaffected_paths = {store.root / row["path"] for row in unaffected}
        read_bytes = Path.read_bytes

        def read_affected_only(path):
            self.assertNotIn(path, unaffected_paths)
            return read_bytes(path)

        # The new caller's constructor settings must not repartition the existing store.
        with patch.object(Path, "read_bytes", read_affected_only):
            self.assertEqual(self.store.apply_item(insert, before=None), "applied")
        updated = manifest(store)
        self.assertEqual(untouched(updated), unaffected)
        self.assertEqual(updated["shard_size"], original["shard_size"])
        self.assertEqual(updated["bucket_count"], original["bucket_count"])
        ranges = [(row["review_id_range"]["min"], row["review_id_range"]["max"])
                  for row in updated["shards"] if row not in unaffected]
        self.assertEqual(ranges, [(first.review_id, insert.review_id),
                                  (third.review_id, fourth.review_id)])
        self.assertCountEqual(store.load(), (*seed, insert))

    def test_completion_ids_and_item_commit_together(self) -> None:
        ids = ("completed-step",)
        before = self.item
        after = replace(before, title="reviewed title")
        self.store.write((before,))
        self.assertEqual(
            self.store.apply_item(after, before=before, completion_ids=ids), "applied"
        )
        committed = self.store.read_state_sources()
        self.assertEqual(committed.items, (after,))
        self.assertEqual(committed.calculated_completion_ids, frozenset(ids))
        self.assertEqual(self.store.apply_item(after, before=before, completion_ids=ids), "already")

        self.store.write((after,), calculated_completion_ids=())
        plan = review_item(after, before=before, completion_ids=ids)
        self.assertEqual(ReviewItemTarget(self.store).observe(plan), "other")
        original = self.store.manifest_path.read_bytes()
        with self.assertRaisesRegex(StorageError, "item matches after.*0 of 1"):
            self.store.apply_item(after, before=before, completion_ids=ids)
        self.assertEqual(self.store.manifest_path.read_bytes(), original)

    def test_schema_one_with_reviewed_item_is_rejected(self) -> None:
        reviewed = replace(self.item, last_reviewed_on=self.item.introduced_on)
        self.store.write((reviewed,))
        old = manifest(self.store)
        old["schema_version"] = 1
        del old["calculated_completion_ids"]
        del old["manifest_sha256"]
        canonical = json.dumps(old, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        old["manifest_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        self.store.manifest_path.write_text(yaml.safe_dump(old, sort_keys=False), encoding="utf-8")
        with self.assertRaises(StorageError) as whole:
            self.store.write((reviewed,))
        with self.assertRaises(StorageError) as single:
            self.store.apply_item(sample(1, "beta"), before=None)
        self.assertEqual(str(single.exception), str(whole.exception))
