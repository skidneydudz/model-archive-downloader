"""Read-only discovery of archive drives for the desktop folder picker."""

import ctypes
import os
import re
import shutil
import stat
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Drive:
    root: Path
    label: str
    free: int
    total: int
    system: bool


if os.name == "nt":
    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)


def _windows_roots():
    # GetLogicalDrives also works on Python 3.11, before os.listdrives.
    mask = _kernel.GetLogicalDrives()
    if not mask:
        raise ctypes.WinError(ctypes.get_last_error())
    for index in range(26):
        if mask & (1 << index):
            root = chr(ord("A") + index) + ":\\"
            if _kernel.GetDriveTypeW(root) in (2, 3):  # removable or fixed
                yield Path(root)


def _windows_mount(directory):
    # GetVolumePathNameW accounts for volumes mounted inside another drive.
    root = ctypes.create_unicode_buffer(32768)
    if not _kernel.GetVolumePathNameW(str(directory), root, len(root)):
        raise ctypes.WinError(ctypes.get_last_error())
    label = ctypes.create_unicode_buffer(261)
    flags = ctypes.c_ulong()
    if not _kernel.GetVolumeInformationW(root.value, label, len(label), None, None,
                                          ctypes.byref(flags), None, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    if flags.value & 0x00080000:  # FILE_READ_ONLY_VOLUME
        raise OSError(f"{root.value} is read-only.")
    mount = Path(root.value)
    # Archive paths may carry the Windows long-path prefix. Match the ordinary
    # drive letter shown in the picker even when the app uses that form for I/O.
    if mount.drive.startswith("\\\\?\\") and mount.drive.endswith(":"):
        mount = Path(root.value[4:])
    system = mount == Path(os.environ.get("SystemDrive", "C:") + "\\")
    return mount, label.value, system


def _unix_roots():
    yield Path("/")
    if sys.platform == "darwin":
        for path in Path("/Volumes").iterdir():
            if path.is_mount():
                yield path
    elif sys.platform.startswith("linux"):
        # Include local block devices even when mounted outside /media or /mnt.
        with Path("/proc/self/mountinfo").open(encoding="utf-8", errors="surrogateescape") as mounts:
            for line in mounts:
                left, _, right = line.partition(" - ")
                fields, fs = left.split(), right.split()
                if len(fields) < 6 or len(fs) < 2 or "rw" not in fields[5].split(","):
                    continue
                if not fs[1].startswith("/dev/") or fs[1].startswith(("/dev/loop", "/dev/ram")):
                    continue
                path = Path(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), fields[4]))
                if path != Path("/") and not path.is_relative_to("/boot") and path.is_mount():
                    yield path


def drive_info(path):
    """Report capacity for an existing folder or its nearest existing ancestor."""
    if not os.fspath(path):
        raise ValueError("Choose an archive folder.")
    directory = Path(path).expanduser().resolve()
    while True:
        try:
            info = directory.stat()
        except FileNotFoundError:
            if directory == directory.parent:
                raise OSError(f"Drive unavailable for {path}.") from None
            directory = directory.parent
        else:
            break
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"{directory} is a file. Choose an archive folder.")
    if os.name == "nt":
        root, label, system = _windows_mount(directory)
    else:
        root = directory
        while root.parent != root and not root.is_mount():
            root = root.parent
        system = root == Path("/")
        label = "" if system else root.name
    usage = shutil.disk_usage(directory)
    return Drive(root, label, usage.free, usage.total, system)


def discover_drives():
    """List each ready local volume once, without creating any folders."""
    drives = []
    devices = set()
    if os.name == "nt":
        # Empty card readers must not raise a Windows "insert disk" dialogue.
        previous = _kernel.GetThreadErrorMode()
        _kernel.SetThreadErrorMode(previous | 1, None)  # SEM_FAILCRITICALERRORS
    try:
        roots = _windows_roots() if os.name == "nt" else _unix_roots()
        for root in roots:
            try:
                drive = drive_info(root)
                device = drive.root.stat().st_dev
            except (OSError, ValueError):
                continue  # Offline, locked, or disconnected while scanning.
            if os.name == "nt" and drive.total < 4 * 1024**3 and drive.label.casefold() in {
                "system reserved", "windows re tools", "efi system partition", "recovery"
            }:
                continue
            if device not in devices:
                drives.append(drive)
                devices.add(device)
    except OSError:
        # The user can still choose an explicit folder if mount enumeration fails.
        pass
    finally:
        if os.name == "nt":
            _kernel.SetThreadErrorMode(previous, None)
    return drives
