"""Place new model bundles and resumable transfers across archive volumes."""

from __future__ import annotations

import shutil
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import archive

if TYPE_CHECKING:
    from downloader import Source


def display_path(root: Path) -> str:
    path = str(root)
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    if path.startswith("\\\\?\\") and path[5:7] == ":\\":
        return path[4:]
    return path


def probe_volume(root: Path):
    """Use the nearest existing directory so a preview creates no files."""
    for path in (root, *root.parents):
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise OSError(f"Cannot access {display_path(root)}. Check the drive and folder permissions.") from exc
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Choose a folder. {display_path(path)} is a file.")
        try:
            return info.st_dev, shutil.disk_usage(path).free
        except OSError as exc:
            raise OSError(f"Cannot read free space at {display_path(root)}. Check the drive.") from exc
    raise OSError(f"Drive unavailable for {display_path(root)}. Reconnect it or choose another folder.")


@dataclass
class Volume:
    roots: list[Path]
    free: int
    assigned: int = 0


def inspect_volumes(destinations):
    """Aliases, subfolders and junctions on one filesystem share one capacity."""
    devices = {}
    for root in destinations:
        device, free = probe_volume(root)
        volume = devices.setdefault(device, Volume([], free))
        volume.roots.append(root)
        volume.free = min(volume.free, free)
    return list(devices.values())


@dataclass(frozen=True)
class Choice:
    root: Path
    volume: int
    size: int


@dataclass(frozen=True)
class Bundle:
    sources: tuple[Source, ...]
    choices: tuple[Choice, ...]
    partial: bool = False

    @property
    def minimum(self):
        return min(c.size for c in self.choices)


def _partials(source, snapshot, total, volumes):
    """Prefer the most advanced partial on each drive, including secondary folders."""
    for i, volume in enumerate(volumes):
        best = None
        for root in volume.roots:
            base = source.root(root)
            _, stage = archive._places(base, snapshot)
            if stage.is_dir():
                left = archive.bytes_to_download(base, snapshot)
                if left < total and (best is None or left < best.size):
                    best = Choice(root, i, left)
        if best is not None:
            yield best


def _options(bundle, capacity):
    eligible = [c for c in bundle.choices if capacity[c.volume] >= c.size]
    return sorted(eligible, key=lambda c: (c.size, capacity[c.volume] - c.size, c.volume))


def _allocate(bundles, usable):
    """Largest first after pinned partials. Try tighter packing if balancing strands space."""
    def greedy(balance):
        chosen = []
        capacity = usable.copy()
        for bundle in bundles:
            options = _options(bundle, capacity)
            if not options:
                chosen.append(None)
                continue
            choice = options[0]
            if balance and not bundle.partial:
                # Equalise the share of each drive's initial available space used by this job.
                choice = max(options, key=lambda c: (capacity[c.volume] / max(1, usable[c.volume]),
                                                      capacity[c.volume]))
            chosen.append(choice)
            capacity[choice.volume] -= choice.size
        return chosen

    chosen = greedy(balance=True)
    if all(chosen) or sum(b.minimum for b in bundles) > sum(max(0, n) for n in usable):
        return chosen
    if any(not _options(b, usable) for b in bundles):
        return chosen
    compact = greedy(balance=False)
    if all(compact) or len(bundles) > 128:
        return compact

    # Two valid greedy orders can both miss a fit. Bound retries for large catalogues.
    dead_ends = set()
    budget = 50_000

    def search(position, capacity):
        nonlocal budget
        if position == len(bundles):
            return True
        state = position, tuple(capacity)
        if budget <= 0 or state in dead_ends:
            return False
        budget -= 1
        bundle = bundles[position]
        seen = set()
        for choice in _options(bundle, capacity):
            index = choice.volume
            # All remaining fresh bundles can use any drive with equal free space.
            if not bundle.partial and capacity[index] in seen:
                continue
            seen.add(capacity[index])
            capacity[index] -= choice.size
            if search(position + 1, capacity):
                compact[position] = choice
                return True
            capacity[index] += choice.size
        dead_ends.add(state)
        return False

    return compact if search(0, usable.copy()) else chosen


def distribute(models, snapshots, existing, volumes):
    """Assign each source exactly once. Group the new sources of each model together."""
    targets = {}
    remaining = {}
    bundles = []
    for model in models:
        fresh = []
        for source in model.sources:
            if source in remaining:
                continue
            if source in existing:
                targets[source] = existing[source]
                remaining[source] = 0
                continue
            snapshot = snapshots[source]
            total = sum(file.size for file in snapshot.files)
            remaining[source] = total
            partials = tuple(_partials(source, snapshot, total, volumes))
            if partials:
                bundles.append(Bundle((source,), partials, partial=True))
            else:
                fresh.append(source)
        if fresh:
            amount = sum(remaining[s] for s in fresh)
            choices = tuple(Choice(v.roots[0], i, amount) for i, v in enumerate(volumes))
            bundles.append(Bundle(tuple(fresh), choices))

    bundles.sort(key=lambda b: (not b.partial, -b.minimum))
    # A negative capacity excludes a drive even for a fully staged, unpublished file.
    usable = [v.free - archive.RESERVE_BYTES for v in volumes]
    problems = {}
    for bundle, choice in zip(bundles, _allocate(bundles, usable)):
        if bundle.partial:
            remaining[bundle.sources[0]] = choice.size if choice else bundle.minimum
        if choice:
            volumes[choice.volume].assigned += choice.size
            for source in bundle.sources:
                targets[source] = choice.root
        else:
            if bundle.partial:
                paths = ", ".join(display_path(c.root) for c in bundle.choices)
                message = f"Free space where this partial download is stored ({paths}) to resume."
            else:
                message = ("The selection cannot fit across these drives. This model needs "
                           f"{bundle.minimum + archive.RESERVE_BYTES:,} free bytes on a single drive "
                           "including the reserve. Add a drive or select fewer models.")
            for source in bundle.sources:
                problems[source] = message
    return targets, remaining, problems
