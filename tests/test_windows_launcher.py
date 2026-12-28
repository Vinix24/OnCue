"""Windows starter contracts, exercised without downloads or a running server."""

import ctypes
import importlib.machinery
import importlib.util
import json
import os
import socket
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotenv import dotenv_values

from oncue.core import config, env_writer, model_download, paths

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def payload(tmp_path, monkeypatch):
    root, data = tmp_path / "install #1", tmp_path / "user data"
    (root / "whisper/bin").mkdir(parents=True)
    data.mkdir()
    for name in ("whisper-cli.exe", "whisper-server.exe"):
        (root / "whisper/bin" / name).touch()
    (root / "oncue-package.json").write_text('{"schema_version":1,"app_version":"1.0.0"}')
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "executable", str(root / "pythonw.exe"))
    monkeypatch.setattr(paths, "_find_repo_root", lambda: None)
    monkeypatch.setattr(paths, "_installed_package_data_dir", lambda: data)
    monkeypatch.setattr(paths, "_installed_package_resources_dir", lambda: ROOT)
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.chdir(tmp_path)
    return root, data


@pytest.mark.parametrize("mode", ["manifest", "frozen", "dev"])
@pytest.mark.parametrize("argument", ["", ".env"])
def test_env_paths_by_install_mode(payload, monkeypatch, argument, mode):
    root, data = payload
    if mode == "frozen":
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(paths, "resolve_app_support", lambda: data)
        monkeypatch.setattr(paths, "_bundle_resources_dir", lambda: ROOT)
    elif mode == "dev":
        monkeypatch.setattr(sys, "executable", str(root.parent / "python"))
    monkeypatch.delenv("STARTER_TEST", raising=False)
    (data / ".env").write_text("STARTER_TEST=user-data\n")
    Path(".env").write_text("STARTER_TEST=wrong-cwd\n")
    assert config.load_env(argument)
    assert os.environ["STARTER_TEST"] == ("wrong-cwd" if mode == "dev" else "user-data")
    target = Path(".env") if mode == "dev" else data / ".env"
    assert env_writer.set_env_var("STARTER_TEST", "written") == target
    assert dotenv_values(target)["STARTER_TEST"] == "written"
    assert env_writer._default_example_path() == (Path(".env.example") if mode == "dev" else ROOT / ".env.example")


@pytest.fixture
def launcher(payload, monkeypatch):
    source = ROOT / "scripts/windows/oncue_launcher.pyw"
    assert source.is_file(), "Windows starter is missing"
    loader = importlib.machinery.SourceFileLoader("windows_launcher", str(source))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    monkeypatch.setattr(module, "model_spec", lambda: model_download._WINDOWS_MODEL)
    monkeypatch.setattr(module, "cpu_threads", lambda: 5)
    return module


def test_seed_once_exact_defaults(launcher, payload):
    root, data = payload
    launcher.prepare_env()
    values = dotenv_values(data / ".env")
    expected = {
        "WHISPER_BACKEND": "whisper.cpp", "WHISPER_MODEL": "large-v3-turbo-q8_0",
        "WHISPER_CPP_BINARY": str(root / "whisper/bin/whisper-cli.exe"),
        "WHISPER_CPP_SERVER_BINARY": str(root / "whisper/bin/whisper-server.exe"),
        "WHISPER_CPP_MODEL_PATH": str(data / "models/ggml-large-v3-turbo-q8_0.bin"),
        "WHISPER_MODEL_SOURCE": "installer", "LLM_PROVIDER": "none",
        "AUDIO_CAPTURE_METHOD": "", "WHISPER_CPP_THREADS": "5",
    }
    assert values == {**dotenv_values(ROOT / ".env.example"), **expected}
    before = (data / ".env").read_bytes()
    launcher.prepare_env()
    assert (data / ".env").read_bytes() == before
    metadata = json.loads((data / "windows-launcher.json").read_text())
    assert metadata["install_root"] == str(root)
    assert metadata["binaries"] == {k: v for k, v in expected.items() if k.endswith("BINARY")}


@pytest.mark.parametrize("custom", [False, True])
def test_move_repairs_only_managed_binaries(launcher, payload, monkeypatch, custom):
    root, data = payload
    launcher.prepare_env()
    env_writer.set_env_vars({"WHISPER_MODEL": "small", "LLM_PROVIDER": "ollama"})
    if custom:
        env_writer.set_env_var("WHISPER_CPP_BINARY", str(data / "custom.exe"))
    before = dotenv_values(data / ".env")
    for name in ("install #2", "install #3"):
        moved = root.with_name(name)
        root.rename(moved)
        monkeypatch.setattr(sys, "executable", str(moved / "pythonw.exe"))
        launcher.prepare_env()
        expected = {**before, "WHISPER_CPP_SERVER_BINARY": str(moved / "whisper/bin/whisper-server.exe")}
        if not custom:
            expected["WHISPER_CPP_BINARY"] = str(moved / "whisper/bin/whisper-cli.exe")
        assert dotenv_values(data / ".env") == expected
        root = moved


@pytest.mark.parametrize("content", [None, b"{", b"\xff", b"null", b"[]", b"{}",
    b'{"schema_version":true}', b'{"schema_version":2}',
    b'{"schema_version":1,"install_root":null,"binaries":{}}'])
def test_unowned_or_invalid_metadata_preserves_existing_env(launcher, payload, caplog, content):
    _, data = payload
    original = b"# custom\r\nWHISPER_CPP_BINARY=stale.exe\r\nLLM_PROVIDER=ollama\r\n"
    (data / ".env").write_bytes(original)
    if content is not None:
        (data / "windows-launcher.json").write_bytes(content)
    launcher.prepare_env()
    assert (data / ".env").read_bytes() == original
    assert "stale.exe" in caplog.text


def test_unreadable_metadata_is_logged_and_preserved(launcher, payload, caplog):
    _, data = payload
    (data / ".env").write_text("WHISPER_CPP_BINARY=stale.exe\n")
    (data / "windows-launcher.json").mkdir()
    launcher.prepare_env()
    assert (data / ".env").read_text() == "WHISPER_CPP_BINARY=stale.exe\n"
    assert "stale.exe" in caplog.text


@pytest.mark.parametrize("field", ["schema_version", "install_root", "binaries", "binary"])
@pytest.mark.parametrize("bad", [None, "unknown", [], {}])
def test_invalid_ownership_fields_never_repair(launcher, payload, monkeypatch, caplog, field, bad):
    root, data = payload
    launcher.prepare_env()
    meta = data / "windows-launcher.json"
    record = json.loads(meta.read_text())
    if field == "binary":
        record["binaries"]["WHISPER_CPP_BINARY"] = bad
    else:
        record[field] = bad
    meta.write_text(json.dumps(record))
    original = (data / ".env").read_bytes()
    moved = root.with_name("moved")
    root.rename(moved)
    monkeypatch.setattr(sys, "executable", str(moved / "pythonw.exe"))
    launcher.prepare_env()
    assert (data / ".env").read_bytes() == original
    assert "stale binaries" in caplog.text


@pytest.mark.parametrize("broken", ["template", "binary", "env"])
def test_broken_inputs_fail_visibly(launcher, payload, monkeypatch, broken):
    root, data = payload
    if broken == "template":
        monkeypatch.setattr(launcher, "resolve_app_resource", lambda _: data / "missing")
    elif broken == "binary":
        (root / "whisper/bin/whisper-cli.exe").rename(root / "missing.exe")
    else:
        (data / ".env").mkdir()
    with pytest.raises((OSError, ValueError)):
        launcher.prepare_env()
    assert not (data / "windows-launcher.json").exists()


def test_metadata_write_failure_is_visible(launcher, payload, monkeypatch):
    _, data = payload
    replace = os.replace

    def deny_metadata(source, target):
        if target == data / "windows-launcher.json":
            raise PermissionError("metadata denied")
        replace(source, target)

    monkeypatch.setattr(os, "replace", deny_metadata)
    with pytest.raises(PermissionError, match="metadata denied"):
        launcher.prepare_env()
    assert (data / ".env").is_file()
    assert not (data / "windows-launcher.json").exists()


@pytest.mark.parametrize("physical,logical,expected", [(1, 2, 2), (6, 12, 5), (32, 64, 8),
    ("bad", 12, 5), (0, 8, 3), (None, None, 2), ("absent", 8, 3), ("exit", 8, 3)])
def test_cpu_thread_rule(payload, monkeypatch, caplog, physical, logical, expected):
    loader = importlib.machinery.SourceFileLoader("cpu_launcher", str(ROOT / "scripts/windows/oncue_launcher.pyw"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)

    def query(*args, **kwargs):
        if physical is None:
            raise subprocess.TimeoutExpired("powershell", 10)
        if physical == "absent":
            raise FileNotFoundError("powershell.exe")
        if physical == "exit":
            raise subprocess.CalledProcessError(1, "powershell")
        return subprocess.CompletedProcess(args, 0, stdout=str(physical))

    monkeypatch.setattr(subprocess, "run", query)
    monkeypatch.setattr(os, "cpu_count", lambda: logical)
    assert module.cpu_threads() == expected
    if physical in (None, "bad", 0, "absent", "exit"):
        assert "CPU" in caplog.text


@pytest.mark.parametrize("failure", ["none", "refused", "port", "setup", "lock"])
def test_main_order_downloader_browser_and_failures(launcher, payload, monkeypatch, failure):
    _, data = payload
    events, messages = [], []
    downloader = model_download.ModelDownloader(target=data / "model.bin")
    monkeypatch.setattr(downloader, "ensure", lambda: events.append("ensure"))
    monkeypatch.setattr(launcher, "ModelDownloader", lambda: downloader)
    monkeypatch.setattr(launcher, "start_after_download", lambda d: events.append(d))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=SimpleNamespace(
        MessageBoxW=lambda *args: messages.append(args))), raising=False)

    def serve(argv, **kwargs):
        assert dotenv_values(data / ".env")["WHISPER_MODEL_SOURCE"] == "installer"
        assert kwargs == {"model_downloader": downloader, "open_browser": launcher.open_app_front_door}
        opened = []
        monkeypatch.setattr(launcher, "open_front_door", lambda p, *, opener: opened.append((p, opener)))
        kwargs["open_browser"](8760)
        assert opened == [(8760, launcher.open_app_window)]
        events.append("serve")
        print("stdout logged")
        print("stderr logged", file=sys.stderr)
        if failure == "refused":
            raise launcher.StartRefusedError("Already running")
        return 0

    monkeypatch.setattr(launcher, "serve", serve)
    if failure == "setup":
        monkeypatch.setattr(launcher, "prepare_env", lambda: (_ for _ in ()).throw(OSError("disk failed")))
    with socket.socket() as port, ExitStack() as stack:
        if failure == "lock":
            (data / "data").mkdir(exist_ok=True)
            launcher.try_lock_exclusive(stack.enter_context((data / "data/windows-launcher.lock").open("a+b")))
        port.bind(("127.0.0.1", 0))
        monkeypatch.setenv("WS_HUB_PORT", str(port.getsockname()[1]))
        if failure != "port":
            port.close()
        assert launcher.main() == (0 if failure == "none" else 1)
    assert events == (["ensure", downloader, "serve"] if failure in ("none", "refused") else [])
    assert bool(messages) == (failure in ("refused", "port", "lock"))
    log = (data / "data/logs/windows-launcher.log").read_text()
    if failure in ("none", "refused"):
        assert "stdout logged" in log and "stderr logged" in log
    if failure == "refused":
        assert messages[0][1] == "Already running"
    if failure == "setup":
        assert "disk failed" in log


def _is_server_module(name):
    return name == "oncue.__main__" or name.startswith(("oncue.server", "oncue.websocket"))


@pytest.fixture
def fresh_server_modules():
    """Forget the server modules for one test, then restore the originals and their package attributes."""
    saved = {n: m for n, m in sys.modules.items() if _is_server_module(n)}
    for name in saved:
        del sys.modules[name]
    yield
    for name in [n for n in sys.modules if _is_server_module(n)]:
        del sys.modules[name]
    sys.modules.update(saved)
    for name, module in saved.items():
        parent, _, child = name.rpartition(".")
        if parent in sys.modules:
            setattr(sys.modules[parent], child, module)


def _fresh_launcher(name):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / "scripts/windows/oncue_launcher.pyw"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def test_import_on_empty_user_data_does_not_build_hub(payload, fresh_server_modules):
    module = _fresh_launcher("fresh_launcher")
    assert list(payload[1].iterdir()) == []
    assert "oncue.__main__" not in sys.modules and "oncue.websocket.hub" not in sys.modules
    assert module.cpu_threads


def test_start_seeds_before_server_import(payload, monkeypatch, fresh_server_modules):
    events = []
    module = _fresh_launcher("ordered_launcher")
    real_seed = module.seed_app_support_defaults
    monkeypatch.setattr(module, "seed_app_support_defaults", lambda: (events.append("seed"), real_seed())[1])
    real_import = __import__

    def recording_import(name, *args, **kwargs):
        if name in ("oncue.__main__", "oncue.server.main") and "import" not in events:
            events.append("import")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", recording_import)
    # The port probe is real: use a free port so a running OnCue on 8760 cannot fail this test.
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        monkeypatch.setenv("WS_HUB_PORT", str(free.getsockname()[1]))
    monkeypatch.setattr(module, "prepare_env", lambda: None)
    monkeypatch.setattr(module, "ModelDownloader", lambda: SimpleNamespace(ensure=lambda: None))
    monkeypatch.setattr(module, "start_after_download", lambda d: None)
    monkeypatch.setattr(module, "serve", lambda *a, **k: 0, raising=False)
    box = SimpleNamespace(user32=SimpleNamespace(MessageBoxW=lambda *a: 0))
    monkeypatch.setattr(ctypes, "windll", box, raising=False)
    assert module.main() == 0
    assert events[:2] == ["seed", "import"]
    assert (payload[1] / "config/presets/sales.yaml").is_file()
    assert not (payload[1] / "config/i18n/en.yaml").exists()


URL = "http://127.0.0.1:8760/"


def _find(launcher, registry, present, environ=None):
    return launcher.find_edge(
        read_registry=lambda hive, key: registry.get(hive),
        exists=lambda path: path in present,
        environ={"ProgramFiles(x86)": "ProgramFilesX86", "ProgramFiles": "ProgramFiles"}
        if environ is None else environ,
    )


def test_edge_found_through_registry_starts_app_window(launcher):
    started, fallback = [], []
    launcher.open_app_window(URL, find=lambda: _find(launcher, {"HKEY_LOCAL_MACHINE": "C:/edge/msedge.exe"},
                                                     {"C:/edge/msedge.exe"}),
                             start=started.append, fallback=fallback.append)
    assert started == [["C:/edge/msedge.exe", f"--app={URL}"]]
    assert fallback == []


def test_registry_order_and_existence_check(launcher):
    both = {"HKEY_LOCAL_MACHINE": "lm.exe", "HKEY_CURRENT_USER": "cu.exe"}
    assert _find(launcher, both, {"lm.exe", "cu.exe"}) == "lm.exe"
    assert _find(launcher, both, {"cu.exe"}) == "cu.exe"
    assert _find(launcher, {"HKEY_LOCAL_MACHINE": '"quoted.exe"'}, {"quoted.exe"}) == "quoted.exe"
    assert _find(launcher, both, set()) is None  # A registered path whose file is gone does not count.


def test_install_folder_used_when_registry_missing(launcher):
    x86 = os.path.join("ProgramFilesX86", "Microsoft", "Edge", "Application", "msedge.exe")
    plain = os.path.join("ProgramFiles", "Microsoft", "Edge", "Application", "msedge.exe")
    assert _find(launcher, {}, {x86, plain}) == x86
    assert _find(launcher, {}, {plain}) == plain
    assert _find(launcher, {"HKEY_LOCAL_MACHINE": "gone.exe"}, {plain}) == plain


@pytest.mark.parametrize("environ", [{}, {"ProgramFiles": ""}])
def test_nothing_found_is_none(launcher, environ):
    assert _find(launcher, {}, set(), environ) is None


def test_registry_reader_oserror_is_not_fatal(launcher):
    def broken(hive, key):
        raise OSError("denied")

    assert launcher.find_edge(read_registry=broken, exists=lambda p: False, environ={}) is None


def test_no_edge_falls_back_to_default_browser(launcher, caplog):
    started, fallback = [], []
    with caplog.at_level("INFO"):
        launcher.open_app_window(URL, find=lambda: None, start=started.append, fallback=fallback.append)
    assert started == [] and fallback == [URL]
    assert "default browser" in caplog.text


def test_start_oserror_falls_back_and_is_logged(launcher, caplog):
    fallback = []

    def start(argv):
        raise OSError("blocked")

    launcher.open_app_window(URL, find=lambda: "edge.exe", start=start, fallback=fallback.append)
    assert fallback == [URL]
    assert "blocked" in caplog.text


def test_fallback_failure_stays_visible(launcher):
    def fail(url):
        raise RuntimeError("no browser")

    with pytest.raises(RuntimeError, match="no browser"):
        launcher.open_app_window(URL, find=lambda: None, fallback=fail)


def test_start_detached_uses_argument_list(launcher, monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: calls.append((argv, kw)))
    launcher._start_detached(["edge.exe", f"--app={URL}"])
    argv, kw = calls[0]
    assert argv == ["edge.exe", f"--app={URL}"]
    assert kw["stdin"] == kw["stdout"] == kw["stderr"] == subprocess.DEVNULL
    assert "shell" not in kw


def test_front_door_opens_app_window_and_honours_no_browser(launcher, monkeypatch):
    opened = []
    monkeypatch.setattr(launcher, "open_app_window", lambda url: opened.append(url))
    from oncue.__main__ import open_front_door

    monkeypatch.setenv("ONCUE_NO_BROWSER", "1")
    assert open_front_door(8760, opener=launcher.open_app_window, wait_ready=lambda p: True) is None
    assert opened == []
    monkeypatch.delenv("ONCUE_NO_BROWSER")
    assert open_front_door(8760, opener=launcher.open_app_window, wait_ready=lambda p: True) == URL
    assert opened == [URL]
