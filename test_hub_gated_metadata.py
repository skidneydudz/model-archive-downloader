import unittest
from unittest.mock import patch

import hub


class GatedMetadataTests(unittest.TestCase):
    def setUp(self):
        self.repo = "publisher/model"
        self.commit = "a" * 40
        self.info = {"id": self.repo, "sha": self.commit, "gated": "auto"}
        self.rows = []
        self.siblings = []
        for name, pointer, digest in (("weights/a", "b" * 40, "c" * 64), ("weights/b", "d" * 40, "e" * 64)):
            self.rows.append({"type": "file", "path": name, "size": 31, "oid": pointer,
                              "lfs": {"oid": "*" * 64, "size": 31}})
            self.siblings.append({"rfilename": name, "blobId": pointer, "size": 31,
                                  "lfs": {"sha256": digest, "size": 31}})
        self.blobs = {"id": self.repo, "sha": self.commit, "siblings": self.siblings}

    def resolve(self):
        with patch.object(hub, "_json_page", side_effect=[
            (self.info, None), (self.rows, None), (self.blobs, None)
        ]) as requests:
            snapshot = hub.resolve_snapshot(self.repo, "main")
        return snapshot, [call.args[0] for call in requests.call_args_list]

    def test_masked_and_omitted_hashes_use_one_pinned_lookup(self):
        del self.rows[1]["lfs"]["oid"]
        snap, urls = self.resolve()
        self.assertEqual(len(urls), 3)
        self.assertTrue(urls[-1].endswith(f"/revision/{self.commit}?blobs=true"))
        self.assertEqual([(f.path, f.algorithm, f.digest) for f in snap.files], [
            (entry["rfilename"], "sha256", entry["lfs"]["sha256"]) for entry in self.siblings])

    def test_public_and_malformed_tree_metadata_still_fail_without_fallback(self):
        for gated, digest in [(False, "*" * 64), ("auto", "invalid")]:
            with self.subTest(gated=gated), patch.object(hub, "_json_page", side_effect=[
                ({**self.info, "gated": gated}, None), (self.rows, None)
            ]) as requests:
                self.rows[0]["lfs"]["oid"] = digest
                with self.assertRaises(hub.HubError):
                    hub.resolve_snapshot(self.repo)
                self.assertEqual(requests.call_count, 2)

    def test_conflicting_or_unusable_pinned_metadata_fails(self):
        entry = self.siblings[0]
        cases = [
            {"sha": "9" * 40}, {"id": "other/model"}, {"siblings": [entry, entry]},
            {"siblings": [{**entry, "rfilename": "wrong-name"}]},
            {"siblings": [{**entry, "blobId": "5" * 40}]},
            {"siblings": [{**entry, "size": 1}]},
            {"siblings": [{**entry, "lfs": {"size": 1, "sha256": "4" * 64}}]},
            {"siblings": [{**entry, "lfs": {"size": 31, "sha256": "5" * 40}}]},
        ]
        inventory = self.blobs
        for change in cases:
            with self.subTest(change=change), self.assertRaises(hub.HubError):
                self.blobs = {**inventory, **change}
                self.resolve()
