"""Exercise the integrity CLI with real recorder output, without audio hardware."""

import json
import os
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

from oncue.audio.recorder import AudioRecorder

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check_recording_integrity.py"
RATE = 16000
MISSING = object()


def session(tmp_path, *, zeros=(), mic_quiet=False, mic_level=0.2, events=(), frames=RATE * 2):
    audio = np.full(frames, 0.2, dtype=np.float32)
    mic = np.full_like(audio, mic_level)
    for start, end in zeros:
        audio[start:end] = 0
        if mic_quiet:
            mic[start:end] = 0
    recorder = AudioRecorder("20261207-120000", tmp_path)
    recorder.write_chunk("prospect", audio, 0)
    recorder.write_chunk("self", mic, 0)
    recorder.set_tap_events(list(events))
    return recorder.finalize()


def check(directory, *, minutes="0.02", as_json=True, **env):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(directory), "--min-minutes", minutes]
        + (["--json"] if as_json else []),
        capture_output=True, text=True, check=False,
        env={**os.environ, "AUDIO_TAP_SIGNAL_LOST_WARN_SECONDS": "0.5",
             "AUDIO_TAP_SIGNAL_FLOOR_RMS": "0.0005", **env},
    )
    assert result.stderr == "" or result.returncode == 2, result.stderr
    report = json.loads(result.stdout) if as_json else result.stdout
    return result.returncode, report


def rewrite(directory, mutate):
    path = directory / "metadata.json"
    data = json.loads(path.read_text())
    mutate(data)
    path.write_text(json.dumps(data))


def test_clean_and_too_short(tmp_path):
    directory = session(tmp_path)
    code, report = check(directory)
    assert code == 0 and report["verdict"] == "PASS"
    assert report["duration_s"] == 2
    assert report["tracks_s"] == {"prospect": 2, "self": 2}
    assert report["zero_runs"] == report["tap_events"] == report["reasons"] == []
    code, report = check(directory, minutes="40")
    assert code == 1 and report["verdict"] == "FAIL"
    assert "shorter" in " ".join(report["reasons"])


@pytest.mark.parametrize("frames", [8024, 8056, 32008])
def test_duration_uses_recorder_rounding(tmp_path, frames):
    code, report = check(session(tmp_path, frames=frames), minutes="0.001")
    assert code == 0 and report["duration_s"] == frames / RATE


@pytest.mark.parametrize("quiet", [False, True])
def test_exact_threshold_across_chunks_and_eof(tmp_path, quiet):
    # Non-aligned start, an exact-threshold run, and a second run through EOF.
    runs = [(123, 8123), (RATE, RATE * 2)]
    directory = session(tmp_path, zeros=runs, mic_quiet=quiet)
    code, report = check(directory)
    assert code == (0 if quiet else 1)
    assert report["zero_runs"] == [
        {"start_s": start / RATE, "duration_s": (end - start) / RATE, "mic_signal": not quiet}
        for start, end in runs
    ]
    code, text = check(directory, as_json=False)
    assert text.startswith("PASS" if quiet else "FAIL")
    assert "prospect" in text and "self" in text and "0.500" in text


def test_short_run_and_nonzero_noise_do_not_drop(tmp_path):
    directory = session(tmp_path, zeros=[(0, 7999)])
    assert check(directory)[0] == 0
    # A single nonzero PCM sample breaks an otherwise qualifying zero run.
    directory = session(tmp_path / "split", zeros=[(100, 8100), (8101, 16100)])
    assert len(check(directory)[1]["zero_runs"]) == 1


def test_events_and_gave_up(tmp_path):
    events = [{"t": i / 10, "event": event} for i, event in enumerate(
        ["lost", "reattach_attempt_1", "reattach_attempt_2", "reattach_attempt_3", "reattached",
         "no_system_audio", "system_audio_present", "gave_up"])]
    directory = session(tmp_path, events=events)
    code, report = check(directory)
    assert code == 1 and report["tap_events"] == events
    assert "gave_up" in " ".join(report["reasons"])
    assert "reattached" in check(directory, as_json=False)[1]


@pytest.mark.parametrize("field", ["session_id", "started_at", "ended_at", "duration_ms",
                                    "duration_ms_per_stream", "sample_rate", "channels", "stream_labels"])
@pytest.mark.parametrize("value", [MISSING, None, {}, "unknown"])
def test_invalid_metadata_evidence_blocks(tmp_path, field, value):
    directory = session(tmp_path)
    rewrite(directory, lambda data: data.pop(field) if value is MISSING else data.update({field: value}))
    code, report = check(directory)
    assert code == 2 and report["verdict"] == "UNMEASURABLE" and report["reasons"]


@pytest.mark.parametrize("field", ["event", "t"])
@pytest.mark.parametrize("value", [MISSING, None, {}, "unknown", float("nan"), float("inf"), True])
def test_invalid_event_evidence_blocks(tmp_path, field, value):
    directory = session(tmp_path, events=[{"event": "lost", "t": 0.5}])
    def mutate(data):
        event = data["tap_events"][0]
        event.pop(field) if value is MISSING else event.update({field: value})
    rewrite(directory, mutate)
    assert check(directory)[0] == 2


@pytest.mark.parametrize("events", [None, {}, "unknown", [None], ["lost"], [{"event": "lost", "t": -1}],
                                    [{"event": "lost", "t": 10}]])
def test_invalid_event_list_blocks(tmp_path, events):
    directory = session(tmp_path)
    rewrite(directory, lambda data: data.update(tap_events=events))
    assert check(directory)[0] == 2


@pytest.mark.parametrize("name", ["metadata.json", "prospect.wav", "self.wav"])
@pytest.mark.parametrize("fault", ["missing", "corrupt", "directory", "symlink", "unreadable"])
def test_unavailable_evidence_blocks(tmp_path, name, fault):
    directory = session(tmp_path)
    path = directory / name
    if fault in {"missing", "directory", "symlink"}:
        saved = path.rename(tmp_path / name)
        if fault == "directory":
            path.mkdir()
        elif fault == "symlink":
            path.symlink_to(saved)
    elif fault == "corrupt":
        path.write_bytes(b"not a recording")
    else:
        path.chmod(0)
    try:
        code, report = check(directory)
        assert code == 2 and report["verdict"] == "UNMEASURABLE" and report["reasons"]
    finally:
        if fault == "unreadable":
            path.chmod(0o600)


@pytest.mark.parametrize("fault", ["truncated", "empty", "active", "wrong_session", "symlink", "parent"])
def test_incomplete_or_wrong_session_blocks(tmp_path, fault):
    directory = session(tmp_path)
    if fault == "truncated":
        path = directory / "prospect.wav"
        path.write_bytes(path.read_bytes()[:-2])
    elif fault == "empty":
        (directory / "metadata.json").write_text("{}")
    elif fault == "active":
        (directory / ".recording").touch()
    elif fault == "wrong_session":
        rewrite(directory, lambda data: data.update(session_id=directory.name + "-other"))
    elif fault == "symlink":
        alias = tmp_path / "alias"
        alias.symlink_to(directory, target_is_directory=True)
        directory = alias
    else:
        directory = directory / ".." / directory.name
    assert check(directory)[0] == 2


@pytest.mark.parametrize("minutes", ["nan", "inf", "-1", "0"])
def test_invalid_minimum_blocks(tmp_path, minutes):
    assert check(session(tmp_path), minutes=minutes)[0] == 2


@pytest.mark.parametrize("level,code", [(0, 0), (0.0001, 0), (0.2, 1)])
def test_initial_zero_run_uses_digital_signal_floor(tmp_path, level, code):
    directory = session(tmp_path, zeros=[(0, RATE * 2)], mic_level=level)
    assert check(directory)[0] == code
    assert check(directory, AUDIO_TAP_SIGNAL_LOST_WARN_SECONDS="3")[1]["zero_runs"] == []


def test_silent_mic_stays_quiet_with_low_signal_floor(tmp_path):
    directory = session(tmp_path, zeros=[(0, RATE * 2)], mic_level=0)
    assert check(directory, AUDIO_TAP_SIGNAL_FLOOR_RMS="1e-10")[0] == 0


@pytest.mark.parametrize("field,value", [
    ("duration_ms", 1000), ("duration_ms", True), ("duration_ms", float("nan")),
    ("duration_ms_per_stream", {"prospect": 1000, "self": 2000}),
    ("duration_ms_per_stream", {"prospect": 2000}), ("duration_ms_per_stream", {"prospect": 2000, "self": None}),
    ("failed_streams", None), ("failed_streams", "unknown"), ("failed_streams", {"prospect": "not started"}),
    ("sample_rate", 8000), ("channels", True), ("ended_at", "2000-01-01T00:00:00+00:00"),
    ("tap_events", [{"event": "lost", "t": 1}, {"event": "reattached", "t": 0}]),
])
def test_inconsistent_evidence_blocks(tmp_path, field, value):
    directory = session(tmp_path)
    rewrite(directory, lambda data: data.update({field: value}))
    assert check(directory)[0] == 2


@pytest.mark.parametrize("rate,channels,width,frames", [(8000, 1, 2, 32000), (16000, 2, 2, 32000),
                                                       (16000, 1, 1, 32000), (16000, 1, 2, 0),
                                                       (16000, 1, 2, 16000)])
def test_invalid_or_shorter_track_blocks(tmp_path, rate, channels, width, frames):
    directory = session(tmp_path)
    with wave.open(str(directory / "prospect.wav"), "wb") as wav:
        wav.setparams((channels, width, rate, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(frames * channels * width))
    rewrite(directory, lambda data: data["duration_ms_per_stream"].update(prospect=round(frames * 1000 / rate)))
    assert check(directory)[0] == 2
