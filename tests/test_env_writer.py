"""Unit tests for the safe .env upsert writer (core.env_writer)."""

from __future__ import annotations

from pathlib import Path

import pytest
from dotenv import dotenv_values

from oncue.core.env_writer import read_env_value, set_env_var, unset_env_vars

_EXAMPLE = (
    "# OnCue config template\n"
    "LANGUAGE=en\n"
    "\n"
    "# --- LLM Provider ---\n"
    "LLM_PROVIDER=gemini\n"
    "GEMINI_API_KEY=\n"
    "OPENAI_API_KEY=\n"
    "\n"
    "# --- License Gate ---\n"
    "# ONCUE_LICENSE_CHECK_URL=https://license.example\n"
    "ONCUE_LICENSE=\n"
)


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_update_existing_key_in_place(tmp_path: Path) -> None:
    env_path = _write(tmp_path / ".env", _EXAMPLE)
    set_env_var("GEMINI_API_KEY", "placeholder-gemini-key", env_path=env_path)

    values = dotenv_values(env_path)
    assert values["GEMINI_API_KEY"] == "placeholder-gemini-key"
    # Every other key is untouched.
    assert values["LLM_PROVIDER"] == "gemini"
    assert values["LANGUAGE"] == "en"
    assert values["OPENAI_API_KEY"] == ""
    assert values["ONCUE_LICENSE"] == ""


def test_append_new_key_when_absent(tmp_path: Path) -> None:
    env_path = _write(tmp_path / ".env", "LLM_PROVIDER=gemini\n")
    set_env_var("ONCUE_LICENSE", "SCP-newkey-1234", env_path=env_path)

    values = dotenv_values(env_path)
    assert values["LLM_PROVIDER"] == "gemini"
    assert values["ONCUE_LICENSE"] == "SCP-newkey-1234"
    # Appended, not inserted mid-file.
    assert env_path.read_text(encoding="utf-8").splitlines()[-1] == "ONCUE_LICENSE=SCP-newkey-1234"


def test_preserves_comments_blanks_and_commented_lookalike(tmp_path: Path) -> None:
    env_path = _write(tmp_path / ".env", _EXAMPLE)
    set_env_var("ONCUE_LICENSE", "SCP-mykey-5678", env_path=env_path)

    text = env_path.read_text(encoding="utf-8")
    # Comments and blank lines survive verbatim.
    assert "# OnCue config template" in text
    assert "# --- License Gate ---" in text
    # The commented CHECK_URL lookalike is NOT mistaken for the license key.
    assert "# ONCUE_LICENSE_CHECK_URL=https://license.example" in text
    assert "ONCUE_LICENSE_CHECK_URL" not in dotenv_values(env_path)
    assert dotenv_values(env_path)["ONCUE_LICENSE"] == "SCP-mykey-5678"


def test_does_not_touch_sibling_prefix_keys(tmp_path: Path) -> None:
    env_path = _write(
        tmp_path / ".env",
        "ONCUE_LICENSE=\nONCUE_LICENSE_SECRET=legacy-secret\n",
    )
    set_env_var("ONCUE_LICENSE", "SCP-real-key-999", env_path=env_path)

    values = dotenv_values(env_path)
    assert values["ONCUE_LICENSE"] == "SCP-real-key-999"
    # The _SECRET sibling must remain exactly as it was.
    assert values["ONCUE_LICENSE_SECRET"] == "legacy-secret"


def test_creates_env_from_example_when_absent(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    example_path = _write(tmp_path / ".env.example", _EXAMPLE)
    assert not env_path.exists()

    set_env_var("GEMINI_API_KEY", "seeded-key-1", env_path=env_path, example_path=example_path)

    assert env_path.exists()
    values = dotenv_values(env_path)
    assert values["GEMINI_API_KEY"] == "seeded-key-1"
    # The rest of the template came along.
    assert values["LLM_PROVIDER"] == "gemini"
    # Secrets file is locked down on creation.
    assert (env_path.stat().st_mode & 0o777) == 0o600


def test_creates_empty_env_when_no_example(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    missing_example = tmp_path / "nope.example"
    set_env_var("OPENAI_API_KEY", "sk-abc12345", env_path=env_path, example_path=missing_example)

    assert dotenv_values(env_path)["OPENAI_API_KEY"] == "sk-abc12345"


def test_simple_value_written_unquoted(tmp_path: Path) -> None:
    env_path = _write(tmp_path / ".env", "GEMINI_API_KEY=\n")
    set_env_var("GEMINI_API_KEY", "AIzaSy_abc-1.2:3", env_path=env_path)
    # Typical keys are alnum + -._:/ and stay unquoted.
    assert "GEMINI_API_KEY=AIzaSy_abc-1.2:3" in env_path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "value",
    ["my secret key", "has#hash", 'has"quote', "back\\slash", "with=equals and space"],
)
def test_special_values_are_quoted_and_roundtrip(tmp_path: Path, value: str) -> None:
    env_path = _write(tmp_path / ".env", "OPENAI_API_KEY=\n")
    set_env_var("OPENAI_API_KEY", value, env_path=env_path)
    assert dotenv_values(env_path)["OPENAI_API_KEY"] == value


def test_empty_value_clears_key(tmp_path: Path) -> None:
    env_path = _write(tmp_path / ".env", "GEMINI_API_KEY=old-value\n")
    set_env_var("GEMINI_API_KEY", "", env_path=env_path)
    assert dotenv_values(env_path)["GEMINI_API_KEY"] == ""


def test_invalid_key_rejected(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    with pytest.raises(ValueError):
        set_env_var("bad key", "x", env_path=env_path)
    with pytest.raises(ValueError):
        set_env_var("1STARTS_WITH_DIGIT", "x", env_path=env_path)


def test_read_env_value_prefers_process_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_path = _write(tmp_path / ".env", "FOO_TOKEN=from-file\n")
    monkeypatch.setenv("FOO_TOKEN", "from-process")
    assert read_env_value("FOO_TOKEN", env_path=env_path) == "from-process"


def test_read_env_value_falls_back_to_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_path = _write(tmp_path / ".env", "FOO_TOKEN=from-file\n")
    monkeypatch.delenv("FOO_TOKEN", raising=False)
    assert read_env_value("FOO_TOKEN", env_path=env_path) == "from-file"


def test_read_env_value_missing_returns_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_path = tmp_path / ".env"  # does not exist
    monkeypatch.delenv("NOPE_TOKEN", raising=False)
    assert read_env_value("NOPE_TOKEN", env_path=env_path) is None


def test_concurrent_writes_all_land(tmp_path: Path) -> None:
    import threading

    env = _write(tmp_path / ".env", "# top\n")
    threads = [
        threading.Thread(target=set_env_var, args=(f"KEY_{i}", f"v{i}"), kwargs={"env_path": env}) for i in range(20)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    values = dotenv_values(env)
    assert {f"KEY_{i}": f"v{i}" for i in range(20)}.items() <= values.items()
    assert env.read_text().startswith("# top\n")


def test_failed_replace_keeps_old_file_and_leaves_no_temp(tmp_path: Path, monkeypatch) -> None:
    env = _write(tmp_path / ".env", "A=1\n")

    def boom(*_a, **_k):
        raise OSError("disk gone")

    monkeypatch.setattr("os.replace", boom)
    with pytest.raises(OSError):
        set_env_var("B", "2", env_path=env)
    assert env.read_text() == "A=1\n"
    assert [p.name for p in tmp_path.iterdir()] == [".env"]


def test_planted_symlink_is_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("untouched")
    work = tmp_path / "work"
    work.mkdir()
    env = _write(work / ".env", "A=1\n")
    for name in (".env.tmp", ".env.1.tmp", ".env.tmp.tmp"):
        (work / name).symlink_to(outside)
    set_env_var("B", "2", env_path=env)
    assert outside.read_text() == "untouched"
    assert dotenv_values(env)["B"] == "2"


def test_mode_is_0600_new_and_existing(tmp_path: Path) -> None:
    fresh = tmp_path / "new" / ".env"
    set_env_var("A", "1", env_path=fresh, example_path=tmp_path / "none")
    assert fresh.stat().st_mode & 0o777 == 0o600
    existing = _write(tmp_path / ".env", "A=1\n")
    existing.chmod(0o600)
    set_env_var("A", "2", env_path=existing)
    assert existing.stat().st_mode & 0o777 == 0o600


def test_unset_env_vars_removes_every_assignment_and_keeps_the_rest(tmp_path: Path) -> None:
    env_path = _write(tmp_path / ".env", _EXAMPLE + "GEMINI_API_KEY=second\n")
    unset_env_vars(["GEMINI_API_KEY", "NOT_THERE"], env_path=env_path)
    text = env_path.read_text(encoding="utf-8")
    assert "GEMINI_API_KEY" not in text and "NOT_THERE" not in text
    assert text == (_EXAMPLE.replace("GEMINI_API_KEY=\n", "")) and not list(tmp_path.glob(".env.*.tmp"))


def test_unset_env_vars_rejects_a_malformed_name(tmp_path: Path) -> None:
    env_path = _write(tmp_path / ".env", _EXAMPLE)
    with pytest.raises(ValueError):
        unset_env_vars(["BAD NAME"], env_path=env_path)
    assert env_path.read_text(encoding="utf-8") == _EXAMPLE
