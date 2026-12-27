"""Download pinned Hugging Face models and verify an archive offline."""

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import archive
import hub
import storage_plan
from pause_control import PauseControl
from storage_plan import display_path


CATALOG = Path(__file__).with_name("catalog.json")
EXPECTED_ERRORS = (ValueError, OSError, hub.HubError, archive.ArchiveError)


@dataclass(frozen=True)
class Source:
    repo: str
    commit: str
    files: tuple[str, ...] | None
    gated: str | bool
    inventory_sha256: str | None = None

    @property
    def url(self):
        return f"{hub.HUB}/{quote(self.repo)}"

    def root(self, destination):
        if self.files is None:
            return destination
        selection = hashlib.sha256("\0".join(self.files).encode()).hexdigest()
        return archive._child(destination, "selected-files", selection)

    def directory(self, destination):
        stub = hub.HubSnapshot(self.repo, self.commit, ())
        return archive._places(self.root(destination), stub)[0]


@dataclass(frozen=True)
class Model:
    name: str
    sources: tuple[Source, ...]


def read_catalog(path):
    with Path(path).open(encoding="utf-8-sig") as stream:
        return parse_catalog(json.load(stream))


def parse_catalog(data):
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("models"), list):
        raise ValueError("Expected a version 1 catalogue with a models list.")
    models = {}
    for entry in data["models"]:
        if not isinstance(entry, dict):
            raise ValueError("Expected a model object in the catalogue.")
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip() or name.strip() != name or name.casefold() in models:
            raise ValueError(f"Invalid or duplicate model name: {name!r}")
        if not isinstance(entry.get("sources"), list) or not entry["sources"]:
            raise ValueError(f"{name} needs at least one source.")
        sources = []
        for item in entry["sources"]:
            if not isinstance(item, dict):
                raise ValueError(f"Invalid source in {name}.")
            repo = hub._valid_id(item.get("repo"))
            archive._parts(repo)
            commit = item.get("commit")
            if not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}", commit):
                raise ValueError(f"{repo} requires an immutable 40-digit commit.")
            files = item.get("files")
            if "files" in item:
                if not isinstance(files, list) or not files or any(not isinstance(f, str) for f in files):
                    raise ValueError(f"{repo} needs a nonempty list of selected file paths.")
                for f in files:
                    archive._parts(f)
                if len({f.casefold() for f in files}) != len(files):
                    raise ValueError(f"{repo} has duplicate selected file paths.")
                files = tuple(sorted(files))
            gate = item.get("gated", False)
            if gate is not False and gate not in ("auto", "manual"):
                raise ValueError(f"Invalid gated value for {repo}.")
            expected = item.get("inventory_sha256")
            if "inventory_sha256" in item and (not isinstance(expected, str)
                                                or not re.fullmatch("[0-9a-f]{64}", expected)):
                raise ValueError(f"{repo} has an invalid inventory_sha256.")
            source = Source(repo, commit, files, gate, expected)
            if source in sources:
                raise ValueError(f"Duplicate source in {name}.")
            sources.append(source)
        models[name.casefold()] = Model(name, tuple(sources))
    if not models:
        raise ValueError("The catalogue has no models.")
    return models


class Events:
    def __init__(self, as_json):
        self.as_json = as_json
        self.lock = threading.Lock()

    def __call__(self, kind, model, message, source=None, **values):
        event = {"type": kind, "model": model, "message": message, **values}
        if source:
            event.update(repo=source.repo, url=source.url)
        with self.lock:
            if self.as_json:
                print(json.dumps(event, ensure_ascii=True), flush=True)
            elif kind == "progress":
                print(f"{model} | {message}: {values['downloaded']:,} / {values['total']:,} bytes "
                      f"({values['speed']/1e6:,.1f} MB/s)", flush=True)
            else:
                print(f"{model + ' | ' if model else ''}{message}", flush=True)


def failure(emit, model, source, exc):
    reason = exc
    while reason is not None:
        if getattr(reason, "status", None) in (401, 403):
            emit("access", model, f"Access required. Visit {source.url}, request or accept publisher access, "
                 "then retry with the approved Hugging Face account or a read token.", source)
            return
        reason = reason.__cause__
    emit("error", model, str(exc), source)


def inventory(source, resolved):
    if resolved.commit != source.commit:
        raise ValueError(f"{source.repo} resolved to a different commit.")
    files = resolved.files
    if source.files is not None:
        by_name = {f.path: f for f in files}
        missing = set(source.files) - by_name.keys()
        if missing:
            raise ValueError(f"{source.repo} is missing selected paths: {', '.join(sorted(missing))}")
        files = tuple(by_name[name] for name in source.files)
    if not files:
        raise ValueError(f"{source.repo} contains no files at {source.commit}.")
    snapshot = hub.HubSnapshot(source.repo, source.commit, tuple(files))
    archive._validate(snapshot)
    check_fingerprint(source, snapshot)
    return snapshot


def read_local(folder, source, *, alternatives=None):
    if not folder.is_dir():
        raise archive.ArchiveError(f"Missing snapshot for {source.repo} @ {source.commit} ({folder})")
    snapshot, _ = archive._read_manifest(folder)
    if snapshot.repo_id != source.repo or snapshot.commit != source.commit or not snapshot.files:
        raise archive.ArchiveError(f"Manifest identity or inventory is invalid: {folder}")
    if source.files is not None:
        paths = frozenset(f.path for f in snapshot.files)
        wanted = frozenset(source.files)
        if paths != wanted:
            # A single legacy folder can hold a different quant of the same commit.
            if alternatives is not None and (paths in alternatives or paths.isdisjoint(wanted)):
                return None
            raise archive.ArchiveError(f"Manifest does not match the selected files: {folder}")
    check_fingerprint(source, snapshot)
    return snapshot


def fingerprint(snapshot):
    records = sorted((f.path, f.size, f.algorithm, f.digest) for f in snapshot.files)
    contents = json.dumps([snapshot.repo_id, snapshot.commit, records],
                          ensure_ascii=True, separators=(",", ":")).encode()
    return hashlib.sha256(contents).hexdigest()


def check_fingerprint(source, snapshot):
    if source.inventory_sha256 and fingerprint(snapshot) != source.inventory_sha256:
        raise archive.ArchiveError(f"The inventory for {source.repo} @ {source.commit} "
                                   "differs from the pinned catalogue fingerprint.")


def receipt(source, folder, snapshot, *, write=False):
    target = archive._child(folder, "publisher-inventory.sha256")
    expected = fingerprint(snapshot)
    if target.exists():
        if target.stat().st_size > 100 or target.read_text(encoding="ascii").strip() != expected:
            raise archive.ArchiveError(f"The manifest differs from the recorded publisher inventory: {folder}")
        return
    if not write:
        if source.inventory_sha256:
            check_fingerprint(source, snapshot)
            return
        raise archive.ArchiveError(f"Missing publisher inventory receipt for {source.repo}. "
                                   "Run Download once to compare the snapshot to its pinned source.")
    tmp = archive._child(folder, "publisher-inventory.tmp")
    tmp.unlink(missing_ok=True)
    with tmp.open("x", encoding="ascii") as stream:
        stream.write(expected + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(target)


def size(snapshot):
    return sum(f.size for f in snapshot.files)


def plain_directory(path):
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError, PermissionError):
        return False
    return (stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def legacy_roots(destination):
    """Look only for known archive markers at the destination and one level below it."""
    roots = {False: [], True: []}
    if not destination.is_dir():
        return roots
    parents = [destination]
    with os.scandir(destination) as entries:
        for entry in entries:
            if entry.name.startswith(".") or entry.name.casefold() in {"models", "selected-files"}:
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except (FileNotFoundError, PermissionError):
                continue
            ignored = stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
            if stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & ignored:
                parents.append(Path(entry.path))
    for parent in [destination, *sorted(parents[1:])]:
        if parent != destination and plain_directory(parent / "models"):
            roots[False].append(parent)
        selected = parent / "selected-files"
        if plain_directory(selected) and plain_directory(selected / "models"):
            roots[True].append(selected)
    return roots


def locate(source, archives, alternatives):
    # Prefer current-format copies across all drives before trying older layouts.
    candidates = [(dest, source.directory(dest), False) for dest in archives]
    for dest, roots in archives.items():
        for root in roots[source.files is not None]:
            try:
                folder = archive._child(root, "models", *archive._parts(source.repo), source.commit)
            except (PermissionError, NotADirectoryError, archive.ArchiveError):
                # Ignore unrelated folders, links and junctions in older layouts.
                continue
            candidates.append((dest, folder, source.files is not None))
    for dest, folder, other_sets_possible in candidates:
        if not folder.exists():
            continue
        snapshot = read_local(folder, source, alternatives=alternatives if other_sets_possible else None)
        if snapshot is None:
            continue
        for f in snapshot.files:
            local = archive._child(folder, "files", *archive._parts(f.path))
            if not local.is_file() or archive._length(local) != f.size:
                raise archive.ArchiveError(f"Missing or wrongly sized archived file: {local}")
        return dest, folder, snapshot
    return None


def make_plan(action, models, destinations, emit, catalog_models, control):
    sources = list(dict.fromkeys(s for m in models for s in m.sources))
    snapshots, errors, found, existing = {}, {}, {}, {}
    with control.activity():
        archives = {dest: legacy_roots(dest) for dest in destinations}
    known_selections = {}
    for model in catalog_models:
        for s in model.sources:
            if s.files:
                known_selections.setdefault((s.repo,s.commit),set()).add(frozenset(s.files))
    need_remote = []
    for s in sources:
        try:
            with control.activity():
                item = locate(s, archives, known_selections.get((s.repo, s.commit), ()))
                if item:
                    dest, folder, local = item
                    existing[s] = dest
                    found[s] = folder
                    snapshots[s] = local
                    if action == "verify" or s.inventory_sha256:
                        receipt(s, folder, local)
                        continue
                elif action == "verify":
                    paths = ", ".join(map(display_path, destinations))
                    raise archive.ArchiveError(f"Missing snapshot for {s.repo} @ {s.commit} in {paths}")
            need_remote.append(s)
        except EXPECTED_ERRORS as exc:
            errors[s] = exc
    if need_remote:
        # Two variants of one repo share a single immutable upstream tree lookup.
        def resolve(repo, commit):
            with control.activity():
                return hub.resolve_snapshot(repo, commit)

        with ThreadPoolExecutor(max_workers=4) as pool:
            lookups = {(s.repo, s.commit): None for s in need_remote}
            for key in lookups:
                lookups[key] = pool.submit(resolve, *key)
            for s in need_remote:
                try:
                    remote = inventory(s, lookups[s.repo, s.commit].result())
                    if s in found and fingerprint(remote) != fingerprint(snapshots[s]):
                        raise archive.ArchiveError(f"The existing manifest differs from the publisher: {found[s]}")
                    snapshots[s] = remote
                except KeyboardInterrupt:
                    control.cancel()
                    raise
                except EXPECTED_ERRORS as exc:
                    errors[s] = exc
                    if s.gated and isinstance(exc, hub.HubError) and exc.status not in (401, 403):
                        # Some gated trees redact checksums while keeping metadata public.
                        try:
                            with control.activity():
                                check_gate(s)
                        except hub.HubError as auth:
                            if auth.status in (401, 403):
                                errors[s] = auth
    ready = []
    for m in models:
        failed = [s for s in m.sources if s in errors]
        for s in failed:
            failure(emit, m.name, s, errors[s])
        if not failed:
            ready.append(m)
    ready.sort(key=lambda m: (sum(size(snapshots[s]) for s in m.sources), m.name.casefold()))
    return ready, snapshots, found, existing, bool(errors)


class Meter:
    """Track absolute per-file offsets across all sources in one logical model."""
    def __init__(self, emit, model, phase, total, stop, clock=time.monotonic):
        self.emit, self.model, self.phase, self.total = emit, model, phase, total
        self.stop = stop
        self.offsets = {}
        self.done = self.previous = 0
        self.clock = clock
        self.at = clock()

    def update(self, key, n):
        if self.stop.is_set():
            raise InterruptedError("Stopped. Partial downloads are available for resume.")
        self.done += n - self.offsets.get(key, 0)
        self.offsets[key] = n
        now = self.clock()
        if now - self.at >= 1:
            self.publish(now)

    def publish(self, now=None):
        now = self.clock() if now is None else now
        rate = max(0, self.done-self.previous) / max(now-self.at, 0.001)
        self.emit("progress", self.model, self.phase, downloaded=self.done,
                  total=self.total, speed=round(rate), phase=self.phase.lower())
        self.at, self.previous = now, self.done

    def seed(self, source, snapshot, offsets):
        for f, offset in zip(snapshot.files, offsets):
            self.offsets[source, f.path] = offset
            self.done += offset
        self.previous = self.done


def check_gate(source):
    # Public file trees can be read even when this account cannot fetch weights.
    with hub._open(f"{hub.HUB}/api/models/{quote(source.repo)}/auth-check",
                   f"Checking read access to {source.repo}", {}):
        pass


class Queue:
    def __init__(self, targets, emit, snapshots, found, stack, control):
        self.targets, self.emit, self.snapshots, self.stack = targets, emit, snapshots, stack
        self.found = found
        self.control = control
        self.stop = threading.Event()
        self.writer_lock = threading.Lock()
        self.writers = {}
        self.locks = {s: threading.Lock() for s in snapshots}
        self.verified = set()

    def writer(self, root):
        with self.writer_lock:
            if root not in self.writers:
                self.writers[root] = self.stack.enter_context(archive.snapshot_writer(root))
            return self.writers[root]

    def run(self, model, action):
        total = sum(size(self.snapshots[s]) for s in model.sources)
        emit = self.emit
        s = model.sources[0]
        try:
            if action == "download":
                transfer = Meter(emit, model.name, "Downloading", total, self.stop, self.control.clock)
                for s in model.sources:
                    with self.control.activity():
                        snap = self.snapshots[s]
                        done, stage = archive._places(s.root(self.targets[s]), snap)
                        if s in self.found or done.is_dir():
                            offsets = [f.size for f in snap.files]
                        else:
                            offsets = [archive._length(archive._child(stage, "files", *archive._parts(f.path)))
                                       for f in snap.files]
                            offsets = [n if n <= f.size else 0 for n, f in zip(offsets, snap.files)]
                        transfer.seed(s, snap, offsets)
                with self.control.activity():
                    emit("status", model.name, "Downloading", downloaded=transfer.done, total=total, speed=0)
                for s in model.sources:
                    with self.locks[s], self.control.activity():
                        snap, root = self.snapshots[s], s.root(self.targets[s])
                        if self.stop.is_set():
                            raise InterruptedError("Stopped.")
                        if s in self.found or s.directory(self.targets[s]).exists():
                            for f in snap.files:
                                transfer.update((s, f.path), f.size)
                            continue
                        if s.gated:
                            check_gate(s)
                        self.writer(root)(snap, progress=lambda msg: None,
                                          byte_progress=lambda p,n: transfer.update((s,p),n),
                                          checkpoint=self.control.checkpoint)
                with self.control.activity():
                    transfer.publish()
            meter = Meter(emit, model.name, "Verifying", total, self.stop, self.control.clock)
            with self.control.activity():
                emit("status", model.name, "Verifying files on disk", downloaded=0, total=total, speed=0)
            for s in model.sources:
                snap = self.snapshots[s]
                with self.locks[s], self.control.activity():
                    if s in self.verified:
                        for f in snap.files:
                            meter.update((s, f.path), f.size)
                        continue
                    destination = self.targets[s]
                    folder = self.found.get(s) or s.directory(destination)
                    write_receipt = action == "download" and (s not in self.found or
                                    (not s.inventory_sha256 and folder == s.directory(destination)))
                    if write_receipt:
                        self.writer(s.root(destination))
                    local = read_local(folder, s)
                    if fingerprint(local) != fingerprint(snap):
                        raise archive.ArchiveError(f"The archived manifest differs from {s.repo} @ {s.commit}.")
                    if action == "verify" or s.inventory_sha256 or (folder / "publisher-inventory.sha256").exists():
                        receipt(s, folder, local)
                    archive._verify(folder, local,
                                    byte_progress=lambda p,n: meter.update((s,p),n),
                                    checkpoint=self.control.checkpoint)
                    if write_receipt:
                        receipt(s, folder, snap, write=True)
                    self.verified.add(s)
            with self.control.activity():
                meter.publish()
                emit("complete", model.name, "Verified all selected files on disk",
                     downloaded=total, total=total, speed=0)
            return True
        except EXPECTED_ERRORS as exc:
            failure(emit, model.name, s, exc)
            return False


def report_placement(action, emit, models, snapshots, targets, remaining, volumes, problems, failed):
    free = sum(volume.free for volume in volumes)
    if action != "verify":
        drives = [dict(roots=list(map(display_path, v.roots)), free=v.free, assigned=v.assigned)
                  for v in volumes]
        details = " · ".join(f"{v['roots'][0]}: {v['assigned']:,} bytes assigned, {v['free']:,} free"
                             for v in drives)
        emit("storage", "", details, volumes=drives, fits=not problems)
    for model in models:
        total = sum(size(snapshots[s]) for s in model.sources)
        missing = sum(remaining[s] for s in model.sources)
        problem = next((problems[s] for s in model.sources if s in problems), None)
        paths = [] if problem else list(dict.fromkeys(display_path(targets[s]) for s in model.sources))
        emit("placement", model.name, ", ".join(paths) or "Needs space",
             destinations=paths, remaining=missing, total=total)
        if problem:
            emit("error", model.name, problem)
        elif action == "plan":
            emit("complete", model.name, f"{total:,} bytes total; {missing:,} bytes left to download.",
                 downloaded=total-missing, total=total, speed=0, remaining=missing, free=free)
    if action == "plan":
        label = "Partial inventory" if failed else "Selection"
        required = sum(remaining.values())
        total = sum(size(snapshots[s]) for s in remaining)
        message = (f"{label}: {required:,} additional bytes across distinct sources. "
                   f"{free:,} bytes free across {len(volumes)} volume(s).")
        if problems:
            message += " The full selection needs more space."
        emit("summary", "", message, action="plan", total=total, remaining=required,
             free=free, fits=not problems, partial=failed)


def read_session(fd, catalog):
    # Read just the first line. PauseControl needs the rest of this pipe, even
    # when the first pause was sent before the worker finished starting up.
    with os.fdopen(os.dup(fd), "rb", buffering=0) as pipe:
        request = json.loads(pipe.readline())
    if not isinstance(request, dict):
        raise ValueError("Invalid session selection.")
    names = request.get("selected")
    if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
        raise ValueError("Select at least one session model.")
    extra = parse_catalog({"version": 1, "models": request.get("models")})
    if catalog.keys() & extra.keys():
        raise ValueError("A session model conflicts with a built-in model.")
    catalog.update(extra)
    return names


def run(args, emit):
    if args.account:
        from account_models import discover
        with Path(args.catalog).open(encoding="utf-8-sig") as stream:
            result = discover(json.load(stream)["models"])
        if args.json_events:
            emit("account", "", "Account models loaded.", **result)
        else:
            for name in result["matched"]:
                emit("status", name, "Private · in catalogue" if name in result["private_matches"] else "In catalogue")
            for model in result["models"]:
                emit("status", model["name"], "Private" if model["sources"][0]["private"] else "Public")
            emit("summary", "", f"{result['skipped']} skipped.")
        return 0
    catalog = read_catalog(args.catalog)
    if args.session:
        args.model = read_session(sys.stdin.fileno(), catalog)
    control = PauseControl(emit)
    if args.interactive_control:
        control.listen(sys.stdin.fileno())
    if args.model:
        missing = [name for name in args.model if name.casefold() not in catalog]
        if missing:
            raise ValueError("Unknown catalogue model(s): " + ", ".join(missing))
        models = list(dict.fromkeys(catalog[k.casefold()] for k in args.model))
    else:
        models = list(catalog.values())
    if args.action == "list":
        for m in models:
            emit("status", m.name, ", ".join(s.repo for s in m.sources), m.sources[0])
        return 0
    with control.activity():
        destinations = list(dict.fromkeys(archive._archive_root(path.expanduser()) for path in args.destination))
        volumes = storage_plan.inspect_volumes(destinations)
        for m in models:
            emit("status", m.name, "Reading local inventory" if args.action=="verify" else "Checking archive and catalogue")
    ready, snapshots, found, existing, failed = make_plan(
        args.action, models, destinations, emit, catalog.values(), control)
    if not ready and args.action != "plan":
        return int(failed)
    with control.activity():
        targets, remaining, problems = storage_plan.distribute(ready, snapshots, existing, volumes)
        report_placement(args.action, emit, ready, snapshots, targets, remaining, volumes, problems, failed)
    if problems:
        return 1
    if args.action != "plan":
        with ExitStack() as stack, ThreadPoolExecutor(max_workers=args.jobs) as pool:
            queue = Queue(targets, emit, snapshots, found, stack, control)
            tasks = [pool.submit(queue.run, model, args.action) for model in ready]
            try:
                for task in as_completed(tasks):
                    if not task.result():
                        failed = True
            except KeyboardInterrupt:
                queue.stop.set()
                control.cancel()
                for task in tasks:
                    task.cancel()
                raise
    return int(failed)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("list","plan","download","verify"))
    parser.add_argument("--catalog", type=Path, default=CATALOG, help="Catalogue JSON file")
    parser.add_argument("--destination", action="append", type=Path,
                        help="Archive folder. Repeat to distribute models across drives.")
    parser.add_argument("--json-events", action="store_true", help="Print one JSON event per line")
    parser.add_argument("--interactive-control", action="store_true",
                        help="Read pause and resume commands from stdin while downloading or verifying")
    parser.add_argument("--jobs", type=int, choices=range(1,9), default=2, metavar="1-8",
                        help="Concurrent model jobs (default 2)")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--model", action="append", help="Catalogue name; repeat to select several models")
    choice.add_argument("--all", action="store_true", help="Select every model")
    choice.add_argument("--account", action="store_true", help="List models owned by your signed-in account")
    choice.add_argument("--session", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.account and args.action != "list":
        parser.error("--account requires list.")
    if args.interactive_control and args.action not in {"download", "verify"}:
        parser.error("--interactive-control requires download or verify.")
    if args.action != "list" and (not args.destination or not (args.model or args.all or args.session)):
        parser.error("Provide --destination and either --model NAME or --all.")
    emit = Events(args.json_events)
    try:
        return run(args, emit)
    except KeyboardInterrupt:
        emit("error", "", "Stopped. Rerun the same download to resume.")
        return 130
    except EXPECTED_ERRORS as exc:
        emit("error", "", str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
