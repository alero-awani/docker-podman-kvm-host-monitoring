#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"
for required in \
    start-from-zero.sh install-dependencies-debian.sh START_HERE.md \
    Canonical_Shared_Container_Projects_1_2_3_Final/Dockerfile \
    Canonical_Shared_Container_Projects_1_2_3_Final/worker.py \
    Canonical_Shared_Container_Projects_1_2_3_Final/SHA256SUMS.txt; do
    if [[ ! -f "$required" ]]; then
        printf 'Missing required first-run file: %s\n' "$required" >&2
        exit 1
    fi
done
for script in ./*.sh; do
    bash -n "$script"
done
python3 -m compileall -q cmbench_v2 cmbench-linux.py test_cmbench.py
(
    cd Canonical_Shared_Container_Projects_1_2_3_Final
    sha256sum -c SHA256SUMS.txt
)
python3 test_cmbench.py
for experiment in E1 E2 E3 E4; do
    python3 cmbench-linux.py "$experiment" --show-matrix >/dev/null
done
printf 'Package verification completed successfully.\n'
