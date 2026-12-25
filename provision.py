"""Bootstrap only Bountix-managed local services. Run as root from fresh.sh."""
import base64
import getpass
import hashlib
import http.cookiejar
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bountix

STATE = Path("/etc/bountix/setup.json")
LOCAL = "http://127.0.0.1:8787"
SCOPES = ["downloaders:read", "filters:write", "releases:read"]


def save(path, data):
    tmp = path.with_suffix(".pending")
    with open(tmp, "w") as f:
        os.fchmod(f.fileno(), 0o600)
        json.dump(data, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def public_host(value):
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        if (len(value) <= 253 and re.fullmatch(
                r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", value.lower())):
            return value.lower()
    else:
        if ip.version == 4 and ip.is_global and not ip.is_multicast:
            return str(ip)
    raise ValueError("Enter a public IPv4 address or domain without a port or path.")


def choose_origin():
    print("For a public HTTPS dashboard, enter your server IPv4 or domain.")
    print("Requires free, reachable TCP ports 80 and 443. Enter alone keeps it private.")
    while True:
        value = input("Address [private]  ").strip()
        if not value:
            return LOCAL
        try:
            host = public_host(value)
        except ValueError as exc:
            print(exc)
            continue
        if Path("/etc/nginx").exists() or Path("/etc/letsencrypt/live/bountix").exists():
            print("Existing web configuration detected. Use private mode with your own proxy.")
            continue
        try:
            check_ports("0.0.0.0", [80, 443])
        except OSError as exc:
            print(exc)
            continue
        print(f"Publish https://{host} via nginx and accept Let's Encrypt terms")
        print("https://letsencrypt.org/repository/ (certificate names are public).")
        if input("Enable public HTTPS? [y/N] ").lower() in ("y", "yes"):
            return "https://" + host


def check_ports(addr, ports):
    for port in ports:
        try:
            with socket.socket() as s:
                s.bind((addr, port))
        except OSError as exc:
            raise OSError(f"TCP port {port} is unavailable.") from exc


def prepare():
    if STATE.exists():
        print("Resuming Bountix setup with your saved settings.")
        return
    check_ports("127.0.0.1", [8080, 7474, 8787])
    print("qBittorrent shares files with other users. You are responsible for what you share.")
    if input("Accept the qBittorrent legal notice and install all three services? [y/N] ").lower() not in ("y", "yes"):
        raise SystemExit("Cancelled.")
    origin = choose_origin()
    while True:
        pwd = getpass.getpass("Choose your Bountix password (12+ characters)  ")
        if 12 <= len(pwd) <= 256 and pwd == getpass.getpass("Confirm password  "):
            break
        print("Use 12 to 256 characters and enter the same password twice.")
    salt = secrets.token_hex(16)
    save(STATE, dict(origin=origin, salt=salt, verifier=bountix.verifier(pwd, salt),
                     password=secrets.token_urlsafe(30), auto_password=secrets.token_urlsafe(30)))


def qb_config(password):
    # qBittorrent 4.6 stores a Qt byte array containing two base64 fields.
    salt = secrets.token_bytes(16)
    key = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, 100000, 64)
    encoded = ":".join(base64.b64encode(part).decode() for part in (salt, key))
    return (r"""[Preferences]
WebUI\Address=127.0.0.1
WebUI\Port=8080
WebUI\LocalHostAuth=true
WebUI\Username=admin
""" + f'WebUI\\Password_PBKDF2="@ByteArray({encoded})"\n')


def session_api(base):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), bountix.NoRedirect,
                                         urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(path, payload=None):
        body = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(base + "/api/" + path, body,
                                     {"Content-Type": "application/json", "Origin": base, "Referer": base + "/"})
        with opener.open(req, timeout=15) as response:
            raw = response.read()
        return json.loads(raw) if raw.strip() else None
    return call


def connect(state, api):
    creds = dict(username="bountix", password=state["auto_password"])
    try:
        api("auth/onboard")
    except urllib.error.HTTPError as exc:
        if exc.code != 503:  # Existing user. Only try our saved credentials.
            raise
    else:
        api("auth/onboard", creds)
    api("auth/login", creds)
    if "token" not in state:
        result = api("keys", {"name": "Bountix", "scopes": SCOPES})
        state["token"] = result.get("data", result)["key"]
        save(STATE, state)
    bountix.cfg["token"] = state["token"]
    if not bountix.clients(bountix.autobrr("downloaders")):
        client = dict(name="Bountix", type="QBITTORRENT", enabled=True,
            host=bountix.cfg["qb"], port=0, tls=False, tls_skip_verify=False,
            username="admin", password=state["password"])
        api("downloaders/test", client)
        api("downloaders", client)
    if not bountix.clients(bountix.autobrr("downloaders")):
        raise ValueError("client registration")
    bountix.filters(bountix.autobrr("filters"))
    bountix.releases(bountix.autobrr("release?limit=1"))


def link(state):
    cfg = dict(qb="http://127.0.0.1:8080", auto="http://127.0.0.1:7474", user="admin",
               storage="/var/lib/bountix-qb", links={}, origin=state["origin"],
               password=state["password"], salt=state["salt"], verifier=state["verifier"])
    bountix.cfg.update(cfg)
    for service in ("qb", "auto"):
        for attempt in range(60):
            try:
                with socket.create_connection(("127.0.0.1", 8080 if service == "qb" else 7474), 1):
                    break
            except OSError:
                time.sleep(1)
        else:
            raise SystemExit(f"Check sudo systemctl status bountix-{service}")
    print("Verifying qBittorrent login…", flush=True)
    print("qBittorrent", bountix.Qbit().call("app/version"))
    print("Connecting autobrr to qBittorrent…", flush=True)
    connect(state, session_api(cfg["auto"]))
    save(bountix.CONFIG, dict(cfg, token=state["token"]))


def main(action):
    os.umask(0o077)
    if action == "prepare":
        return prepare()
    state = json.loads(STATE.read_text())
    if action == "qb":
        print(qb_config(state["password"]), end="")
    elif action == "host":
        if state["origin"] != LOCAL:
            print(public_host(state["origin"].removeprefix("https://")))
    elif action == "link":
        link(state)
    elif action == "credentials":
        if not sys.stdout.isatty():
            raise SystemExit("Use an interactive terminal.")
        print("qBittorrent   admin    ", state["password"])
        print("autobrr       bountix  ", state["auto_password"])


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except urllib.error.HTTPError as exc:
        sys.exit(f"Setup stopped at {exc.url.split('?')[0]} (HTTP {exc.code}). Rerun setup to retry.")
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(f"Setup failed ({type(exc).__name__}). Check the services above and rerun setup.")
