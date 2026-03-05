#!/usr/bin/env bash
# AutoDev Agent — setup script
# Usage: bash setup.sh

set -euo pipefail

echo "========================================="
echo "  AutoDev Agent — Setup"
echo "========================================="

# Check Python version
PYTHON=${PYTHON:-python3}
if ! command -v "$PYTHON" &>/dev/null; then
    echo "ERROR: $PYTHON not found. Install Python 3.10+."
    exit 1
fi

PY_VERSION=$("$PYTHON" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
PY_MAJOR=$("$PYTHON" -c 'import sys; print(sys.version_info.major)')
PY_MINOR=$("$PYTHON" -c 'import sys; print(sys.version_info.minor)')

if [[ "$PY_MAJOR" -lt 3 ]] || { [[ "$PY_MAJOR" -eq 3 ]] && [[ "$PY_MINOR" -lt 10 ]]; }; then
    echo "ERROR: Python 3.10+ required (found $PY_VERSION)"
    exit 1
fi
echo "OK: Python $PY_VERSION"

# Create virtual environment
if [[ ! -d .venv ]]; then
    echo "Creating virtual environment..."
    "$PYTHON" -m venv .venv
fi

source .venv/bin/activate
echo "OK: Virtual environment activated"

# Install package
echo "Installing autodev-agent..."
pip install --upgrade pip -q
pip install -e ".[dev]" -q
echo "OK: Package installed"

# Check for config
if [[ ! -f autodev.yaml ]]; then
    echo ""
    echo "NOTE: No autodev.yaml found."
    echo "Copy the example config and customize it:"
    echo "  cp autodev.example.yaml autodev.yaml"
    echo "  vi autodev.yaml"
fi

# Check for required env vars
echo ""
echo "Environment check:"
for var in OPENAI_API_KEY AZURE_OPENAI_API_KEY; do
    if [[ -n "${!var:-}" ]]; then
        echo "  OK: $var is set"
    else
        echo "  --: $var not set (optional)"
    fi
done

echo ""
echo "========================================="
echo "  Setup complete!"
echo ""
echo "  Activate: source .venv/bin/activate"
echo "  Run:      autodev chat"
echo "  Help:     autodev --help"
echo "========================================="
