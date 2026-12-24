#!/usr/bin/env bash
# Optional fresh-host provisioning. No existing service files are replaced.
set -euo pipefail
. /etc/os-release
[[ $ID == ubuntu && $VERSION_ID == 24.04 && $(uname -m) == x86_64 ]] || { echo 'Fresh install targets Ubuntu 24.04 x86-64.'; exit 1; }
for name in bountix-qb bountix-auto; do
 if id "$name" >/dev/null 2>&1 || [[ -e /var/lib/$name || -e /etc/systemd/system/$name.service ]]; then
  echo "Existing $name detected. Rerun install.sh without --fresh for dashboard setup."; exit 1
 fi
done
if command -v qbittorrent-nox >/dev/null || command -v autobrr >/dev/null || [[ -e /etc/bountix/config.json || -e /opt/bountix/autobrr ]]; then
 echo 'Existing installation detected. Use install.sh without --fresh.'; exit 1
fi
/usr/bin/python3 - <<'PY'
import socket
for port in [8080,7474,8787]:
    with socket.socket() as s:
        s.bind(("127.0.0.1",port))
PY
echo 'This installs qBittorrent-nox from Ubuntu and the latest stable autobrr Linux release from GitHub.'
echo 'qBittorrent is a file sharing program. Uploaded files may be shared with others.'
echo 'You are solely responsible for the content you share. Review applicable laws.'
read -r -p 'Do you accept the qBittorrent legal notice and want to install both services? Type yes to continue. ' answer
[[ "$answer" == yes ]] || exit 1
apt-get update
apt-get install --no-install-recommends -y ca-certificates qbittorrent-nox
install -d -m 0755 /opt/bountix
/usr/bin/python3 -I - <<'PY'
import urllib.request, json, hashlib, io, tarfile, pathlib
def get(url):
    with urllib.request.urlopen(url, timeout=90) as resp:
        return resp.read(200_000_000)
meta=json.loads(get('https://api.github.com/repos/autobrr/autobrr/releases/latest'))
asset=next((x for x in meta['assets'] if x['name'].lower().endswith(('linux_x86_64.tar.gz','linux_amd64.tar.gz'))),None)
if not asset:
    raise SystemExit('No supported Linux x86-64 autobrr release was found.')
print('Fetching',asset['name'])
data=get(asset['browser_download_url'])
if asset.get('digest') != 'sha256:'+hashlib.sha256(data).hexdigest():
    raise SystemExit('GitHub release digest missing or mismatched. Stopped before extraction.')
with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
    for binary in ['autobrr','autobrrctl']:
        member=next(m for m in archive.getmembers() if m.isfile() and m.name in (binary,'./'+binary))
        target=pathlib.Path('/opt/bountix')/binary
        with target.open('xb') as out:
            out.write(archive.extractfile(member).read())
        target.chmod(0o755)
PY
for name in bountix-qb bountix-auto; do
 useradd --system --home-dir "/var/lib/$name" --create-home --shell /usr/sbin/nologin "$name"
 chmod 0711 "/var/lib/$name"
done
install -o bountix-qb -g bountix-qb -m 0700 -d /var/lib/bountix-qb/.config/qBittorrent /var/lib/bountix-qb/Downloads
runuser -u bountix-qb -- tee /var/lib/bountix-qb/.config/qBittorrent/qBittorrent.conf >/dev/null <<'EOF'
[Preferences]
WebUI\Address=127.0.0.1
WebUI\Port=8080
WebUI\LocalHostAuth=true
EOF
install -o bountix-auto -g bountix-auto -m 0700 -d /var/lib/bountix-auto/config
for name in bountix-qb bountix-auto; do
 launch='/usr/bin/stdbuf -oL /usr/bin/qbittorrent-nox --webui-port=8080'
 if /usr/bin/qbittorrent-nox --help 2>&1 | grep -q -- '--confirm-legal-notice'; then launch="$launch --confirm-legal-notice"; fi
 if [[ $name == bountix-auto ]]; then launch='/opt/bountix/autobrr --config=/var/lib/bountix-auto/config'; fi
 cat >"/etc/systemd/system/$name.service" <<EOF
[Unit]
Description=$name
After=network-online.target

[Service]
User=$name
Group=$name
WorkingDirectory=/var/lib/$name
ExecStart=$launch
StandardInput=data
StandardInputText=y
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths=/var/lib/$name

[Install]
WantedBy=multi-user.target
EOF
done
systemctl daemon-reload
systemctl enable --now bountix-qb bountix-auto
sleep 3
systemctl is-active --quiet bountix-qb && systemctl is-active --quiet bountix-auto || { echo 'Check systemctl status bountix-qb bountix-auto'; exit 1; }
cat <<'EOF'
Finish the two first-run screens before continuing. On your own computer open a second terminal and run
ssh -N -L 8787:127.0.0.1:8787 -L 8080:127.0.0.1:8080 -L 7474:127.0.0.1:7474 user@server

On the server, privately retrieve the temporary qBittorrent password with
sudo journalctl -u bountix-qb -b --no-pager | grep -i 'temporary password' | tail -1

1. Open http://127.0.0.1:8080 and log in as admin. Set a permanent Web UI password.
2. Open http://127.0.0.1:7474 and create your autobrr account and API key.
3. Return here. Never send the password or key in a chat.
EOF
read -r -p 'Press Enter once both are ready. ' unused
