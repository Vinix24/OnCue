"""Stored recording downloads use the library readers and local-access guard."""

import io
import json
import shutil
import subprocess
import sys
import zipfile
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient

from oncue.core import recording_library as lib
from oncue.core.recording_trash import move_to_trash
from oncue.notetaker.sessions import render_transcript_md
from tests.test_notetaker_router import BASE, EVIL_ORIGIN, GOOD_ORIGIN, _client, _state

SID = "20261201-100000"
BODY = "[00:01] Me: Ready for the review.\n[01:03] Speaker 2: Let's discuss the café.\n"
SUMMARY = ("# Summary\n\nReview agreed.\n\n## Overview\n\nDiscussed next steps.\n\n"
           "## Keywords\n\n- planning\n\n## Action items\n\n- Send the proposal.\n\n"
           "## Open questions\n\n- Which date?\n")


@pytest.fixture
def recording(tmp_path):
    state = _state(tmp_path)
    session = state.sessions_dir() / SID
    session.mkdir()
    (session / "metadata.json").write_text(json.dumps({"title": "Planning", "duration_ms": 63000}))
    (session / "transcript.md").write_text(render_transcript_md(session, BODY, "en"), encoding="utf-8")
    reports = tmp_path / "reports"
    reports.mkdir()
    report = reports / f"2026-12-01T10-02-00_{SID}_report.json"
    report.write_text(json.dumps({"session_id": SID, "short_summary": "Review agreed.",
                                 "overview": "Discussed next steps.", "keywords": ["planning"],
                                 "action_items": ["Send the proposal."], "open_questions": ["Which date?"]}))
    with _client(state) as client:
        yield client, session, report


@pytest.fixture(params=["transcript.txt", "summary.md"])
def download(request):
    return request.param


def test_download_content_and_headers(recording, download):
    client, session, _ = recording
    response = client.get(f"/api/sessions/{SID}/{download}", headers=GOOD_ORIGIN)
    assert response.status_code == 200
    media = "text/plain" if download == "transcript.txt" else "text/markdown"
    assert response.headers["content-type"] == f"{media}; charset=utf-8"
    assert response.headers["content-disposition"] == f'attachment; filename="2026-12-01-Planning-{download}"'
    assert response.headers["cache-control"] == "no-store"
    expected = (session / "transcript.md").read_text(encoding="utf-8") if download == "transcript.txt" else SUMMARY
    assert response.content == expected.encode("utf-8")


@pytest.mark.parametrize("title,stem", [(' /Q4\\ "café"\r\n\x00', "2026-12-01-Q4-cafe"), ("会议/\\", SID)])
def test_safe_ascii_filename(recording, download, title, stem):
    client, session, _ = recording
    (session / "metadata.json").write_text(json.dumps({"title": title}))
    response = client.get(f"/api/sessions/{SID}/{download}")
    assert response.status_code == 200
    assert response.headers["content-disposition"] == f'attachment; filename="{stem}-{download}"'


@pytest.mark.parametrize("sid", ["unknown", "%2e%2e", "..%2Foutside", "%2Fabsolute", "-invalid"])
def test_unknown_or_unsafe_id(recording, download, sid):
    client, _, _ = recording
    assert client.get(f"/api/sessions/{sid}/{download}").status_code == 404


def test_trash_and_symlinked_session(recording, download):
    client, session, _ = recording
    move_to_trash(session.parent, SID)
    assert client.get(f"/api/sessions/{SID}/{download}").status_code == 404
    session.symlink_to(session.parent / ".trash" / SID, target_is_directory=True)
    assert client.get(f"/api/sessions/{SID}/{download}").status_code == 404


@pytest.mark.parametrize("content", [
    None, "{}", "null", "{broken", '{"session_id": "other", "short_summary": "Wrong"}',
])
def test_missing_or_unusable_summary(recording, content):
    client, _, report = recording
    if content is None:
        report.rename(report.with_suffix(".absent"))
    else:
        report.write_text(content)
    assert client.get(f"/api/sessions/{SID}/summary.md").status_code == 404


@pytest.mark.parametrize("marker", [".recording", ".transcribe-pending"])
def test_busy_recording(recording, download, marker):
    client, session, _ = recording
    (session / marker).write_text("{}")
    assert client.get(f"/api/sessions/{SID}/{download}").status_code == 409


def test_local_and_origin_guard(recording, download):
    client, _, _ = recording
    url = f"/api/sessions/{SID}/{download}"
    assert client.get(url, headers=EVIL_ORIGIN).status_code == 403
    with TestClient(client.app, base_url=BASE, client=("203.0.113.9", 50000)) as remote:
        assert remote.get(url).status_code == 403


@pytest.mark.parametrize("mode,status", [
    ("missing", 404), ("symlink", 404), ("invalid_utf8", 500), ("unreadable", 500), ("empty", 404),
])
def test_unavailable_transcript(recording, mode, status):
    client, session, _ = recording
    path = session / "transcript.md"
    saved = path.with_suffix(".saved")
    path.rename(saved)
    if mode == "symlink":
        path.symlink_to(saved)
    elif mode == "invalid_utf8":
        path.write_bytes(b"\xff")
    elif mode in {"unreadable", "empty"}:
        path.write_text("")
        if mode == "unreadable":
            path.chmod(0)
    response = client.get(f"/api/sessions/{SID}/transcript.txt")
    assert response.status_code == status and response.json()["detail"]


@pytest.mark.parametrize("key,value", [("short_summary", {"bad": 1}), ("keywords", "bad"), ("action_items", [None])])
def test_invalid_summary_fields_remain_a_visible_failure(recording, key, value):
    client, _, report = recording
    fields = json.loads(report.read_text())
    fields[key] = value
    report.write_text(json.dumps(fields))
    response = client.get(f"/api/sessions/{SID}/summary.md")
    assert response.status_code == 500 and response.json()["detail"]


def test_partial_summary_and_symlinked_report(recording):
    client, _, report = recording
    report.write_text(json.dumps({"session_id": SID, "short_summary": "Review agreed."}))
    response = client.get(f"/api/sessions/{SID}/summary.md")
    assert response.status_code == 200 and response.text == "# Summary\n\nReview agreed.\n"
    saved = report.with_suffix(".saved")
    report.rename(saved)
    report.symlink_to(saved)
    assert client.get(f"/api/sessions/{SID}/summary.md").status_code == 404


def test_complete_transcript_preserves_reader_default_limit(recording):
    client, session, _ = recording
    text = BODY * (lib.TRANSCRIPT_MAX_CHARS // len(BODY) + 1)
    (session / "transcript.md").write_text(text, encoding="utf-8")
    assert lib.read_transcript(session) == (text[:lib.TRANSCRIPT_MAX_CHARS], True)
    response = client.get(f"/api/sessions/{SID}/transcript.txt")
    assert response.status_code == 200 and response.text == text


def test_transcript_disappears_during_read(recording, monkeypatch):
    client, session, _ = recording
    path = session / "transcript.md"
    original = type(path).read_text

    def disappear(target, *args, **kwargs):
        if target == path:
            target.rename(target.with_suffix(".absent"))
        return original(target, *args, **kwargs)

    monkeypatch.setattr(type(path), "read_text", disappear)
    assert client.get(f"/api/sessions/{SID}/transcript.txt").status_code == 404


FULL_FIELDS = {"overview": "Discussed <b>next</b> steps.", "topics": [], "decisions": ["Go ahead", "Ship in January"],
               "action_items": ["Send the proposal."], "open_questions": []}


def _store_form(session, form="full", fields=None, *, raw=None):
    directory = session / "summaries"
    directory.mkdir(exist_ok=True)
    document = {"schema_version": 1, "form": form, "fields": FULL_FIELDS if fields is None else fields}
    (directory / f"{form}.json").write_text(raw if raw is not None else json.dumps(document), encoding="utf-8")


def test_form_download_lists_sections_in_field_order_and_skips_empty_fields(recording):
    client, session, _ = recording
    _store_form(session)
    response = client.get(f"/api/sessions/{SID}/summary.md?form=full", headers=GOOD_ORIGIN)
    assert response.status_code == 200
    assert response.text == ("# Full report\n\n## Overview\n\nDiscussed <b>next</b> steps.\n\n"
                             "## Decisions\n\n- Go ahead\n- Ship in January\n\n"
                             "## Action items\n\n- Send the proposal.\n")
    assert response.headers["content-type"] == "text/markdown; charset=utf-8"
    assert response.headers["content-disposition"] == 'attachment; filename="2026-12-01-Planning-summary-full.md"'
    assert response.headers["cache-control"] == "no-store"


def test_report_summary_without_form_is_unchanged_next_to_a_stored_form(recording):
    client, session, _ = recording
    _store_form(session)
    response = client.get(f"/api/sessions/{SID}/summary.md")
    assert response.text == SUMMARY
    assert response.headers["content-disposition"].endswith('Planning-summary.md"')


def test_unknown_form_is_404_unknown_form(recording):
    client, _, _ = recording
    response = client.get(f"/api/sessions/{SID}/summary.md?form=nope")
    assert response.status_code == 404 and response.json()["detail"] == "unknown_form"


def test_form_that_was_not_generated_is_404(recording):
    client, _, _ = recording
    assert client.get(f"/api/sessions/{SID}/summary.md?form=short").status_code == 404


BAD_FIELDS = json.dumps({"schema_version": 1, "form": "full", "fields": {"overview": 3}})


@pytest.mark.parametrize("raw", ["{broken", "[]", BAD_FIELDS])
def test_corrupt_form_is_409_summary_corrupt(recording, raw):
    client, session, _ = recording
    _store_form(session, raw=raw)
    response = client.get(f"/api/sessions/{SID}/summary.md?form=full")
    assert response.status_code == 409 and response.json()["detail"] == "summary_corrupt"


def test_form_download_is_refused_for_a_non_local_request(recording):
    client, session, _ = recording
    _store_form(session)
    url = f"/api/sessions/{SID}/summary.md?form=full"
    assert client.get(url, headers=EVIL_ORIGIN).status_code == 403
    with TestClient(client.app, base_url=BASE, client=("203.0.113.9", 50000)) as remote:
        assert remote.get(url).status_code == 403


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _docx_paragraphs(content: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(content)) as package:
        assert set(package.namelist()) == {"[Content_Types].xml", "_rels/.rels", "word/document.xml",
                                           "word/styles.xml", "word/_rels/document.xml.rels"}
        root = ElementTree.fromstring(package.read("word/document.xml"))
        for name in package.namelist():
            ElementTree.fromstring(package.read(name))
    parents = {child: parent for parent in root.iter() for child in parent}
    assert all(parents[br].tag == W + "r" for br in root.iter(W + "br"))
    return ["".join(element.text or "" if element.tag == W + "t" else "\n"
                    for element in p.iter() if element.tag in (W + "t", W + "br"))
            for p in root.iter(W + "p")]


def _blocks_of(markdown: str) -> list[str]:
    """The Markdown blocks in order, with the heading and bullet markers removed."""
    out = []
    for chunk in markdown.strip("\n").split("\n\n"):
        for line in chunk.split("\n") if chunk.startswith("- ") else [chunk]:
            if line.startswith("\\"):
                out.append(line[1:])
            else:
                out.append(line.removeprefix("# ").removeprefix("## ").removeprefix("- "))
    return out


def test_transcript_md_has_heading_date_and_one_paragraph_per_line(recording):
    client, session, _ = recording
    response = client.get(f"/api/sessions/{SID}/transcript.md", headers=GOOD_ORIGIN)
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/markdown; charset=utf-8"
    assert response.headers["content-disposition"] == 'attachment; filename="2026-12-01-Planning-transcript.md"'
    assert response.headers["cache-control"] == "no-store"
    stored = [line for line in (session / "transcript.md").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert stored[-2:] == BODY.splitlines()
    paragraphs = ["\\" + line if line.startswith("#") else line for line in stored]
    assert response.text == "\n\n".join(["# Planning", "2026-12-01", *paragraphs]) + "\n"


def test_transcript_md_escapes_block_markers(recording):
    client, session, _ = recording
    lines = ["# not a heading", "- not a bullet", "* star", "+ plus", "> quote", "12. numbered", "1.5 later", "plain"]
    (session / "transcript.md").write_text("\n\n".join(lines) + "\n", encoding="utf-8")
    text = client.get(f"/api/sessions/{SID}/transcript.md").text
    body = text.split("\n\n", 2)[2].split("\n\n")
    assert body[:7] == ["\\# not a heading", "\\- not a bullet", "\\* star", "\\+ plus", "\\> quote",
                        "12\\. numbered", "1\\.5 later"]
    assert body[7].rstrip("\n") == "plain"


def test_transcript_docx_matches_the_markdown_blocks(recording):
    client, _, _ = recording
    response = client.get(f"/api/sessions/{SID}/transcript.docx", headers=GOOD_ORIGIN)
    assert response.status_code == 200
    assert response.headers["content-type"] == DOCX
    assert response.headers["content-disposition"] == 'attachment; filename="2026-12-01-Planning-transcript.docx"'
    assert response.headers["cache-control"] == "no-store"
    markdown = client.get(f"/api/sessions/{SID}/transcript.md").text
    assert _docx_paragraphs(response.content) == _blocks_of(markdown)


@pytest.mark.parametrize("query,markdown_url,name", [
    ("", "summary.md", "summary"), ("?form=full", "summary.md?form=full", "summary-full"),
])
def test_summary_docx_matches_the_markdown_blocks(recording, query, markdown_url, name):
    client, session, _ = recording
    _store_form(session)
    response = client.get(f"/api/sessions/{SID}/summary.docx{query}", headers=GOOD_ORIGIN)
    assert response.status_code == 200 and response.headers["content-type"] == DOCX
    assert response.headers["content-disposition"] == f'attachment; filename="2026-12-01-Planning-{name}.docx"'
    assert response.headers["cache-control"] == "no-store"
    assert _docx_paragraphs(response.content) == [
        "\u2022\u00a0" + b if line.startswith("- ") else b
        for line, b in zip(_md_lines(client.get(f"/api/sessions/{SID}/{markdown_url}").text),
                           _blocks_of(client.get(f"/api/sessions/{SID}/{markdown_url}").text))]


def _md_lines(markdown: str) -> list[str]:
    out = []
    for chunk in markdown.strip("\n").split("\n\n"):
        out.extend(chunk.split("\n") if chunk.startswith("- ") else [chunk])
    return out


def test_docx_text_is_literal_and_control_characters_are_dropped(recording):
    client, session, _ = recording
    text = 'Me: <b>&amp;</b> "quoted" \'x\'\nMe: bell\x07 and nul\x00 end\ttab\n'
    (session / "transcript.md").write_text(text, encoding="utf-8")
    response = client.get(f"/api/sessions/{SID}/transcript.docx")
    assert response.status_code == 200
    assert _docx_paragraphs(response.content)[2:] == ['Me: <b>&amp;</b> "quoted" \'x\'', "Me: bell and nul end\ttab"]


def test_docx_keeps_line_breaks_inside_a_paragraph(recording):
    client, session, _ = recording
    _store_form(session, fields={**FULL_FIELDS, "overview": "first line\nsecond line"})
    summary = _docx_paragraphs(client.get(f"/api/sessions/{SID}/summary.docx?form=full").content)
    assert "first line\nsecond line" in summary
    from oncue.core.docx_writer import build_docx
    assert _docx_paragraphs(build_docx([("p", "a\r\nb\rc")])) == ["a\nb\nc"]


def test_docx_bytes_are_deterministic(recording):
    client, session, _ = recording
    _store_form(session)
    for url in ("transcript.docx", "summary.docx", "summary.docx?form=full"):
        assert client.get(f"/api/sessions/{SID}/{url}").content == client.get(f"/api/sessions/{SID}/{url}").content


def test_docx_writer_rejects_an_unknown_block_kind():
    from oncue.core.docx_writer import build_docx
    with pytest.raises(ValueError):
        build_docx([("table", "x")])


@pytest.mark.skipif(sys.platform != "darwin" or shutil.which("textutil") is None, reason="textutil is macOS only")
def test_textutil_reads_the_generated_docx(recording, tmp_path):
    client, session, _ = recording
    _store_form(session)
    for url, expected in (("transcript.docx", "Planning"), ("summary.docx?form=full", "Full report")):
        path = tmp_path / "out.docx"
        path.write_bytes(client.get(f"/api/sessions/{SID}/{url}").content)
        text = subprocess.run(["textutil", "-convert", "txt", "-stdout", str(path)], capture_output=True,
                              text=True, check=True).stdout
        assert expected in text
        assert ("Let's discuss the café." if url.startswith("transcript") else "Ship in January") in text
    _store_form(session, fields={**FULL_FIELDS, "overview": "first line\nsecond line"})
    path.write_bytes(client.get(f"/api/sessions/{SID}/summary.docx?form=full").content)
    lines = subprocess.run(["textutil", "-convert", "txt", "-stdout", str(path)], capture_output=True,
                           text=True, check=True).stdout.splitlines()
    assert "first line" in lines and "second line" in lines


@pytest.fixture(params=["transcript.md", "transcript.docx", "summary.docx"])
def new_download(request):
    return request.param


def test_new_routes_guard_busy_and_unknown(recording, new_download):
    client, session, _ = recording
    url = f"/api/sessions/{SID}/{new_download}"
    assert client.get(url, headers=EVIL_ORIGIN).status_code == 403
    with TestClient(client.app, base_url=BASE, client=("203.0.113.9", 50000)) as remote:
        assert remote.get(url).status_code == 403
    assert client.get(f"/api/sessions/unknown/{new_download}").status_code == 404
    (session / ".recording").write_text("{}")
    assert client.get(url).status_code == 409


@pytest.mark.parametrize("mode,status", [("missing", 404), ("empty", 404), ("invalid_utf8", 500)])
def test_new_transcript_routes_unavailable(recording, mode, status):
    client, session, _ = recording
    path = session / "transcript.md"
    path.unlink()
    if mode != "missing":
        path.write_bytes(b"\xff" if mode == "invalid_utf8" else b"")
    for route in ("transcript.md", "transcript.docx"):
        assert client.get(f"/api/sessions/{SID}/{route}").status_code == status


def test_summary_docx_errors_match_summary_md(recording):
    client, session, report = recording
    assert client.get(f"/api/sessions/{SID}/summary.docx?form=nope").json()["detail"] == "unknown_form"
    assert client.get(f"/api/sessions/{SID}/summary.docx?form=nope").status_code == 404
    assert client.get(f"/api/sessions/{SID}/summary.docx?form=short").status_code == 404
    _store_form(session, raw="{broken")
    response = client.get(f"/api/sessions/{SID}/summary.docx?form=full")
    assert response.status_code == 409 and response.json()["detail"] == "summary_corrupt"
    fields = json.loads(report.read_text())
    report.write_text(json.dumps({**fields, "keywords": "bad"}))
    assert client.get(f"/api/sessions/{SID}/summary.docx").status_code == 500
    report.rename(report.with_suffix(".absent"))
    assert client.get(f"/api/sessions/{SID}/summary.docx").status_code == 404
