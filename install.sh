#!/usr/bin/env bash
# Install the dashboard. Optional --fresh also provisions qBittorrent and autobrr.
set -euo pipefail
cd "$(dirname "$0")"
case "${1:-}" in
  --check)
    bash -n install.sh
    for script in fresh.sh setup.sh https.sh bountix-cli; do bash -n "$script"; done
    python3 -B -m unittest -v
    exit 0 ;;
  --help|-h)
    echo "Usage: sudo bash install.sh [--fresh|--update|--uninstall|--reinstall] or bash install.sh --check"
    exit 0 ;;
esac
for file in index.html bountix.py torrentleech.py configure.py bountix.service fresh.sh provision.py https.sh bountix-cli setup.sh remove.py; do
  [[ -f "$file" ]] || { echo "Missing $file. Run the installer from a complete checkout." >&2; exit 1; }
done
if [[ $(id -u) != 0 || ! -d /run/systemd/system ]]; then
  echo "Run with sudo on a systemd host." >&2
  exit 1
fi
if [[ $# -gt 1 || ( $# -eq 1 && $1 != --fresh && $1 != --update && $1 != --uninstall && $1 != --reinstall ) ]]; then echo 'Usage: sudo bash install.sh [--fresh|--update|--uninstall|--reinstall]'; exit 1; fi
/usr/bin/python3 -c 'import sys; assert sys.version_info >= (3,11)' || { echo 'Requires Python 3.11+'; exit 1; }
exec 9>/run/bountix-install.lock
flock -n 9 || { echo 'Another setup is running.'; exit 1; }
if [[ ${1:-} == --update ]]; then
  if [[ ! -s /etc/bountix/config.json || ! -f /etc/systemd/system/bountix.service ]] ||
     ! grep -Fxq 'ExecStart=/usr/bin/python3 -I -B /opt/bountix/bountix.py' /etc/systemd/system/bountix.service; then
    echo "No standard Bountix dashboard found. Run setup first." >&2
    exit 1
  fi
  /usr/bin/python3 -I -B -c 'import sys;sys.path.insert(0,".");import bountix'
  echo "Checking autobrr permissions for indexers and IRC…"
  /usr/bin/python3 -I -B provision.py upgrade-tracker
  backup=$(mktemp -d /opt/bountix/.previous.XXXXXXXX)
  files=(index.html bountix.py torrentleech.py provision.py)
  for file in "${files[@]}"; do cp -p "/opt/bountix/$file" "$backup/"; done
  trap 'rm -rf -- "$backup"' EXIT
  if install -m 0644 "${files[@]}" /opt/bountix/ && systemctl restart bountix.service &&
     sleep 2 && systemctl is-active --quiet bountix.service; then
    echo 'Dashboard updated. Refresh the browser and sign in again.'
    exit 0
  fi
  echo 'Dashboard update failed. Restoring previous version.' >&2
  cp -p "$backup/"* /opt/bountix/
  systemctl restart bountix.service
  exit 1
fi
if [[ ${1:-} == --uninstall || ${1:-} == --reinstall ]]; then
  /usr/bin/python3 -I -B remove.py "${1#--}"
  if [[ $1 == --uninstall ]]; then exit 0; fi
fi
if [[ $# -eq 1 ]]; then
  if [[ -f /etc/bountix/installed && -s /etc/bountix/config.json ]]; then
    echo "Bountix is already installed. Keeping your settings."
    exec /usr/local/bin/bountix status
  fi
  if [[ -s /etc/bountix/config.json && ! -e /etc/bountix/setup.json ]]; then
    echo "Existing dashboard found. Keeping your configuration."
    exec bash bountix-cli status
  fi
  bash fresh.sh
fi
install -d -m 0755 /opt/bountix
install -d -m 0700 /etc/bountix
install -m 0644 index.html bountix.py torrentleech.py configure.py provision.py /opt/bountix/
if [[ $# -eq 1 ]]; then
  /usr/bin/python3 -I -B provision.py upgrade-tracker
  install -m 0644 setup.sh /opt/bountix/
  install -m 0755 bountix-cli /usr/local/bin/bountix
else
  BOUNTIX_CONFIG=/etc/bountix/config.json /usr/bin/python3 -I -c 'import sys;sys.path.insert(0,"/opt/bountix");import configure;configure.configure()'
fi
install -m 0644 bountix.service /etc/systemd/system/bountix.service
systemctl daemon-reload
systemctl enable bountix.service
systemctl restart bountix.service
origin=$(/usr/bin/python3 -I -c 'import json; print(json.load(open("/etc/bountix/config.json"))["origin"])')
if [[ $# -eq 1 ]]; then
  check=(--noproxy '*' --retry 10 --retry-delay 1 --retry-connrefused --max-time 5)
  if [[ $origin == https://* ]]; then
    check+=(--resolve "${origin#https://}:443:127.0.0.1")
  fi
  if ! curl -fs "${check[@]}" "$origin/" -o /dev/null; then
    echo 'Dashboard check failed. Run sudo systemctl status bountix and retry setup.'
    exit 1
  fi
  touch /etc/bountix/installed
  rm -f /etc/bountix/reset.json
  if [[ $origin == http://127.0.0.1:8787 ]]; then
    echo 'In Termius, add a Local forward for this SSH host from 127.0.0.1:8787 to 127.0.0.1:8787.'
  fi
  echo 'Use sudo bountix to check status.'
else
  sleep 2
  systemctl is-active --quiet bountix.service || { echo 'Check sudo systemctl status bountix'; exit 1; }
fi
echo "Open $origin"
