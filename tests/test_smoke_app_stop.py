"""`stop_app` of scripts/smoke_app.sh, run as written against a real child process.

No port and no `ps`, so it also runs where the end-to-end cases in test_smoke_app.py cannot.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "smoke_app.sh"


@pytest.mark.skipif(sys.platform != "darwin", reason="smoke_app.sh targets macOS")
@pytest.mark.parametrize(("trap", "returned"), [("", 0), ("trap '' TERM; ", 1)])
def test_stop_app_reports_an_app_that_ignores_sigterm(trap: str, returned: int, tmp_path: Path) -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    functions = "".join(
        re.findall(r"^(?:descendants_of|stop_app)\(\) \{\n.*?^\}\n", text, re.MULTILINE | re.DOTALL)
    )
    harness = (
        "set -euo pipefail\n"
        + functions
        + f'bash -c "{trap}echo ready; exec sleep 30" >"$1" &\nPID=$!\n'
        + 'until [[ -s "$1" ]]; do sleep 0.05; done\n'
        + "status=0\nstop_app || status=$?\n"
        + 'echo "returned=$status alive=$(kill -0 %1 2>/dev/null && echo yes || echo no)"\n'
    )
    result = subprocess.run(
        ["bash", "-c", harness, "bash", str(tmp_path / "ready.flag")],
        capture_output=True, text=True, timeout=60, check=False,
        env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "SMOKE_STOP_TIMEOUT": "2"},
    )
    assert result.stdout.strip() == f"returned={returned} alive=no", result.stderr
    assert ("SIGKILL" in result.stderr) is bool(returned)
