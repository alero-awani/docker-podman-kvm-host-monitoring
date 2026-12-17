#!/usr/bin/env bash
# Installs host packages required by cmbench on Debian and Ubuntu.
set -euo pipefail
export LC_ALL=C
export LANG=C

if [[ ! -r /etc/os-release ]]; then
    printf 'ERROR: /etc/os-release is unavailable; automatic installation is unsupported.\n' >&2
    exit 1
fi
. /etc/os-release
case "${ID:-}:${ID_LIKE:-}" in
    debian:*|ubuntu:*|*:debian*) ;;
    *)
        printf 'ERROR: automatic installation supports Debian and Ubuntu only (found %s).\n' "${PRETTY_NAME:-unknown}" >&2
        exit 1
        ;;
esac

if [[ $EUID -eq 0 ]]; then
    SUDO=()
    TARGET_USER="${SUDO_USER:-root}"
else
    if ! command -v sudo >/dev/null 2>&1; then
        printf 'ERROR: sudo is required for automatic package installation.\n' >&2
        exit 1
    fi
    SUDO=(sudo)
    TARGET_USER="${USER:?USER is not set}"
    sudo -v
fi

printf 'Updating package metadata...\n'
"${SUDO[@]}" apt-get update
printf 'Installing Python, Docker, Podman, and cgroup prerequisites...\n'
"${SUDO[@]}" env DEBIAN_FRONTEND=noninteractive apt-get install -y \
    ca-certificates docker.io podman python3 python3-psutil sudo \
    uidmap slirp4netns fuse-overlayfs

"${SUDO[@]}" systemctl enable --now docker

if [[ "$TARGET_USER" != "root" ]] && ! id -nG "$TARGET_USER" | tr ' ' '\n' | grep -qx docker; then
    "${SUDO[@]}" usermod -aG docker "$TARGET_USER"
    printf 'Docker group membership was added for %s.\n' "$TARGET_USER"
fi

printf 'Dependency installation completed.\n'
