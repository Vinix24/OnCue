"""Keys, mirror, migration and repair of the AI services register (ADR-013, P2a2)."""

import os

import pytest
from dotenv import dotenv_values

from oncue.core import ai_services as reg
from oncue.core import ai_services_sync as sync

KEY = "synthetic-key-0001"
_NAMES = ("LLM_PROVIDER", "LLM_MODEL", "OLLAMA_BASE_URL", "AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_VERSION")
_NAMES += ("GCP_PROJECT", "GCP_LOCATION", "OPENROUTER_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY")
_NAMES += ("GEMINI_API_KEY", "GOOGLE_API_KEY", "AZURE_OPENAI_API_KEY")


@pytest.fixture
def env(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("# keep me\nOTHER=1\n", encoding="utf-8")
    monkeypatch.setattr("oncue.core.env_writer._default_env_path", lambda: path)
    monkeypatch.setattr("oncue.core.env_writer._default_example_path", lambda: tmp_path / ".env.example")
    monkeypatch.setattr(reg, "_path", lambda: tmp_path / "ai_services.json")
    for name in _NAMES:  # set then delete, so teardown also removes what the code under test puts in os.environ
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    return path


def put(env, **values):
    env.write_text(env.read_text() + "".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")


def vals(env):
    return dotenv_values(env)


def svc(kind="openrouter", **fields):
    fields = {"model": "m1", **fields}
    return {"openrouter": {}, "ollama": {"base_url": "http://localhost:11434"}}[kind] | fields


def start_with(env):
    sid = reg.add_service("openrouter", "first", svc())
    sync.transact(lambda d: d.update(default=sid) or sid, KEY)
    return sid


def test_mirror_for_ollama_azure_vertex_and_custom(env):
    sid = reg.add_service("ollama", "o", svc("ollama", base_url="http://localhost:9"))
    sync.set_default(sid)
    assert (vals(env)["LLM_PROVIDER"], vals(env)["OLLAMA_BASE_URL"]) == ("ollama", "http://localhost:9")
    az = reg.add_service("azure", "a", {"model": "dep", "endpoint": "https://t.example.com", "api_version": "v1"})
    sync.transact(lambda d: az, KEY)
    sync.set_default(az)
    assert vals(env)["AZURE_OPENAI_ENDPOINT"] == "https://t.example.com" and vals(env)["AZURE_OPENAI_API_KEY"] == KEY
    assert vals(env)["OLLAMA_BASE_URL"] == "http://localhost:9"  # another kind's names stay
    cu = reg.add_service("custom", "c", {"model": "cm", "base_url": "https://llm.example.com/v1"})
    sync.transact(lambda d: cu, KEY)
    sync.set_default(cu)
    v = vals(env)
    assert (v["LLM_PROVIDER"], v["LLM_MODEL"]) == ("custom", "cm") and v["AZURE_OPENAI_API_KEY"] == KEY
    assert "llm.example.com" not in env.read_text()


def test_removing_the_default_clears_its_key_and_gives_none(env):
    sid = start_with(env)
    other = reg.add_service("ollama", "o", svc("ollama"))
    assert vals(env)["OPENROUTER_API_KEY"] == KEY
    sync.remove(other)  # not the default: the mirror stays
    assert vals(env)["OPENROUTER_API_KEY"] == KEY
    sync.remove(sid)
    v = vals(env)
    assert v["LLM_PROVIDER"] == "none" and "OPENROUTER_API_KEY" not in v and sync.key_var(sid) not in v


@pytest.mark.parametrize("step", ["key", "register", "mirror"])
def test_failure_at_each_step_restores_agreement(env, monkeypatch, step):
    sid = start_with(env)
    other = reg.add_service("ollama", "o", svc("ollama"))
    boom = OSError("injected")
    target, name = {"key": (sync, "_env"), "register": (reg, "_write"), "mirror": (sync, "_mirror")}[step]
    original = getattr(target, name)
    calls = []

    def fail_once(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise boom
        return original(*a, **k)

    monkeypatch.setattr(target, name, fail_once)

    def add_new(data):
        data["default"] = other
        return other

    with pytest.raises(OSError) as raised:
        sync.transact(add_new, "another-key-0002")
    assert raised.value is boom
    data = reg.load()
    default = next(s for s in data["services"] if s["id"] == data["default"])
    v = vals(env)
    assert (v["LLM_PROVIDER"], v["LLM_MODEL"]) == (default["kind"], default["model"])
    assert v["OPENROUTER_API_KEY"] == KEY  # another kind's names are never touched
    assert {n for n in v if n.startswith("ONCUE_SERVICE_")} == {
        sync.key_var(x["id"]) for x in data["services"] if sync.key_present(x["id"])
    }
    assert (data["default"] == sid) is (step != "mirror") and v[sync.key_var(sid)] == KEY


def _fail_once(monkeypatch, target, name):
    original = getattr(target, name)
    calls = []

    def wrapper(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("injected")
        return original(*a, **k)

    monkeypatch.setattr(target, name, wrapper)


def test_remove_killed_right_after_the_register_write_leaves_at_most_an_orphan_key(env, monkeypatch):
    sid = start_with(env)
    other = reg.add_service("ollama", "o", svc("ollama"))
    sync.transact(lambda d: other, "other-key-0002")

    def killed(updates):
        raise OSError("killed")

    with monkeypatch.context() as m:
        m.setattr(sync, "_heal", lambda *a, **k: None)  # a kill runs no repair
        m.setattr(sync, "_env", killed)
        with pytest.raises(OSError):
            sync.remove(other)
    assert [s["id"] for s in reg.load()["services"]] == [sid]  # gone from the register
    assert vals(env)[sync.key_var(other)] == "other-key-0002"  # only an orphan key is left
    sync._drop_orphans(reg._read())
    assert sync.key_var(other) not in vals(env) and vals(env)[sync.key_var(sid)] == KEY


def test_remove_failing_right_before_the_register_write_keeps_service_and_key(env, monkeypatch):
    sid = start_with(env)
    other = reg.add_service("ollama", "o", svc("ollama"))
    sync.transact(lambda d: other, "other-key-0002")
    _fail_once(monkeypatch, reg, "_write")
    with pytest.raises(OSError):
        sync.remove(other)
    assert {s["id"] for s in reg.load()["services"]} == {sid, other}
    assert vals(env)[sync.key_var(other)] == "other-key-0002"


def test_remove_default_failing_in_the_mirror_still_clears_the_mirrored_key(env, monkeypatch):
    sid = start_with(env)
    _fail_once(monkeypatch, sync, "_mirror")
    with pytest.raises(OSError):
        sync.remove(sid)
    v = vals(env)
    assert v["LLM_PROVIDER"] == "none" and "OPENROUTER_API_KEY" not in v and sync.key_var(sid) not in v
    assert "OPENROUTER_API_KEY" not in os.environ


def test_key_var_refuses_a_non_id():
    for bad in ("../x", "svc_XYZ", "svc_" + "A" * 16, ""):
        with pytest.raises(reg.AIServicesValidationError):
            sync.key_var(bad)


# --- migration from .env, repair and the start hook (P2a2-2) ---------------------------------------


AZ_ENV = {"AZURE_OPENAI_ENDPOINT": "https://t.example.com", "AZURE_OPENAI_API_KEY": KEY}
REMOTE = "http://remote.example.com:11434"


def migrated(env, **values):
    put(env, **values)
    assert sync.migrate_from_env() is True
    data = reg.load()
    return data, next(s for s in data["services"] if s["id"] == data["default"]) if data["default"] else None


@pytest.mark.parametrize("provider", [None, "none"])
def test_migration_empty_or_none_gives_empty_register(env, provider):
    data, _ = migrated(env, **({} if provider is None else {"LLM_PROVIDER": provider}))
    assert data["services"] == [] and data["default"] is None


@pytest.mark.parametrize(
    ("kind", "extra", "model", "fields"),
    [
        ("openrouter", {"OPENROUTER_API_KEY": KEY}, "m1", {}),
        ("openai", {"OPENAI_API_KEY": KEY}, "m1", {}),
        ("groq", {"GROQ_API_KEY": KEY}, "m1", {}),
        ("gemini", {"GEMINI_API_KEY": KEY}, "m1", {}),
        ("ollama", {}, "m1", {"base_url": "http://localhost:11434/v1"}),
        ("azure", AZ_ENV, "m1", {"endpoint": "https://t.example.com", "api_version": "2024-10-21"}),
        ("vertex", {"GCP_PROJECT": "proj-x"}, "m1", {"project": "proj-x", "location": "europe-west4"}),
    ],
)  # fmt: skip
def test_migration_per_kind_copies_key_and_keeps_mirror(env, kind, extra, model, fields):
    before = {"LLM_PROVIDER": kind, "LLM_MODEL": model, **extra}
    data, service = migrated(env, **before)
    assert service["kind"] == kind and service["model"] == model and data["default"] == service["id"]
    assert {k: v for k, v in service.items() if k in fields} == fields
    names = [
        n
        for n in ("OPENROUTER_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY", "AZURE_OPENAI_API_KEY")
        if n in extra
    ]
    assert (vals(env).get(sync.key_var(service["id"])) == KEY) == bool(names)
    for name, value in before.items():  # the mirror leaves the existing names as they were
        assert vals(env)[name] == value


def test_migration_model_from_yaml_when_llm_model_empty(env):
    _, service = migrated(env, LLM_PROVIDER="ollama", LLM_MODEL="")
    assert service["model"] == "qwen2.5:7b"


@pytest.mark.parametrize("kind", ["openai", "groq", "gemini"])
def test_no_model_anywhere_refuses(env, kind, caplog):
    put(env, LLM_PROVIDER=kind, **{"OPENAI_API_KEY": KEY})
    raw = env.read_bytes()
    assert sync.migrate_from_env() is False
    assert not reg._path().exists() and env.read_bytes() == raw
    assert "LLM_MODEL" in caplog.text and KEY not in caplog.text


def test_gemini_prefers_google_key_and_add_service_still_refuses(env):
    _, service = migrated(
        env, LLM_PROVIDER="gemini", LLM_MODEL="g", GOOGLE_API_KEY="google-synth", GEMINI_API_KEY="gem-synth"
    )
    assert vals(env)[sync.key_var(service["id"])] == "google-synth"
    for kind in ("openai", "groq", "gemini"):
        with pytest.raises(reg.AIServicesValidationError):
            reg.add_service(kind, "x", {"model": "m"})


@pytest.mark.parametrize(
    ("values", "name"),
    [
        ({"LLM_PROVIDER": "mystery", "LLM_MODEL": "m"}, "LLM_PROVIDER"),
        ({"LLM_PROVIDER": "ollama", "LLM_MODEL": "m", "OLLAMA_BASE_URL": REMOTE}, "OLLAMA_BASE_URL"),
        ({"LLM_PROVIDER": "azure", "LLM_MODEL": "m"}, "AZURE_OPENAI_ENDPOINT"),
        ({"LLM_PROVIDER": "vertex", "LLM_MODEL": "m"}, "GCP_PROJECT"),
    ],
)  # fmt: skip
def test_refused_setting_creates_nothing_and_logs_name_only(env, caplog, values, name):
    put(env, **values)
    raw = env.read_bytes()
    assert sync.migrate_from_env() is False
    assert not reg._path().exists() and env.read_bytes() == raw
    assert name in caplog.text
    assert "remote.example.com" not in caplog.text and "mystery" not in caplog.text


def test_second_start_does_not_migrate_again(env):
    put(env, LLM_PROVIDER="openrouter", LLM_MODEL="m1", OPENROUTER_API_KEY=KEY)
    assert sync.migrate_from_env() is True
    first = reg._path().read_text()
    put(env, LLM_MODEL="other")
    assert sync.migrate_from_env() is False and reg._path().read_text() == first


def test_crash_before_register_write_leaves_no_register(env, monkeypatch):
    put(env, LLM_PROVIDER="openrouter", LLM_MODEL="m1", OPENROUTER_API_KEY=KEY)
    monkeypatch.setattr(reg, "_write", lambda data: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        sync.migrate_from_env()
    assert not reg._path().exists()
    assert not [n for n in vals(env) if n.startswith("ONCUE_SERVICE_")]
    monkeypatch.undo()


def test_failed_first_migration_keeps_env_and_the_next_start_migrates(env, monkeypatch):
    put(env, LLM_PROVIDER="openrouter", LLM_MODEL="m1", OPENROUTER_API_KEY=KEY)
    before = env.read_bytes()
    _fail_once(monkeypatch, reg, "_write")
    with pytest.raises(OSError):
        sync.migrate_from_env()
    assert env.read_bytes() == before and not reg._path().exists()
    assert not [n for n in vals(env) if n.startswith("ONCUE_SERVICE_")]
    assert sync.migrate_from_env() is True
    data = reg.load()
    default = next(s for s in data["services"] if s["id"] == data["default"])
    assert default["kind"] == "openrouter" and default["model"] == "m1"
    assert vals(env)[sync.key_var(default["id"])] == KEY and vals(env)["LLM_PROVIDER"] == "openrouter"


def test_repair_removes_orphan_and_fixes_provider_logging_names_only(env, caplog):
    sid = start_with(env)
    put(env, ONCUE_SERVICE_SVC_0123456789ABCDEF_KEY="orphan-synth")
    env.write_text(env.read_text().replace("LLM_PROVIDER=openrouter", "LLM_PROVIDER=ollama"))
    fixed = sync.repair()
    assert "LLM_PROVIDER" in fixed and vals(env)["LLM_PROVIDER"] == "openrouter"
    assert "ONCUE_SERVICE_SVC_0123456789ABCDEF_KEY" not in vals(env) and sync.key_present(sid)
    assert "ONCUE_SERVICE_SVC_0123456789ABCDEF_KEY" in caplog.text
    assert "orphan-synth" not in caplog.text and KEY not in caplog.text


def test_repair_without_register_does_nothing(env):
    raw = env.read_bytes()
    assert sync.repair() == [] and env.read_bytes() == raw


def test_gemini_mirror_covers_process_only_google_key_and_removal(env, monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "inherited-synth")

    def change(d):
        s = reg.add_migrated_service(d, "gemini", "Gemini", {"model": "g"})
        d["default"] = s
        return s

    gid = sync.transact(change, KEY)
    assert os.environ["GOOGLE_API_KEY"] == KEY and os.environ["GEMINI_API_KEY"] == KEY
    assert vals(env)["GOOGLE_API_KEY"] == KEY and vals(env)["GEMINI_API_KEY"] == KEY
    sync.remove(gid)
    assert "GOOGLE_API_KEY" not in os.environ and "GEMINI_API_KEY" not in os.environ
    assert "GOOGLE_API_KEY" not in vals(env) and "GEMINI_API_KEY" not in vals(env)


def test_start_once_runs_once_and_failing_step_does_not_stop(env, monkeypatch, caplog):
    calls = []
    monkeypatch.setattr(sync, "_started", False)
    monkeypatch.setattr(sync, "migrate_from_env", lambda: calls.append("m") or (_ for _ in ()).throw(RuntimeError("x")))
    monkeypatch.setattr(sync, "repair", lambda: calls.append("r"))
    sync.start_once()
    sync.start_once()
    assert calls == ["m", "r"] and "failed (RuntimeError)" in caplog.text
