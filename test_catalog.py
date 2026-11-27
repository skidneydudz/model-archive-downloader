import json
import unittest
from pathlib import Path

import downloader


class PublishedCatalogueTests(unittest.TestCase):
    def test_every_download_is_pinned_and_listed_in_the_public_guide(self):
        folder = Path(__file__).resolve().parent
        path = folder / "catalog.json"
        models = json.loads(path.read_text(encoding="utf-8"))["models"]
        guide = (folder / "CATALOG.md").read_text(encoding="utf-8")
        parsed = downloader.read_catalog(path)
        self.assertEqual(len(parsed), len(models))
        sizes = {}
        checks = {}
        revisions = set()
        for model in models:
            name = model["name"]
            self.assertEqual(parsed[name.casefold()].name, name)
            self.assertIn(f"| {name} |", guide)
            for source in model["sources"]:
                repo, commit = source["repo"], source["commit"]
                self.assertEqual(source["url"], f"https://huggingface.co/{repo}")
                self.assertIn(f"({source['url']}/tree/{commit})", guide)
                self.assertRegex(source["inventory_sha256"], r"^[a-f0-9]{64}$")
                self.assertGreater(source["size_bytes"], 0)
                key = (repo, commit, tuple(sorted(source.get("files", ()))))
                self.assertEqual(sizes.setdefault(key, source["size_bytes"]), source["size_bytes"])
                self.assertEqual(checks.setdefault(key, source["inventory_sha256"]), source["inventory_sha256"])
                revisions.add((repo, commit))
        self.assertIn(f"{len(models)} models use {len(revisions)} pinned", guide)
        self.assertIn(f"{sum(sizes.values()):,} bytes", guide)
