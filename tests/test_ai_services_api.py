"""API for the AI services register (ADR-013, P2c1)."""

from __future__ import annotations

from pathlib import Path

import pytest
from dotenv import dotenv_values
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from oncue.core import ai_services as reg
from oncue.core import ai_services_sync as sync
from oncue.notetaker.ai_services_api import build_ai_services_router

KEY = "synthetic-key-0001"
URL = "/api/settings/ai-services"
FIELDS = {
    "openrouter": {"model": "m"},
    "ollama": {"model": "m", "base_url": "http://127.0.0.1:11434"},
    "azure": {"model": "m", "endpoint": "https://t.example.com", "api_version": "v1"},
    "vertex": {"model": "m", "project": "p", "location": "l"},
    "custom": {"model": "m", "base_url": "https://llm.example.com/v1"},
}


def make_client(allow: bool = True) -> TestClient:
    def guard(request) -> None:
        if not allow:
            raise HTTPException(status_code=403, detail="no")

    app = FastAPI()
    app.include_router(build_ai_services_router(guard))
    return TestClient(app)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".env"
    path.write_text("OTHER=1\n", encoding="utf-8")
    monkeypatch.setattr("oncue.core.env_writer._default_env_path", lambda: path)
    monkeypatch.setattr("oncue.core.env_writer._default_example_path", lambda: tmp_path / ".env.example")
    monkeypatch.setattr(reg, "_path", lambda: tmp_path / "ai_services.json")
    for name in ("LLM_PROVIDER", "LLM_MODEL", "OPENROUTER_API_KEY", "AZURE_OPENAI_API_KEY"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    reg._write({"schema_version": reg.SCHEMA_VERSION, "default": None, "services": []})
    return path


@pytest.fixture
def client(env: Path) -> TestClient:
    return make_client()


def seed(kind: str, key: str | None = None, fields: dict | None = None) -> str:
    return sync.transact(
        lambda d: reg.add_offered_service(d, kind, f"L-{kind}", fields or FIELDS[kind]), key or sync.KEEP
    )


def test_every_route_refuses_without_the_token(env):
    c, sid = make_client(allow=False), "svc_" + "0" * 16
    calls = [c.get(URL), c.post(f"{URL}/default", json={"id": None}), c.delete(f"{URL}/{sid}")]
    assert [r.status_code for r in calls] == [403] * 3


def test_list_shows_key_presence_and_tier_and_never_a_key(client):
    a, b = seed("openrouter", KEY), seed("custom")
    c = seed("custom", fields={"model": "m", "base_url": "http://127.0.0.1:9"})
    r = client.get(URL)
    assert r.json()["default"] is None
    rows = {s["id"]: s for s in r.json()["services"]}
    assert (rows[a]["key_present"], rows[a]["tier"]) == (True, "public")
    assert (rows[b]["key_present"], rows[b]["tier"], rows[c]["tier"]) == (False, "public", "local")
    kinds = {k["kind"]: k for k in r.json()["kinds"]}
    assert set(kinds) == set(FIELDS) and kinds["vertex"]["key"] == "none" and kinds["ollama"]["key"] == "optional"
    assert kinds["azure"]["fields"] == ["model", "endpoint", "api_version"] and kinds["openrouter"]["key"] == "required"
    assert KEY not in r.text and "ONCUE_SERVICE" not in r.text and "_KEY" not in r.text


def test_default_set_none_and_removal(client, env):
    sid = seed("openrouter", KEY)
    assert client.post(f"{URL}/default", json={"id": sid}).json() == {"ok": True}
    assert client.get(URL).json()["default"] == sid and dotenv_values(env)["LLM_PROVIDER"] == "openrouter"
    assert client.post(f"{URL}/default", json={"id": None}).status_code == 200
    assert client.get(URL).json()["default"] is None and dotenv_values(env)["LLM_PROVIDER"] == "none"
    assert [client.post(f"{URL}/default", json=b).status_code for b in ({"id": 5}, {}, {"id": None, "x": 1})] == [
        400
    ] * 3
    client.post(f"{URL}/default", json={"id": sid})
    assert client.delete(f"{URL}/{sid}").json() == {"ok": True}
    assert client.get(URL).json()["default"] is None
    assert KEY not in env.read_text() and sync.key_var(sid) not in env.read_text()


def test_unknown_id_is_404_on_every_id_route(client):
    for sid in ("svc_" + "a" * 16, "../x", "nope"):
        assert client.post(f"{URL}/default", json={"id": sid}).status_code == 404
        assert client.delete(f"{URL}/{sid}").status_code == 404


def test_corrupt_or_missing_register_is_409_and_nothing_changes(client, env):
    sid = "svc_" + "a" * 16
    calls = [lambda: client.get(URL), lambda: client.delete(f"{URL}/{sid}")]
    calls.append(lambda: client.post(f"{URL}/default", json={"id": None}))
    reg._path().write_text("{not json", encoding="utf-8")
    before = (reg._path().read_bytes(), env.read_bytes())
    assert [c().json()["reason"] for c in calls] == ["register_unavailable"] * 3
    assert (reg._path().read_bytes(), env.read_bytes()) == before
    reg._path().unlink()
    assert [c().status_code for c in calls] == [409] * 3 and not reg._path().exists()


def test_a_failed_write_is_500_save_failed(client, monkeypatch):
    sid = seed("ollama")

    def boom(*_a, **_k):
        raise OSError("disk path /secret")

    monkeypatch.setattr(reg, "_write", boom)
    r = client.delete(f"{URL}/{sid}")
    assert r.status_code == 500 and r.json()["reason"] == "save_failed" and "secret" not in r.text


def snap(env):
    return reg._path().read_bytes(), env.read_bytes()


def add(client, kind, key=None, **over):
    body = {"kind": kind, "label": "New", "fields": FIELDS.get(kind, {"model": "m"}), **over}
    if key is not None:
        body["key"] = key
    return client.post(URL, json=body)


def test_add_and_key_routes_refuse_without_the_token(env):
    c, sid = make_client(allow=False), "svc_" + "0" * 16
    assert [c.post(URL, json={}).status_code, c.post(f"{URL}/{sid}/key", json={"key": None}).status_code] == [403] * 2


@pytest.mark.parametrize("kind", sorted(FIELDS))
def test_add_each_kind_never_sets_the_default(client, env, kind):
    mode = {"openrouter": "required", "azure": "required", "vertex": "none"}.get(kind, "optional")
    r = add(client, kind, KEY if mode != "none" else None)
    assert r.status_code == 200 and r.json()["ok"] is True
    sid = r.json()["id"]
    data = client.get(URL).json()
    assert data["default"] is None and [s["id"] for s in data["services"]] == [sid]
    assert data["services"][0]["key_present"] is (mode != "none")
    assert KEY not in r.text and KEY not in reg._path().read_text()


def test_add_tier_follows_the_address(client):
    a = add(client, "custom").json()["id"]
    b = add(client, "custom", fields={"model": "m", "base_url": "http://127.0.0.1:9"}).json()["id"]
    tiers = {s["id"]: s["tier"] for s in client.get(URL).json()["services"]}
    assert (tiers[a], tiers[b]) == ("public", "local")


def bad_bodies():
    f = FIELDS
    return [
        {"kind": "openai", "label": "x", "fields": {"model": "m"}},
        {"kind": "nope", "label": "x", "fields": {}},
        {"kind": "openrouter", "label": "x", "fields": {}, "key": KEY},
        {"kind": "openrouter", "label": "x", "fields": {"model": "m", "extra": "v"}, "key": KEY},
        {"kind": "openrouter", "label": "x", "fields": f["openrouter"]},
        {"kind": "openrouter", "label": "x", "fields": f["openrouter"], "key": None},
        {"kind": "openrouter", "label": "x", "fields": f["openrouter"], "key": "short"},
        {"kind": "openrouter", "label": "x", "fields": f["openrouter"], "key": 12345678},
        {"kind": "vertex", "label": "x", "fields": f["vertex"], "key": KEY},
        {"kind": "custom", "label": "x", "fields": {"model": "m", "base_url": "https://u:p@h.example.com"}},
        {"kind": "custom", "label": "x", "fields": {"model": "m", "base_url": "https://h.example.com/?q=1"}},
        {"kind": "custom", "label": "x", "fields": {"model": "m", "base_url": "https://h.example.com/#f"}},
        {"kind": "custom", "label": "x", "fields": {"model": "m", "base_url": "http://h.example.com"}},
        {"kind": "custom", "label": " ", "fields": f["custom"]},
        {"kind": "custom", "label": "x", "fields": "m"},
        {"kind": "custom", "label": "x"},
    ]


def test_every_refused_add_is_400_and_writes_nothing(client, env):
    before = snap(env)
    for body in bad_bodies():
        r = client.post(URL, json=body)
        assert r.status_code == 400, body
        assert snap(env) == before, body
    assert client.post(URL, content=b"[1]").status_code == 400


def test_errors_name_only_a_known_field_and_echo_nothing(client, env):
    secret = "sekret-value-xyz"
    r = client.post(URL, json={"kind": "custom", "label": "x", "fields": {"model": "m", "zz_unknown": secret}})
    assert r.status_code == 400 and "zz_unknown" not in r.text and secret not in r.text
    r = client.post(
        URL, json={"kind": "custom", "label": "x", "fields": {"model": "m", "base_url": f"http://{secret}.test"}}
    )
    assert r.json()["reason"] == "invalid_field" and "base_url" in r.json()["message"]
    assert secret not in r.text
    r = client.post(URL, json={"kind": "custom", "label": "x", "fields": {"model": "m"}, "key": secret[:4]})
    assert secret[:4] not in r.text


def test_set_and_remove_a_key(client, env):
    sid = add(client, "custom").json()["id"]
    assert client.post(f"{URL}/{sid}/key", json={"key": KEY}).json() == {"ok": True}
    assert sync.key_present(sid) and KEY not in client.get(URL).text
    assert client.post(f"{URL}/{sid}/key", json={"key": None}).json() == {"ok": True}
    assert not sync.key_present(sid)


def test_key_route_refusals_write_nothing(client, env):
    req, vtx = seed("openrouter", KEY), seed("vertex")
    before = snap(env)
    cases = [(req, {"key": None}), (req, {"key": "short"}), (req, {"key": 5}), (vtx, {"key": KEY}), (req, {})]
    for sid, body in cases:
        assert client.post(f"{URL}/{sid}/key", json=body).status_code == 400, body
    assert snap(env) == before and sync.key_present(req)


def test_key_route_unknown_id_is_404(client):
    for sid in ("svc_" + "a" * 16, "nope"):
        assert client.post(f"{URL}/{sid}/key", json={"key": KEY}).status_code == 404


def test_add_and_key_with_a_corrupt_register_are_409(client, env):
    reg._path().write_text("{not json", encoding="utf-8")
    before = snap(env)
    sid = "svc_" + "a" * 16
    rs = [add(client, "custom"), client.post(f"{URL}/{sid}/key", json={"key": KEY})]
    assert [r.status_code for r in rs] == [409, 409] and snap(env) == before
