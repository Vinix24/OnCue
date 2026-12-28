"""Subprocess output is decoded as UTF-8 even when the interpreter's preferred encoding is ASCII."""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from oncue.core.config import TranscriberConfig
from oncue.modules.transcriber import orphans
from oncue.modules.transcriber.backends.whisper_cpp_backend import WhisperCppBackend

ROOT = Path(__file__).resolve().parents[1]
DUTCH = "Dit is een café met coördinatie en één reünie"

CHILD = textwrap.dedent(
    """
    import locale, sys
    from pathlib import Path
    from oncue.core.config import TranscriberConfig
    from oncue.modules.transcriber.backends.whisper_cpp_backend import WhisperCppBackend

    preferred = locale.getpreferredencoding(False)
    assert preferred.lower() in ("ascii", "ansi_x3.4-1968", "us-ascii"), preferred
    tmp = Path(sys.argv[1])
    config = TranscriberConfig(whisper_cpp_binary=sys.argv[2], whisper_cpp_model_path=sys.argv[3], language="nl",
                               whisper_cpp_server_enabled=False)
    backend = WhisperCppBackend(config, temp_dir=tmp / "chunks")
    result = backend._run_whisper([sys.argv[2]])
    sys.stdout.buffer.write(result.stdout.encode("utf-8"))
    """
)


def _fake_binary(tmp_path: Path) -> Path:
    binary = tmp_path / "whisper-cli"
    binary.write_text(
        f"#!{sys.executable}\nimport sys\nsys.stdout.buffer.write({DUTCH!r}.encode('utf-8'))\n",
        encoding="utf-8",
    )
    binary.chmod(0o755)
    return binary


@pytest.mark.skipif(sys.platform == "win32", reason="shebang fake binary")
def test_run_whisper_keeps_dutch_text_under_ascii_locale(tmp_path) -> None:
    binary = _fake_binary(tmp_path)
    model = tmp_path / "ggml-large-v3.bin"
    model.write_text("model", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "LANG", "LC_ALL", "LC_CTYPE")}
    env.update(LC_ALL="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0", PYTHONPATH=str(ROOT / "src"))
    proc = subprocess.run(
        [sys.executable, "-c", CHILD, str(tmp_path), str(binary), str(model)],
        capture_output=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert proc.stdout.decode("utf-8") == DUTCH


@pytest.mark.skipif(sys.platform == "win32", reason="shebang fake binary")
def test_run_whisper_replaces_invalid_bytes_instead_of_raising(tmp_path) -> None:
    binary = tmp_path / "whisper-cli"
    binary.write_text(f"#!{sys.executable}\nimport sys\nsys.stdout.buffer.write(b'caf\\xff ok')\n", encoding="utf-8")
    binary.chmod(0o755)
    model = tmp_path / "m.bin"
    model.write_text("model", encoding="utf-8")
    backend = WhisperCppBackend(
        TranscriberConfig(
            whisper_cpp_binary=str(binary), whisper_cpp_model_path=str(model), whisper_cpp_server_enabled=False
        ),
        temp_dir=tmp_path / "chunks",
    )
    result = backend._run_whisper([str(binary)])
    assert result is not None
    assert result.stdout == "caf� ok"


def test_text_mode_subprocess_calls_in_src_set_an_encoding() -> None:
    offenders = []
    for path in (ROOT / "src/oncue").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for marker in ("text=True", "universal_newlines=True"):
            start = 0
            while (idx := text.find(marker, start)) != -1:
                window = text[max(0, idx - 400) : idx + 400]
                if "subprocess." in window and "encoding=" not in window:
                    offenders.append(f"{path.relative_to(ROOT)}:{text.count(chr(10), 0, idx) + 1}")
                start = idx + 1
    assert offenders == []


def test_orphans_listing_decodes_utf8(monkeypatch) -> None:
    seen = {}

    def fake_run(*args, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(orphans.subprocess, "run", fake_run)
    orphans._list_processes_posix()
    assert seen["encoding"] == "utf-8"
    assert seen["errors"] == "replace"


def test_app_plist_sets_pythonutf8() -> None:
    import setup_app

    assert setup_app.info_plist("1.0")["LSEnvironment"]["PYTHONUTF8"] == "1"


@pytest.mark.skipif(sys.platform != "darwin", reason="Mach-O packaging")
def test_assembly_adds_pythonutf8_and_keeps_existing_keys(tmp_path) -> None:
    import shutil

    import setup_app

    app = tmp_path / "OnCue.app"
    main = app / "Contents/MacOS/OnCue"
    main.parent.mkdir(parents=True)
    shutil.copy("/usr/bin/true", main)
    shell = tmp_path / "shell"
    shutil.copy("/usr/bin/false", shell)
    info = setup_app.info_plist("old")
    info["LSEnvironment"] = {"KEEP_ME": "1"}
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts/assemble_shell_app.py"), str(app), str(shell)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    env = plistlib.loads((app / "Contents/Info.plist").read_bytes())["LSEnvironment"]
    assert env == {"KEEP_ME": "1", "PYTHONUTF8": "1"}
