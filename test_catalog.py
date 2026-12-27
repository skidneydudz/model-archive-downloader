import json
import unittest
from pathlib import Path

import downloader


class PublishedCatalogueTests(unittest.TestCase):
    def test_public_dudz_and_kestrel_entries_are_full_unique_repositories(self):
        entries = downloader.read_catalog(Path(__file__).with_name("catalog.json"))
        published = set()
        for model in entries.values():
            for source in model.sources:
                if not source.repo.startswith("jamescaden/"):
                    continue
                self.assertEqual(len(model.sources), 1)
                self.assertIsNone(source.files)
                self.assertIs(source.gated, False)
                self.assertNotIn(source.repo.casefold(), published)
                published.add(source.repo.casefold())
        self.assertEqual(len(published), 23)

    def test_every_download_is_pinned_and_listed_in_the_public_guide(self):
        folder = Path(__file__).resolve().parent
        path = folder / "catalog.json"
        models = json.loads(path.read_text(encoding="utf-8"))["models"]
        guide = (folder / "CATALOG.md").read_text(encoding="utf-8")
        parsed = downloader.read_catalog(path)
        self.assertEqual(len(parsed), len(models))
        rows = [row for row in guide.splitlines() if row.startswith("| ")][2:]
        names = [model["name"] for model in models]
        self.assertEqual(names, sorted(names, key=str.casefold))
        self.assertEqual([row.split(" | ")[0][2:] for row in rows], names)
        sizes = {}
        checks = {}
        revisions = set()
        selections = set()
        for model, row in zip(models, rows):
            name = model["name"]
            self.assertEqual(parsed[name.casefold()].name, name)
            selection = set()
            for source in model["sources"]:
                repo, commit = source["repo"], source["commit"]
                self.assertEqual(source["url"], f"https://huggingface.co/{repo}")
                self.assertIn(f"({source['url']}/tree/{commit})", row)
                self.assertRegex(source["inventory_sha256"], r"^[a-f0-9]{64}$")
                self.assertGreater(source["size_bytes"], 0)
                key = (repo, commit, tuple(sorted(source.get("files", ()))))
                selection.add(key)
                self.assertEqual(sizes.setdefault(key, source["size_bytes"]), source["size_bytes"])
                self.assertEqual(checks.setdefault(key, source["inventory_sha256"]), source["inventory_sha256"])
                revisions.add((repo, commit))
            self.assertNotIn(frozenset(selection), selections, name)
            selections.add(frozenset(selection))
        self.assertIn(f"{len(models)} models use {len(revisions)} pinned", guide)
        self.assertIn(f"{sum(sizes.values()):,} bytes", guide)
