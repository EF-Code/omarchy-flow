#!/usr/bin/env bash
# Omarchy Flow — Full Test Suite & Quality Gate Runner
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$(realpath "$0")")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

TEST_XDG_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/omarchy-flow-tests.XXXXXX")"
TEST_CONFIG_HOME="$TEST_XDG_ROOT/config"
TEST_RUNTIME_DIR="$TEST_XDG_ROOT/runtime"
TEST_STATE_HOME="$TEST_XDG_ROOT/state"
TEST_DATA_HOME="$TEST_XDG_ROOT/data"
mkdir -m 700 "$TEST_CONFIG_HOME" "$TEST_RUNTIME_DIR" "$TEST_STATE_HOME" "$TEST_DATA_HOME"
cleanup() {
  rm -rf -- "$TEST_XDG_ROOT"
}
trap cleanup EXIT
export XDG_CONFIG_HOME="$TEST_CONFIG_HOME"
export XDG_RUNTIME_DIR="$TEST_RUNTIME_DIR"
export XDG_STATE_HOME="$TEST_STATE_HOME"
export XDG_DATA_HOME="$TEST_DATA_HOME"

if [[ -n "${OMARCHY_FLOW_PYTHON:-}" && -x "$OMARCHY_FLOW_PYTHON" ]]; then
  PYTHON_BIN="$OMARCHY_FLOW_PYTHON"
elif [[ -n "${VIRTUAL_ENV:-}" && -x "$VIRTUAL_ENV/bin/python" ]]; then
  PYTHON_BIN="$VIRTUAL_ENV/bin/python"
elif [[ -x "$HOME/.venv/bin/python" ]]; then
  PYTHON_BIN="$HOME/.venv/bin/python"
elif [[ -x "$HOME/.local/share/venvs/default/bin/python" ]]; then
  PYTHON_BIN="$HOME/.local/share/venvs/default/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3)"
else
  echo "Error: Python 3 not found on system PATH." >&2
  exit 1
fi
export OMARCHY_FLOW_PYTHON="$PYTHON_BIN"

echo "=== 1. Validating Omarchy Plugin Manifest ==="
omarchy plugin validate .
echo "Manifest OK."

echo ""
echo "=== 2. Linting QML Components (qmllint) ==="
OMARCHY_SHELL_PATH="${OMARCHY_PATH:-/usr/share/omarchy}/shell"
qmllint -I "$OMARCHY_SHELL_PATH" BarWidget.qml SettingsView.qml FlowDropdown.qml FlowModelCatalog.qml FlowModelState.qml Pill.qml Service.qml
echo "QML Lint OK."

echo ""
echo "=== 3. Running Backend Unit Tests ==="
"$PYTHON_BIN" tests/test_backend.py
echo "Unit tests OK."

echo ""
echo "=== Model Catalog QML Runtime Checks ==="
mkdir -m 700 "$TEST_XDG_ROOT/qml" "$TEST_XDG_ROOT/qml/scripts"
cp FlowModelCatalog.qml "$TEST_XDG_ROOT/qml/FlowModelCatalog.qml"
cp FlowPaths.js "$TEST_XDG_ROOT/qml/FlowPaths.js"
cp scripts/flowctl scripts/gemini-dictate.py "$TEST_XDG_ROOT/qml/scripts/"
cp tests/test_models.qml "$TEST_XDG_ROOT/qml/shell.qml"
QML_MODEL_OUTPUT="$(QT_QPA_PLATFORM=offscreen timeout 20 quickshell -p "$TEST_XDG_ROOT/qml/shell.qml" 2>&1)" || {
  echo "$QML_MODEL_OUTPUT"
  exit 1
}
if [[ "$QML_MODEL_OUTPUT" != *FLOW_MODEL_TEST_PASS* || "$QML_MODEL_OUTPUT" == *FLOW_MODEL_TEST_FAIL* ]]; then
  echo "$QML_MODEL_OUTPUT"
  exit 1
fi
echo "Model catalog runtime OK."

echo ""
echo "=== Model Selection Failure and Synchronization Checks ==="
cp FlowModelState.qml "$TEST_XDG_ROOT/qml/"
cp scripts/flowctl "$TEST_XDG_ROOT/qml/scripts/real-flowctl"
export FLOW_TEST_REAL_FLOWCTL="$TEST_XDG_ROOT/qml/scripts/real-flowctl"
"$FLOW_TEST_REAL_FLOWCTL" model gemini-transcribe-1 >/dev/null
# Simulate an upgrade from a retired saved cloud choice.
printf "%s\n" gemini-3.5-transcribe > "$XDG_CONFIG_HOME/omarchy-flow/selected_model.txt"
chmod 600 "$XDG_CONFIG_HOME/omarchy-flow/selected_model.txt"
mkdir -m 700 "$TEST_XDG_ROOT/qml/fixtures"
for mode in fail malformed timeout slow-save write-fails bad-status slow-settings settings-write-fails; do
  cp tests/model_fixture.sh "$TEST_XDG_ROOT/qml/fixtures/$mode"
  chmod 700 "$TEST_XDG_ROOT/qml/fixtures/$mode"
done
cp tests/model_fixture.sh "$TEST_XDG_ROOT/qml/scripts/flowctl"
chmod 700 "$TEST_XDG_ROOT/qml/scripts/flowctl"
cp tests/test_model_state.qml "$TEST_XDG_ROOT/qml/shell.qml"
QML_STATE_OUTPUT="$(QT_QPA_PLATFORM=offscreen timeout 25 quickshell -p "$TEST_XDG_ROOT/qml/shell.qml" 2>&1)" || {
  echo "$QML_STATE_OUTPUT"
  exit 1
}
if [[ "$QML_STATE_OUTPUT" != *FLOW_MODEL_STATE_TEST_PASS* || "$QML_STATE_OUTPUT" == *FLOW_MODEL_STATE_TEST_FAIL* ]]; then
  echo "$QML_STATE_OUTPUT"
  exit 1
fi
echo "Model selection failure and synchronization runtime OK."

echo ""
echo "=== Settings Queue and Failed Save Checks ==="
cp SettingsView.qml FlowDropdown.qml "$TEST_XDG_ROOT/qml/"
ln -s "$OMARCHY_SHELL_PATH/Commons" "$TEST_XDG_ROOT/qml/Commons"
ln -s "$OMARCHY_SHELL_PATH/Ui" "$TEST_XDG_ROOT/qml/Ui"
cp tests/test_settings.qml "$TEST_XDG_ROOT/qml/shell.qml"
QML_SETTINGS_OUTPUT="$(QT_QPA_PLATFORM=offscreen timeout 20 quickshell -p "$TEST_XDG_ROOT/qml/shell.qml" 2>&1)" || {
  echo "$QML_SETTINGS_OUTPUT"
  exit 1
}
if [[ "$QML_SETTINGS_OUTPUT" != *FLOW_SETTINGS_TEST_PASS* || "$QML_SETTINGS_OUTPUT" == *FLOW_SETTINGS_TEST_FAIL* ]]; then
  echo "$QML_SETTINGS_OUTPUT"
  exit 1
fi
echo "Settings queue and failed save runtime OK."

echo ""
echo "=== 4. Testing CLI Dispatcher (flowctl) ==="
./scripts/flowctl help >/dev/null
./scripts/flowctl status >/dev/null
./scripts/flowctl list-models >/dev/null
echo "CLI Dispatcher OK."

echo ""
echo "=== 5. Syntax Compilation Checks ==="
bash -n scripts/flowctl tests/run.sh
"$PYTHON_BIN" -m py_compile scripts/gemini-dictate.py tests/test_backend.py
echo "Syntax checks OK."

echo ""
echo "=== 6. Verifying Repository Cleanliness & Portability ==="
# Check for unintended hardcoded user paths in source files
if rg -n '/home/[A-Za-z0-9._-]+' \
  BarWidget.qml Pill.qml Service.qml manifest.json scripts tests \
  --glob '*.qml' --glob '*.py' --glob '*.sh' --glob '*.json'; then
  echo "Error: Hardcoded developer home path found in core QML or manifest files!" >&2
  exit 1
fi
echo "Portability check OK."

echo ""
echo "=== 7. Shell Script Quality ==="
if command -v shellcheck >/dev/null 2>&1; then
  shellcheck --severity=info scripts/flowctl tests/run.sh tests/model_fixture.sh
  echo "ShellCheck OK."
else
  echo "ShellCheck not installed; skipped."
fi

echo ""
echo "All Omarchy Flow tests passed successfully! 🌊"
