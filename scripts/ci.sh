#!/bin/bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
    PYTHON_BIN="${PYTHON_BIN:-$ROOT_DIR/.venv/bin/python}"
else
    # Worktree: no own .venv — fall back to the main checkout's venv.
    MAIN_DIR="$(dirname "$(git -C "$ROOT_DIR" rev-parse --path-format=absolute --git-common-dir)")"
    if [[ -x "$MAIN_DIR/.venv/bin/python" ]]; then
        PYTHON_BIN="${PYTHON_BIN:-$MAIN_DIR/.venv/bin/python}"
    else
        PYTHON_BIN="${PYTHON_BIN:-python}"
    fi
fi

# Always test the source of THIS checkout, not the editable install of the
# main checkout (relevant when PYTHON_BIN comes from another checkout).
export PYTHONPATH="$ROOT_DIR/src${PYTHONPATH:+:$PYTHONPATH}"

echo "=== OnCue — CI Gate ==="

# Gate 1: Lint
echo "--- [1/6] Ruff lint ---"
"$PYTHON_BIN" -m ruff check src/ tests/ $(git ls-files 'scripts/*.py' 'scripts/**/*.py')

# Gate 2: Tests
echo "--- [2/6] Pytest ---"
# Full runs are serialized on one machine: the runner, the pre-push hook and
# builders all share this lock, so two runs never share the machine at once.
"$PYTHON_BIN" scripts/with_full_test_lock.py -- "$PYTHON_BIN" -m pytest tests/ -q -n "${PYTEST_WORKERS:-2}" --dist loadgroup
swift test --package-path native/oncue-bar
swift build --package-path native/oncue-bar --product OnCueBar

# Gate 3: License-worker TS suite (vitest + tsc)
echo "--- [3/6] License-worker TS suite (vitest + tsc) ---"
if command -v npm &>/dev/null; then
    (
        # Pin the Node major from .nvmrc: better-sqlite3 11.x has no prebuilds for
        # Node 26, so node-gyp compiles from source and fails. engine-strict makes
        # that mismatch visible.
        NODE_MAJOR="$(sed -E 's/^v?([0-9]+).*/\1/' "$ROOT_DIR/.nvmrc")"
        ACTIVE_MAJOR="$(node -v | sed -E 's/^v([0-9]+).*/\1/')"
        if [[ "$ACTIVE_MAJOR" != "$NODE_MAJOR" ]]; then
            PINNED_NODE="$(find "$HOME/.nvm/versions/node" -maxdepth 1 -type d -name "v${NODE_MAJOR}.*" 2>/dev/null | sort -V | tail -n1 || true)"
            if [[ -z "$PINNED_NODE" || ! -x "$PINNED_NODE/bin/node" ]]; then
                echo "[FAIL] .nvmrc pins Node $NODE_MAJOR but no matching runtime under \$HOME/.nvm/versions/node. Run: nvm install $NODE_MAJOR" >&2
                exit 1
            fi
            export PATH="$PINNED_NODE/bin:$PATH"
            echo "gate3: active node v$ACTIVE_MAJOR != pinned major $NODE_MAJOR, using $PINNED_NODE/bin/node"
        else
            echo "gate3: active node v$ACTIVE_MAJOR matches .nvmrc major, using as-is"
        fi
        echo "gate3: node $(node -v) / npm $(npm -v)"
        cd "$ROOT_DIR/server/license-worker"
        npm ci
        npm test
        npx tsc --noEmit
    )
else
    echo "[WARN] npm not found — skipping license-worker TS suite"
fi

# Gate 4: Lockfile consistency (uv.lock must match pyproject.toml)
echo "--- [4/6] Lockfile consistency ---"
if command -v uv &>/dev/null; then
    uv lock --locked
    echo "uv.lock is consistent with pyproject.toml"
    # constraints.txt (what CI and the installers install against) must follow uv.lock.
    "$PYTHON_BIN" scripts/constraints.py --check
else
    echo "[WARN] uv not found — skipping lockfile consistency check"
fi

# Gate 4: Dependency vulnerability audit
echo "--- [5/6] Dependency audit ---"
# PYSEC-2026-3447 (setuptools): macOS-sdist MANIFEST.in Unicode bug, fixed in
# setuptools>=83.0.0; the lock pins >=84.1.0. Keep the ignore identical to
# security-audit.yml and export_public.sh.
# CVE-2025-3000: accept + monitor (transitive via silero-vad; no patch available).
# CVE-2026-145808 (transformers): only in the `transformers serve` HTTP handlers, not run here;
# remove with the upgrade to transformers>=5.25.0 (planned before 1.1.0).
# CVE-2026-137940 (pillow): only in ImageMath divide/modulo, not used here; remove when a fix ships.
# Review both CVE-2026 exceptions by 2027-01-22 at the latest.
"$PYTHON_BIN" -m pip_audit --skip-editable --ignore-vuln CVE-2025-3000 --ignore-vuln PYSEC-2026-3447 --ignore-vuln CVE-2026-145808 --ignore-vuln CVE-2026-137940

# Gate 5: SBOM generation
# cyclonedx-py CLI not installed. Install via: pip install cyclonedx-bom
# Then run: cyclonedx-py environment --of JSON -o sbom.json
echo "--- [6/6] SBOM ---"
if command -v cyclonedx-py &>/dev/null; then
    cyclonedx-py environment --of JSON -o sbom.json
    echo "SBOM written to sbom.json"
else
    echo "[SKIP] cyclonedx-py not installed — SBOM generation skipped"
fi

# Gate 6: PRO_UPGRADE_URL single source of truth
echo "--- [+] PRO_UPGRADE_URL single-source-of-truth ---"
# The dashboard-facing value lives in dashboard/js/constants.js. Python cannot
# load that JS at runtime, so src/oncue/auth/license_format.py is the
# single named Python mirror, and tests/auth/test_email_capture_no_key.py pins
# both to the same URL. No other file in the product surface (dashboard, src,
# config) may carry the literal. The license worker under server/ has its own
# links; that is a different component and deliberately out of scope; docs and
# daily-log are prose, not code.
PRO_URL_LITERAL="oncueassistant.com"
PRO_URL_DASHBOARD_FILE="dashboard/js/constants.js"
PRO_URL_PYTHON_MIRROR="src/oncue/auth/license_format.py"
PRO_URL_PIN_TEST="tests/auth/test_email_capture_no_key.py"
PRO_URL_SEARCH_PATHS=(dashboard src config)
pro_url_hits=$(git grep -n --fixed-strings "$PRO_URL_LITERAL" -- "${PRO_URL_SEARCH_PATHS[@]}" \
    ":(exclude)$PRO_URL_DASHBOARD_FILE" \
    ":(exclude)$PRO_URL_PYTHON_MIRROR" 2>/dev/null || true)
if [[ -n "$pro_url_hits" ]]; then
    echo "[FAIL] '$PRO_URL_LITERAL' literal found outside $PRO_URL_DASHBOARD_FILE and $PRO_URL_PYTHON_MIRROR:"
    echo "$pro_url_hits"
    exit 1
fi
for pro_url_file in "$PRO_URL_DASHBOARD_FILE" "$PRO_URL_PYTHON_MIRROR" "$PRO_URL_PIN_TEST"; do
    if ! git grep -q --fixed-strings "$PRO_URL_LITERAL" -- "$pro_url_file"; then
        echo "[FAIL] $pro_url_file does not declare '$PRO_URL_LITERAL'"
        exit 1
    fi
done
echo "PRO_UPGRADE_URL single source of truth OK ($PRO_URL_DASHBOARD_FILE + $PRO_URL_PYTHON_MIRROR mirror, pinned by $PRO_URL_PIN_TEST)"

# Gate 7: Import sanity
echo "--- [+] Import sanity ---"
"$PYTHON_BIN" - <<'PY'
import importlib

modules = [
    "oncue.core.config",
    "oncue.audio.capture",
    "oncue.websocket.hub",
    "oncue.modules.talk_time",
]

for module in modules:
    importlib.import_module(module)

print("Import checks passed")
PY

# Gate 8: Release-build auth hardening
# Simulates a release artifact and proves the dev/test key is absent, an
# untrusted-pubkey key is rejected even with SCP_DEV_BUILD=1, and a
# production-signed key still verifies. Injects a TEST prod pubkey via env, so
# it does not depend on the real _PROD_PUBKEY_HEX being embedded. set -e fails
# the gate on any non-zero exit.
echo "--- [+] Auth hardening (release-build key trust) ---"
"$PYTHON_BIN" scripts/ci_auth_hardening_check.py

# Gate 9: Credential scope for worker processes
# Fails when a credential-shaped variable carries a literal value in a committed
# environment source (.claude/settings*.json env block, .env.example) — those are
# injected into every session started here and inherit into every worker.
# Undeclared credential-shaped variables in the ambient environment are reported but
# do not fail: they come from the operator's shell/launchd/tmux, not from this repo.
# Run with --strict to make that half fatal when verifying an operator remediation.
echo "--- [+] Credential scope (worker process environment) ---"
"$PYTHON_BIN" scripts/check_env_credential_scope.py

echo "=== CI gate passed ==="
