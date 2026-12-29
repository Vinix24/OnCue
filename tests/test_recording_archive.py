from __future__ import annotations

import stat
import zipfile
from pathlib import Path

import pytest

from oncue.core import recording_archive as ra
from oncue.core.config import ArchiveLimits
from oncue.core.recording_archive import ArchiveRefusal, ArchiveRefusedError, RefusalReason


def make_zip(path: Path, entries: list, compression=zipfile.ZIP_STORED) -> Path:
    with zipfile.ZipFile(path, "w", compression) as zf:
        for entry in entries:
            zf.writestr(*entry)
    return path


def refusal(path: Path, limits: ArchiveLimits | None = None) -> RefusalReason:
    result = ra.validate_archive(path, limits or ArchiveLimits())
    assert isinstance(result, ArchiveRefusal)
    return result.reason


def test_clean_archive_validates_and_extracts(tmp_path):
    z, listing, out = prepared(tmp_path, [("meta.json", b"{}"), ("notes/", b""), ("notes/a.txt", b"hello")])
    assert [m.name for m in listing] == ["meta.json", "notes", "notes/a.txt"]
    ra.extract_archive(z, listing, out, ArchiveLimits())
    assert (out / "notes" / "a.txt").read_bytes() == b"hello"


@pytest.mark.parametrize("name", ["../x", "a/../../x", "/etc/x", "C:/x", "a\\b", "a/../b", ""])
def test_unsafe_names_refused(tmp_path, name):
    # A ZipInfo, because writestr() itself fails on an empty plain name in Python 3.11.
    assert refusal(make_zip(tmp_path / "a.zip", [(zipfile.ZipInfo(name), b"x")])) is RefusalReason.UNSAFE_NAME


def test_nul_in_stored_name_refused_and_nothing_extracted(tmp_path):
    z = make_zip(tmp_path / "a.zip", [("a_evil", b"x")])
    z.write_bytes(z.read_bytes().replace(b"a_evil", b"a\x00evil"))
    assert zipfile.ZipFile(z).infolist()[0].filename == "a"
    out = tmp_path / "out"
    out.mkdir()
    assert refusal(z) is RefusalReason.UNSAFE_NAME
    assert list(out.iterdir()) == []


def test_symlink_refused(tmp_path):
    info = zipfile.ZipInfo("link")
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    assert refusal(make_zip(tmp_path / "a.zip", [(info, b"x")])) is RefusalReason.NON_REGULAR_MEMBER


def test_encrypted_flag_refused(tmp_path):
    z = make_zip(tmp_path / "a.zip", [("secret", b"x")])
    data = bytearray(z.read_bytes())
    central = data.index(b"PK\x01\x02")
    data[central + 8] |= 0x1  # general purpose bit 0: encrypted
    z.write_bytes(bytes(data))
    assert refusal(z) is RefusalReason.ENCRYPTED


@pytest.mark.parametrize(
    ("limits", "reason"),
    [
        (ArchiveLimits(max_members=1), RefusalReason.TOO_MANY_MEMBERS),
        (ArchiveLimits(max_file_bytes=2), RefusalReason.MEMBER_TOO_LARGE),
        (ArchiveLimits(max_total_bytes=5), RefusalReason.TOTAL_TOO_LARGE),
    ],
)
def test_count_and_size_caps(tmp_path, limits, reason):
    assert refusal(make_zip(tmp_path / "a.zip", [("a", b"123"), ("b", b"456")]), limits) is reason


def test_ratio_cap(tmp_path):
    z = make_zip(tmp_path / "a.zip", [("a", b"\0" * 100_000)], zipfile.ZIP_DEFLATED)
    assert refusal(z, ArchiveLimits(max_ratio=200)) is RefusalReason.RATIO_TOO_HIGH


def test_duplicate_after_case_folding(tmp_path):
    z = make_zip(tmp_path / "a.zip", [("Notes/A.txt", b"1"), ("notes/a.TXT", b"2")])
    assert refusal(z) is RefusalReason.DUPLICATE_PATH


def test_not_a_zip_missing_and_truncated_file(tmp_path):
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"this is not a zip")
    z = make_zip(tmp_path / "a.zip", [("a", b"hello" * 100)])
    z.write_bytes(z.read_bytes()[:-10])
    for path in (bad, tmp_path / "missing.zip", z):
        assert refusal(path) is RefusalReason.NOT_A_ZIP


def prepared(tmp_path, entries):
    z = make_zip(tmp_path / "a.zip", entries)
    out = tmp_path / "out"
    out.mkdir()
    return z, ra.validate_archive(z, ArchiveLimits()), out


def test_failure_midway_leaves_target_as_it_was(tmp_path, monkeypatch):
    z, listing, out = prepared(tmp_path, [("d/", b""), ("d/one", b"1"), ("d/two", b"2")])
    real_open, calls = ra.os.open, []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("disk full")
        return real_open(*args, **kwargs)

    monkeypatch.setattr(ra.os, "open", flaky)
    with pytest.raises(ArchiveRefusedError) as err:
        ra.extract_archive(z, listing, out, ArchiveLimits())
    assert err.value.args[0].reason is RefusalReason.EXTRACT_FAILED
    assert list(out.iterdir()) == []


def test_extract_refuses_non_empty_target_and_stale_listing(tmp_path):
    z, listing, out = prepared(tmp_path, [("a", b"1")])
    (out / "mine").write_text("keep")
    with pytest.raises(ArchiveRefusedError) as err:
        ra.extract_archive(z, listing, out, ArchiveLimits())
    assert err.value.args[0].reason is RefusalReason.TARGET_NOT_EMPTY
    (out / "mine").unlink()
    make_zip(z, [("a", b"1"), ("b", b"2")])
    with pytest.raises(ArchiveRefusedError):
        ra.extract_archive(z, listing, out, ArchiveLimits())
    assert list(out.iterdir()) == []


def test_limits_from_env(monkeypatch):
    monkeypatch.setenv("IMPORT_ARCHIVE_MAX_MEMBERS", "5")
    monkeypatch.setenv("IMPORT_ARCHIVE_MAX_RATIO", "")
    limits = ArchiveLimits.from_env()
    assert limits.max_members == 5 and limits.max_ratio == 200
    monkeypatch.setenv("IMPORT_ARCHIVE_MAX_MEMBERS", "abc")
    pytest.raises(ValueError, ArchiveLimits.from_env)
