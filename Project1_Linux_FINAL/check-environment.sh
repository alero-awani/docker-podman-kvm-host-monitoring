#!/usr/bin/env bash
set -euo pipefail
failed=0
for command_name in python3 docker podman systemctl systemd-run sudo sha256sum; do
    if command -v "$command_name" >/dev/null 2>&1; then
        printf 'OK   %s\n' "$command_name"
    else
        printf 'MISS %s\n' "$command_name"
        failed=1
    fi
done
if python3 -c 'import sys; raise SystemExit(sys.version_info < (3,10))'; then
    printf 'OK   Python >= 3.10\n'
else
    printf 'MISS Python >= 3.10\n'
    failed=1
fi
if python3 -c 'import psutil' >/dev/null 2>&1; then
    printf 'OK   python3-psutil\n'
else
    printf 'MISS python3-psutil (Debian/Ubuntu: sudo apt install python3-psutil)\n'
    failed=1
fi
if [[ -f /sys/fs/cgroup/cgroup.controllers ]]; then
    printf 'OK   cgroup v2\n'
else
    printf 'MISS cgroup v2\n'
    failed=1
fi
if command -v docker >/dev/null 2>&1; then
    if docker info >/dev/null 2>&1; then
        printf 'OK   Docker daemon access\n'
    else
        printf 'MISS Docker daemon access for the current user\n'
        printf '     Add the user to the docker group, then log out and in again.\n'
        failed=1
    fi
fi
if command -v podman >/dev/null 2>&1; then
    if podman info >/dev/null 2>&1; then
        printf 'OK   Podman local access\n'
    else
        printf 'MISS Podman local access\n'
        failed=1
    fi
fi
exit "$failed"
