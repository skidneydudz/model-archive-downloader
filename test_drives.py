import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import drives


class DriveTests(unittest.TestCase):
    def test_missing_subfolder_reports_existing_volume_without_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "new archive" / "models"
            volume = drives.drive_info(path)
            self.assertEqual(volume.root, drives.drive_info(tmp).root)
            self.assertGreater(volume.total, 0)
            self.assertGreaterEqual(volume.free, 0)
            self.assertFalse(path.parent.exists())

    def test_invalid_folders(self):
        with self.assertRaises(ValueError):
            drives.drive_info("")
        with self.assertRaises((OSError, ValueError)):
            drives.drive_info(__file__)
        with self.assertRaises((OSError, ValueError)):
            drives.drive_info(Path(__file__) / "archive")

    def test_discovery_skips_absent_devices_and_aliases(self):
        roots = "_windows_roots" if os.name == "nt" else "_unix_roots"
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            first = drives.Drive(folder, "Storage", 100, 200, False)
            alias = drives.Drive(folder, "Storage alias", 100, 200, False)
            with patch.object(drives, roots, return_value=[folder] * 3), \
                    patch.object(drives, "drive_info", side_effect=[first, OSError("offline"), alias]):
                self.assertEqual(drives.discover_drives(), [first])

    @unittest.skipUnless(os.name == "nt", "Windows drive types")
    def test_windows_root_filter(self):
        with patch.object(drives, "_kernel") as kernel:
            kernel.GetLogicalDrives.return_value = 0b11111100
            kernel.GetDriveTypeW.side_effect = [3, 2, 4, 5, 1, 0]
            self.assertEqual(list(drives._windows_roots()), [Path("C:/"), Path("D:/")])

    @unittest.skipUnless(os.name == "nt", "Windows extended path prefix")
    def test_long_path_root_matches_drive_picker(self):
        root = os.environ.get("SystemDrive", "C:") + "\\"
        self.assertEqual(drives.drive_info("\\\\?\\" + root).root, Path(root))
        self.assertTrue(drives.drive_info("\\\\?\\" + root).system)

    def test_linux_mounts_ignore_virtual_filesystems_and_decode_spaces(self):
        from io import StringIO
        mountinfo = (
            "1 0 1:1 / / rw - ext4 /dev/sda1 rw\n"
            "2 1 1:2 / /media/One\\040Touch rw - exfat /dev/sdb1 rw\n"
            "3 1 1:3 / /boot/efi rw - vfat /dev/sda2 rw\n"
            "4 1 1:4 / /mnt/private ro - ext4 /dev/sdc1 ro\n"
            "5 1 1:5 / /tmp rw - tmpfs tmpfs rw\n"
            "6 1 1:6 / /snap/tool rw - squashfs /dev/loop9 rw\n"
        )
        with patch.object(drives.sys, "platform", "linux"), \
                patch.object(Path, "open", return_value=StringIO(mountinfo)), \
                patch.object(Path, "is_mount", return_value=True):
            self.assertEqual(list(drives._unix_roots()), [Path("/"), Path("/media/One Touch")])


if __name__ == "__main__":
    unittest.main()
