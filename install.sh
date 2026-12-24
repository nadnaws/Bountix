#!/usr/bin/env bash
# Install the dashboard. Optional --fresh also provisions qBittorrent and autobrr.
set -euo pipefail
cd "$(dirname "$0")"
case "${1:-}" in
  --check)
    bash -n install.sh
    bash -n fresh.sh
    python3 -B -m unittest -v
    exit 0 ;;
  --help|-h)
    echo "Usage: sudo bash install.sh [--fresh] or bash install.sh --check"
    exit 0 ;;
esac
for file in index.html bountix.py torrentleech.py configure.py bountix.service fresh.sh; do
  [[ -f "$file" ]] || { echo "Missing $file. Run the installer from a complete checkout." >&2; exit 1; }
done
if [[ $(id -u) != 0 || ! -d /run/systemd/system ]]; then
  echo "Run with sudo on a systemd host." >&2
  exit 1
fi
if [[ $# -gt 1 || ( $# -eq 1 && $1 != --fresh ) ]]; then echo 'Usage: sudo bash install.sh [--fresh]'; exit 1; fi
/usr/bin/python3 -c 'import sys; assert sys.version_info >= (3,11)' || { echo 'Requires Python 3.11+'; exit 1; }
if [[ $# -eq 1 ]]; then bash fresh.sh; fi
install -d -m 0755 /opt/bountix
install -d -m 0700 /etc/bountix
install -m 0644 index.html bountix.py torrentleech.py configure.py /opt/bountix/
BOUNTIX_CONFIG=/etc/bountix/config.json /usr/bin/python3 -I -c 'import sys;sys.path.insert(0,"/opt/bountix");import configure;configure.configure()'
install -m 0644 bountix.service /etc/systemd/system/bountix.service
systemctl daemon-reload
systemctl enable bountix.service
systemctl restart bountix.service
sleep 2
systemctl is-active --quiet bountix.service || { journalctl -u bountix -n 8 --no-pager; exit 1; }
echo 'Bountix started on 127.0.0.1:8787. Use your SSH tunnel or configured TLS proxy.'
