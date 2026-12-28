"""Library API and pages of the one server: status derivation, report link, local-only."""

# ruff: noqa: F811  (the rs fixture is imported from tests.one_server and used as a test argument)
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from oncue.notetaker.api import build_router
from tests.one_server import BASE, EVIL_ORIGIN, GOOD_ORIGIN, PORT, rs  # noqa: F401
from tests.test_notetaker_router import _state
from tests.test_recording_trash import retention_paths as retention_paths

REPO_ROOT = Path(__file__).resolve().parent.parent
UUID = "3f2b8c1e-9a44-4d1b-8e0a-5c6d7e8f9a0b"


@pytest.fixture(params=["app", "router"])
def client(rs, request):
    """The library routes, served by the one server's app and by the bare router built from injected state."""
    app = rs.app
    if request.param == "router":
        app = FastAPI()
        app.include_router(
            build_router(_state(rs.sessions.parent, sessions_dir=lambda: rs.sessions, port=lambda: PORT))
        )
    with TestClient(app, base_url=BASE, client=("127.0.0.1", 50000)) as c:
        yield c


def _session(rs, name: str, *files: str, metadata: dict | None = None) -> Path:
    path = Path(rs.OUT_DIR) / name
    path.mkdir()
    for f in files:
        (path / f).write_text("x" if f.endswith(".wav") else "[00:01] Me: hello\n[00:03] Other: hi there\n")
    if metadata is not None:
        (path / "metadata.json").write_text(json.dumps(metadata))
    return path


def _report(rs, session_id: str, stamp: str = "2026-11-10T09-00-00", **fields) -> Path:
    reports = Path(rs.OUT_DIR).parent / "reports"
    reports.mkdir(exist_ok=True)
    path = reports / f"{stamp}_{session_id}_report.json"
    data = {"session_id": session_id, "call_duration_ms": 61000, "call_started_at": "2026-11-10T09:00:00+00:00"}
    path.write_text(json.dumps({**data, **fields}))
    return path


def _rows(client) -> dict[str, dict]:
    response = client.get("/api/sessions", headers=GOOD_ORIGIN)
    assert response.status_code == 200
    return {row["id"]: row for row in response.json()["sessions"]}


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ((".recording", "self.wav"), "recording"),
        ((".recording", ".transcribe-pending", "transcript.md"), "recording"),
        ((".transcribe-pending", "self.wav"), "transcribing"),
        (("transcription-failed.txt", "self.wav"), "failed"),
        (("recovery-failed.txt",), "failed"),
        (("transcript.md", "self.wav"), "ready"),
        (("transcript.md", "transcription-failed.txt"), "failed"),
        (("self.wav", "prospect.wav"), "incomplete"),
    ],
)
def test_status_is_derived_from_markers_and_files(rs, client, files, expected) -> None:
    _session(rs, "20261110-090000", *files)
    assert _rows(client)["20261110-090000"]["status"] == expected


def test_directory_without_transcript_report_or_audio_is_skipped(rs, client) -> None:
    _session(rs, "20261110-090000", "metadata.json")
    _session(rs, "20261110-100000")
    (Path(rs.OUT_DIR) / "stray.txt").write_text("x")
    assert _rows(client) == {}


def test_sessions_are_listed_newest_first_with_title_date_and_duration(rs, client) -> None:
    _session(rs, "20261108-140300", "transcript.md", metadata={"duration_ms": 754000})
    _session(rs, "20261110-090000", "transcript.md", metadata={"title": "Planning call", "duration_ms": 1000})
    response = client.get("/api/sessions").json()["sessions"]
    assert [r["id"] for r in response] == ["20261110-090000", "20261108-140300"]
    assert response[0]["title"] == "Planning call"
    assert response[1]["title"] in ("Meeting 8 Nov, 14:03", "Meeting 8 nov, 14:03")
    assert response[1]["date"] == "2026-11-08"
    assert response[1]["duration_s"] == 754
    assert response[1]["has_summary"] is False


def test_copilot_directory_with_report_is_listed_with_summary_and_report_duration(rs, client) -> None:
    _session(rs, UUID)
    _report(
        rs,
        UUID,
        short_summary="Agreed on next steps.",
        full_transcript=[{"speaker": "Me", "text": "hi", "start_ms": 2000, "end_ms": 3000}],
    )
    row = _rows(client)[UUID]
    assert (row["status"], row["has_summary"], row["duration_s"]) == ("ready", True, 61)
    detail = client.get(f"/api/sessions/{UUID}").json()
    assert detail["summary"]["short_summary"] == "Agreed on next steps."
    assert detail["transcript"] is None and detail["speakers"] == []


def test_report_is_linked_by_exact_session_id_and_agreeing_json(rs, client) -> None:
    _session(rs, UUID, "transcript.md")
    _report(rs, UUID + "-other", short_summary="Wrong session.")
    _report(rs, UUID, stamp="2026-11-10T08-00-00", short_summary="Old.")
    _report(rs, UUID, stamp="2026-11-10T09-30-00", short_summary="Newest.")
    assert client.get(f"/api/sessions/{UUID}").json()["summary"]["short_summary"] == "Newest."
    mismatch = _report(rs, UUID, stamp="2026-11-11T09-30-00", short_summary="Names another session.")
    mismatch.write_text(json.dumps({"session_id": "someone-else", "short_summary": "x"}))
    detail = client.get(f"/api/sessions/{UUID}").json()
    assert detail["summary"] is None and detail["status"] == "ready"


def test_corrupt_report_shows_the_transcript_without_summary_and_logs(rs, client, caplog) -> None:
    _session(rs, UUID, "transcript.md")
    _report(rs, UUID).write_text("{not json")
    detail = client.get(f"/api/sessions/{UUID}").json()
    assert detail["summary"] is None and "hello" in detail["transcript"]
    assert "Unreadable" in caplog.text


def test_detail_has_header_transcript_speakers_and_no_summary(rs, client) -> None:
    _session(rs, "20261108-140300", "transcript.md", metadata={"duration_ms": 90000})
    detail = client.get("/api/sessions/20261108-140300").json()
    assert detail["speakers"] == ["Me", "Other"]
    assert detail["duration_s"] == 90 and detail["summary"] is None
    assert "[00:03] Other: hi there" in detail["transcript"]


@pytest.mark.parametrize("session", ["..", "../x", "%2e%2e", "a/b", "-x", "nope"])
def test_detail_refuses_invalid_ids_and_unknown_sessions(rs, client, session) -> None:
    assert client.get(f"/api/sessions/{session}").status_code in (400, 404)


def test_detail_refuses_a_symlink_out_of_the_sessions_dir(rs, client, tmp_path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "transcript.md").write_text("secret")
    os.symlink(outside, Path(rs.OUT_DIR) / "link")
    assert client.get("/api/sessions/link").status_code == 404
    assert "link" not in _rows(client)


def test_detail_of_an_empty_directory_is_404(rs, client) -> None:
    _session(rs, "20261110-090000")
    assert client.get("/api/sessions/20261110-090000").status_code == 404


def test_library_api_is_local_only(rs) -> None:
    remote = TestClient(rs.app, base_url=BASE, client=("203.0.113.9", 50000))
    assert remote.get("/api/sessions").status_code == 403
    assert remote.get("/api/sessions/20261110-090000").status_code == 403


def test_library_api_refuses_a_foreign_origin(rs, client) -> None:
    assert client.get("/api/sessions", headers=EVIL_ORIGIN).status_code == 403
    assert client.get("/api/sessions/20261110-090000", headers=EVIL_ORIGIN).status_code == 403


def test_root_serves_the_library_and_record_serves_the_recorder(rs, client) -> None:
    assert 'id="list-view"' in client.get("/").text
    record = client.get("/record")
    assert record.status_code == 200 and 'id="rec"' in record.text and 'id="list-view"' not in record.text
    assert client.get("/bar").status_code == 200
    mark = client.get("/assets/oncue-mark.svg")
    assert mark.status_code == 200
    assert mark.headers["content-type"].startswith("image/svg+xml")
    assert 'viewBox="0 0 64 64"' in mark.text and 'aria-label="OnCue"' in mark.text
    loader = client.get("/css/oncue-loader.css")
    assert loader.status_code == 200
    assert loader.headers["content-type"].startswith("text/css")
    assert "oncue-loader-baton" in loader.text


@pytest.mark.parametrize("language", ["en", "nl"])
def test_catalog_endpoint_carries_the_library_section(rs, client, language) -> None:
    data = client.get(f"/i18n/{language}.json").json()
    assert data["library"]["heading"] and data["recorder"]["heading"]


def test_library_texts_exist_in_both_languages_and_the_page_uses_only_known_keys() -> None:
    en, nl = (
        yaml.safe_load((REPO_ROOT / f"config/i18n/{lang}.yaml").read_text(encoding="utf-8"))["library"]
        for lang in ("en", "nl")
    )
    assert set(en) == set(nl) and all(en.values()) and all(nl.values())
    html = (REPO_ROOT / "dashboard" / "library.html").read_text(encoding="utf-8")
    used = set(re.findall(r"library\.([a-z_]+)", html)) | set(re.findall(r'tr\("([a-z_]+)"', html))
    used.discard("status_")
    used.discard("type_")
    used.discard("mic_")
    used |= {f"type_{t}" for t in ("call", "meeting", "self")}
    used |= {f"mic_{s}" for s in ("denied", "restricted", "notDetermined", "unknown")}
    used |= {f"status_{s}" for s in ("recording", "transcribing", "ready", "failed", "incomplete")}
    assert used <= set(en)


def test_sessions_query_returns_the_matching_line_and_refuses_foreign_origin(rs, client) -> None:
    _session(rs, "20261110-090000", "transcript.md")
    _session(rs, "20261111-090000", "transcript.md")
    (Path(rs.OUT_DIR) / "20261111-090000" / "transcript.md").write_text("[00:01] Me: the budget is tight\n")
    response = client.get("/api/sessions", params={"q": "budget"}, headers=GOOD_ORIGIN)
    assert [row["id"] for row in response.json()["sessions"]] == ["20261111-090000"]
    assert response.json()["sessions"][0]["match"] == {"line_no": 0, "line": "[00:01] Me: the budget is tight"}
    assert client.get("/api/sessions", params={"q": "budget"}, headers=EVIL_ORIGIN).status_code == 403


def test_rename_endpoint_stores_the_title_and_maps_errors(rs, client) -> None:
    session = _session(rs, "20261110-090000", "transcript.md")

    def post(session_id: str, origin=GOOD_ORIGIN, **body) -> int:
        return client.post(f"/api/sessions/{session_id}/rename", headers=origin, **body).status_code

    ok = client.post("/api/sessions/20261110-090000/rename", json={"title": "Budget call"}, headers=GOOD_ORIGIN)
    assert ok.json() == {"id": "20261110-090000", "title": "Budget call"}
    assert json.loads((session / "metadata.json").read_text())["title"] == "Budget call"
    assert post("20261110-090000", json={"title": " "}) == 400
    assert post("20261110-090000", content=b"nope") == 400
    assert post("20990101-000000", json={"title": "x"}) == 404
    assert post("..%2Fx", json={"title": "x"}) in (400, 404)
    assert post("20261110-090000", EVIL_ORIGIN, json={"title": "x"}) == 403


def test_a_rerender_always_ends_a_rename_in_progress() -> None:
    """Filter and sort re-render the table, which removes the rename form: editing must not stay true."""
    html = (REPO_ROOT / "dashboard" / "library.html").read_text(encoding="utf-8")
    body = html.split("function renderTable() {", 1)[1].split("\n    }", 1)[0]
    assert "editing = false;" in body.split("replaceChildren", 1)[0]


def test_the_one_server_empties_the_expired_trash_at_startup(real_startup_sweep, rs) -> None:
    import datetime as dt

    from oncue.core import recording_trash

    _session(rs, "20250101-100000", "transcript.md")
    recording_trash.move_to_trash(Path(rs.OUT_DIR), "20250101-100000", now=dt.datetime(2025, 1, 2, tzinfo=dt.UTC))
    with TestClient(rs.app, base_url=BASE, client=("127.0.0.1", 50000)):
        pass
    assert not (Path(rs.OUT_DIR) / ".trash" / "20250101-100000").exists()


def test_the_trash_view_shows_a_load_failure() -> None:
    html = (REPO_ROOT / "dashboard" / "library.html").read_text(encoding="utf-8")
    body = html.split("async function loadTrash() {", 1)[1].split("const list = $", 1)[0]
    assert "console.error" in body and 'tr("trash_load_failed"' in body and "return;" in body
    assert "catch (e) { return; }" not in body


def test_the_row_menu_offers_delete_for_old_and_new_recording_ids() -> None:
    from oncue.core.recording_library import NOTETAKER_ID_RE

    html = (REPO_ROOT / "dashboard" / "library.html").read_text(encoding="utf-8")
    rule = re.search(r"if \(/(.+?)/\.test\(s\.id\)\) menu\.append\(rename, del\)", html)
    assert rule and rule.group(1) == NOTETAKER_ID_RE.pattern  # the page has the API's rule, not an older copy
    for session_id in ("20261124-100000", "20261124-100000-k3m7qz"):
        assert re.fullmatch(rule.group(1), session_id)


def test_folders_workflow_filters_search_and_restore(rs, client) -> None:
    sid, other = "20261201-100000", "20261202-100000"
    _session(rs, sid, "transcript.md")
    _session(rs, other, "transcript.md")
    before = _rows(client)[sid]
    assert before["folder_id"] is None
    response = client.post("/api/folders", json={"name": " Projects "}, headers=GOOD_ORIGIN)
    assert response.status_code == 201
    folder = response.json()
    fid = folder["id"]
    assert folder == {"id": fid, "name": "Projects", "session_count": 0}
    assert client.patch(f"/api/folders/{fid}", json={"name": "Work"}).json()["name"] == "Work"
    assigned = client.put(f"/api/sessions/{sid}/folder", json={"folder_id": fid})
    assert assigned.status_code == 200 and assigned.json() == {"id": sid, "folder_id": fid}
    assert _rows(client)[sid] == {**before, "folder_id": fid}
    assert client.get(f"/api/sessions/{sid}").json()["folder_id"] == fid
    rows = client.get("/api/sessions", params={"folder_id": fid, "q": "hello"}).json()["sessions"]
    assert [r["id"] for r in rows] == [sid] and rows[0]["match"]["line_no"] == 0
    unfiled = client.get("/api/sessions", params={"folder_id": "none"}).json()["sessions"]
    assert [r["id"] for r in unfiled] == [other]
    assert client.get("/api/folders").json() == {"folders": [{"id": fid, "name": "Work", "session_count": 1}]}
    assert client.post(f"/api/sessions/{sid}/trash").status_code == 200
    assert client.get("/api/folders").json()["folders"][0]["session_count"] == 0
    assert client.post(f"/api/trash/{sid}/restore").status_code == 200
    assert _rows(client)[sid]["folder_id"] == fid
    assert client.put(f"/api/sessions/{sid}/folder", json={"folder_id": None}).status_code == 200
    assert _rows(client)[sid]["folder_id"] is None
    client.put(f"/api/sessions/{sid}/folder", json={"folder_id": fid})
    assert client.delete(f"/api/folders/{fid}").json() == {"ok": True}
    assert _rows(client)[sid] == before
    assert client.get("/api/folders").json() == {"folders": []}


def test_folders_validation_unknown_ids_and_corrupt_state(rs, client) -> None:
    from oncue.core.recording_folders import STATE_NAME

    sid = "20261201-100000"
    _session(rs, sid, "transcript.md")
    fid = client.post("/api/folders", json={"name": "Work"}).json()["id"]
    assert client.post("/api/folders", json={"name": "work"}).status_code == 409
    other = client.post("/api/folders", json={"name": "Other"}).json()["id"]
    assert client.patch(f"/api/folders/{other}", json={"name": "WORK"}).status_code == 409
    for body in ({}, {"name": None}, {"name": ""}, {"name": 42}, {"name": "a/b"}, [], {"name": "New", "extra": 1}):
        assert client.post("/api/folders", json=body).status_code == 400
        assert client.patch(f"/api/folders/{fid}", json=body).status_code == 400
    assert client.post("/api/folders", content=b"invalid JSON").status_code == 400
    assert client.put(f"/api/sessions/{sid}/folder", json={"folder_id": fid}).status_code == 200
    for body in ({}, {"folder_id": 42}, {"folder_id": "none"}, {"folder_id": "../x"}, []):
        assert client.put(f"/api/sessions/{sid}/folder", json=body).status_code == 400
    assert _rows(client)[sid]["folder_id"] == fid
    missing = "0" * 32
    assert client.patch(f"/api/folders/{missing}", json={"name": "Name"}).status_code == 404
    assert client.delete(f"/api/folders/{missing}").status_code == 404
    assert client.put(f"/api/sessions/{sid}/folder", json={"folder_id": missing}).status_code == 404
    assert client.put("/api/sessions/missing/folder", json={"folder_id": fid}).status_code == 404
    assert client.put("/api/sessions/-invalid/folder", json={"folder_id": fid}).status_code == 400
    assert client.get("/api/sessions", params={"folder_id": missing}).status_code == 404
    assert client.get("/api/sessions", params={"folder_id": ""}).status_code == 400
    (Path(rs.OUT_DIR) / STATE_NAME).write_text("{broken")
    for method, url, kwargs in (
        ("get", "/api/folders", {}), ("post", "/api/folders", {"json": {"name": "New"}}),
    ):
        assert client.request(method, url, **kwargs).status_code == 500


@pytest.fixture
def fresh_error_log():
    from oncue.core import recording_folders as rf

    rf._logged_errors.clear()
    yield
    rf._logged_errors.clear()


def _break_index(rs, kind: str) -> Path:
    from oncue.core.recording_folders import STATE_NAME

    path = Path(rs.OUT_DIR) / STATE_NAME
    if kind == "symlink":
        target = Path(rs.OUT_DIR).parent / "elsewhere.json"
        target.write_text('{"version": 1, "folders": {}, "assignments": {}}')
        path.symlink_to(target)
    else:
        path.write_text("{broken" if kind == "corrupt" else '{"version":2,"folders":{},"assignments":{}}')
    return path


@pytest.mark.parametrize("kind", ["corrupt", "symlink", "version"])
def test_broken_folder_index_degrades_reads_and_refuses_writes(rs, client, kind, fresh_error_log, caplog) -> None:
    sid = "20261201-100000"
    _session(rs, sid, "transcript.md")
    path = _break_index(rs, kind)
    before = path.read_bytes() if kind != "symlink" else str(path.readlink())
    with caplog.at_level("ERROR", logger="oncue.core.recording_folders"):
        first = client.get("/api/sessions", headers=GOOD_ORIGIN)
        second = client.get("/api/sessions", headers=GOOD_ORIGIN)
    for response in (first, second):
        assert response.status_code == 200
        assert response.json()["folders_unavailable"] is True
        assert response.json()["sessions"][0]["folder_id"] is None
    assert len([r for r in caplog.records if "Folder index unavailable" in r.getMessage()]) == 1
    detail = client.get(f"/api/sessions/{sid}", headers=GOOD_ORIGIN)
    assert detail.status_code == 200
    assert detail.json()["folder_id"] is None and detail.json()["folders_unavailable"] is True
    for folder in ("0" * 32, "none"):
        filtered = client.get("/api/sessions", params={"folder_id": folder}, headers=GOOD_ORIGIN)
        assert filtered.status_code == 200
        assert filtered.json() == {"sessions": [], "folders_unavailable": True}
    for method, url, kwargs in (
        ("post", "/api/folders", {"json": {"name": "New"}}),
        ("patch", f"/api/folders/{'0' * 32}", {"json": {"name": "New"}}),
        ("delete", f"/api/folders/{'0' * 32}", {}),
        ("put", f"/api/sessions/{sid}/folder", {"json": {"folder_id": None}}),
    ):
        assert client.request(method, url, **kwargs).status_code == 500
    assert (path.read_bytes() if kind != "symlink" else str(path.readlink())) == before


def test_healthy_folder_index_has_no_unavailable_flag(rs, client) -> None:
    _session(rs, "20261201-100000", "transcript.md")
    assert "folders_unavailable" not in client.get("/api/sessions").json()
    assert "folders_unavailable" not in client.get("/api/sessions/20261201-100000").json()


@pytest.mark.parametrize("method,path,body", [
    ("GET", "/api/folders", None), ("POST", "/api/folders", {"name": "New"}),
    ("PATCH", "/api/folders/unknown", {"name": "New"}), ("DELETE", "/api/folders/unknown", None),
    ("PUT", "/api/sessions/unknown/folder", {"folder_id": None}),
])
def test_folders_reuse_the_local_and_origin_guard(rs, client, method, path, body) -> None:
    assert client.request(method, path, json=body, headers=EVIL_ORIGIN).status_code == 403
    with TestClient(rs.app, base_url=BASE, client=("203.0.113.9", 50000)) as remote:
        assert remote.request(method, path, json=body).status_code == 403


def test_folders_write_failure_is_500_and_preserves_state(rs, client, monkeypatch) -> None:
    from oncue.core import recording_folders

    folder = client.post("/api/folders", json={"name": "Original"}).json()

    def fail(*args):
        raise OSError("disk unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(recording_folders.os, "replace", fail)
        response = client.patch(f"/api/folders/{folder['id']}", json={"name": "New"})
    assert response.status_code == 500
    assert client.get("/api/folders").json() == {"folders": [folder]}
