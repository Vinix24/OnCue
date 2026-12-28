"""Format sniffing from the first bytes and the afconvert wrapper (subprocess boundary replaced)."""

import stat
import subprocess
import sys

import pytest

from oncue.core import audio_convert as conv
from tests.test_recording_import import make_wav

M4A_HEAD = b"\x00\x00\x00\x20ftypM4A \x00\x00\x00\x00"


@pytest.mark.parametrize("head, expected", [
    (b"ID3\x04\x00\x00\x00\x00\x00\x00", "mp3"),
    (b"\xff\xfb\x90\x00" + b"\x00" * 20, "mp3"),
    (M4A_HEAD, "m4a"),
    (b"\x00\x00\x00\x20ftypmp42\x00\x00\x00\x00", "m4a"),
    (b"\x00\x00\x00\x20ftypheic\x00\x00\x00\x00", None),
    (b"\xff\xf1\x50\x80" + b"\x00" * 20, None),  # ADTS AAC: sync bits but layer 00
    (b"\x8a\x01\x44\xf3random-bytes-here", None),
    (b"", None),
])
def test_sniff_by_header(tmp_path, head, expected):
    path = tmp_path / "x.bin"
    path.write_bytes(head)
    assert conv.sniff_format(path) == expected


def test_wav_is_wav_whatever_the_name(tmp_path):
    make_wav(tmp_path / "a.wav")
    (tmp_path / "a.wav").rename(tmp_path / "a.mp3")
    assert conv.sniff_format(tmp_path / "a.mp3") == "wav"


def _darwin(monkeypatch, which="/usr/bin/afconvert"):
    monkeypatch.setattr(conv.sys, "platform", "darwin")
    monkeypatch.setattr(conv.shutil, "which", lambda _name: which)


def test_runs_afconvert_as_argument_list_into_owner_only_file(tmp_path, monkeypatch):
    _darwin(monkeypatch)
    src, dst = tmp_path / "in.m4a", tmp_path / "out.wav"
    src.write_bytes(M4A_HEAD)
    seen = {}

    def fake_run(args, **kwargs):
        seen.update(args=args, kwargs=kwargs, mode=stat.S_IMODE(dst.stat().st_mode))
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(conv.subprocess, "run", fake_run)
    conv.convert_to_import_wav(src, dst, 7)
    assert seen["args"] == ["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(src), str(dst)]
    assert seen["mode"] == 0o600
    kw = seen["kwargs"]
    assert kw["timeout"] == 7 and kw["encoding"] == "utf-8" and kw["errors"] == "replace" and not kw.get("shell")


@pytest.mark.parametrize("failure, reason", [
    (lambda a, **k: subprocess.CompletedProcess(a, 1, "", "secret afconvert output"), "undecodable"),
    (lambda a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired(a, 1)), "conversion_timeout"),
    (lambda a, **k: (_ for _ in ()).throw(FileNotFoundError("afconvert")), "needs_mac"),
])
def test_failures_carry_a_machine_reason_and_remove_the_target(tmp_path, monkeypatch, failure, reason):
    _darwin(monkeypatch)
    src, dst = tmp_path / "in.mp3", tmp_path / "out.wav"
    src.write_bytes(b"ID3")
    monkeypatch.setattr(conv.subprocess, "run", failure)
    with pytest.raises(conv.AudioConvertError) as info:
        conv.convert_to_import_wav(src, dst, 5)
    assert info.value.reason == reason and "secret" not in str(info.value)
    assert not dst.exists()


def test_needs_mac_off_macos_or_without_afconvert(tmp_path, monkeypatch):
    src, dst = tmp_path / "in.mp3", tmp_path / "out.wav"
    src.write_bytes(b"ID3")
    monkeypatch.setattr(conv.sys, "platform", "linux")
    with pytest.raises(conv.AudioConvertError) as info:
        conv.convert_to_import_wav(src, dst, 5)
    assert info.value.reason == "needs_mac" and not dst.exists()
    _darwin(monkeypatch, which=None)
    with pytest.raises(conv.AudioConvertError) as info:
        conv.convert_to_import_wav(src, dst, 5)
    assert info.value.reason == "needs_mac" and not dst.exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="afconvert ships with macOS only")
def test_real_afconvert_decodes_m4a(tmp_path):
    make_wav(tmp_path / "s.wav", seconds=1, rate=44100, channels=2)
    subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", str(tmp_path / "s.wav"), str(tmp_path / "s.m4a")],
                   check=True)
    assert conv.sniff_format(tmp_path / "s.m4a") == "m4a"
    conv.convert_to_import_wav(tmp_path / "s.m4a", tmp_path / "o.wav", 60)
    import wave
    with wave.open(str(tmp_path / "o.wav")) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
