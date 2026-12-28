"""Follow the live OS default while keeping one continuous microphone track."""

from types import SimpleNamespace

import pytest

import oncue.audio.capture as cap
from oncue.audio import wasapi
from oncue.audio.tap_health import TapAttachState
from tests.test_mic_resilience import _dev, _drain, _FakeSd, _is_silence, _start, _tick


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setattr(cap.sys, "platform", "darwin")
    monkeypatch.setattr(cap, "_active_stream_count", 0)
    monkeypatch.setattr(cap, "_live_input_names", lambda: None)


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_non_darwin_default_never_probes_or_swaps(monkeypatch, platform):
    monkeypatch.setattr(cap.sys, "platform", platform)
    probes = []

    def probe():
        probes.append(True)
        return "Headset"

    monkeypatch.setattr(cap, "_live_default_input_name", probe)
    sd, mic, clock = _start(monkeypatch)
    try:
        old = sd.live
        sd.devices.append(_dev(1, "Headset"))
        sd.default.device = (1, -1)
        for _ in range(40):
            _tick(sd, mic, clock, 1)
            mic._watchdog_step()
        assert probes == []
        assert len(sd.streams) == 1 and sd.reinits == 1
        assert sd.live is old and not old.closed
    finally:
        mic.stop()


@pytest.mark.parametrize("name", ["Built-in Mic", "Headset", None])
def test_darwin_default_probed_at_most_once_per_second(monkeypatch, name):
    probes = []
    sd, mic, clock = _start(monkeypatch)

    def probe():
        probes.append(clock.now)
        return name

    monkeypatch.setattr(cap, "_live_default_input_name", probe)
    try:
        sd.devices.append(_dev(1, "Headset"))
        for step in range(16):
            clock.now = step / 4
            sd.live.block()
            mic._watchdog_step()
            assert len(probes) == step // 4 + 1
        assert probes == [0.0, 1.0, 2.0, 3.0]
        assert len(sd.streams) == (2 if name == "Headset" else 1)
    finally:
        mic.stop()


@pytest.mark.parametrize("early_block", [False, True])
@pytest.mark.parametrize("device", [None, "", "  "])
def test_default_join_debounced_padded_and_logged_once(monkeypatch, caplog, device, early_block):
    sd, mic, clock = _start(monkeypatch, device=device)
    try:
        _tick(sd, mic, clock, 5)
        old = sd.live
        monkeypatch.setattr(cap, "_live_default_input_name", lambda: "Headset", raising=False)

        def refresh():
            sd.devices = [_dev(0, "Built-in Mic"), _dev(1, "Headset")]
            sd.default.device = (1, -1)

        def open_delay(stream):
            clock.now += 0.4
            if early_block:
                stream.block()

        monkeypatch.setattr(sd, "_initialize", refresh)
        sd.on_start = open_delay
        mic._watchdog_step()
        _tick(sd, mic, clock, 9)
        mic._watchdog_step()
        assert sd.live is old and sd.reinits == 1  # polling cannot refresh the stale list
        _tick(sd, mic, clock, 1)
        mic._watchdog_step()
        assert old.closed and sd.live.device == 1 and sd.reinits == 2
        assert mic.device_label == "Headset" and mic._started
        assert cap._active_portaudio_stream_count() == 1
        _tick(sd, mic, clock, 1)
        chunks = _drain(mic)
        assert len(chunks) == 20  # includes the sub-second reopen gap
        assert sum(_is_silence(c) for c in chunks) == 4 - int(early_block)
        assert chunks[-1].any()
        for _ in range(20):
            _tick(sd, mic, clock, 1)
            mic._watchdog_step()
        assert len(sd.streams) == 2
        switches = [r.getMessage() for r in caplog.records if "Mic device reopened:" in r.getMessage()]
        assert len(switches) == 1 and "Built-in Mic -> Headset" in switches[0]
    finally:
        mic.stop()
    assert cap._active_portaudio_stream_count() == 0


def test_first_block_after_swap_fills_short_device_startup_gap(monkeypatch):
    sd, mic, clock = _start(monkeypatch)
    try:
        sd.devices.append(_dev(1, "Headset"))
        monkeypatch.setattr(cap, "_live_default_input_name", lambda: "Headset")
        _tick(sd, mic, clock, 5)
        mic._watchdog_step()
        _tick(sd, mic, clock, 10)
        mic._watchdog_step()
        clock.now += 0.5  # start() returned before the device delivered its first block
        sd.live.block()
        chunks = _drain(mic)
        assert len(chunks) == 20 and sum(_is_silence(c) for c in chunks) == 4
        assert chunks[-1].any()
    finally:
        mic.stop()


def test_default_swap_preserves_host_api_with_duplicate_endpoint_names(monkeypatch):
    sd = _FakeSd([{**_dev(0, "Built-in Mic"), "hostapi": 2}])
    sd, mic, clock = _start(monkeypatch, sd)
    try:
        sd.devices.extend([_dev(1, "Headset"), {**_dev(2, "Headset"), "hostapi": 2}])
        monkeypatch.setattr(cap, "_live_default_input_name", lambda: "Headset")
        _tick(sd, mic, clock, 5)
        mic._watchdog_step()
        _tick(sd, mic, clock, 10)
        mic._watchdog_step()
        assert sd.live.device == 2 and mic.device_label == "Headset"
    finally:
        mic.stop()


def test_unreadable_opened_device_is_logged_without_stopping(monkeypatch, caplog):
    sd = _FakeSd([_dev(0, "Built-in Mic")])

    def query_failure(device):
        raise OSError("device identity unavailable")

    monkeypatch.setattr(sd, "query_devices", query_failure)
    _, mic, _ = _start(monkeypatch, sd)
    try:
        assert mic._started and mic.device_label == "default"
        assert "Could not identify the opened default microphone" in caplog.text
    finally:
        mic.stop()


@pytest.mark.parametrize("device", [0, "Built-in Mic"])
def test_explicit_microphone_does_not_probe_or_follow(monkeypatch, device):
    sd, mic, clock = _start(monkeypatch, device=device)

    def unexpected_probe():
        pytest.fail("An explicitly selected microphone must not probe the default")

    monkeypatch.setattr(cap, "_live_default_input_name", unexpected_probe)
    try:
        sd.devices.append(_dev(1, "Headset"))
        sd.default.device = (1, -1)
        for _ in range(30):
            _tick(sd, mic, clock, 1)
            mic._watchdog_step()
        assert len(sd.streams) == 1 and sd.reinits == 1
    finally:
        mic.stop()


def test_flapping_or_unknown_default_resets_debounce(monkeypatch):
    sd, mic, clock = _start(monkeypatch)
    try:
        for name in ["Headset", "Built-in Mic", "Headset", None, "Headset", "USB Mic"] * 3:
            monkeypatch.setattr(cap, "_live_default_input_name", lambda: name)
            _tick(sd, mic, clock, 10)
            mic._watchdog_step()
        assert len(sd.streams) == 1 and sd.reinits == 1
        sd.devices.append(_dev(1, "USB Mic"))
        _tick(sd, mic, clock, 10)
        mic._watchdog_step()
        assert sd.live.device == 1 and len(sd.streams) == 2
    finally:
        mic.stop()


def test_failed_default_swap_retries_without_stopping(monkeypatch):
    sd, mic, clock = _start(monkeypatch)
    try:
        sd.devices.append(_dev(1, "Headset"))
        sd.default.device = (1, -1)
        monkeypatch.setattr(cap, "_live_default_input_name", lambda: "Headset")
        _tick(sd, mic, clock, 5)
        mic._watchdog_step()
        _tick(sd, mic, clock, 10)
        sd.fail_opens = 1
        mic._watchdog_step()
        assert mic.tap_health().attach_state is TapAttachState.DETACHED
        assert mic._stream is None and mic._started
        assert cap._active_portaudio_stream_count() == 0
        clock.now += 1.0
        mic._watchdog_step()
        _tick(sd, mic, clock, 1)
        assert sd.live.device == 1 and mic._outage_since is None
        assert mic.tap_health().attach_state is TapAttachState.ATTACHED
        assert len(_drain(mic)) == 26
    finally:
        mic.stop()


@pytest.mark.parametrize("visible", [False, True])
def test_other_registered_stream_is_never_terminated(monkeypatch, visible):
    sd, mic, clock = _start(monkeypatch)
    cap._reinit_portaudio_and_register(sd)  # another capture backend holds a registration
    try:
        if visible:
            sd.devices.append(_dev(1, "Headset"))
        monkeypatch.setattr(cap, "_live_default_input_name", lambda: "Headset")
        _tick(sd, mic, clock, 5)
        mic._watchdog_step()
        _tick(sd, mic, clock, 10)
        mic._watchdog_step()
        assert sd.reinits == 1
        assert len(sd.streams) == (2 if visible else 1)
        assert cap._active_portaudio_stream_count() == 2
    finally:
        mic.stop()
        cap._unregister_stream()


@pytest.mark.parametrize("joined", [False, True])
@pytest.mark.parametrize("name", ["Headset", None, "", " ", 42, "read-error", "missing-device"])
def test_live_default_probe_balances_com_and_reports_failures(monkeypatch, caplog, joined, name):
    calls = []

    def default_microphone():
        if name == "read-error":
            raise OSError("default input unavailable")
        if name == "missing-device":
            return None
        return SimpleNamespace(name=name)

    monkeypatch.setattr(wasapi, "_com_initialize_mta", lambda: joined)
    monkeypatch.setattr(wasapi, "_com_uninitialize", lambda: calls.append("uninitialize"))
    monkeypatch.setattr(wasapi, "_import_soundcard", lambda: SimpleNamespace(default_microphone=default_microphone))
    assert cap._live_default_input_name() == ("Headset" if name == "Headset" else None)
    assert calls == (["uninitialize"] if joined else [])
    assert ("Could not read the OS default microphone" in caplog.text) == (name != "Headset")


def test_missing_live_default_in_portaudio_is_an_open_failure(monkeypatch, caplog):
    sd, mic, _ = _start(monkeypatch)
    try:
        assert mic._open_input(default_name="Missing") is None
        assert cap._active_portaudio_stream_count() == 1
        assert "OS default microphone is not available to PortAudio: Missing" in caplog.text
        assert len(sd.streams) == 1 and sd.live.started
    finally:
        mic.stop()
