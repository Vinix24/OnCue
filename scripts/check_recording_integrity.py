#!/usr/bin/env python3
"""Check a finished notetaker recording. Exit 0: PASS, 1: FAIL, 2: UNMEASURABLE."""

from __future__ import annotations

import argparse
import json
import math
import wave
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path

import numpy as np

from oncue.audio.replay import ReplayAudioStream
from oncue.audio.tap_health import DEFAULT_REATTACH_MAX_ATTEMPTS, TapHealthTracker
from oncue.core.config import load_env
from oncue.core.recording_library import (
    METADATA_NAME,
    NOTETAKER_AUDIO_LABELS,
    RECORDING_MARKER,
    read_metadata,
    resolve_session_dir,
)

RATE, CHUNK = 16000, 1024
EVENTS = {"lost", "reattached", "gave_up", "no_system_audio", "system_audio_present"} | {
    f"reattach_attempt_{i}" for i in range(1, DEFAULT_REATTACH_MAX_ATTEMPTS + 1)
}


def number(value, name, *, positive=False):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0 or (positive and value == 0):
        raise ValueError(f"Invalid {name}: expected a finite {'positive' if positive else 'nonnegative'} number")
    return value


def regular_file(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing or nonregular evidence: {path.name}")
    return path


def metadata_for(directory):
    regular_file(directory / METADATA_NAME)
    data = read_metadata(directory)
    if not data:
        raise ValueError("Missing, unreadable or malformed metadata.json")
    if data.get("session_id") != directory.name:
        raise ValueError("metadata session_id does not match the selected directory")
    start, end = (datetime.fromisoformat(data[key]) for key in ("started_at", "ended_at"))
    if end < start:
        raise ValueError("metadata ended_at precedes started_at")
    if type(data["sample_rate"]) is not int or data["sample_rate"] != RATE:
        raise ValueError("metadata sample_rate must be 16000")
    if type(data["channels"]) is not int or data["channels"] != 1:
        raise ValueError("metadata channels must be 1")
    if sorted(data["stream_labels"]) != sorted(NOTETAKER_AUDIO_LABELS):
        raise ValueError("metadata must describe both prospect and self tracks")
    # AudioRecorder omits these optional fields when there are no failures/events.
    if data.get("failed_streams", {}) != {}:
        raise ValueError("metadata contains failed or invalid streams")
    number(data["duration_ms"], "duration_ms", positive=True)
    for label in NOTETAKER_AUDIO_LABELS:
        number(data["duration_ms_per_stream"][label], f"{label} duration", positive=True)
    events = data.get("tap_events", [])
    if not isinstance(events, list):
        raise ValueError("tap_events must be a list when present")
    previous = 0
    for event in events:
        if not isinstance(event, dict) or not isinstance(event.get("event"), str) or event["event"] not in EVENTS:
            raise ValueError("Unknown or malformed tap event")
        offset = number(event["t"], "tap event offset")
        # The recorder rounds offsets to tenths of a second.
        if offset < previous or offset > data["duration_ms"] / 1000 + 0.05:
            raise ValueError("Tap event offset outside the recording or out of order")
        previous = offset
    return data, events


def scan(directory, data, report):
    tracker = TapHealthTracker()
    threshold = number(tracker.signal_lost_seconds, "loss threshold", positive=True)
    floor = number(tracker.signal_floor_rms, "signal floor", positive=True)
    report.update(loss_threshold_s=threshold, mic_signal_floor_rms=floor)
    counts = {}
    for label in NOTETAKER_AUDIO_LABELS:
        path = regular_file(directory / f"{label}.wav")
        with wave.open(str(path), "rb") as wav:
            if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth(), wav.getcomptype()) != (RATE, 1, 2, "NONE"):
                raise ValueError(f"{label}: expected 16 kHz mono PCM16 WAV")
            counts[label] = wav.getnframes()
        report["tracks_s"][label] = counts[label] / RATE
        if counts[label] == 0 or round(counts[label] * 1000 / RATE) != data["duration_ms_per_stream"][label]:
            raise ValueError(f"{label}: empty track or duration disagrees with metadata")
    report["duration_s"] = max(report["tracks_s"].values())
    if round(max(counts.values()) * 1000 / RATE) != data["duration_ms"]:
        raise ValueError("Total duration disagrees with metadata")
    if len(set(counts.values())) != 1:
        raise ValueError("Track lengths differ; missing audio cannot be classified as silence")
    zero_start, mic_signal = None, False

    def finish(end):
        nonlocal zero_start, mic_signal
        if zero_start is not None and end - zero_start >= threshold * RATE:
            report["zero_runs"].append({
                "start_s": zero_start / RATE, "duration_s": (end - zero_start) / RATE, "mic_signal": mic_signal,
            })
        zero_start, mic_signal = None, False

    with ExitStack() as stack:
        streams = [ReplayAudioStream(directory / f"{label}.wav", chunk_size_frames=CHUNK)
                   for label in NOTETAKER_AUDIO_LABELS]
        for stream in streams:
            stack.callback(stream.stop)
            stream.start()
        for offset in range(0, counts["prospect"], CHUNK):
            system, mic = (stream.read() for stream in streams)
            expected = min(CHUNK, counts["prospect"] - offset)
            if system is None or mic is None or len(system) != expected or len(mic) != expected:
                raise ValueError(f"Truncated audio at {offset / RATE:.6f}s")
            # Split at sample transitions so neither chunk boundaries nor EOF shorten a run.
            edges = [0, *(np.flatnonzero(np.diff(system == 0)) + 1), len(system)]
            for left, right in zip(edges, edges[1:]):
                tracker.observe(system[left:right])
                if tracker.snapshot().zero_run_chunks > 0:
                    if zero_start is None:
                        zero_start = offset + int(left)
                        mic_tracker = TapHealthTracker(signal_floor_rms=floor)
                    # observe returns True on the first above-floor frame in this run.
                    mic_signal |= mic_tracker.observe(mic[left:right])
                else:
                    finish(offset + int(left))
        finish(counts["prospect"])


def check_recording(session_dir, min_minutes=40):
    """Return a report and CLI status; invalid evidence always yields status 2."""
    report = {"verdict": "UNMEASURABLE", "reasons": [], "tracks_s": {}, "duration_s": None,
              "zero_runs": [], "tap_events": []}
    try:
        minimum = number(min_minutes, "min-minutes", positive=True) * 60
        requested = Path(session_dir).absolute()
        if ".." in requested.parts:
            raise ValueError("Parent traversal is not a session directory")
        directory = resolve_session_dir(requested.name, requested.parent)
        if directory is None:
            raise ValueError("Missing, invalid or symlinked session directory")
        if (directory / RECORDING_MARKER).exists() or (directory / RECORDING_MARKER).is_symlink():
            raise ValueError("Recording is unfinished (.recording marker present)")
        data, report["tap_events"] = metadata_for(directory)
        scan(directory, data, report)
        if report["duration_s"] < minimum:
            report["reasons"].append(f"Recording shorter than {min_minutes:g} minutes")
        for run in report["zero_runs"]:
            if run["mic_signal"]:
                report["reasons"].append(f"Tap dropout at {run['start_s']:.6f}s for {run['duration_s']:.6f}s")
        if any(event["event"] == "gave_up" for event in report["tap_events"]):
            report["reasons"].append("Tap gave_up event recorded")
    except (OSError, ValueError, TypeError, KeyError, EOFError, wave.Error) as exc:
        report["reasons"].append(f"{type(exc).__name__}: {exc}")
        return report, 2
    report["verdict"] = "FAIL" if report["reasons"] else "PASS"
    return report, 1 if report["verdict"] == "FAIL" else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session_dir", type=Path)
    parser.add_argument("--min-minutes", type=float, default=40)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    load_env()
    report, status = check_recording(args.session_dir, args.min_minutes)
    if args.json:
        print(json.dumps(report, allow_nan=False))
    else:
        print(report["verdict"])
        print(f"Duration (seconds): total={report['duration_s']}, tracks={report['tracks_s']}")
        if "loss_threshold_s" in report:
            print(f"Loss threshold: {report['loss_threshold_s']:g}s; "
                  f"mic signal RMS floor: {report['mic_signal_floor_rms']:g}")
        for run in report["zero_runs"]:
            print(f"Zero run at {run['start_s']:.6f}s, length {run['duration_s']:.6f}s, mic signal={run['mic_signal']}")
        for event in report["tap_events"]:
            print(f"Tap event at {event['t']:.3f}s: {event['event']}")
        for reason in report["reasons"]:
            print(f"Reason: {reason}")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
