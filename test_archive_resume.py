import hashlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import archive
import hub


class Response(io.BytesIO):
    def __init__(self, data, status, headers):
        super().__init__(data)
        self.status = status
        self.headers = headers


class InterruptedArchiveTests(unittest.TestCase):
    def test_dropped_stream_reuses_hash_even_after_range_restart(self):
        payload = b"0123456789"
        file = hub.HubFile("weights", len(payload), "sha256", hashlib.sha256(payload).hexdigest())
        snap = hub.HubSnapshot("publisher/example", "a" * 40, (file,))
        for restart in (False, True):
            with self.subTest(restart=restart), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                done, stage = archive._places(root, snap)
                staged = stage / "files" / file.path
                staged.parent.mkdir(parents=True)
                staged.write_bytes(payload[:3])
                interrupted = (Response(payload[:6], 200, {}) if restart else
                               Response(payload[3:6], 206, {"Content-Range": "bytes 3-9/10"}))
                remainder = Response(payload[6:], 206, {"Content-Range": "bytes 6-9/10"})
                progress = []
                with (patch.object(hub, "open_file", side_effect=[interrupted, remainder]) as transfer,
                      patch.object(archive, "_hash_existing", wraps=archive._hash_existing) as hashing,
                      patch.object(archive.time, "sleep")):
                    archive.archive_snapshot(root, snap, progress=lambda _: None,
                                             byte_progress=lambda name, offset: progress.append(offset))
                self.assertEqual([call.kwargs["offset"] for call in transfer.call_args_list], [3, 6])
                self.assertEqual(hashing.call_count, 1)
                self.assertEqual(0 in progress, restart)
                self.assertEqual(progress[-1], len(payload))
                archive._verify(done, snap)

    def test_changed_partial_during_backoff_is_never_published(self):
        file = hub.HubFile("weights", 4, "sha256", hashlib.sha256(b"abcd").hexdigest())
        snap = hub.HubSnapshot("publisher/example", "a" * 40, (file,))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            done, stage = archive._places(root, snap)
            staged = stage / "files" / file.path

            def change_partial(_delay):
                staged.write_bytes(b"XX")
                os.utime(staged, (1234567890, 1234567890))

            with (patch.object(hub, "open_file", return_value=Response(b"ab", 200, {})) as transfer,
                  patch.object(archive.time, "sleep", side_effect=change_partial),
                  self.assertRaisesRegex(archive.ArchiveError, "Partial file changed")):
                archive.archive_snapshot(root, snap, progress=lambda _: None)
            self.assertEqual(transfer.call_count, 1)
            self.assertFalse(done.exists())

    def test_backoff_checks_pause_and_exhausts_retry_budget(self):
        file = hub.HubFile("weights", 4, "sha256", hashlib.sha256(b"abcd").hexdigest())
        snap = hub.HubSnapshot("publisher/example", "a" * 40, (file,))
        steps = []
        with (tempfile.TemporaryDirectory() as temp,
              patch.object(hub, "open_file", side_effect=hub.HubError("busy", 429, 10)) as transfer,
              patch.object(archive.time, "sleep", side_effect=steps.append),
              self.assertRaisesRegex(archive.ArchiveError, "Download failed")):
            archive.archive_snapshot(Path(temp), snap, progress=lambda _: None,
                                     checkpoint=lambda: steps.append("pause check"))
        self.assertEqual(transfer.call_count, 4)
        self.assertEqual(sum(s for s in steps if s != "pause check"), 30)
        for i, step in enumerate(steps):
            if step != "pause check":
                self.assertLessEqual(step, 0.25)
                self.assertEqual(steps[i - 1], "pause check")

    def test_resume_or_restart_with_model_progress_and_readback(self):
        data = b"model weight fixture"
        prefix = data[:5]
        file = hub.HubFile("model.bin", len(data), "sha256", hashlib.sha256(data).hexdigest())
        snapshot = hub.HubSnapshot("publisher/example", "a" * 40, (file,))
        for supports_ranges in (True, False):
            with self.subTest(supports_ranges=supports_ranges), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                done, stage = archive._places(root, snapshot)
                partial = stage / "files" / file.path
                partial.parent.mkdir(parents=True)
                partial.write_bytes(prefix)
                if supports_ranges:
                    headers = {"Content-Range": f"bytes {len(prefix)}-{len(data) - 1}/{len(data)}"}
                    response = Response(data[len(prefix):], 206, headers)
                else:
                    response = Response(data, 200, {})
                updates = []
                def record(name, offset):
                    self.assertEqual(name, file.path)
                    updates.append(offset)
                with patch.object(hub, "open_file", return_value=response) as transfer:
                    archive.archive_snapshot(root, snapshot, progress=lambda _: None, byte_progress=record)
                    transfer.assert_called_once_with(snapshot, file, offset=len(prefix))
                self.assertEqual(updates[0], len(prefix))
                self.assertEqual(updates[-1], len(data))
                self.assertEqual(0 in updates, not supports_ranges)
                self.assertEqual((done / "files" / file.path).read_bytes(), data)
                updates.clear()
                archive._verify(done, snapshot, byte_progress=record)
                self.assertEqual(updates[-1], len(data))
                (done / "files" / file.path).write_bytes(bytes(len(data)))
                with self.assertRaisesRegex(archive.ArchiveError, "damaged"):
                    archive._verify(done, snapshot)

    def test_wrong_hash_is_never_promoted_to_finished(self):
        file = hub.HubFile("example.bin", 3, "sha256", hashlib.sha256(b"yes").hexdigest())
        snapshot = hub.HubSnapshot("publisher/example", "b" * 40, (file,))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.object(hub, "open_file", side_effect=lambda *a, **k: Response(b"bad", 200, {})):
                with self.assertRaisesRegex(archive.ArchiveError, "Checksum mismatch"):
                    archive.archive_snapshot(root, snapshot, progress=lambda _: None)
            done, _ = archive._places(root, snapshot)
            self.assertFalse(done.exists())
