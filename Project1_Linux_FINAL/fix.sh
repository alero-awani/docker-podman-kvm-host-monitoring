#!/usr/bin/env bash
# Compatibility entry point. Migration rules make this run only missing/corrective rows.
set -euo pipefail
export LC_ALL=C
export LANG=C
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
bash "$SCRIPT_DIR/project1-e0-linux.sh" "$@"
for experiment in 1 2 3 4; do
    bash "$SCRIPT_DIR/project1-e${experiment}-linux.sh" "$@"
done
