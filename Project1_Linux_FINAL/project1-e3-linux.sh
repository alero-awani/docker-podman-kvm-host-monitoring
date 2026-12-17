#!/usr/bin/env bash
set -euo pipefail
export LC_ALL=C
export LANG=C
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="${PROJECT_ROOT:-$SCRIPT_DIR}"
exec python3 "$SCRIPT_DIR/cmbench-linux.py" E3 --project-root "$PROJECT_ROOT" "$@"
