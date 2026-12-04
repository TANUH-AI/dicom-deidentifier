"""Resolve the sources a command reads, download remote ones, and read local ones.

`resolve_sources` expands URLs, local DICOM files, directories and `.txt`/`.csv` lists into
`DicomSource` items, refusing any URL outside `allowed_prefixes`. `fetch_dicom` reads a local
file or downloads a URL into memory through `fetch`, which retries transient failures.
`is_url` says which of the two a string is, and `image_key` is the redacted form of a URL every
key shown or stored goes through.

A signed URL keeps its access token in the user info, query string or fragment, so the key
removes all three before anything is printed or stored. An allowed prefix must end in `/`,
scheme and host compare case-insensitively, and a URL carrying user info or a `..` path
segment, raw or percent-encoded, is refused outright. Redirects are never followed, because a
redirect could leave the hosts the caller allowed.
"""

from __future__ import annotations

import csv
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import unquote, urlsplit, urlunsplit

if TYPE_CHECKING:
    import httpx2 as httpx

DICOM_MAX_BYTES = 256 * 1024 * 1024  # mammograms run 40-60 MB; leave headroom
DICOM_TIMEOUT_SECONDS = 60.0
FETCH_ATTEMPTS = 3
FETCH_BACKOFF_SECONDS = 1.0
_RETRIED_STATUSES = {408, 429}
_DICOM_SUFFIXES = frozenset({".dcm", ".dicom"})
_URL_TOKEN = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://\S+")


class DicomSourceRefused(ValueError):
    """A source path or URL cannot be used. Never includes a URL query string."""


@dataclass(frozen=True)
class DicomSource:
    """One resolved DICOM input: either a remote URL or a local file path."""

    kind: Literal["url", "file"]
    raw: str
    key: str


@dataclass(frozen=True)
class Fetched:
    """One download's or read's result: the body, or None with the last error."""

    data: bytes | None
    attempts: int
    error: str | None


def is_url(value: str) -> bool:
    lower = value.strip().lower()
    return lower.startswith("http://") or lower.startswith("https://")


def image_key(url: str) -> str:
    """`url` without any user name or password, query string or fragment."""
    parts = urlsplit(url.strip())
    netloc = parts.netloc.rpartition("@")[2]
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def new_client(timeout: float = DICOM_TIMEOUT_SECONDS) -> httpx.Client:
    """A client that gives up after `timeout` seconds and never follows a redirect.

    `httpx2` is imported here, at call time, because the module is importable for its
    local-file half without the `remote` extra, and another package may own the `httpx`
    name in a shared environment.
    """
    import httpx2 as httpx

    return httpx.Client(timeout=timeout, follow_redirects=False)


def fetch(
    client: httpx.Client,
    url: str,
    *,
    attempts: int = FETCH_ATTEMPTS,
    max_bytes: int = DICOM_MAX_BYTES,
    backoff: float = FETCH_BACKOFF_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> Fetched:
    """Download `url`, trying up to `attempts` times.

    A timeout, a connection failure, a 5xx, a 408 or a 429 is tried again after `backoff`
    seconds, then twice that, and so on. Any other 4xx, a malformed URL, a redirect and a
    body larger than `max_bytes` are not retried, because trying again would get the same
    answer. The error string never carries the URL's query string.
    """
    import httpx2 as httpx

    error = "not attempted"
    for attempt in range(1, attempts + 1):
        if attempt > 1:
            sleep(backoff * 2 ** (attempt - 2))
        try:
            with client.stream("GET", url) as response:
                if response.is_redirect:
                    return Fetched(None, attempt, f"HTTP {response.status_code} redirect")
                if response.status_code >= 400:
                    error = f"HTTP {response.status_code}"
                    if response.status_code < 500 and response.status_code not in _RETRIED_STATUSES:
                        return Fetched(None, attempt, error)
                    continue
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > max_bytes:
                        return Fetched(None, attempt, f"body larger than {max_bytes} bytes")
                return Fetched(bytes(body), attempt, None)
        except (httpx.InvalidURL, httpx.UnsupportedProtocol) as failure:
            return Fetched(None, attempt, _redacted(failure))
        except httpx.HTTPError as failure:
            error = _redacted(failure)
    return Fetched(None, attempts, error)


def _redacted(failure: Exception) -> str:
    """The exception's class and message with every URL-looking substring reduced to its key.

    The message is scanned for anything that looks like a URL rather than replacing one known
    string, because httpx errors sometimes embed a normalised reconstruction of the URL that
    would not match the original text.
    """
    message = f"{type(failure).__name__}: {failure}"
    return _URL_TOKEN.sub(_keyed, message)


def _keyed(match: re.Match[str]) -> str:
    try:
        return image_key(match.group())
    except ValueError:
        return "<unparseable URL>"


def _normalised_prefix(prefix: str) -> str:
    """Validate and normalise an allowed URL prefix (must end with `/`, lowercase scheme/host)."""
    parts = urlsplit(prefix.strip())
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        raise DicomSourceRefused(f"Invalid allowed URL prefix: {prefix!r}")
    if not parts.path.endswith("/"):
        raise DicomSourceRefused(f"Allowed URL prefix must end with '/': {prefix!r}")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, "", ""))


def _url_matches_prefix(url: str, norm_prefixes: Sequence[str]) -> tuple[bool, str]:
    """Return `(matched, redacted_key)` for `url`, rejecting `..` traversal and userinfo."""
    parts = urlsplit(url.strip())
    key = image_key(url)
    if parts.username is not None or parts.password is not None:
        return False, key
    decoded_path = unquote(parts.path)
    if ".." in decoded_path.split("/"):
        return False, key
    normalised = urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, "", ""))
    return any(normalised.startswith(p) for p in norm_prefixes), key


def _is_dicom_file(path: Path) -> bool:
    """True when `path` has a DICOM extension or carries the 128-byte preamble + `DICM` magic.

    Also matches extensionless and UID-named files (e.g. `1.2.840.10008.1`).
    """
    if path.suffix.lower() in _DICOM_SUFFIXES:
        return True
    try:
        with path.open("rb") as handle:
            header = handle.read(132)
        return len(header) == 132 and header[128:132] == b"DICM"
    except OSError:
        return False


def resolve_sources(
    inputs: Sequence[str],
    *,
    allowed_prefixes: Sequence[str] = (),
) -> list[DicomSource]:
    """Expand `inputs` (URLs, local DICOM files, directories, or `.txt`/`.csv` lists) into
    `DicomSource` items. Raises `DicomSourceRefused` on invalid or disallowed inputs."""
    resolved: list[DicomSource] = []
    _resolve_into(
        inputs,
        allowed_prefixes=allowed_prefixes,
        norm_prefixes=None,
        stack=frozenset(),
        base_dir=None,
        out=resolved,
    )
    if not resolved:
        raise DicomSourceRefused("No DICOM sources provided")
    return resolved


def _resolve_into(
    inputs: Sequence[str],
    *,
    allowed_prefixes: Sequence[str],
    norm_prefixes: tuple[str, ...] | None,
    stack: frozenset[Path],
    base_dir: Path | None,
    out: list[DicomSource],
) -> None:
    for raw_item in inputs:
        item = raw_item.strip()
        if not item:
            continue
        if is_url(item):
            if norm_prefixes is None:
                norm_prefixes = tuple(_normalised_prefix(p) for p in allowed_prefixes)
            out.append(_resolve_url(item, norm_prefixes))
            continue

        path = Path(item)
        if not path.is_absolute() and base_dir is not None:
            candidate = base_dir / path
            if candidate.exists():
                path = candidate
        if not path.exists():
            raise DicomSourceRefused(f"Source does not exist: {item}")

        if path.is_dir():
            dcm_files = sorted(p for p in path.rglob("*") if p.is_file() and _is_dicom_file(p))
            if not dcm_files:
                raise DicomSourceRefused(f"No DICOM files found under directory: {item}")
            for dcm in dcm_files:
                out.append(DicomSource(kind="file", raw=str(dcm), key=str(dcm)))
        elif path.suffix.lower() in (".txt", ".csv"):
            real = path.resolve()
            if real in stack:
                raise DicomSourceRefused(f"Cycle detected in source list: {item}")
            entries = _read_list_file(path)
            _resolve_into(
                entries,
                allowed_prefixes=allowed_prefixes,
                norm_prefixes=norm_prefixes,
                stack=stack | {real},
                base_dir=path.parent,
                out=out,
            )
        else:
            out.append(DicomSource(kind="file", raw=str(path), key=str(path)))


def _read_list_file(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise DicomSourceRefused(f"Could not read source list {path}: {error}") from error

    if path.suffix.lower() == ".txt":
        return [
            line.strip()
            for line in text.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]

    # .csv: read `dicom_url`, `url`, `path`, or the first column. The first row is skipped as a
    # header only when it names no URL and no path that exists — checked in the working
    # directory and in the list's own folder, which is where a relative entry is read from.
    entries: list[str] = []
    reader = csv.reader(text.splitlines())
    rows = [row for row in reader if row and any(cell.strip() for cell in row)]
    if not rows:
        return entries
    header = [cell.strip().lower() for cell in rows[0]]
    col_idx = 0
    for name in ("dicom_url", "url", "path"):
        if name in header:
            col_idx = header.index(name)
            break
    else:
        first_cells = [cell.strip() for cell in rows[0] if cell.strip()]
        looks_like_source = any(
            is_url(cell) or Path(cell).exists() or (path.parent / cell).exists()
            for cell in first_cells
        )
        if looks_like_source:
            header = []
    data_rows = rows[1:] if header else rows
    for row in data_rows:
        if col_idx < len(row):
            cell = row[col_idx].strip()
            if cell and not cell.startswith("#"):
                entries.append(cell)
    return entries


def _resolve_url(url: str, norm_prefixes: tuple[str, ...]) -> DicomSource:
    matched, key = _url_matches_prefix(url, norm_prefixes)
    if not norm_prefixes:
        raise DicomSourceRefused(
            f"Refused URL {key}: no allowed URL prefixes configured "
            "(set allowed prefixes or pass --allow-prefix)"
        )
    if not matched:
        raise DicomSourceRefused(f"Refused URL {key}: does not match any allowed prefix")
    return DicomSource(kind="url", raw=url, key=key)


def fetch_dicom(
    source: DicomSource,
    *,
    client: httpx.Client | None = None,
    max_bytes: int = DICOM_MAX_BYTES,
) -> Fetched:
    """Read a local DICOM file or download a remote DICOM URL into memory."""
    if source.kind == "file":
        try:
            data = Path(source.raw).read_bytes()
        except OSError as error:
            return Fetched(None, 1, f"OS error: {error.strerror or error}")
        if len(data) > max_bytes:
            return Fetched(None, 1, f"body larger than {max_bytes} bytes")
        return Fetched(data, 1, None)

    if client is not None:
        return fetch(client, source.raw, max_bytes=max_bytes)

    with new_client() as own_client:
        return fetch(own_client, source.raw, max_bytes=max_bytes)
