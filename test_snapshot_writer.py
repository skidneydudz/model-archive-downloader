import hashlib
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import archive
import hub


class SnapshotWriterTests(unittest.TestCase):
    def test_parallel_commits_share_one_root_lock(self):
        empty = hub.HubFile("empty", 0, "sha256", hashlib.sha256(b"").hexdigest())
        first = hub.HubSnapshot("owner/first", "a" * 40, (empty,))
        second = hub.HubSnapshot("owner/second", "b" * 40, (empty,))
        first_started = threading.Event()
        resume = threading.Event()

        def pause(message):
            first_started.set()
            self.assertTrue(resume.wait(10))

        with tempfile.TemporaryDirectory() as directory:
            with archive.snapshot_writer(directory) as write, ThreadPoolExecutor(2) as pool:
                first_job = pool.submit(write, first, progress=pause)
                try:
                    self.assertTrue(first_started.wait(5))
                    with self.assertRaisesRegex(archive.ArchiveError, "Already writing"):
                        write(first)
                    with self.assertRaisesRegex(archive.ArchiveError, "Could not lock"):
                        archive.archive_snapshot(directory, second)
                    second_job = pool.submit(write, second, progress=lambda _: None)
                    self.assertTrue((second_job.result(timeout=5) / "empty").exists())
                finally:
                    resume.set()
                self.assertTrue((first_job.result(timeout=5) / "empty").exists())
            self.assertEqual(archive.verify_archive(directory, progress=lambda _: None), 2)
            with self.assertRaisesRegex(archive.ArchiveError, "closed"):
                write(first)

    @unittest.skipUnless(os.name == "nt", "Windows volume GUID paths")
    def test_volume_address_is_preserved_without_touching_a_device(self):
        root = Path(r"\\?\Volume{00000000-0000-0000-0000-000000000001}\Model Archive")
        self.assertEqual(str(archive._archive_root(root)), str(root))

    @unittest.skipUnless(os.name == "nt", "Windows network paths")
    def test_extended_local_and_unc_paths_are_idempotent_without_contacting_a_share(self):
        for standard, extended in (
            (r"C:\Archive", r"\\?\C:\Archive"),
            (r"\\server\share\Model Archive", r"\\?\UNC\server\share\Model Archive"),
        ):
            with self.subTest(path=standard):
                self.assertEqual(archive._windows_long_path(Path(standard)), Path(extended))
                self.assertEqual(archive._windows_long_path(Path(extended)), Path(extended))


if __name__ == "__main__":
    unittest.main()
