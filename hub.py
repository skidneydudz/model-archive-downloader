"""Small read-only client for the Hugging Face Hub."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from typing import Iterator
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


HUB = "https://huggingface.co"
_PAGE_SIZE = 500
_TIMEOUT = 45
_TRANSIENT = {408, 429, 500, 502, 503, 504}


@dataclass(frozen=True)
class HubFile:
    path: str
    size: int
    algorithm: str
    digest: str


@dataclass(frozen=True)
class HubSnapshot:
    repo_id: str
    commit: str
    files: tuple[HubFile, ...]


class HubError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, retry_after: int | None = None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def _is_hub(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc.lower() in {"huggingface.co", "huggingface.co:443"}


class _HubRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urlsplit(newurl)
        if parts.scheme != "https" or not parts.hostname or parts.username is not None:
            raise HubError("Hugging Face returned an unsafe redirect.")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and _is_hub(req.full_url) and _is_hub(newurl):
            auth = req.get_header("Authorization")
            if auth:
                redirected.add_unredirected_header("Authorization", auth)
        return redirected


_OPENER = build_opener(_HubRedirects())


def _retry_after(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return max(0, int(value))
    except ValueError:
        try:
            return max(0, round(parsedate_to_datetime(value).timestamp() - time.time()))
        except (ValueError, TypeError, OverflowError):
            return None


def _access_token() -> str:
    token = os.environ.get("HF_TOKEN", "").strip()
    if token:
        return token
    if os.environ.get("HF_HUB_DISABLE_IMPLICIT_TOKEN", "").upper() in {"1", "ON", "YES", "TRUE"}:
        return ""
    cache = Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache")
    home = Path(os.environ.get("HF_HOME") or cache / "huggingface")
    path = Path(os.environ.get("HF_TOKEN_PATH") or home / "token").expanduser()
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeError):
        raise HubError("Could not read the saved Hugging Face login. Run hf auth login to refresh it.") from None


def _open(url: str, label: str, headers: dict[str, str]):
    if not _is_hub(url):
        raise HubError("Expected an HTTPS address on huggingface.co.")
    request = Request(url, headers={"User-Agent": "Model-Archive/1.0", "Accept-Encoding": "identity", **headers})
    token = _access_token()
    if token:
        if not token.isascii() or any(ch.isspace() or not ch.isprintable() for ch in token):
            raise HubError("The Hugging Face access token contains invalid characters.")
        # urllib never copies this header automatically when following a redirect.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        return _OPENER.open(request, timeout=_TIMEOUT)
    except HTTPError as exc:
        wait = _retry_after(exc.headers.get("Retry-After"))
        code = exc.code
        exc.close()
        hints = {
            401: "Check the model name and run hf auth login if access is required.",
            403: "Check the model page for access, then use hf auth login with an approved account.",
            404: "Check the model name, revision and file availability.",
            429: "Hugging Face is rate-limiting requests. Try again later.",
        }
        hint = hints.get(code, "Try again if the service is temporarily unavailable.")
        raise HubError(f"{label}: HTTP {code}. {hint}", code, wait) from None
    except (URLError, OSError, HTTPException) as exc:
        # A redirected URL may contain an expiring storage signature. Omit it.
        raise HubError(f"{label}: connection failed ({type(exc).__name__}). Check network access and retry.") from None


def _json_page(url: str, label: str):
    for attempt in range(3):
        try:
            with _open(url, label, {"Accept": "application/json"}) as response:
                payload = json.load(response)
                link = response.headers.get("Link", "")
                match = re.search(r'<([^>]+)>\s*;\s*rel="next"', link, re.IGNORECASE)
                next_page = urljoin(response.url, match.group(1)) if match else None
                if next_page and not _is_hub(next_page):
                    raise HubError("The Hub returned a pagination link outside huggingface.co.")
                return payload, next_page
        except HubError as exc:
            if attempt == 2 or exc.status not in _TRANSIENT | {None}:
                raise
            delay = exc.retry_after if exc.retry_after is not None else 2**attempt
            if delay > 15:
                raise
        except (HTTPException, OSError) as exc:
            if attempt == 2:
                raise HubError(f"{label}: unable to read the response ({type(exc).__name__}).") from None
            delay = 2**attempt
        except (UnicodeError, ValueError):
            raise HubError(f"{label}: the Hub returned invalid JSON.") from None
        time.sleep(delay)


def _rows(url: str, label: str) -> Iterator[dict]:
    seen_pages = set()
    while url:
        if url in seen_pages:
            raise HubError(f"{label}: the Hub repeated a page of results.")
        seen_pages.add(url)
        page, url = _json_page(url, label)
        if not isinstance(page, list):
            raise HubError(f"{label}: the Hub returned an invalid list.")
        for item in page:
            if not isinstance(item, dict):
                raise HubError(f"{label}: the Hub returned an invalid entry.")
            yield item


def _valid_id(repo_id: str) -> str:
    if not isinstance(repo_id, str):
        raise HubError("Expected a Hugging Face model ID.")
    parts = repo_id.split("/")
    if len(parts) > 2 or any(not re.fullmatch(r"[\w.-]+", p) or p in {".", ".."} for p in parts):
        raise HubError(f"Invalid model ID {repo_id!r}. Use owner/model or a Hub model alias.")
    return repo_id


def list_models(author: str) -> Iterator[str]:
    """Yield all visible model IDs owned by one publisher, following the Hub cursor."""
    if not isinstance(author, str) or "/" in author:
        raise HubError("Expected a Hugging Face account or organization name.")
    _valid_id(author)
    params = urlencode({"author": author, "sort": "id", "expand": "sha", "limit": _PAGE_SIZE})
    seen = set()
    for row in _rows(f"{HUB}/api/models?{params}", f"Listing {author}"):
        repo_id = _valid_id(row.get("id"))
        if repo_id not in seen:
            seen.add(repo_id)
            yield repo_id


def _file(row: dict) -> HubFile:
    path = row.get("path")
    if (not isinstance(path, str) or "\\" in path or any(ord(c) < 32 for c in path)
            or any(p in {"", ".", ".."} for p in path.split("/"))):
        raise HubError("The Hub returned an invalid file path.")
    size = row.get("size")
    if type(size) is not int or size < 0:
        raise HubError(f"The Hub did not supply a valid size for {path!r}.")
    lfs = row.get("lfs")
    if lfs is None and not row.get("xetHash"):
        algorithm, digest, length = "git-sha1", row.get("oid"), 40
    else:
        if not isinstance(lfs, dict) or lfs.get("size") != size:
            raise HubError(f"The Hub did not supply complete LFS metadata for {path!r}.")
        algorithm, digest, length = "sha256", lfs.get("oid"), 64
    if not isinstance(digest, str) or not re.fullmatch(rf"[0-9a-f]{{{length}}}", digest):
        raise HubError(f"The Hub did not supply a valid {algorithm} digest for {path!r}.")
    return HubFile(path, size, algorithm, digest)


def _pinned_siblings(repo: str, commit: str) -> dict[str, dict]:
    label = f"Reading file metadata for {repo}@{commit}"
    data, _ = _json_page(f"{HUB}/api/models/{quote(repo)}/revision/{commit}?blobs=true", label)
    if (not isinstance(data, dict) or data.get("id") != repo or data.get("sha") != commit
            or not isinstance(data.get("siblings"), list)):
        raise HubError(f"{label}: the Hub did not return the pinned file inventory.")
    siblings = {}
    for entry in data["siblings"]:
        name = entry.get("rfilename") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not name or name in siblings:
            raise HubError(f"{label}: the Hub returned an invalid or duplicate file name.")
        siblings[name] = entry
    return siblings


def resolve_snapshot(repo_id: str, revision: str = "main") -> HubSnapshot:
    """Resolve a branch, tag or commit and enumerate the tree at that exact commit."""
    _valid_id(repo_id)
    if not isinstance(revision, str) or not revision or revision in {".", ".."}:
        raise HubError("Expected a branch, tag or commit for the revision.")
    label = f"Resolving {repo_id}@{revision}"
    info_url = f"{HUB}/api/models/{quote(repo_id)}/revision/{quote(revision, safe='')}?expand=sha&expand=gated"
    info, _ = _json_page(info_url, label)
    commit = info.get("sha") if isinstance(info, dict) else None
    if not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}", commit):
        raise HubError(f"{label}: the Hub did not return a full commit hash.")
    canonical_id = _valid_id(info.get("id"))
    tree_url = f"{HUB}/api/models/{quote(canonical_id)}/tree/{commit}?recursive=true&limit={_PAGE_SIZE}"
    files = {}
    siblings = None
    for row in _rows(tree_url, f"Listing files for {canonical_id}@{commit[:12]}"):
        if row.get("type") == "directory":
            continue
        if row.get("type") != "file":
            raise HubError(f"{canonical_id}: the tree contains an unsupported entry type.")
        lfs = row.get("lfs")
        if (info.get("gated") in ("auto", "manual", True) and isinstance(lfs, dict)
                and lfs.get("oid") in (None, "*" * 64) and isinstance(row.get("path"), str)):
            if siblings is None:
                siblings = _pinned_siblings(canonical_id, commit)
            entry = siblings.get(row["path"], {})
            blob_lfs = entry.get("lfs")
            if (not isinstance(blob_lfs, dict) or type(entry.get("size")) is not int
                    or type(blob_lfs.get("size")) is not int or entry["size"] != row.get("size")
                    or blob_lfs["size"] != entry["size"]
                    or (row.get("oid") is not None and entry.get("blobId") != row["oid"])):
                raise HubError(f"The Hub returned inconsistent pinned metadata for {row['path']!r}.")
            row = {**row, "lfs": {**lfs, "oid": blob_lfs.get("sha256")}}
        file = _file(row)
        if file.path in files:
            raise HubError(f"{canonical_id}: the Hub returned duplicate file {file.path!r}.")
        files[file.path] = file
    return HubSnapshot(canonical_id, commit, tuple(files[path] for path in sorted(files)))


def open_file(snapshot: HubSnapshot, file: HubFile, offset: int = 0):
    """Open an uncompressed stream. Callers check the range before appending bytes."""
    if type(offset) is not int or offset < 0:
        raise ValueError("A download offset must be a nonnegative integer.")
    repo = quote(_valid_id(snapshot.repo_id))
    url = f"{HUB}/{repo}/resolve/{quote(snapshot.commit, safe='')}/{quote(file.path)}?download=true"
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    return _open(url, f"Downloading {snapshot.repo_id}/{file.path}", headers)
