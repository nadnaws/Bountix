#!/usr/bin/env bash
# Keep the final call last. Bash may be reading this file from a curl pipe.
bootstrap_bountix() (
    set -euo pipefail
    case "${1:-install}" in
        install|update|uninstall|reinstall) action=${1:-install} ;;
        *) echo "Choose install, update, uninstall or reinstall." >&2; exit 2 ;;
    esac
    [[ $# -le 1 ]] || exit 2
    if [[ ! -d /run/systemd/system || ! -r /etc/os-release ]]; then
        echo "Paste the command in your Ubuntu server's SSH session." >&2
        exit 1
    fi
    . /etc/os-release
    if [[ $ID != ubuntu || $VERSION_ID != 24.04 || $(uname -m) != x86_64 ]]; then
        echo "Quick install requires Ubuntu 24.04 x86-64." >&2
        exit 1
    fi
    if (( EUID )); then
        sudo bash -c "$(declare -f bootstrap_bountix); bootstrap_bountix $action"
        exit
    fi
    work=$(mktemp -d /tmp/bountix.XXXXXXXX)
    trap 'rm -rf -- "$work"' EXIT
    echo "Getting Bountix…"
    curl -fsSL --retry 3 --proto '=https' https://codeload.github.com/nadnaws/Bountix/tar.gz/refs/heads/main -o "$work/src.tgz"
    tar -xzf "$work/src.tgz" -C "$work" --strip-components=1 --no-same-owner
    cd "$work"
    if ! command -v python3 >/dev/null; then
        apt-get update -qq
        apt-get install -y python3
    fi
    if [[ $action == install ]]; then
        bash install.sh --fresh
    else
        bash install.sh "--$action"
    fi
)
bootstrap_bountix "$@" </dev/tty
