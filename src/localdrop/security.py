"""Filename/path safety, checksums, disk checks and streaming ZIP helpers."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import time
import unicodedata
import zipfile

CHUNK_SIZE = 4 * 1024 * 1024  # 4 MiB streaming chunks
DISK_RESERVE_BYTES = 64 * 1024 * 1024  # keep a little headroom on the volume

_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')


class TransferError(Exception):
    """A user-facing transfer failure."""


class DiskSpaceError(TransferError):
    """Raised when the destination volume does not have enough free space."""


def sha256_file(path: str | os.PathLike[str]) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def is_valid_sha256(value: object) -> bool:
    if not isinstance(value, str):
        return False
    value = value.strip().lower()
    return len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def sanitize_filename(name: object, default: str = "file") -> str:
    """Return a single safe path component that cannot escape a directory."""
    if not isinstance(name, str):
        name = str(name or "")
    name = unicodedata.normalize("NFC", name)
    # Only the final component is ever kept, no matter what separators arrive.
    name = name.replace("\\", "/").split("/")[-1]
    name = _INVALID_CHARS.sub("_", name)
    name = name.strip().rstrip(". ")
    if not name or name in (".", ".."):
        return default

    stem, ext = os.path.splitext(name)
    # Windows reserves device names even when followed by an extension (NUL.tar.gz).
    if stem.upper() in _WIN_RESERVED or stem.split(".")[0].upper() in _WIN_RESERVED:
        stem = "_" + stem
    if not stem:
        stem = default
    # Keep names comfortably below Windows path component limits.
    if len(stem) > 110:
        stem = stem[:110].rstrip(". ") or default
    if len(ext) > 24:
        ext = ext[:24]
    result = (stem + ext).strip().rstrip(". ")
    return result or default


def sanitize_rel_path(rel_path: object, fallback_name: object = "file", max_depth: int = 12) -> str:
    """Sanitize a browser supplied relative path (used for folder uploads/ZIP entries)."""
    raw = str(rel_path or "").replace("\\", "/")
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", ".", ".."):
            continue
        # Strip drive prefixes such as "C:" from the first component.
        part = re.sub(r"^[A-Za-z]:", "", part)
        part = part.strip()
        if not part or part in (".", ".."):
            continue
        parts.append(sanitize_filename(part, default="file"))
        if len(parts) >= max_depth:
            break
    if not parts:
        parts = [sanitize_filename(fallback_name, default="file")]
    return "/".join(parts)


def unique_arcname(arcname: str, used: set[str]) -> str:
    """Deduplicate ZIP entry names case-insensitively, keeping the extension."""
    candidate = arcname
    base, ext = os.path.splitext(arcname)
    n = 2
    while candidate.lower() in used:
        candidate = f"{base} ({n}){ext}"
        n += 1
    used.add(candidate.lower())
    return candidate


def check_disk_space(path: str | os.PathLike[str], required_bytes: int, what: str = "transfer") -> None:
    """Raise DiskSpaceError if the volume holding *path* lacks room for the transfer."""
    target = os.fspath(path)
    while target and not os.path.exists(target):
        parent = os.path.dirname(target)
        if parent == target:
            break
        target = parent
    free = shutil.disk_usage(target or ".").free
    needed = max(0, int(required_bytes)) + DISK_RESERVE_BYTES
    if free < needed:
        raise DiskSpaceError(
            f"Not enough free disk space for {what}: need {format_size(needed)}, "
            f"only {format_size(free)} available."
        )


def format_size(num_bytes: int | float) -> str:
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


class _HashingWriter:
    """File-like writer that hashes every byte written through it."""

    def __init__(self, fh) -> None:
        self._fh = fh
        self._hasher = hashlib.sha256()

    def write(self, data) -> int:
        self._hasher.update(data)
        return self._fh.write(data)

    def flush(self) -> None:
        self._fh.flush()

    def tell(self) -> int:
        return self._fh.tell()

    def hexdigest(self) -> str:
        return self._hasher.hexdigest()


def build_zip(zip_path: str | os.PathLike[str], entries: list[tuple[str, str]]) -> str:
    """Create a STORED (fast, no RAM blow-up) ZIP64 archive and return its SHA-256."""
    used: set[str] = set()
    with open(zip_path, "wb") as raw_fh:
        writer = _HashingWriter(raw_fh)
        with zipfile.ZipFile(writer, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
            for src, arc in entries:
                safe_arc = unique_arcname(sanitize_rel_path(arc, os.path.basename(src)), used)
                info = zipfile.ZipInfo.from_file(src, arcname=safe_arc)
                info.compress_type = zipfile.ZIP_STORED
                with open(src, "rb") as src_fh, zf.open(info, "w", force_zip64=True) as dst_fh:
                    shutil.copyfileobj(src_fh, dst_fh, length=CHUNK_SIZE)
        return writer.hexdigest()


def choose_archive_name(
    files: list[dict],
    provided: object = None,
    prefix: str = "LocalDrop",
) -> str:
    """Pick a safe .zip archive name for a packaged batch."""
    if isinstance(provided, str) and provided.strip():
        name = sanitize_filename(provided.strip(), default="LocalDrop.zip")
        if not name.lower().endswith(".zip"):
            name += ".zip"
        return name

    rels = [str(f.get("rel_path") or "") for f in files]
    roots = {r.split("/")[0] for r in rels if "/" in r}
    if roots and all("/" in r for r in rels) and len(roots) == 1:
        root = sanitize_filename(next(iter(roots)), default="LocalDrop")
        return root + ".zip"

    stamp = time.strftime("%H%M%S")
    return f"{prefix}_{len(files)}_files_{stamp}.zip"
