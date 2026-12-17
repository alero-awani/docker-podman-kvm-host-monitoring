#!/usr/bin/env bash
# First-run entry point. It also resumes safely when results already exist.
set -euo pipefail
export LC_ALL=C
export LANG=C

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

if ! bash "$SCRIPT_DIR/check-environment.sh"; then
    printf '\nThe host is not ready. Installing Debian/Ubuntu dependencies...\n'
    bash "$SCRIPT_DIR/install-dependencies-debian.sh"

    # Group membership changes do not affect the current process. Re-enter once
    # through the docker group, without asking the student to log out and in.
    if ! docker info >/dev/null 2>&1 && getent group docker >/dev/null 2>&1; then
        if [[ "${CMBENCH_DOCKER_GROUP_REEXEC:-0}" != "1" ]] && command -v sg >/dev/null 2>&1; then
            printf 'Activating Docker group membership for this run...\n'
            printf -v command_line 'CMBENCH_DOCKER_GROUP_REEXEC=1 bash %q' "$SCRIPT_DIR/start-from-zero.sh"
            for argument in "$@"; do
                printf -v quoted_argument '%q' "$argument"
                command_line+=" $quoted_argument"
            done
            exec sg docker -c "$command_line"
        fi
    fi
fi

printf '\nValidating the complete environment...\n'
bash "$SCRIPT_DIR/check-environment.sh"

if [[ -f "${PROJECT_ROOT:-$SCRIPT_DIR}/data/v2/e1/metadata.json" ]]; then
    printf '\nExisting checkpoints found. Resuming the campaign...\n'
else
    printf '\nNo checkpoints found. Starting a complete E0-E4 campaign from zero...\n'
fi

exec bash "$SCRIPT_DIR/fix.sh" "$@"
