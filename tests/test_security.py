"""Filename/path safety, ZIP creation and checksum helper tests."""

from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pytest

from localdrop.security import (
    DiskSpaceError,
    build_zip,
    check_disk_space,
    choose_archive_name,
    is_valid_sha256,
    sanitize_filename,
    sanitize_rel_path,
    sha256_file,
    unique_arcname,
)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("photo.jpg", "photo.jpg"),
        ("..\\..\\Windows\\evil.txt", "evil.txt"),
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\me\\file.txt", "file.txt"),
        ("bad<>:\"|?*name.txt", "bad_______name.txt"),
        ("trailing. . .", "trailing"),
        ("CON", "_CON"),
        ("con.txt", "_con.txt"),
        ("NUL.tar.gz", "_NUL.tar.gz"),
        ("LPT1", "_LPT1"),
        ("", "file"),
        ("..", "file"),
        ("   ", "file"),
        ("ümlaut-文件.txt", "ümlaut-文件.txt"),
    ],
)
def test_sanitize_filename(raw, expected):
    result = sanitize_filename(raw)
    assert result == expected
    # Never escapes a single component.
    assert "/" not in result and "\\" not in result
    assert result not in (".", "..")


def test_sanitize_filename_long_names_keep_extension():
    name = "a" * 500 + ".tar.gz"
    result = sanitize_filename(name)
    assert len(result) < 160
    assert result.endswith(".gz")


def test_sanitize_rel_path_strips_traversal_and_drive_prefixes():
    assert sanitize_rel_path("../../Holiday/2024/pic.jpg") == "Holiday/2024/pic.jpg"
    assert sanitize_rel_path("C:\\Users\\me\\docs\\a.txt") == "Users/me/docs/a.txt"
    assert sanitize_rel_path("folder//sub/./file.txt") == "folder/sub/file.txt"
    assert sanitize_rel_path("", "fallback.txt") == "fallback.txt"
    assert sanitize_rel_path("..", "fallback.txt") == "fallback.txt"
    assert sanitize_rel_path("a/b/../../../c.txt") == "a/b/c.txt"
    assert sanitize_rel_path("CON/file.txt") == "_CON/file.txt"


def test_unique_arcname_deduplicates_case_insensitively():
    used: set[str] = set()
    assert unique_arcname("a.txt", used) == "a.txt"
    assert unique_arcname("A.txt", used) == "A (2).txt"
    assert unique_arcname("a.txt", used) == "a (3).txt"
    assert unique_arcname("folder/b.txt", used) == "folder/b.txt"
    assert unique_arcname("folder/b.txt", used) == "folder/b (2).txt"


def test_checksum_helpers(tmp_path: Path):
    import hashlib

    p = tmp_path / "x.bin"
    p.write_bytes(b"localdrop")
    assert sha256_file(p) == hashlib.sha256(b"localdrop").hexdigest()
    assert is_valid_sha256("a" * 64)
    assert is_valid_sha256("A" * 64)
    assert not is_valid_sha256("a" * 63)
    assert not is_valid_sha256("g" * 64)
    assert not is_valid_sha256(None)
    assert not is_valid_sha256(123)


def test_check_disk_space_raises_with_message(monkeypatch):
    class FakeUsage:
        total = 1_000_000_000
        used = 999_000_000
        free = 128  # below reserve

    import shutil

    monkeypatch.setattr(shutil, "disk_usage", lambda path: FakeUsage())
    with pytest.raises(DiskSpaceError) as exc:
        check_disk_space(".", 1_000_000, "test transfer")
    assert "disk space" in str(exc.value).lower()


def test_choose_archive_name():
    files = [
        {"rel_path": "Photos/a.jpg"},
        {"rel_path": "Photos/sub/b.jpg"},
    ]
    assert choose_archive_name(files, None) == "Photos.zip"
    assert choose_archive_name(files, "My Folder") == "My Folder.zip"
    assert choose_archive_name(files, "already.zip") == "already.zip"
    assert choose_archive_name(files, "../evil.zip") == "evil.zip"
    plain = [{"rel_path": "a.txt"}, {"rel_path": "b.txt"}]
    name = choose_archive_name(plain, None)
    assert name.startswith("LocalDrop_2_files_") and name.endswith(".zip")
    # Mixed roots fall back to the default name.
    mixed = [{"rel_path": "Photos/a.jpg"}, {"rel_path": "Videos/b.mp4"}]
    assert choose_archive_name(mixed, None).startswith("LocalDrop_2_files_")


def test_build_zip_streams_and_deduplicates(tmp_path: Path):
    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    a.write_bytes(b"first")
    b.write_bytes(b"")  # zero-byte file
    zip_path = tmp_path / "out.zip"
    build_zip(zip_path, [(str(a), "same.txt"), (str(b), "same.txt")])
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        assert names == ["same.txt", "same (2).txt"]
        assert zf.read("same.txt") == b"first"
        assert zf.read("same (2).txt") == b""
    # Rejects traversal-style arcnames by sanitizing them.
    zip_path2 = tmp_path / "out2.zip"
    build_zip(zip_path2, [(str(a), "../../evil.txt")])
    with zipfile.ZipFile(zip_path2) as zf:
        assert zf.namelist() == ["evil.txt"]
