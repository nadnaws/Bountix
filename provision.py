"""Bootstrap only Bountix-managed local services. Run as root from fresh.sh."""
import base64
import getpass
import hashlib
import http.cookiejar
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import secrets
import socket
import sys
import time
import urllib.error
import urllib.request

# The installed credentials command never needs dashboard code. Keep it independent
# of files replaceable by the socket-activated dashboard updater.
if __name__ != "__main__" or sys.argv[1:] != ["credentials"]:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import bountix

STATE = Path("/etc/bountix/setup.json")
RESET = STATE.with_name("reset.json")
LOCAL = "http://127.0.0.1:8787"
TRACKER_SCOPES = ["indexers:write", "irc:write"]
SCOPES = ["downloaders:read", "filters:write", "releases:read", *TRACKER_SCOPES]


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


def detect_ipv4():
    # Prefer the server's own public interface. NAT hosts may need an external lookup.
    try:
        rows = json.loads(subprocess.check_output(["ip","-j","-4","addr","show","scope","global"],timeout=3))
        for row in rows:
            for item in row["addr_info"]:
                ip = ipaddress.IPv4Address(item["local"])
                if ip.is_global and not ip.is_multicast:
                    return str(ip)
    except (OSError,ValueError,KeyError,subprocess.SubprocessError):
        pass
    try:
        print("Looking up the public IPv4 via api.ipify.org…")
        with urllib.request.urlopen("https://api.ipify.org", timeout=5) as response:
            return public_host(str(ipaddress.IPv4Address(response.read(64).decode().strip())))
    except (OSError,ValueError,urllib.error.URLError):
        return ""


def choose_origin():
    while True:
        print("Dashboard address\n  1  Public IPv4 (auto-detect)\n  2  Custom domain\n  3  Private via SSH")
        choice = input("Choose [3]  ").strip()
        if choice in ("","3"):
            return LOCAL
        if choice not in ("1","2"):
            continue
        try:
            if choice=="1":
                host = detect_ipv4()
                if not host or input(f"Is {host} the public IPv4 of this VPS/server? [Y/n] ").strip().lower() not in ("","y","yes"):
                    value = input("Enter your server IPv4, or press Enter to go back  ").strip()
                    if not value:
                        continue
                    host = public_host(str(ipaddress.IPv4Address(value)))
            else:
                host = public_host(input("Domain pointing to this server  ").strip())
                if host[-1].isdigit():
                    raise ValueError("Choose IPv4 for a numeric address.")
        except ValueError:
            print("Check the address and try again.")
            continue
        print("Public HTTPS requires free, reachable TCP ports 80 and 443.")
        if (not STATE.with_name("https-managed").is_file() and
                (Path("/etc/nginx").exists() or Path("/etc/letsencrypt/live/bountix").exists())):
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
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind((addr, port))
        except OSError as exc:
            raise OSError(f"TCP port {port} is unavailable.") from exc


def reset_accounts():
    if not RESET.is_file():
        return []
    return json.loads(RESET.read_text()).get("accounts", [])


def classify_service(name):
    """Accept the layout created by the original installer, never adopt by name alone."""
    home = Path("/var/lib") / name
    unit = Path("/etc/systemd/system") / (name + ".service")
    if home.is_symlink() or unit.is_symlink():
        raise SystemExit(f"Unexpected link for {name}. Leaving it untouched.")
    try:
        account = pwd.getpwnam(name)
    except KeyError:
        if unit.exists() or home.exists():
            raise SystemExit(f"{name} has files but no matching service account. Nothing replaced.")
        return False
    if (not 0 < account.pw_uid < 1000 or account.pw_dir != str(home)
            or account.pw_shell != "/usr/sbin/nologin" or not home.is_dir()
            or home.stat().st_uid != account.pw_uid):
        raise SystemExit(f"Unrecognized {name} account. Nothing replaced.")
    if unit.exists():
        launch = ("/usr/bin/stdbuf -oL /usr/bin/qbittorrent-nox --webui-port=8080"
                  if name == "bountix-qb" else "/opt/bountix/autobrr --config=/var/lib/bountix-auto/config")
        lines = unit.read_text().splitlines()
        commands = [l for l in lines if l.startswith("ExecStart=")]
        if (unit.stat().st_uid != 0 or f"User={name}" not in lines
                or f"WorkingDirectory={home}" not in lines
                or commands not in (["ExecStart=" + launch], ["ExecStart=" + launch + " --confirm-legal-notice"])):
            raise SystemExit(f"Custom {name} unit detected. Use dashboard-only setup.")
    elif name not in reset_accounts() and not Path("/opt/bountix/autobrr").is_file() and any(home.iterdir()):
        raise SystemExit(f"Unrecognized {name} data. Nothing replaced.")
    return True


def inspect_host():
    managed = [name for name in ("bountix-qb", "bountix-auto") if classify_service(name)]
    if not STATE.exists():
        if Path("/etc/systemd/system/bountix.service").exists():
            raise SystemExit("Existing dashboard unit detected. Check sudo systemctl status bountix.")
        if not managed and (shutil.which("autobrr") or Path("/opt/bountix/autobrr").exists()):
            raise SystemExit("Existing autobrr installation. Use dashboard-only setup.")
        if not managed and shutil.which("qbittorrent-nox"):
            print("qBittorrent is already packaged. Setup uses a separate Bountix account.")
        ports = [8787]
        for name, port in [("bountix-qb", 8080), ("bountix-auto", 7474)]:
            if name not in managed or subprocess.run(
                    ["systemctl", "is-active", "--quiet", name]).returncode:
                ports.append(port)
        check_ports("127.0.0.1", ports)
    return [name for name in managed if name not in reset_accounts()]


def verify_listener(name, port):
    # Never send existing passwords to an unrelated process occupying a local port.
    pid = subprocess.check_output(["systemctl", "show", "-p", "MainPID", "--value", name],
                                  text=True).strip()
    if not pid.isdigit() or int(pid) < 2:
        raise SystemExit(f"{name} is not running.")
    expected = pwd.getpwnam(name).pw_uid
    for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
        cols = line.split()
        if cols[1] == f"0100007F:{port:04X}" and cols[3] == "0A" and int(cols[7]) == expected:
            for fd in Path(f"/proc/{pid}/fd").iterdir():
                try:
                    if os.readlink(fd) == f"socket:[{cols[9]}]":
                        return
                except FileNotFoundError:
                    continue
    raise SystemExit(f"Expected {name} on 127.0.0.1:{port}. Check sudo systemctl status {name}.")


def temporary_password():
    # Only use the current service invocation. Never print the journal or a password.
    ident = subprocess.check_output(["systemctl", "show", "bountix-qb", "-p", "InvocationID",
                                     "--value"], text=True).strip()
    if not re.fullmatch("[a-fA-F0-9]{32}", ident):
        return None
    logs = subprocess.check_output(["journalctl", "-b", "-u", "bountix-qb", "--no-pager",
                                    "-o", "cat", "-n", "100", "_SYSTEMD_INVOCATION_ID=" + ident],
                                   text=True, errors="replace")
    match = re.search(r"temporary password is provided for this session:\s*([^\s]+)", logs)
    return match.group(1) if match else None


def login_qb(state, cfg):
    if "bountix-qb" in state.get("legacy", []) and not state.get("qb_verified"):
        # A permanent password may have been set after the journal entry was created.
        path = "/var/lib/bountix-qb/.config/qBittorrent/qBittorrent.conf"
        conf = subprocess.check_output(["runuser", "-u", "bountix-qb", "--", "cat", path],
                                       text=True, errors="replace")
        stored = any(line.startswith("WebUI\\Password") and line.partition("=")[2].strip()
                     for line in conf.splitlines())
        temp = None if stored else temporary_password()
        if temp:
            bountix.cfg["password"] = temp
            try:
                bountix.Qbit().call("app/setPreferences",
                                     {"json": json.dumps({"web_ui_password": state["password"]})})
            finally:
                bountix.cfg.update(cfg)
        elif not state.get("new_qb"):
            cfg["user"] = input("Existing qBittorrent username [admin]  ").strip() or "admin"
            cfg["password"] = getpass.getpass("Existing qBittorrent Web UI password  ")
            if not cfg["password"]:
                raise SystemExit("A password is required. Your qBittorrent account is unchanged.")
            bountix.cfg.update(cfg)
    client = bountix.Qbit()
    try:
        version = client.call("app/version")
    except (ValueError, urllib.error.HTTPError):
        raise SystemExit("qBittorrent login failed. Check the Web UI credentials and rerun setup.")
    if state.get("legacy"):
        state.update(user=cfg["user"], password=cfg["password"], qb_verified=True)
        save(STATE, state)
    print("qBittorrent", version)
    if state.get("init_peer_limits"):
        # Only the installer that created this profile should set its defaults.
        limits = dict(max_connec=-1, max_connec_per_torrent=-1,
                      max_uploads=-1, max_uploads_per_torrent=-1)
        client.call("app/setPreferences", {"json": json.dumps(limits)})
        prefs = client.call("app/preferences")
        if any(prefs.get(key) != value for key, value in limits.items()):
            raise SystemExit("Could not verify qBittorrent peer connections and upload slots. Rerun setup.")
        del state["init_peer_limits"]
        save(STATE, state)


def prepare(managed=()):
    if STATE.exists():
        print("Resuming Bountix setup with your saved settings.")
        return
    if managed:
        print("Found an earlier Bountix setup. Resume with existing app data and logins.")
        print("A temporary qBittorrent password will be replaced with a permanent one.")
        if input("Resume setup? [y/N] ").strip().lower() not in ("y", "yes"):
            raise SystemExit("Cancelled. No service changes made.")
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
    save(STATE, dict(legacy=list(managed), origin=origin, salt=salt, verifier=bountix.verifier(pwd, salt),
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
    creds = dict(username=state.get("auto_user", "bountix"), password=state["auto_password"])
    try:
        api("auth/onboard")
    except urllib.error.HTTPError as exc:
        if exc.code != 503:  # Existing user. Only try our saved credentials.
            raise
        if "bountix-auto" in state.get("legacy", []) and not state.get("auto_user"):
            creds["username"] = input("Existing autobrr username  ").strip()
            creds["password"] = getpass.getpass("Existing autobrr password  ")
            if not all(creds.values()):
                raise SystemExit("Existing autobrr login required. No account replaced.")
    else:
        if state.get("legacy"):
            state["auto_user"] = creds["username"]
            save(STATE, state)
        api("auth/onboard", creds)
    api("auth/login", creds)
    if state.get("legacy"):
        state.update(auto_user=creds["username"], auto_password=creds["password"])
        save(STATE, state)
    if "token" not in state:
        result = api("keys", {"name": "Bountix", "scopes": SCOPES})
        state["token"] = result.get("data", result)["key"]
        state["native_tracker"] = True
        save(STATE, state)
    bountix.cfg["token"] = state["token"]
    if not bountix.clients(bountix.autobrr("downloaders")):
        client = dict(name="Bountix", type="QBITTORRENT", enabled=True,
            host=bountix.cfg["qb"], port=0, tls=False, tls_skip_verify=False,
            username=state.get("user", "admin"), password=state["password"])
        api("downloaders/test", client)
        api("downloaders", client)
    if not bountix.clients(bountix.autobrr("downloaders")):
        raise ValueError("client registration")
    bountix.filters(bountix.autobrr("filters"))
    bountix.releases(bountix.autobrr("release?limit=1"))


def link(state):
    cfg = dict(qb="http://127.0.0.1:8080", auto="http://127.0.0.1:7474", user=state.get("user", "admin"),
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
    verify_listener("bountix-qb", 8080)
    verify_listener("bountix-auto", 7474)
    print("Verifying qBittorrent login…", flush=True)
    login_qb(state, cfg)
    print("Connecting autobrr to qBittorrent…", flush=True)
    connect(state, session_api(cfg["auto"]))
    save(bountix.CONFIG, dict(cfg, token=state["token"]))


def upgrade_tracker():
    # Only upgrade the local account created and verified by quick setup.
    if not STATE.exists():
        return
    state = json.loads(STATE.read_text())
    cfg = json.loads(bountix.CONFIG.read_text())
    if (cfg.get("auto") != "http://127.0.0.1:7474" or not state.get("token")
            or cfg.get("token") != state["token"] or state.get("native_tracker")):
        return
    if not state.get("tracker_token"):
        verify_listener("bountix-auto", 7474)
        api = session_api(cfg["auto"])
        api("auth/login",dict(username=state.get("auto_user","bountix"),password=state["auto_password"]))
        result = api("keys",dict(name="Bountix TorrentLeech",scopes=TRACKER_SCOPES))
        state["tracker_token"] = result.get("data",result)["key"]
        save(STATE, state)
    if cfg.get("tracker_token") != state["tracker_token"]:
        save(bountix.CONFIG, dict(cfg,tracker_token=state["tracker_token"]))


def main(action):
    os.umask(0o077)
    if action == "upgrade-tracker":
        return upgrade_tracker()
    if action == "prepare":
        return prepare(inspect_host())
    state = json.loads(STATE.read_text())
    if action == "qb":
        state["new_qb"] = True
        state["init_peer_limits"] = True
        save(STATE, state)
        print(qb_config(state["password"]), end="")
    elif action == "host":
        if state["origin"] != LOCAL:
            print(public_host(state["origin"].removeprefix("https://")))
    elif action == "link":
        link(state)
    elif action == "credentials":
        if not sys.stdout.isatty():
            raise SystemExit("Use an interactive terminal.")
        print("qBittorrent", state.get("user", "admin"), state["password"])
        print("autobrr", state.get("auto_user", "bountix"), state["auto_password"])


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except urllib.error.HTTPError as exc:
        sys.exit(f"Setup stopped at {exc.url.split('?')[0]} (HTTP {exc.code}). Rerun setup to retry.")
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Setup failed ({type(exc).__name__}). Check the services above and rerun setup.")
