#!/usr/bin/env bash
set -euo pipefail
export LC_ALL=C
export LANG=C
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
for experiment in 0 1 2 3 4; do
    bash "$SCRIPT_DIR/project1-e${experiment}-linux.sh" "$@"
done
