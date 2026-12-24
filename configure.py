"""Interactive, root-only provisioning. Never put credentials on the command line."""
import getpass
import json
import os
from pathlib import Path
import secrets
from urllib.parse import urlsplit

import bountix


def ask(prompt, default):
    return input(f"{prompt} [{default}] ").strip() or default


def address(prompt, default, origin_only=False):
    while True:
        s = ask(prompt, default).rstrip("/")
        u = urlsplit(s)
        if (u.hostname and (u.scheme == "https" or
                (u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1")))
                and not (u.username or u.password or u.query or u.fragment)
                and not (origin_only and u.path)):
            return s
        print("Use a loopback HTTP address or HTTPS URL without credentials or query parameters.")


def configure():
    old = json.loads(bountix.CONFIG.read_text()) if bountix.CONFIG.exists() else {}
    print("Enter server addresses as seen by Bountix. Press Enter to keep a default.")
    qb = address("qBittorrent", old.get("qb", "http://127.0.0.1:8080"))
    auto = address("autobrr", old.get("auto", "http://127.0.0.1:7474"))
    user = ask("qBittorrent user", old.get("user", "admin"))
    password = getpass.getpass("qBittorrent password: ")
    token = getpass.getpass("autobrr API key: ").strip()
    if not password or not token:
        raise SystemExit("Both service credentials are required.")
    origin = address("Dashboard browser origin", old.get("origin", "http://127.0.0.1:8787"), True)
    print("The next links open the native apps in your browser. Use tunnel addresses if appropriate.")
    links = {k: address(label, old.get("links", {}).get(k, url))
             for k, label, url in [("qb", "qBittorrent browser URL", qb), ("auto", "autobrr browser URL", auto)]}
    storage = ask("Local path on the downloads filesystem, or - to show only free space",
                  old.get("storage") or ("/var/lib/bountix-qb" if Path("/var/lib/bountix-qb").is_dir() else "-"))
    if storage != "-" and not Path(storage).is_absolute():
        raise SystemExit("Storage must be an absolute path.")
    pwd = getpass.getpass("New Bountix dashboard password (12+ characters): ")
    if len(pwd) < 12 or pwd != getpass.getpass("Confirm Bountix password: "):
        raise SystemExit("Passwords must match and contain at least 12 characters.")
    salt = secrets.token_hex(16)
    c = dict(qb=qb, auto=auto, user=user, password=password, token=token, origin=origin,
             links=links, storage=storage if storage != "-" else "",
             salt=salt, verifier=bountix.verifier(pwd, salt))
    bountix.cfg.update(c)
    try:
        print("Testing qBittorrent and autobrr…")
        print("qBittorrent", bountix.qb.call("app/version"))
        bountix.filters(bountix.autobrr("filters"))
        bountix.releases(bountix.autobrr("release?limit=1"))
        clients = bountix.clients(bountix.autobrr("downloaders"))
    except Exception:
        raise SystemExit("Cannot verify both APIs. Check the service addresses, passwords and token scopes. No configuration saved.")
    if not clients and input("Register this qBittorrent account as a download client in autobrr? [y/N] ").lower() == "y":
        try:
            bountix.autobrr("downloaders", dict(name="Bountix", type="QBITTORRENT", enabled=True,
                host=qb, port=0, tls=qb.startswith("https:"), tls_skip_verify=False, username=user,
                password=password, settings={"basic": dict(auth=True, username=user, password=password)}), "POST")
            clients = bountix.clients(bountix.autobrr("downloaders"))
        except Exception:
            print("Could not register qBittorrent. Check Download Clients in autobrr.")
    if not clients:
        print("Add or enable qBittorrent in autobrr before creating filters.")
    os.umask(0o077)
    temp = bountix.CONFIG.with_suffix(".new")
    temp.write_text(json.dumps(c, indent=2))
    temp.chmod(0o600)
    temp.replace(bountix.CONFIG)
    print("Saved. Dashboard address", origin)


if __name__ == "__main__":
    configure()
