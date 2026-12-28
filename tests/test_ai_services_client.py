"""Client and privacy per AI service (ADR-013, P2b)."""
from __future__ import annotations

import asyncio
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from pydantic import BaseModel, ValidationError

from oncue.core import ai_services as reg
from oncue.core import ai_services_sync as sync
from oncue.core import llm_routing
from oncue.core.config import DetectorConfig
from oncue.core.llm_client import LLMClient, ServiceCallError, build_service_client
from oncue.core.llm_routing import build_llm_client, resolve_llm
from oncue.core.privacy_gate import PrivacyGateError

KEY_A, KEY_B, PII = "synthetic-key-a", "synthetic-key-b", "mail jan@example.com"
LOOP = "http://127.0.0.1:9/v1"


class Answer(BaseModel):
    text: str


@pytest.fixture
def env(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("", encoding="utf-8")
    monkeypatch.setattr("oncue.core.env_writer._default_env_path", lambda: tmp_path / ".env")
    monkeypatch.setattr(reg, "_path", lambda: tmp_path / "ai_services.json")
    monkeypatch.setattr(llm_routing, "_register_cache", None)
    names = ("LLM_PROVIDER", "LLM_MODEL", "TRUST_OWN_TENANT", "ALLOW_RAW_LLM_PII", "DETECTOR_CONFIRM_LLM_MODEL")
    names += ("OLLAMA_BASE_URL", "OPENROUTER_API_KEY", "AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_KEY")
    names += ("AZURE_OPENAI_API_VERSION", "GCP_PROJECT", "GCP_LOCATION", "PII_REDACTION")
    for name in names:  # set then delete: teardown also removes what the mirror writes into os.environ
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.delenv("DETECTOR_CONFIRM_LLM_PROVIDER", raising=False)
    return tmp_path


def make(kind, label, fields, key=None, default=False):
    sid = reg.add_service(kind, label, {"model": "m1", **fields})
    key and sync.transact(lambda d: sid, key)
    default and sync.set_default(sid)
    return sid


def cfg(provider, **kw):
    return DetectorConfig(llm_provider=provider, llm_model="m1", llm_timeout_ms=5000, **kw)


@pytest.fixture
def stub():
    """``start(status, body, location)`` -> (base url, hit list) of a loopback server; closed afterwards."""
    servers = []

    def start(status=200, body=b"{}", location=None):
        hits = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                hits.append(1)
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                if location:
                    self.send_header("Location", location)
                self.end_headers()
                self.wfile.write(body)

        servers.append(HTTPServer(("127.0.0.1", 0), Handler))
        threading.Thread(target=servers[-1].serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{servers[-1].server_port}/v1", hits

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_route_carries_default_service_but_not_with_a_per_task_provider(env, monkeypatch):
    make("openrouter", "m", {}, KEY_A, default=True)
    route = resolve_llm("detector_confirm", cfg("openrouter"))
    assert route.service["label"] == "m" and KEY_A not in str(route.service)
    assert resolve_llm("detector_confirm", cfg("ollama")).service is None  # start-call override of another kind
    monkeypatch.setenv("DETECTOR_CONFIRM_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("DETECTOR_CONFIRM_LLM_MODEL", "m2")
    assert resolve_llm("detector_confirm", cfg("openrouter")).service is None


def test_services_build_from_their_own_fields_and_key(env):
    a = make("custom", "a", {"base_url": "http://127.0.0.1:9001/v1"}, KEY_A)
    b = make("custom", "b", {"base_url": "http://127.0.0.1:9002/v1"}, KEY_B)
    ca, cb = (build_service_client(reg.get(x), timeout_ms=1000) for x in (a, b))
    assert (ca.api_key, str(ca.base_url), cb.api_key, str(cb.base_url)) == (
        KEY_A, "http://127.0.0.1:9001/v1/", KEY_B, "http://127.0.0.1:9002/v1/")
    assert build_service_client(reg.get(make("custom", "k", {"base_url": LOOP})), timeout_ms=1000).api_key == "custom"
    with pytest.raises(ValueError, match="no key"):
        build_service_client(reg.get(make("openrouter", "o", {})), timeout_ms=1000)


def test_register_cache_follows_the_file_and_a_corrupt_file_raises(env):
    sid = make("openrouter", "main", {}, KEY_A, default=True)
    assert resolve_llm("detector_confirm", cfg("openrouter")).service["label"] == "main"
    reg.update_service(sid, {"label": "renamed"})
    assert resolve_llm("detector_confirm", cfg("openrouter")).service["label"] == "renamed"
    (env / "ai_services.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(reg.AIServicesFileError):
        resolve_llm("detector_confirm", cfg("openrouter"))


def test_a_redirect_is_an_error_and_the_second_address_gets_nothing(env, stub):
    target, target_hits = stub()
    first, first_hits = stub(status=307, location=target + "/chat/completions")
    client = build_service_client(reg.get(make("custom", "c", {"base_url": first}, KEY_A)), timeout_ms=3000)
    with pytest.raises(Exception, match="307"):
        client.chat.completions.create(model="m1", messages=[{"role": "user", "content": "hi"}])
    assert (len(first_hits), target_hits) == (1, [])


def test_remote_ollama_is_public_and_refused_under_local_at_resolve_and_call(env):
    make("ollama", "remote", {"base_url": "https://10.0.0.5:11434/v1"}, default=True)
    with pytest.raises(PrivacyGateError, match="remote"):
        resolve_llm("detector_confirm", cfg("ollama", privacy="local"))
    client = build_llm_client(resolve_llm("detector_confirm", cfg("ollama", privacy="public")))
    client.privacy = "local"
    with pytest.raises(PrivacyGateError, match="remote"):
        client.create(model="m1", system_prompt="s", user_text="t", response_model=Answer)


def test_loopback_custom_is_not_redacted_and_public_custom_is(env):
    sid = make("custom", "lo", {"base_url": LOOP}, default=True)
    local = build_llm_client(resolve_llm("detector_confirm", cfg("custom", privacy="local")))
    assert (local._redact(PII, True), local._redact(PII, False) != PII) == (PII, True)
    reg.update_service(sid, {"base_url": "https://llm.example.com/v1"})
    assert build_llm_client(resolve_llm("detector_confirm", cfg("custom")))._redact(PII, True) != PII


@pytest.mark.parametrize("kind", ["azure", "vertex"])
def test_azure_and_vertex_follow_trust_own_tenant(env, monkeypatch, kind):
    fields = {"endpoint": "https://t.example.com", "api_version": "v1"}
    fields = fields if kind == "azure" else {"project": "p", "location": "l"}
    client = LLMClient.__new__(LLMClient)
    client.provider, client._service = kind, reg.get(make(kind, "t", fields, KEY_A if kind == "azure" else None))
    assert client._redact(PII, True) != PII
    monkeypatch.setenv("TRUST_OWN_TENANT", "true")
    assert client._redact(PII, True) == PII


@pytest.mark.parametrize("kind", ["openrouter", "azure"])
def test_default_service_without_base_url_builds(env, kind):
    fields = {"endpoint": "https://example.openai.azure.com", "api_version": "2024-06-01"} if kind == "azure" else {}
    make(kind, "d", fields, KEY_A, default=True)
    client = build_llm_client(resolve_llm("detector_confirm", cfg(kind)))
    assert client._service is not None and client._service["kind"] == kind
    assert client._ollama_base_url is None


def test_ollama_service_keeps_its_own_base_url(env):
    make("ollama", "o", {"base_url": f" {LOOP} "}, default=True)
    client = build_llm_client(resolve_llm("detector_confirm", cfg("ollama", privacy="public")))
    assert client._ollama_base_url == LOOP


MARKER = "synthetic-body-marker-7f3a"


def _service_client(env, kind="custom", fields=None, **kw):
    make(kind, "svc", fields or {}, KEY_A, default=True)
    return build_llm_client(resolve_llm("detector_confirm", cfg(kind, **kw)))


def _chain(exc):
    out = []
    while exc is not None:
        out.append(exc)
        exc = exc.__cause__ or exc.__context__
    return out


@pytest.mark.parametrize("status", [400, 500])
def test_service_error_has_status_but_no_body_in_error_or_logs(env, stub, caplog, status):
    url, _ = stub(status=status, body=f'{{"error": "{MARKER} echo {KEY_A}"}}'.encode())
    client = _service_client(env, fields={"base_url": url})
    client._client.max_retries = 0
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ServiceCallError) as info:
        client.create(model="m1", system_prompt="s", user_text="t", response_model=Answer)
    err = info.value
    assert f"HTTP {status}" in str(err) and "'svc'" in str(err)
    assert err.__cause__ is None and err.__context__ is None and err.__suppress_context__
    assert [type(e) for e in _chain(err)] == [ServiceCallError]
    assert MARKER not in str(err) + repr(err) + caplog.text and KEY_A not in str(err) + caplog.text
    assert not any(MARKER in r.getMessage() or (r.exc_text or "") for r in caplog.records)


def test_streaming_error_is_sanitized_too(env, stub, caplog):
    url, _ = stub(status=400, body=MARKER.encode())
    client = _service_client(env, fields={"base_url": url})
    caplog.set_level(logging.DEBUG)

    async def run():
        async for _ in client.astream(model="m1", system_prompt="s", user_text="t", response_model=Answer):
            pass

    with pytest.raises(ServiceCallError) as info:
        asyncio.run(run())
    assert "HTTP 400" in str(info.value) and info.value.__context__ is None
    assert MARKER not in str(info.value) + caplog.text


def test_own_errors_pass_through_a_service_client(env):
    client = _service_client(env, fields={"base_url": LOOP}, privacy="local")
    client._service = {**client._service, "kind": "openrouter", "label": "pub"}
    client.privacy = "local"
    with pytest.raises(PrivacyGateError):
        client.create(model="m1", system_prompt="s", user_text="t", response_model=Answer)
    assert client._sanitized(ValueError("own")) is None and client._sanitized(TimeoutError()) is None
    assert client._sanitized(ValidationError.from_exception_data("x", [])) is not None


def test_fallback_reason_still_sees_the_original_error(env, monkeypatch):
    class BoomError(Exception):
        status_code = 429

    make("openrouter", "or", {}, KEY_A, default=True)
    resolved = resolve_llm("detector_confirm", cfg("openrouter"))
    client = LLMClient("openrouter", timeout_ms=1000, fallback_models=("m2",), service=resolved.service)
    calls = []

    def invoke(model, kwargs):
        calls.append(model)
        if model == "m1":
            raise BoomError(MARKER)
        return Answer(text="ok")

    monkeypatch.setattr(client, "_invoke_create", invoke)
    kw = {"model": "m1", "system_prompt": "s", "user_text": "t", "response_model": Answer}
    assert client.create(**kw).text == "ok" and calls == ["m1", "m2"]
    monkeypatch.setattr(client, "_invoke_create", lambda model, kwargs: (_ for _ in ()).throw(BoomError(MARKER)))
    with pytest.raises(ServiceCallError, match="HTTP 429") as info:
        client.create(**kw)
    assert MARKER not in str(info.value)


def test_a_client_without_a_service_raises_the_sdk_error(env, stub, monkeypatch):
    url, _ = stub(status=400, body=MARKER.encode())
    monkeypatch.setenv("OLLAMA_BASE_URL", url)
    client = LLMClient("ollama", timeout_ms=3000, privacy="public")
    monkeypatch.setattr("oncue.core.llm_client._ensure_ollama_num_ctx_model", lambda *a: "m1")
    with pytest.raises(Exception) as info:
        client.create(model="m1", system_prompt="s", user_text="t", response_model=Answer)
    assert not isinstance(info.value, ServiceCallError) and MARKER in str(info.value)


def _service(monkeypatch, kind, fields):
    """A service dict as the register would hold it (openai, groq and gemini exist only through migration)."""
    monkeypatch.setattr(sync, "service_key", lambda sid: KEY_A)
    return {"id": "s1", "kind": kind, "label": "e", "model": "m1", **fields}


@pytest.mark.parametrize("kind", ["openai", "groq", "openrouter", "azure", "custom"])
def test_service_clients_never_take_their_address_from_the_environment(env, monkeypatch, kind):
    for name in ("OPENAI_BASE_URL", "AZURE_OPENAI_ENDPOINT"):
        monkeypatch.setenv(name, "https://other.example.net/v1")
    fields = {"openai": {}, "groq": {}, "openrouter": {}, "custom": {"base_url": LOOP},
              "azure": {"endpoint": "https://t.example.com", "api_version": "v1"}}[kind]
    client = build_service_client(_service(monkeypatch, kind, fields), timeout_ms=1000)
    assert "other.example.net" not in str(client.base_url)
    expected = {"openai": "https://api.openai.com/v1/", "groq": "https://api.groq.com/openai/v1/",
                "openrouter": "https://openrouter.ai/api/v1/", "custom": LOOP + "/",
                "azure": "https://t.example.com/openai/"}[kind]
    assert str(client.base_url) == expected


@pytest.mark.parametrize("kind", ["gemini", "vertex"])
def test_genai_service_ignores_base_url_env_and_does_not_follow_redirects(env, monkeypatch, kind):
    pytest.importorskip("google.genai")
    for name in ("GOOGLE_GEMINI_BASE_URL", "GOOGLE_VERTEX_BASE_URL"):
        monkeypatch.setenv(name, "https://other.example.net/")
    fields = {"project": "p", "location": "europe-west4"} if kind == "vertex" else {}
    client = build_service_client(_service(monkeypatch, kind, fields), timeout_ms=1000)
    options = client._api_client._http_options
    want = "https://europe-west4-aiplatform.googleapis.com/" if kind == "vertex" else "https://generativelanguage.googleapis.com/"
    assert options.base_url == want and options.client_args["follow_redirects"] is False
