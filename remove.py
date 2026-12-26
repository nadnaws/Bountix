"""Remove only installer-owned services. Never walk or remove a download tree."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import provision

ETC = Path("/etc/bountix")
UNITS = Path("/etc/systemd/system")
APP = Path("/opt/bountix")
CLI = Path("/usr/local/bin/bountix")
STATE = Path("/var/lib/bountix")
QB = Path("/var/lib/bountix-qb/.config/qBittorrent")
AUTO = Path("/var/lib/bountix-auto/config")
SITE = Path("/etc/nginx/sites-available/bountix")
ENABLED = Path("/etc/nginx/sites-enabled/bountix")
BACKUPS = Path("/var/backups/bountix")
FILES = ("updater.py", "storage.py", "index.html", "bountix.py", "configure.py", "provision.py", "torrentleech.py",
         "setup.sh", "autobrr", "autobrrctl")
SETTINGS = ("setup.json", "config.json", "config.new", "setup.pending", "config.pending", "installed")


def run(*args):
    subprocess.run(args, check=True)


def active(unit):
    return subprocess.run(["systemctl", "is-active", "--quiet", unit]).returncode == 0


def preflight():
    for path in (ETC, APP, CLI, BACKUPS, QB.parent, QB, AUTO, UNITS/"bountix.service"):
        if path.is_symlink():
            raise SystemExit(f"Unexpected link at {path}. Nothing changed.")
    if STATE.is_symlink() and STATE.resolve() != Path("/var/lib/private/bountix"):
        raise SystemExit("Unexpected Bountix state link. Nothing changed.")
    accounts = [n for n in ("bountix-auto", "bountix-qb") if provision.classify_service(n)]
    dashboard = UNITS/"bountix.service"
    if dashboard.exists() and "ExecStart=/usr/bin/python3 -I -B /opt/bountix/bountix.py" not in dashboard.read_text().splitlines():
        raise SystemExit("Custom dashboard unit. Nothing changed.")
    if CLI.exists() and b"/etc/bountix/config.json" not in CLI.read_bytes():
        raise SystemExit("Custom bountix command. Nothing changed.")
    units = []
    for name in ("bountix", *accounts):
        if (UNITS/(name + ".service.d")).exists():
            raise SystemExit(f"Custom service overrides for {name}. Nothing changed.")
        if (UNITS/(name + ".service")).is_file():
            units.append(name)
        elif active(name):
            raise SystemExit(f"Unrecognized active service {name}. Nothing changed.")
    proxy = (ETC/"https-managed").is_file()
    if proxy:
        if ENABLED.is_symlink():
            if ENABLED.resolve() != SITE.resolve():
                raise SystemExit("Custom nginx site link. Nothing changed.")
        elif ENABLED.exists():
            raise SystemExit("Custom nginx site. Nothing changed.")
        for site in [SITE, SITE.with_suffix(".http"), SITE.with_suffix(".new")]:
            if site.is_symlink() or (site.exists() and "root /var/www/bountix;" not in site.read_text()):
                raise SystemExit("Custom nginx configuration. Nothing changed.")
        if ENABLED.is_symlink():
            run("nginx", "-t")
    return accounts, units, proxy


def archive(src, backup):
    if not src.exists() and not src.is_symlink():
        return
    dest = backup / src.relative_to("/")
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if dest.exists() or dest.is_symlink():
        raise SystemExit(f"Backup path already occupied at {dest}.")
    shutil.move(str(src), str(dest))


def remove(action):
    if action not in ("reinstall", "uninstall"):
        raise SystemExit("Expected reinstall or uninstall.")
    accounts, units, proxy = preflight()
    evidence = units or any((ETC/f).exists() for f in SETTINGS) or (APP/"autobrr").exists()
    if not evidence and not accounts:
        print("No managed installation found.")
        return
    if not evidence and provision.RESET.exists():
        print("Bountix is already uninstalled.")
        return
    print("Stop " + (", ".join(units) or "the partial installation") + " and back up settings.")
    print("Downloads and qBittorrent queue data stay in place. Seeding stops during removal.")
    print("Dashboard settings, RSS rules, app passwords and autobrr filters move to a private backup.")
    if action == "reinstall":
        print("Setup will start again with new logins and no active automation rules.")
    if input(f"Type {action.upper()} to continue  ").strip() != action.upper():
        raise SystemExit("Cancelled. No changes made.")
    ETC.mkdir(mode=0o700, exist_ok=True)
    BACKUPS.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix="before-" + action + "-", dir=BACKUPS))
    print("Private backup", backup, flush=True)
    if proxy and ENABLED.is_symlink():
        ENABLED.unlink()
        try:
            run("nginx", "-t")
            if active("nginx"):
                run("systemctl", "reload", "nginx")
        except BaseException:
            ENABLED.symlink_to(SITE)
            raise
    if (UNITS/"bountix-update.socket").exists():
        run("systemctl","disable","--now","bountix-update.socket")
    for filename in ("bountix-update.socket","bountix-update@.service"):
        archive(UNITS/filename, backup)
    for name in units:
        run("systemctl", "disable", "--now", name + ".service")
        if active(name):
            raise SystemExit(f"{name} is still running. Settings left in place.")
    # Dashboard state uses systemd's DynamicUser private directory.
    if "bountix" in units or (ETC/"config.json").exists():
        for suffix in ("", "-shm", "-wal", "-journal"):
            archive(STATE/("rss.sqlite3" + suffix), backup)
    if "bountix-qb" in accounts:
        archive(QB/"qBittorrent.conf", backup)
        archive(QB/"qBittorrent.conf.bak", backup)
    if "bountix-auto" in accounts:
        archive(AUTO, backup)
    if proxy:
        for site in (SITE, SITE.with_suffix(".http"), SITE.with_suffix(".new")):
            archive(site, backup)
    # Leave account IDs and the proxy ownership flag for a later clean install.
    provision.save(provision.RESET, {"accounts": accounts, "backup": str(backup)})
    for filename in SETTINGS:
        archive(ETC/filename, backup)
    for name in units:
        archive(UNITS/(name + ".service"), backup)
    for filename in FILES:
        archive(APP/filename, backup)
    archive(CLI, backup)
    run("systemctl", "daemon-reload")
    print("Bountix removed. Keep the backup private. Ubuntu packages and certificates were retained.")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        remove(sys.argv[1])
    except (OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Removal stopped. Check the backup and service status before continuing. {exc}")
