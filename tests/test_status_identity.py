"""The identity the macOS shell checks before it attaches: /status names the app, and the endpoint file."""

# ruff: noqa: F811  (fixtures come from tests.one_server and are used as arguments)
from __future__ import annotations

import json
import os

import pytest
from fastapi.testclient import TestClient

from oncue.core import server_endpoint
from tests.one_server import BASE, rs  # noqa: F401  (a fixture)


def test_status_carries_the_app_name_phase_and_pid(rs) -> None:
    with TestClient(rs.app, base_url=BASE, client=("127.0.0.1", 50000)) as client:
        body = client.get("/status").json()
    assert body["app"] == "oncue"
    assert body["phase"] == "idle"
    assert body["pid"] == os.getpid()
    assert server_endpoint.is_oncue_status(body)


@pytest.mark.parametrize(
    "body",
    [
        {"phase": "idle", "pid": 7},  # a foreign service, or an old build without the app name
        {"app": "other", "phase": "idle", "pid": 7},
        {"app": "oncue", "phase": "idle", "pid": "7"},
        {"app": "oncue", "phase": "idle", "pid": 7.0},
        {"app": "oncue", "phase": "idle", "pid": True},
        {"app": "oncue", "phase": None, "pid": 7},
        {"app": "oncue", "pid": 7},
        ["oncue", "idle", 7],
        None,
    ],
)
def test_identity_refuses_anything_but_the_exact_fields(body) -> None:
    assert not server_endpoint.is_oncue_status(body)


def test_endpoint_file_round_trip_and_removal_by_owner_only(tmp_path) -> None:
    path = server_endpoint.write_endpoint(43123, tmp_path)
    assert path == tmp_path / "run" / "server.json"
    content = server_endpoint.read_endpoint(tmp_path)
    assert content["schema"] == 1 and content["port"] == 43123 and content["pid"] == os.getpid()
    assert isinstance(content["started_at"], float) and isinstance(content["version"], str)
    assert [p.name for p in path.parent.iterdir()] == ["server.json"]  # no temp file left behind

    path.write_text(json.dumps({**content, "pid": os.getpid() + 100000}))
    assert server_endpoint.remove_endpoint(tmp_path) is False
    assert path.exists()
    server_endpoint.write_endpoint(43123, tmp_path)
    assert server_endpoint.remove_endpoint(tmp_path) is True
    assert not path.exists()
    assert server_endpoint.remove_endpoint(tmp_path) is False


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{not json",
        "[]",
        '{"schema": 2, "port": 43123, "pid": 99}',
        '{"port": 43123, "pid": 99}',
        '{"schema": 1, "port": 0, "pid": 99}',
        '{"schema": 1, "port": 70000, "pid": 99}',
        '{"schema": 1, "port": "43123", "pid": 99}',
        '{"schema": 1, "port": 43123, "pid": 1}',
        '{"schema": 1, "port": 43123}',
    ],
)
def test_a_malformed_endpoint_file_reads_as_absent(tmp_path, text) -> None:
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "server.json").write_text(text)
    assert server_endpoint.read_endpoint(tmp_path) is None


def test_missing_endpoint_file_reads_as_absent(tmp_path) -> None:
    assert server_endpoint.read_endpoint(tmp_path) is None


@pytest.mark.parametrize("port", [0, 65536, -1, True, "8780"])
def test_writing_a_bad_port_is_refused(tmp_path, port) -> None:
    with pytest.raises(ValueError):
        server_endpoint.write_endpoint(port, tmp_path)
    assert not (tmp_path / "run" / "server.json").exists()
