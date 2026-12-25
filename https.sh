#!/usr/bin/env bash
# Only called for a validated public address on a fresh server.
set -euo pipefail
host=$1
[[ $host =~ ^[a-z0-9.-]+$ ]] || exit 1
site=/etc/nginx/sites-available/bountix
live=/etc/letsencrypt/live/bountix
if [[ ! -f /etc/bountix/https-managed ]]; then
    [[ ! -e /etc/nginx && ! -e $live ]] || { echo 'Existing web configuration. Stopping.'; exit 1; }
    touch /etc/bountix/https-managed
fi
apt-get install -qq -y --no-install-recommends nginx snapd
systemctl enable --now snapd.socket
snap wait system seed.loaded
if ! snap list certbot >/dev/null 2>&1; then
    snap install --classic certbot
fi
mkdir -p /var/www/bountix
if [[ -L /etc/nginx/sites-enabled/default && $(readlink -f /etc/nginx/sites-enabled/default) == /etc/nginx/sites-available/default ]]; then
    unlink /etc/nginx/sites-enabled/default
fi
cat > "$site.http" <<'NGINX'
server {
    listen 80;
    listen [::]:80;
    server_name _;
    location ^~ /.well-known/acme-challenge/ { root /var/www/bountix; }
    location / { return 404; }
}
NGINX
if [[ ! -s $site ]]; then cp "$site.http" "$site"; fi
ln -sfn "$site" /etc/nginx/sites-enabled/bountix
nginx -t
systemctl enable --now nginx
systemctl reload nginx
args=(-d "$host")
if [[ $host =~ ^[0-9.]+$ ]]; then
    args=(--ip-address "$host" --preferred-profile shortlived)
fi
if ! /snap/bin/certbot certonly --non-interactive --agree-tos --register-unsafely-without-email \
    --webroot -w /var/www/bountix --cert-name bountix --keep-until-expiring "${args[@]}" \
    --deploy-hook "systemctl reload nginx"; then
    echo "Check that $host points here and port 80 is reachable. Rerun the install command to retry."
    exit 1
fi
cp "$site.http" "$site.new"
cat >> "$site.new" <<NGINX
server {
    listen 443 ssl;
    listen [::]:443 ssl;
    server_name $host;
    ssl_certificate $live/fullchain.pem;
    ssl_certificate_key $live/privkey.pem;
    client_max_body_size 16m;
    access_log off;
    location / {
        proxy_set_header Host \$http_host;
        proxy_pass http://127.0.0.1:8787;
    }
}
NGINX
mv "$site.new" "$site"
nginx -t
systemctl reload nginx
