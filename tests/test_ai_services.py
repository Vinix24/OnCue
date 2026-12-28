import json
import os
import re
import stat

import pytest

from oncue.core import ai_services as reg

FIELDS = {
    "openrouter": {"model": "m"},
    "ollama": {"model": "m", "base_url": "http://localhost:11434"},
    "azure": {"model": "dep", "endpoint": "https://t.example.com", "api_version": "2024-06-01"},
    "vertex": {"model": "m", "project": "p", "location": "europe-west4"},
    "custom": {"model": "m", "base_url": "https://llm.example.com/v1"},
}
Invalid = reg.AIServicesValidationError


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    path = tmp_path / "ai_services.json"
    monkeypatch.setattr(reg, "_path", lambda: path)
    monkeypatch.delenv("TRUST_OWN_TENANT", raising=False)
    return path


@pytest.mark.parametrize("kind", FIELDS)
def test_round_trip(kind):
    sid = reg.add_service(kind, "Label", FIELDS[kind])
    assert reg.get(sid) == {"id": sid, "kind": kind, "label": "Label", **FIELDS[kind]}
    reg.update_service(sid, {"model": "other", "label": "New"})
    assert (reg.get(sid)["model"], reg.get(sid)["label"]) == ("other", "New")
    reg.remove_service(sid)
    assert reg.list_services() == []


def test_file_sits_beside_env(tmp_path, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(reg, "_default_env_path", lambda: tmp_path / ".env")
    assert reg._path() == tmp_path / "ai_services.json"


def test_unknown_kind_missing_and_extra_fields_refused():
    for kind, fields in [
        ("nope", {"model": "m"}),
        ("ollama", {"model": "m"}),
        ("openrouter", {"model": "m", "x": "y"}),
    ]:
        with pytest.raises(Invalid):
            reg.add_service(kind, "L", fields)
    sid = reg.add_service("openrouter", "L", FIELDS["openrouter"])
    with pytest.raises(Invalid):
        reg.update_service(sid, {"kind": "azure"})
    with pytest.raises(reg.AIServicesNotFoundError):
        reg.update_service("missing", {"model": "m"})


@pytest.mark.parametrize("kind", ["openai", "groq", "gemini"])
def test_migration_only_kinds_refused(kind):
    with pytest.raises(Invalid):
        reg.add_service(kind, "L", {"model": "m"})


@pytest.mark.parametrize(
    "url, ok",
    [
        ("https://user:pass@llm.example.com", False),
        ("http://llm.example.com", False),
        ("http://10.0.0.5:11434", False),
        ("ftp://llm.example.com", False),
        ("https://llm.example.com:99999", False),
        ("https://llm.example.com/v1?api-key=x", False),
        ("https://llm.example.com/v1#x", False),
        ("http://localhost:11434", True),
        ("http://127.0.0.1:11434", True),
        ("http://[::1]:11434", True),
        ("https://llm.example.com", True),
    ],
)
def test_url_rules(url, ok):
    if ok:
        reg.add_service("custom", "L", {"model": "m", "base_url": url})
    else:
        with pytest.raises(Invalid):
            reg.add_service("custom", "L", {"model": "m", "base_url": url})


def test_query_and_fragment_errors_do_not_echo_value():
    for url in ("https://llm.example.com/v1?api-key=SECRET123", "https://llm.example.com/v1#SECRET123"):
        with pytest.raises(Invalid) as exc:
            reg.add_service("custom", "L", {"model": "m", "base_url": url})
        assert "SECRET123" not in str(exc.value) and "base_url" in str(exc.value)


def test_validation_error_does_not_echo_value():
    with pytest.raises(Invalid) as exc:
        reg.add_service("custom", "L", {"model": "m", "base_url": "https://u:SECRET123@x.example.com/?k=SECRET123"})
    assert "SECRET123" not in str(exc.value) and "base_url" in str(exc.value)
    sid = reg.add_service("custom", "L", FIELDS["custom"])
    with pytest.raises(Invalid) as exc:
        reg.update_service(sid, {"base_url": "http://x.example.com/?t=SECRET123"})
    assert "SECRET123" not in str(exc.value)


def test_tier_per_kind_and_address(monkeypatch):
    def t(kind, **f):
        return reg.tier_of_service({"kind": kind, **f})

    assert t("ollama", base_url="http://localhost:11434") == "local"
    assert t("ollama", base_url="http://[::1]:11434") == "local"
    assert t("ollama", base_url="https://10.0.0.5:11434") == "public"
    assert t("custom", base_url="http://127.0.0.1:8080") == "local"
    assert t("custom", base_url="https://localhost.example.com") == "public"
    assert {t(k) for k in ("openrouter", "openai", "groq", "gemini", "azure", "vertex")} == {"public"}
    monkeypatch.setenv("TRUST_OWN_TENANT", "true")
    assert (t("azure"), t("vertex"), t("openrouter")) == ("tenant", "tenant", "public")


def test_default_rules():
    assert reg.load()["default"] is None and reg.list_services() == []
    a = reg.add_service("openrouter", "A", FIELDS["openrouter"])
    b = reg.add_service("custom", "B", FIELDS["custom"])
    assert reg.load()["default"] is None
    reg.set_default(a)
    reg.remove_service(b)
    assert reg.load()["default"] == a
    reg.remove_service(a)
    assert reg.load()["default"] is None
    with pytest.raises(reg.AIServicesNotFoundError):
        reg.set_default("missing")


def _stored(entry):
    return json.dumps({"schema_version": 1, "default": None, "services": [entry]})


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        "[]",
        json.dumps({"schema_version": 2, "default": None, "services": []}),
        json.dumps({"schema_version": 1, "default": "gone", "services": []}),
        json.dumps({"schema_version": 1, "default": None, "services": [{"id": "x", "kind": "openrouter"}]}),
        *[
            _stored({"id": "svc_" + "a" * 16, "kind": k, "label": "L", "model": "m"})
            for k in ([], {}, 5, None, True)
        ],
        *[
            _stored({"id": i, "kind": "openrouter", "label": "L", "model": "m"})
            for i in ("svc_ABCDEF0123456789", "svc_abc-def012345678", "svc_abc", "svc_" + "a" * 17, "x", 7)
        ],
    ],
)
def test_corrupt_file_raises_and_stays_untouched(store, content):
    store.write_text(content)
    with pytest.raises(reg.AIServicesFileError):
        reg.load()
    with pytest.raises(reg.AIServicesFileError):
        reg.add_service("openrouter", "L", FIELDS["openrouter"])
    assert store.read_text() == content


def test_generated_id_is_env_name_safe():
    ids = [reg.add_service("openrouter", "L", FIELDS["openrouter"]) for _ in range(20)]
    assert all(re.fullmatch(r"svc_[0-9a-f]{16}", i) for i in ids)


def test_unreadable_file_is_an_error_not_empty(store):
    store.mkdir()
    with pytest.raises(reg.AIServicesFileError):
        reg.load()


def test_atomic_write_leaves_no_temp_and_failure_keeps_old_file(store, monkeypatch):
    sid = reg.add_service("openrouter", "L", FIELDS["openrouter"])
    assert [p.name for p in store.parent.iterdir()] == ["ai_services.json"]
    before = store.read_text()
    monkeypatch.setattr(reg.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("boom")))
    with pytest.raises(OSError):
        reg.update_service(sid, {"model": "z"})
    assert store.read_text() == before and [p.name for p in store.parent.iterdir()] == ["ai_services.json"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_file_mode_is_user_only(store):
    reg.add_service("openrouter", "L", FIELDS["openrouter"])
    assert stat.S_IMODE(store.stat().st_mode) == 0o600
