#!/usr/bin/env bash
set -euo pipefail
. /etc/os-release
[[ $ID == ubuntu && $VERSION_ID == 24.04 && $(uname -m) == x86_64 ]] || { echo 'Quick install requires Ubuntu 24.04 x86-64.'; exit 1; }
exec 9>/run/bountix-install.lock
flock -n 9 || { echo 'Another setup is running.'; exit 1; }
install -d -m 0700 /etc/bountix
provision() { /usr/bin/python3 -I -B provision.py "$@"; }
echo 'Bountix  /  Ubuntu 24.04'
provision prepare
export DEBIAN_FRONTEND=noninteractive
echo '[1/4] Installing qBittorrent and autobrr'
apt-get update -qq
apt-get install --no-install-recommends -y -qq ca-certificates qbittorrent-nox
install -d -m 0755 /opt/bountix
if [[ ! -x /opt/bountix/autobrr ]]; then
/usr/bin/python3 -I - <<'PY'
import urllib.request, hashlib, io, tarfile, pathlib
# Pin the published digest. The release API rate limits shared server IPs.
name = 'autobrr_1.94.0_linux_x86_64.tar.gz'
url = 'https://github.com/autobrr/autobrr/releases/download/v1.94.0/' + name
digest = 'd261e8eaefac90ce074a49cc4063353415ca576f8fa4ad26336ae650de1df44d'
print('Fetching', name, flush=True)
with urllib.request.urlopen(url, timeout=90) as resp:
    data = resp.read(200_000_000)
if hashlib.sha256(data).hexdigest() != digest:
    raise SystemExit('Unexpected release checksum. Stopped before extraction.')
with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
    for binary in ['autobrr']:
        member=next(m for m in archive.getmembers() if m.isfile() and m.name in (binary,'./'+binary))
        target=pathlib.Path('/opt/bountix')/binary
        tmp=target.with_suffix('.new')
        with tmp.open('wb') as out:
            out.write(archive.extractfile(member).read())
        tmp.chmod(0o755)
        tmp.replace(target)
PY
fi
echo '[2/4] Starting private services'
for name in bountix-qb bountix-auto; do
    if ! id "$name" >/dev/null 2>&1; then
        useradd --system --user-group --home-dir "/var/lib/$name" --create-home --shell /usr/sbin/nologin "$name"
        chmod 0711 "/var/lib/$name"
    fi
done
runuser -u bountix-auto -- mkdir -p -m 0700 /var/lib/bountix-auto/config
runuser -u bountix-qb -- mkdir -p -m 0700 /var/lib/bountix-qb/.config/qBittorrent /var/lib/bountix-qb/Downloads
qb_file=/var/lib/bountix-qb/.config/qBittorrent/qBittorrent.conf
if [[ ! -s "$qb_file" ]]; then
    provision qb | runuser -u bountix-qb -- sh -c 'umask 077; cat > "$1.new" && test -s "$1.new" && mv "$1.new" "$1"' sh "$qb_file"
fi
for name in bountix-qb bountix-auto; do
 [[ ! -e /etc/systemd/system/$name.service ]] || continue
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
for name in bountix-qb bountix-auto; do systemctl is-active --quiet "$name"; done
echo '[3/4] Testing logins and connecting both apps'
provision link
echo '[4/4] Setting up dashboard access'
host=$(provision host)
if [[ -n $host ]]; then
    bash https.sh "$host"
fi
