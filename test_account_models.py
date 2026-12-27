import json
import os
import unittest
from unittest.mock import call, patch
from urllib.parse import parse_qs, urlsplit

import account_models
import downloader
import hub


COMMIT = "a" * 40
FILE = hub.HubFile("model.bin", 3456, "sha256", "b" * 64)


def row(repo, **changes):
    return {"id": f"author/{repo}", "sha": COMMIT, "disabled": False,
            "gated": False, "private": False, **changes}


def entry(name, repo, **changes):
    return {"name": name, "sources": [{"repo": f"author/{repo}", "commit": COMMIT, **changes}]}


class AccountModelsTests(unittest.TestCase):
    def setUp(self):
        self.page = self.enterContext(patch.object(hub, "_json_page"))
        self.resolve = self.enterContext(patch.object(hub, "resolve_snapshot", side_effect=self.snapshot))
        self.download = self.enterContext(patch.object(hub, "open_file"))

    def test_session_selection_preserves_queued_pause_command(self):
        first = entry("First", "one")
        second = entry("Second", "two", private=True)
        catalog = downloader.parse_catalog({"version": 1, "models": [first]})
        request = {"models": [second], "selected": ["First", "Second"]}
        reader, writer = os.pipe()
        with os.fdopen(reader, "rb") as pipe:
            with os.fdopen(writer, "wb") as stream:
                stream.write(json.dumps(request).encode() + b"\r\npause\n")
            self.assertEqual(downloader.read_session(pipe.fileno(), catalog), request["selected"])
            self.assertEqual(pipe.readline(), b"pause\n")
        self.assertEqual(catalog["second"].sources[0].repo, "author/two")

    def test_session_cannot_replace_bundled_revision(self):
        catalog = downloader.parse_catalog({"version": 1, "models": [entry("One", "one")]})
        request = {"models": [entry("ONE", "different")], "selected": ["ONE"]}
        reader, writer = os.pipe()
        with os.fdopen(reader, "rb") as pipe:
            with os.fdopen(writer, "wb") as stream:
                stream.write(json.dumps(request).encode() + b"\n")
            with self.assertRaisesRegex(ValueError, "conflicts"):
                downloader.read_session(pipe.fileno(), catalog)
        self.assertEqual(catalog["one"].sources[0].repo, "author/one")

    @staticmethod
    def snapshot(repo, commit):
        return hub.HubSnapshot(repo, commit, (FILE,))

    def pages(self, *rows):
        answers = [({"name": "author", "auth": {"other": "ignore"}}, None)]
        for index, page in enumerate(rows, 1):
            next_link = f"{hub.HUB}/api/models?cursor={index}" if index < len(rows) else None
            answers.append((page, next_link))
        self.page.side_effect = answers

    def test_paginated_list_matches_bundled_and_resolves_only_extra_revisions(self):
        self.pages([row("original"), row("extra", private=True)],
                   [row("extra", private=True), row("second", gated="auto")])
        result = account_models.discover([entry("Original Model", "original")])
        self.assertEqual(self.page.call_args_list[0].args[0], f"{hub.HUB}/api/whoami-v2")
        query = urlsplit(self.page.call_args_list[1].args[0])
        self.assertEqual(query.path, "/api/models")
        self.assertEqual(parse_qs(query.query), {"author": ["author"], "limit": ["500"],
                                               "expand": ["sha", "private", "gated", "disabled"]})
        self.assertEqual(self.page.call_args_list[2].args[0], f"{hub.HUB}/api/models?cursor=1")
        self.resolve.assert_has_calls([call("author/extra", COMMIT), call("author/second", COMMIT)],
                                     any_order=True)
        self.assertEqual(self.resolve.call_count, 2)
        self.download.assert_not_called()
        self.assertEqual(result["author"], "author")
        self.assertEqual(result["skipped"], 0)
        self.assertEqual(result["matched"], ["Original Model"])
        extra, second = result["models"]
        self.assertEqual(extra, entry(
            "author/extra", "extra", url=f"{hub.HUB}/author/extra", private=True, gated=False,
            size_bytes=FILE.size, inventory_sha256=downloader.fingerprint(self.snapshot("author/extra", COMMIT))))
        self.assertEqual(second["sources"][0]["gated"], "auto")
        self.assertIs(second["sources"][0]["private"], False)
        self.assertNotIn("ignore", repr(result))

    def test_new_revision_or_partial_bundle_gets_a_distinct_full_download(self):
        bundled = [entry("Author/updated", "updated", commit="d" * 40),
                   entry("One file", "partial", files=["config.json"]),
                   {"name": "Package", "sources": [s["sources"][0] for s in
                                                  (entry("First", "one"), entry("Second", "two"))]}]
        self.pages([row("updated"), row("partial"), row("one")])
        result = account_models.discover(bundled)
        self.assertEqual(result["matched"], [])
        self.assertEqual([model["name"] for model in result["models"]],
                         ["author/one", "author/partial", "author/updated @ aaaaaaaa"])
        for model in result["models"]:
            self.assertNotIn("files", model["sources"][0])

    def test_failures_and_untrusted_repositories_do_not_hide_valid_results(self):
        self.pages([row("ok"), row("secret", id="someone/secret"), row("disabled", disabled=True),
                    row("redirect"), row("unavailable"), row("moved"), row("unknown", private=None),
                    row("invalid", sha="main"), row("alias", id="alias"), row("../other"), row("empty")])

        def resolve(repo, commit):
            if repo == "author/unavailable":
                raise hub.HubError("Access denied", 403)
            if repo == "author/redirect":
                return self.snapshot("other/redirect", commit)
            if repo == "author/moved":
                return self.snapshot(repo, "c" * 40)
            if repo == "author/empty":
                return hub.HubSnapshot(repo, commit, ())
            return self.snapshot(repo, commit)

        self.resolve.side_effect = resolve
        result = account_models.discover([])
        self.assertEqual(result["skipped"], 10)
        self.assertEqual([model["name"] for model in result["models"]], ["author/ok"])
        self.assertEqual(self.resolve.call_count, 5)

    def test_invalid_identity_or_sign_in_failure_never_lists_models(self):
        self.page.side_effect = [hub.HubError("Sign-in required", 401),
                                 ({"name": "invalid/name"}, None), ([], None)]
        for _ in range(3):
            with self.assertRaises(hub.HubError):
                account_models.discover([])
        self.assertEqual(self.page.call_count, 3)
        self.resolve.assert_not_called()

    def test_empty_account(self):
        self.pages([])
        self.assertEqual(account_models.discover([]),
                         {"author": "author", "models": [], "matched": [], "private_matches": [], "skipped": 0})
        self.resolve.assert_not_called()

    def test_same_revision_can_become_private(self):
        self.pages([row("one", private=True)])
        result = account_models.discover([entry("Sample", "one")])
        self.assertEqual(result["private_matches"], ["Sample"])
        self.assertEqual(result["models"], [])
