"""Store pinned Hugging Face snapshots as ordinary, offline-verifiable files."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import shutil
import stat
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import hub


RESERVE_BYTES = 64 * 1024**2
CHUNK = 1024**2
COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
RESERVED = re.compile(r"(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])", re.I)


class ArchiveError(RuntimeError):
    pass


def _parts(name):
    if not isinstance(name, str):
        raise ArchiveError("Invalid path in snapshot metadata.")
    parts = name.split("/")
    for part in parts:
        if (not part or part.endswith((" ", ".")) or len(part.encode("utf-16-le")) > 510
                or any(ord(c) < 32 or c in '<>:"\\|?*' for c in part)
                or RESERVED.fullmatch(part.split(".")[0].rstrip(" "))):
            raise ArchiveError(f"Cannot store this path portably on Windows: {name!r}")
    return parts


def _validate(snapshot):
    repo = _parts(snapshot.repo_id)
    if len(repo) > 2 or not isinstance(snapshot.commit, str) or not COMMIT.fullmatch(snapshot.commit):
        raise ArchiveError("Invalid model ID or immutable commit in snapshot metadata.")
    nodes = {}
    for file in snapshot.files:
        parts = _parts(file.path)
        length = {"sha256": 64, "git-sha1": 40}.get(file.algorithm)
        if (type(file.size) is not int or file.size < 0 or not length
                or not isinstance(file.digest, str)
                or not re.fullmatch(rf"[0-9a-f]{{{length}}}", file.digest)):
            raise ArchiveError(f"Invalid size or checksum for {file.path!r}")
        for i in range(1, len(parts) + 1):
            path = "/".join(parts[:i])
            key = path.casefold()
            is_dir = i < len(parts)
            if key in nodes and (not is_dir or nodes[key] != (path, True)):
                raise ArchiveError(f"Conflicting snapshot paths at {path!r}")
            nodes[key] = (path, is_dir)
    return repo


def _child(base, *parts):
    """Reject filesystem redirects below the user's chosen archive root."""
    path = base
    for part in parts:
        path /= part
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ArchiveError(f"Archive path redirects elsewhere: {path}")
    return path


def _places(root, snapshot):
    parts = [*_validate(snapshot), snapshot.commit]
    return _child(root, "models", *parts), _child(root, ".incomplete", *parts)


def _windows_long_path(absolute):
    """Give an absolute Windows path extended-length semantics for Win32 I/O."""
    path = str(absolute)
    if path.startswith(("\\\\?\\", "\\\\.\\")):
        return absolute
    if path.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + path[2:])
    return Path("\\\\?\\" + path)


def _archive_root(root):
    root = Path(root)
    if os.name != "nt":
        return root.resolve()
    # Windows resolves a volume GUID to its current drive letter. Preserve explicit
    # volume addressing so reconnecting a different drive cannot redirect a transfer.
    if root.is_absolute() and root.drive.lower().startswith("\\\\?\\volume{") and root.drive.endswith("}"):
        return root
    # Prefix before resolution in case the chosen directory is already over
    # MAX_PATH. Reapply afterwards if resolving a junction removed the prefix.
    absolute = Path(os.path.abspath(root))
    return _windows_long_path(_windows_long_path(absolute).resolve())


def selected_root(root):
    """Keep explicitly selected files separate from full repository snapshots."""
    return _child(_archive_root(root), "selected-files")


@contextmanager
def _lock(root):
    # The OS releases this byte-range lock even on forced termination.
    if os.name == "nt":
        import msvcrt
    else:
        import fcntl
    with _child(root, ".archive.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ArchiveError(f"Could not lock {root}. Check for another running download.") from exc
        yield


def _length(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return 0
    if not stat.S_ISREG(info.st_mode):
        raise ArchiveError(f"Expected an ordinary file at {path}")
    return info.st_size


def bytes_to_download(root, snapshot):
    """Estimate missing bytes locally. A damaged partial may need to be fetched again."""
    done, stage = _places(_archive_root(root), snapshot)
    if _child(done, "manifest.json").is_file():
        return 0
    remaining = 0
    for file in snapshot.files:
        size = _length(_child(stage, "files", *_parts(file.path)))
        remaining += file.size - size if size <= file.size else file.size
    return remaining


def _space(root, amount):
    free = shutil.disk_usage(root).free
    if free < amount + RESERVE_BYTES:
        raise ArchiveError(f"Insufficient space on {root}: {amount:,} download bytes plus "
                           f"{RESERVE_BYTES:,} reserve required, {free:,} bytes free.")


def _new_hash(file):
    if file.algorithm == "sha256":
        return hashlib.sha256()
    return hashlib.sha1(f"blob {file.size}\0".encode("ascii"), usedforsecurity=False)


def _hash_existing(path, file, byte_progress=None, checkpoint=None):
    check = _new_hash(file)
    if path.exists():
        with path.open("rb") as stream:
            while True:
                if checkpoint:
                    checkpoint()
                block = stream.read(4 * CHUNK)
                if not block:
                    break
                check.update(block)
                if byte_progress:
                    byte_progress(file.path, stream.tell())
    return check


def _raise_walk_error(exc):
    raise exc


def _tree(stage, files):
    data = _child(stage, "files")
    wanted = {file.path for file in files}
    for directory, children, names in os.walk(data, onerror=_raise_walk_error):
        parent = Path(directory)
        for name in children:
            _child(parent, name)
        for name in names:
            path = _child(parent, name)
            if path.relative_to(data).as_posix() not in wanted:
                raise ArchiveError(f"Unexpected file in snapshot: {path}")


class _ConnectionBroken(Exception):
    def __init__(self, message, check, offset):
        super().__init__(message)
        self.check = check
        self.offset = offset


def _partial_signature(path, offset):
    """Detect a changed or replaced partial while waiting to reconnect."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        if not offset:
            return None
        raise
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1 or info.st_size != offset:
        raise ArchiveError(f"Partial file changed during download: {path}")
    return info.st_dev, info.st_ino, info.st_mtime_ns


def _retry_wait(delay, checkpoint):
    if checkpoint is None:
        time.sleep(delay)
        return
    while delay > 0:
        checkpoint()
        interval = min(delay, 0.25)
        time.sleep(interval)
        delay -= interval


def _copy_response(response, path, file, offset, check, progress, byte_progress=None, checkpoint=None):
    status = response.status
    end = file.size
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise ArchiveError(f"Unexpected transfer encoding for {file.path}")
    if status == 206:
        span = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
        if not span:
            raise ArchiveError(f"Invalid Content-Range for {file.path}")
        start, last, total = map(int, span.groups())
        if start != offset or total != file.size or not start <= last < total:
            raise ArchiveError(f"Server supplied a different byte range for {file.path}")
        end = last + 1
    elif status == 200:
        if offset:
            progress(f"Server restarted {file.path} from the beginning.")
            offset, check = 0, _new_hash(file)
            if byte_progress:
                byte_progress(file.path, 0)
    else:
        raise ArchiveError(f"Unexpected HTTP {status} for {file.path}")
    header = response.headers.get("Content-Length")
    if header is not None and (not header.isdigit() or int(header) != end - offset):
        raise ArchiveError(f"Server size disagrees with the inventory for {file.path}")
    last_update = time.monotonic()
    with path.open("ab" if offset else "wb") as output:
        if offset and output.tell() != offset:
            raise ArchiveError(f"Partial file changed during download: {path}")

        def suspend_transfer():
            output.flush()
            response.close()

        while offset < end:
            if checkpoint and checkpoint(suspend_transfer):
                # Resume from this hash state with a fresh Hub URL and Range request.
                return check, offset
            try:
                block = response.read(min(CHUNK, end - offset))
            except (OSError, http.client.HTTPException) as exc:
                raise _ConnectionBroken("Connection interrupted", check, offset) from exc
            if not block:
                raise _ConnectionBroken("Connection closed before the expected file size", check, offset)
            output.write(block)
            check.update(block)
            offset += len(block)
            if byte_progress:
                byte_progress(file.path, offset)
            if time.monotonic() - last_update >= 5:
                progress(f"{file.path}: {offset:,} / {file.size:,} bytes")
                last_update = time.monotonic()
        if offset == file.size:
            output.flush()
            os.fsync(output.fileno())
    return check, offset


def _fetch(path, snapshot, file, progress, byte_progress=None, checkpoint=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    size = _length(path)
    if path.exists() and path.stat().st_nlink > 1:
        raise ArchiveError(f"Partial file has another hard link: {path}")
    if size > file.size:
        path.unlink()
        size = 0
    if byte_progress:
        byte_progress(file.path, size)
    check = _hash_existing(path, file, checkpoint=checkpoint)
    failures = 0
    clean_retry = False
    while True:
        if checkpoint:
            checkpoint()
        if size == file.size:
            if check.hexdigest() == file.digest:
                if not path.exists():
                    path.touch()
                if byte_progress:
                    byte_progress(file.path, file.size)
                return
            path.unlink(missing_ok=True)
            if clean_retry or not file.size:
                raise ArchiveError(f"Checksum mismatch for {file.path}; the snapshot is incomplete.")
            progress(f"Checksum mismatch for {file.path}. Retrying the complete file.")
            size, check, clean_retry = 0, _new_hash(file), True
            if byte_progress:
                byte_progress(file.path, 0)
        _space(path.parent, file.size - size)
        try:
            with hub.open_file(snapshot, file, offset=size) as response:
                check, size = _copy_response(response, path, file, size, check, progress, byte_progress, checkpoint)
        except (hub.HubError, _ConnectionBroken) as exc:
            status = getattr(exc, "status", None)
            if (status is not None and status not in (408, 425, 429) and status < 500) or failures >= 3:
                raise ArchiveError(f"Download failed for {file.path}: {exc}") from exc
            failures += 1
            if isinstance(exc, _ConnectionBroken):
                # A server ignoring Range may have restarted both the file and its hash.
                check, size = exc.check, exc.offset
            before = _partial_signature(path, size)
            delay = min(30, max(2**(failures - 1), getattr(exc, "retry_after", 0) or 0))
            progress(f"Retrying {file.path} in {delay}s ({exc})")
            _retry_wait(delay, checkpoint)
            if _partial_signature(path, size) != before:
                raise ArchiveError(f"Partial file changed during download: {path}")


def _requested_aliases(repo_id, requested_ids):
    if isinstance(requested_ids, str):
        raise ArchiveError("Requested model IDs must be a collection of repository names.")
    try:
        return sorted({hub._valid_id(name) for name in requested_ids
                       if name != repo_id}, key=lambda name: (name.casefold(), name))
    except (TypeError, hub.HubError) as exc:
        raise ArchiveError("Invalid requested model ID in archive metadata.") from exc


def _manifest(snapshot, aliases):
    data = {"version": 1, "source": "huggingface", "repo_id": snapshot.repo_id,
            "commit": snapshot.commit, "archived_at": datetime.now(timezone.utc).isoformat(),
            "files": [{"path": f.path, "size": f.size, "algorithm": f.algorithm, "digest": f.digest}
                      for f in snapshot.files]}
    if aliases:
        data["requested_ids"] = aliases
    return data


def _write_manifest(directory, data):
    meta = _child(directory, "manifest.json")
    tmp = _child(directory, "manifest.tmp")
    tmp.unlink(missing_ok=True)
    with tmp.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(meta)


def _read_manifest(directory):
    try:
        with _child(directory, "manifest.json").open(encoding="utf-8") as stream:
            data = json.load(stream)
        if data["version"] != 1 or data["source"] != "huggingface":
            raise ValueError("Unsupported format or source")
        snapshot = hub.HubSnapshot(repo_id=data["repo_id"], commit=data["commit"],
                                   files=tuple(hub.HubFile(**file) for file in data["files"]))
        _validate(snapshot)
        if "requested_ids" in data:
            if not isinstance(data["requested_ids"], list):
                raise ValueError("Expected a list of requested model IDs")
            data["requested_ids"] = _requested_aliases(snapshot.repo_id, data["requested_ids"])
        return snapshot, data
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ArchiveError(f"Unreadable manifest in {directory}: {exc}") from exc


def _verify(directory, snapshot, *, byte_progress=None, checkpoint=None):
    _tree(directory, snapshot.files)
    for file in snapshot.files:
        path = _child(directory, "files", *_parts(file.path))
        if (not path.is_file() or _length(path) != file.size
                or _hash_existing(path, file, byte_progress, checkpoint).hexdigest() != file.digest):
            raise ArchiveError(f"Missing or damaged archived file: {path}")
        if byte_progress:
            byte_progress(file.path, file.size)


def _write_snapshot(root, snapshot, progress, requested_ids, byte_progress=None, checkpoint=None):
    done, stage = _places(root, snapshot)
    aliases = _requested_aliases(snapshot.repo_id, requested_ids)
    if done.exists():
        stored, manifest = _read_manifest(done)
        if (stored.repo_id != snapshot.repo_id or stored.commit != snapshot.commit
                or set(stored.files) != set(snapshot.files)):
            raise ArchiveError(f"Existing archive has a different inventory: {done}")
        progress(f"Verifying existing copy of {snapshot.repo_id} @ {snapshot.commit[:12]}")
        _verify(done, stored, byte_progress=byte_progress, checkpoint=checkpoint)
        known = manifest.get("requested_ids", [])
        if set(aliases).difference(known):
            manifest["requested_ids"] = _requested_aliases(snapshot.repo_id, known + aliases)
            _write_manifest(done, manifest)
        return done / "files"
    _space(root, bytes_to_download(root, snapshot))
    data = _child(stage, "files")
    data.mkdir(parents=True, exist_ok=True)
    _tree(stage, snapshot.files)
    for index, file in enumerate(snapshot.files, 1):
        if checkpoint:
            checkpoint()
        progress(f"[{index}/{len(snapshot.files)}] {file.path} ({file.size:,} bytes)")
        _fetch(_child(data, *_parts(file.path)), snapshot, file, progress, byte_progress, checkpoint)
    # Readers only see this directory after every file has passed its upstream hash.
    _write_manifest(stage, _manifest(snapshot, aliases))
    done.parent.mkdir(parents=True, exist_ok=True)
    stage.rename(done)
    return done / "files"


@contextmanager
def snapshot_writer(root):
    """Hold the process lock and allow threads to archive distinct commits concurrently."""
    root = _archive_root(root)
    root.mkdir(parents=True, exist_ok=True)
    condition = threading.Condition()
    active = set()
    accepting = True

    def write(snapshot, *, progress=print, requested_ids=(), byte_progress=None, checkpoint=None):
        identity = snapshot.repo_id.casefold(), snapshot.commit
        with condition:
            if not accepting:
                raise ArchiveError("This archive writer is closed.")
            if identity in active:
                raise ArchiveError(f"Already writing {snapshot.repo_id} @ {snapshot.commit}")
            active.add(identity)
        try:
            return _write_snapshot(root, snapshot, progress, requested_ids, byte_progress, checkpoint)
        finally:
            with condition:
                active.remove(identity)
                condition.notify_all()

    with _lock(root):
        try:
            yield write
        finally:
            with condition:
                accepting = False
                condition.wait_for(lambda: not active)


def archive_snapshot(root, snapshot, *, progress=print, requested_ids=(), byte_progress=None, checkpoint=None):
    """Resume, verify, and atomically publish one commit. Return its files directory."""
    with snapshot_writer(root) as write:
        return write(snapshot, progress=progress, requested_ids=requested_ids,
                     byte_progress=byte_progress, checkpoint=checkpoint)


def verify_archive(root, *, progress=print, verified=None, verified_files=None):
    """Verify every published manifest against local bytes, without contacting the Hub."""
    models = _child(_archive_root(root), "models")
    if not models.exists():
        return 0
    count = 0
    failures = []
    for folder, directories, _ in os.walk(models, onerror=_raise_walk_error):
        directory = Path(folder)
        parts = directory.relative_to(models).parts
        for name in directories:
            _child(directory, name)
        if len(parts) < 2:
            continue
        if len(parts) == 2 and (not COMMIT.fullmatch(parts[-1]) or
                (not (directory / "files").exists() and any(COMMIT.fullmatch(n) for n in directories))):
            continue
        directories.clear()
        try:
            snapshot, manifest = _read_manifest(directory)
            if tuple([*_parts(snapshot.repo_id), snapshot.commit]) != parts:
                raise ArchiveError(f"Manifest identity does not match its directory: {directory}")
            progress(f"Verifying {snapshot.repo_id} @ {snapshot.commit[:12]}")
            _verify(directory, snapshot)
            names = [snapshot.repo_id, *manifest.get("requested_ids", ())]
            if verified is not None:
                verified.update((name.casefold(), snapshot.commit) for name in names)
            if verified_files is not None:
                paths = frozenset(file.path for file in snapshot.files)
                verified_files.update((name.casefold(), snapshot.commit, paths) for name in names)
            count += 1
        except (ArchiveError, OSError) as exc:
            failures.append(str(exc))
    if failures:
        raise ArchiveError("\n".join(failures))
    return count
