import hashlib
import io
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import archive
import hub
from pause_control import PauseControl


class PauseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.events = []
        self.paused = threading.Event()

        def emit(kind, model, message, state):
            self.events.append(state)
            if state == "paused":
                self.paused.set()

        self.control = PauseControl(emit)
        self.payload = b"sample checkpoint data"
        self.file = hub.HubFile("weights.bin", len(self.payload), "sha256", hashlib.sha256(self.payload).hexdigest())

    def test_two_downloads_close_streams_before_ack_and_resume_at_flushed_offsets(self):
        snaps = [hub.HubSnapshot(f"example/{suffix}", "a" * 40, (self.file,)) for suffix in ("one", "two")]
        first_reads = {snap.repo_id: threading.Event() for snap in snaps}
        allow_read = threading.Event()
        streams = {}
        payload = self.payload

        class Response(io.BytesIO):
            def __init__(self, repo, offset):
                super().__init__(payload[offset:])
                self.repo = repo
                self.status = 206 if offset else 200
                self.headers = {"Content-Length": str(len(payload) - offset)}
                if offset:
                    self.headers["Content-Range"] = f"bytes {offset}-{len(payload) - 1}/{len(payload)}"

            def read(self, n):
                first_reads[self.repo].set()
                if not allow_read.wait(5):
                    raise AssertionError("Timeout waiting to release fixture data")
                return super().read(n)

        def open_file(snap, file, offset=0):
            response = Response(snap.repo_id, offset)
            streams[snap.repo_id, offset] = response
            return response

        def download(snap, write):
            with self.control.activity():
                return write(snap, progress=lambda _: None, checkpoint=self.control.checkpoint)

        with (patch.object(hub, "open_file", side_effect=open_file), patch.object(archive, "CHUNK", 4),
              archive.snapshot_writer(self.root) as write, ThreadPoolExecutor(2) as pool):
            futures = [pool.submit(download, snap, write) for snap in snaps]
            try:
                for event in first_reads.values():
                    self.assertTrue(event.wait(5))
                self.control.command("pause")
                self.assertEqual(self.events, ["pausing"])
                allow_read.set()
                self.assertTrue(self.paused.wait(5))
                for snap, future in zip(snaps, futures):
                    self.assertTrue(streams[snap.repo_id, 0].closed)
                    self.assertFalse(future.done())
                    _, staged = archive._places(self.root, snap)
                    self.assertEqual((staged / "files" / self.file.path).read_bytes(), payload[:4])
                self.control.command("resume")
                for snap, future in zip(snaps, futures):
                    self.assertEqual((future.result(5) / self.file.path).read_bytes(), payload)
                    self.assertIn((snap.repo_id, 4), streams)
                self.assertEqual(len(streams), 4)
                self.assertEqual(self.events, ["pausing", "paused", "running"])
            finally:
                allow_read.set()
                self.control.cancel()

    def test_disk_verification_resumes_without_starting_its_hash_again(self):
        snap = hub.HubSnapshot("example/one", "b" * 40, (self.file,))
        data = self.root / "files" / self.file.path
        data.parent.mkdir()
        data.write_bytes(self.payload)
        offsets = []

        def report(name, offset):
            offsets.append(offset)
            if len(offsets) == 1:
                self.control.command("pause")

        def verify():
            with self.control.activity():
                archive._verify(self.root, snap, byte_progress=report, checkpoint=self.control.checkpoint)

        with patch.object(archive, "CHUNK", 2), ThreadPoolExecutor(1) as pool:
            result = pool.submit(verify)
            try:
                self.assertTrue(self.paused.wait(5))
                self.assertEqual(offsets, [8])
                self.assertFalse(result.done())
                self.control.command("resume")
                result.result(5)
                self.assertEqual(offsets, [8, 16, len(self.payload), len(self.payload)])
            finally:
                self.control.cancel()

    def test_disconnecting_stdin_wakes_a_paused_worker(self):
        reader, writer = os.pipe()
        with os.fdopen(reader, "rb", buffering=0) as source, os.fdopen(writer, "wb", buffering=0) as commands:
            self.control.listen(source.fileno())
            commands.write(b"ignored\npause\n")
            self.assertTrue(self.paused.wait(5))
            commands.close()
            with self.control.condition:
                self.assertTrue(self.control.condition.wait_for(lambda: self.control.cancelled, timeout=5))
            with self.assertRaises(InterruptedError), self.control.activity():
                self.fail("A closed control pipe should stop queued work")
