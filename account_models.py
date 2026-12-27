"""Discover the signed-in user's model revisions without persisting account data."""

import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

import downloader
import hub


def _account_name():
    profile, _ = hub._json_page(f"{hub.HUB}/api/whoami-v2", "Checking Hugging Face sign-in")
    name = profile.get("name") if isinstance(profile, dict) else None
    if not isinstance(name, str) or not re.fullmatch(r"[\w.-]+", name) or name in (".", ".."):
        raise hub.HubError("Hugging Face did not supply a valid account name.")
    return name


def _resolve(row):
    """Return just the fields needed for one whole-repository download."""
    source = downloader.Source(row["id"], row["sha"], None, row["gated"])
    try:
        resolved = hub.resolve_snapshot(source.repo, source.commit)
        if resolved.repo_id != source.repo:
            return None
        snapshot = downloader.inventory(source, resolved)
    except downloader.EXPECTED_ERRORS:
        return None
    return {
        "repo": source.repo,
        "url": source.url,
        "commit": source.commit,
        "gated": source.gated,
        "private": row["private"],
        "size_bytes": downloader.size(snapshot),
        "inventory_sha256": downloader.fingerprint(snapshot),
    }


def discover(bundled: list[dict]) -> dict:
    """Match complete bundled revisions and resolve only missing account models."""
    author = _account_name()
    query = urlencode({"author": author, "expand": ["sha", "private", "gated", "disabled"],
                       "limit": hub._PAGE_SIZE}, doseq=True)
    bundled_names = {}
    names = set()
    for model in bundled:
        names.add(model["name"].casefold())
        sources = model["sources"]
        if len(sources) == 1 and "files" not in sources[0]:
            source = sources[0]
            bundled_names[source["repo"], source["commit"]] = model["name"]

    seen = set()
    pending, matched, models, private_matches = [], [], [], []
    skipped = 0
    for row in hub._rows(f"{hub.HUB}/api/models?{query}", "Listing your Hugging Face models"):
        try:
            repo = hub._valid_id(row.get("id"))
        except hub.HubError:
            skipped += 1
            continue
        commit = row.get("sha")
        if ("/" not in repo or repo.split("/")[0].casefold() != author.casefold()
                or row.get("disabled", False) is not False
                or type(row.get("private")) is not bool
                or (row.get("gated") is not False and row.get("gated") not in ("auto", "manual"))
                or not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}", commit)):
            skipped += 1
            continue
        if repo.casefold() in seen:
            continue
        seen.add(repo.casefold())
        name = bundled_names.get((repo, commit))
        if name:
            matched.append(name)
            if row["private"]:
                private_matches.append(name)
        else:
            pending.append(row)

    with ThreadPoolExecutor(max_workers=3) as pool:
        for source in pool.map(_resolve, sorted(pending, key=lambda row: row["id"].casefold())):
            if source is None:
                skipped += 1
                continue
            name = source["repo"]
            suffix = 1
            while name.casefold() in names:
                name = f"{source['repo']} @ {source['commit'][:8]}"
                if suffix > 1:
                    name += f" ({suffix})"
                suffix += 1
            names.add(name.casefold())
            models.append({"name": name, "sources": [source]})
    return {"author": author, "models": models, "skipped": skipped,
            "matched": sorted(matched, key=str.casefold), "private_matches": private_matches}
