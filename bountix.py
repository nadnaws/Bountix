"""Bountix. One local dashboard for qBittorrent and autobrr. Python 3.11+."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
from urllib.parse import parse_qs
import shutil
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent
CONFIG = Path(os.environ.get("BOUNTIX_CONFIG", "/etc/bountix/config.json"))
sys.path.insert(0,str(ROOT))
from torrentleech import TorrentLeech, Invalid, ID, limits
import storage
import updater

rss = None
cfg = {}
lock = threading.RLock()
sessions = {}
attempts = []


class BadInput(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(url, method="GET", data=None, headers=None):
    req = Request(url, data=data, headers=headers or {}, method=method)
    with build_opener(ProxyHandler({}), NoRedirect).open(req, timeout=5) as r:
        raw = r.read(32 * 1024 * 1024 + 1)
        if len(raw) > 32 * 1024 * 1024:
            raise ValueError("Response too large")
        return raw, r.headers


def autobrr(path, payload=None, method="GET"):
    token = cfg.get("tracker_token") if path in ("irc","indexer") else None
    headers = {"X-API-Token": token or cfg["token"], "Content-Type": "application/json"}
    raw, _ = fetch(cfg["auto"] + "/api/" + path, method,
                   json.dumps(payload).encode() if payload is not None else None, headers)
    return json.loads(raw) if raw.strip() and (method == "GET" or (path == "filters" and method == "POST")) else None


class Qbit:
    def __init__(self):
        self.cookie = ""
        self.modern = None
        self.next_login = 0
        self.guard = threading.RLock()

    def call(self, path, fields=None, file=None):
        with self.guard:
            host = cfg["qb"]
            base = host + "/api/v2/"
            headers = {"Referer": host + "/", "Origin": host}
            if not self.cookie:
                if time.monotonic() < self.next_login:
                    raise ValueError("Login cooldown")
                self.next_login = time.monotonic() + 60
                form = urlencode(dict(username=cfg["user"], password=cfg["password"])).encode()
                msg, meta = fetch(base + "auth/login", "POST", form, headers)
                if msg.strip() != b"Ok." or not meta.get("Set-Cookie"):
                    raise ValueError("Check login")
                self.cookie = meta["Set-Cookie"].split(";", 1)[0]
                self.next_login = 0
            headers["Cookie"] = self.cookie
            data = None
            if fields is not None:
                data = urlencode(fields).encode()
            if path == "torrents/add":
                sep = secrets.token_hex(20)
                headers["Content-Type"] = "multipart/form-data; boundary=" + sep
                field = ('name="torrents"; filename="upload.torrent"\r\nContent-Type: application/x-bittorrent'
                         if file else 'name="urls"')
                data = (f"--{sep}\r\nContent-Disposition: form-data; {field}\r\n\r\n".encode()
                        + (file or fields["urls"].encode()) + b"\r\n")
                for name, value in (fields or {}).items():
                    if name in ("tags","ratioLimit","seedingTimeLimit","inactiveSeedingTimeLimit"):
                        data += (f'--{sep}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n').encode()
                data += f"--{sep}--\r\n".encode()
            try:
                raw, _ = fetch(base + path, "GET" if data is None else "POST", data, headers)
            except HTTPError as exc:
                if exc.code in (401, 403):
                    self.cookie = ""
                raise
            if data is None:
                return raw.decode().strip() if path == "app/version" else json.loads(raw)
            if raw.strip().lower().startswith(b"fail"):
                raise BadInput("qBittorrent rejected the request.")
            if raw.startswith(b"{"):
                result = json.loads(raw)
                if result.get("failed_count") or result.get("errors") or result.get("failed"):
                    raise BadInput("qBittorrent could not add the torrent.")

    def action(self, op, key, *, delete_files=False, added=None):
        if not re.fullmatch(r"[0-9A-Fa-f]{40}|[0-9A-Fa-f]{64}", key):
            raise BadInput("Invalid torrent ID.")
        if type(delete_files) is not bool or (delete_files and op != "remove"):
            raise BadInput("Invalid file deletion choice.")
        if op == "remove":
            # A stale panel must not delete data belonging to a re-added transfer.
            if delete_files:
                if type(added) is not int or added <= 0:
                    raise BadInput("Reopen the transfer before deleting files.")
                rows = self.call("torrents/info?hashes=" + key)
                if (not isinstance(rows, list) or len(rows) != 1
                        or rows[0].get("hash", "").lower() != key.lower()
                        or rows[0].get("added_on") != added):
                    raise BadInput("This transfer changed. Reopen it before deleting files.")
                selection([dict(hash=key,added=added)],True,self)
            return self.call("torrents/delete", {"hashes": key, "deleteFiles": "true" if delete_files else "false"})
        if self.modern is None:
            version = self.call("app/version").lstrip("v").split(".")[0]
            self.modern = int(version) >= 5
        route = ("stop" if op == "pause" else "start") if self.modern else op
        return self.call("torrents/" + route, {"hashes": key})


qb = Qbit()


def status(s, progress):
    if s.startswith(("paused", "stopped")):
        return "Paused"
    if s in ("error", "missingFiles"):
        return "Error"
    for prefix, label in (("checking", "Checking"), ("queued", "Queued"),
                          ("moving", "Moving"), ("allocating", "Allocating")):
        if s.startswith(prefix):
            return label
    return "Seeding" if progress >= 1 else "Downloading"


def as_list(value):
    if isinstance(value, dict):
        value = value.get("data", value.get("releases", value.get("filters", value.get("downloaders", []))))
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("Unknown API response")
    return value


def releases(rows):
    output = []
    for r in as_list(rows):
        actions = r.get("action_status") or []
        index = r.get("indexer") or {}
        tracker = index.get("name", index.get("identifier", "")) if isinstance(index, dict) else index
        for a in actions or [{}]:
            status_code = a.get("status") or r.get("push_status") or r.get("filter_status", "")
            result = {"PUSH_APPROVED": "Approved", "PUSH_REJECTED": "Rejected",
                      "PUSH_ERROR": "Error", "FILTER_REJECTED": "Rejected"}.get(status_code, "Pending")
            output.append(dict(name=r.get("name") or r.get("torrent_name") or "Untitled",
                               filter=a.get("filter") or r.get("filter") or "",
                               time=r.get("timestamp"), status=result, tracker=tracker,
                               clientType=a.get("type", "")))
    return output


def filters(rows):
    return [dict(id=int(f["id"]), name=f["name"], enabled=bool(f.get("enabled")),
                 match=f.get("match_releases") or "",
                 tags=[s.strip() for a in f.get("actions") or []
                       for s in (a.get("tags") or "").split(",") if s.strip().startswith("bountix-")])
            for f in as_list(rows)]


def clients(rows):
    return [dict(id=int(c["id"]), name=c["name"]) for c in as_list(rows)
            if c.get("type") == "QBITTORRENT" and c.get("enabled")]


def join(torrents, rules, recent):
    names = Counter(t.get("name") for t in torrents.values())
    tags, approvals = defaultdict(list), defaultdict(list)
    for rule in rules:
        for tag in rule["tags"]:
            tags[tag].append(rule["name"])
    for r in recent:
        if r["status"] == "Approved" and r["clientType"] == "QBITTORRENT" and r["filter"]:
            try:
                when = datetime.fromisoformat(r["time"]).timestamp()
                approvals[r["name"]].append((when, r["filter"]))
            except (ValueError, TypeError):
                pass
    output = []
    for key, t in torrents.items():
        name = t.get("name") or "Untitled"
        added = t.get("added_on", 0)
        linked = [n for tag in (t.get("tags") or "").split(",") for n in tags.get(tag.strip(), [])]
        inferred = [n for when, n in approvals.get(name, []) if abs(when-added) <= 180]
        rule = source = ""
        if len(linked) == 1:
            rule, source = linked[0], "Tag"
        elif not linked and len(inferred) == 1 and names[name] == 1:
            rule, source = inferred[0], "Inferred"
        try:
            tracker = urlsplit(t.get("tracker") or "").hostname or ""
        except ValueError:
            tracker = ""
        progress = t.get("progress", 0)
        output.append(dict(hash=key, name=name, size=t.get("size", 0), progress=progress,
                           state=status(t.get("state", ""), progress), tracker=tracker,
                           downLimit=max(0,t.get("dl_limit",0))//1024, upLimit=max(0,t.get("up_limit",0))//1024,
                           down=t.get("dlspeed", 0), up=t.get("upspeed", 0),
                           ratio=t.get("ratio", -1), uploaded=t.get("uploaded", 0),
                           downloaded=t.get("downloaded", 0), added=added,
                           seed=t.get("seeding_time", 0), filter=rule, source=source))
    return sorted(output, key=lambda t: -t["added"])


def state():
    errors = []
    jobs = {
        "sync": lambda: qb.call("sync/maindata?rid=0"),
        "filters": lambda: filters(autobrr("filters")),
        "releases": lambda: releases(autobrr("release?limit=100")),
        "clients": lambda: clients(autobrr("downloaders")),
    }
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = {key: pool.submit(fn) for key, fn in jobs.items()}
        res = {}
        for key, task in tasks.items():
            try:
                res[key] = task.result()
            except Exception:
                errors.append(("qBittorrent" if key == "sync" else "autobrr " + key) + " unavailable")
    sync = res.get("sync") or {}
    stats = sync.get("server_state") or {}
    rules, recent = res.get("filters", []), res.get("releases", [])
    total = None
    if cfg.get("storage"):
        try:
            total = shutil.disk_usage(cfg["storage"]).total
        except OSError:
            errors.append("Storage path unavailable")
    torrents = sync.get("torrents") or {}
    summaries = join(torrents, rules, recent)
    info = {}
    if rss:
        info, logs = rss.inspect(torrents,summaries)
        managed = {r.get("fid") for r in [info,*info.get("rules",[])]}
        rules = [r for r in rules if r["id"] not in managed]
        recent = sorted(recent + logs, key=lambda r:r.get("time") or "",reverse=True)
        if info["error"]:
            errors.append(info["error"])
    return dict(torrents=summaries, rss=info, managedDisk=bool(os.environ.get("BOUNTIX_DOWNLOADS")),
                downLimit=max(0,stats.get("dl_rate_limit",0))//1024,
                upLimit=max(0,stats.get("up_rate_limit",0))//1024,
                filters=rules, releases=recent, clients=res.get("clients", []),
                down=stats.get("dl_info_speed"), up=stats.get("up_info_speed"),
                uploaded=stats.get("alltime_ul"), downloaded=stats.get("alltime_dl"),
                free=stats.get("free_space_on_disk"), total=total, errors=errors,
                qb="sync" in res, auto="filters" in res and "releases" in res,
                links=cfg.get("links", {}))


def selection(items, erase=False, client=qb):
    if not isinstance(items,list) or not 1<=len(items)<=100 or type(erase)!=bool:
        raise BadInput("Select 1 to 100 transfers.")
    rows = client.call("torrents/info")
    live = {t["hash"]:t for t in rows}
    keys = []
    if erase:
        storage.ownership(rows)
    for item in items:
        key = item["hash"]
        if (not ID.fullmatch(key) or key in keys or key not in live or type(item["added"])!=int
                or item["added"]<=0 or item["added"]!=live[key].get("added_on")):
            raise BadInput("Transfers changed. Refresh your selection.")
        if erase:
            path = Path(live[key]["content_path"])
            for other,t in live.items():
                other_path = Path(t["content_path"])
                if other!=key and (other_path==path or path in other_path.parents or other_path in path.parents):
                    raise BadInput("Another torrent uses this path. Keep the files.")
        keys.append(key)
    return "|".join(keys)


def bulk(p):
    op, items = p["action"],p["items"]
    erase = p.get("deleteFiles",False)
    keys = selection(items,erase)
    if op=="remove":
        qb.call("torrents/delete",{"hashes":keys,"deleteFiles":"true" if erase else "false"})
    elif op in ("pause","resume"):
        modern = int(qb.call("app/version").lstrip("v").split(".")[0])>=5
        route = {"pause":"stop","resume":"start"}[op] if modern else op
        qb.call("torrents/"+route,{"hashes":keys})
    elif op=="target":
        limits(p)
        with rss.lock,rss.db() as db:
            for item in items:
                if not db.execute("""UPDATE tasks SET target=?,hours=?,enabled=1
                        WHERE hash=? AND tag=? AND added=? AND client=?""",
                        (p["target"],p["hours"],item["hash"],item["tag"],item["added"],rss.client)).rowcount:
                    raise BadInput("Select only managed TorrentLeech transfers.")
    else:
        raise BadInput("Unknown bulk action.")


def upload_check(item=None):
    """Only return rate controls and counts. Never forward preferences, peer IPs or tracker URLs."""
    with qb.guard:
        prefs = qb.call("app/preferences")
        info = qb.call("transfer/info")
        mode = qb.call("transfer/speedLimitsMode")
        current = qb.call("transfer/uploadLimit")
        if mode not in (0,1) or type(current)!=int:
            raise BadInput("qBittorrent did not report the active upload profile.")
        report = dict(active=max(0,current),alternative=bool(mode),
                      connection=info.get("connection_status","unknown"),
                      speed=info.get("up_info_speed"),port=prefs.get("listen_port"),
                      scheduled=prefs.get("scheduler_enabled"),queue=prefs.get("queueing_enabled"),
                      slots=prefs.get("max_uploads"),torrentSlots=prefs.get("max_uploads_per_torrent"),
                      maxSeeding=prefs.get("max_active_uploads"),maxActive=prefs.get("max_active_torrents"),
                      normal=prefs.get("up_limit"),alternate=prefs.get("alt_up_limit"))
        if item is not None:
            key,added = item["hash"],item["added"]
            if not ID.fullmatch(key) or type(added)!=int or added<=0:
                raise BadInput("Invalid transfer.")
            rows=qb.call("torrents/info?hashes="+key)
            if len(rows)!=1 or rows[0]["hash"]!=key or rows[0]["added_on"]!=added:
                raise BadInput("Transfer changed. Select it again.")
            row=rows[0]
            report.update(torrent=max(0,row["up_limit"]),peers=row.get("num_leechs"),
                          swarm=row.get("num_incomplete"),seeds=row.get("num_seeds"),
                          state=row["state"],torrentSpeed=row.get("upspeed"))
        return report


def clear_upload(p):
    # Only lift the cap currently displayed. A profile switch or re-add invalidates the request.
    if p.get("scope") not in ("global","torrent") or type(p.get("expected"))!=int or p["expected"]<=0:
        raise BadInput("Check upload limits again.")
    torrent = p["scope"]=="torrent"
    item = p if torrent else None
    field = "torrent" if torrent else "active"
    with qb.guard:
        before = upload_check(item)
        if before[field]!=p["expected"] or (not torrent and before["alternative"] is not p.get("alternative")):
            raise BadInput("Upload settings changed. Check again.")
        if torrent:
            qb.call("torrents/setUploadLimit",dict(hashes=p["hash"],limit=0))
        else:
            qb.call("transfer/setUploadLimit",dict(limit=0))
        after = upload_check(item)
        if after[field] or before["alternative"]!=after["alternative"]:
            raise BadInput("Could not verify the new limit. Recheck the active profile.")
        return after


def upload_summary():
    report = upload_check()
    rows = qb.call("torrents/info")
    report.update(transfers=len(rows),capped=sum(t["up_limit"]>0 for t in rows),
                  queuedSeeds=sum(t["state"]=="queuedUP" for t in rows),
                  connectedLeechers=sum(max(0,t.get("num_leechs",0)) for t in rows))
    return report


def speed(p):
    values = (p["downLimit"],p["upLimit"])
    if any(type(v)!=int or not 0<=v<=2097151 for v in values):
        raise BadInput("Use whole KiB/s or zero for unlimited.")
    if p.get("scope")=="global":
        path, args = "transfer/",{}
    elif p.get("scope")=="torrent":
        path, args = "torrents/",dict(hashes=selection([p]))
    else:
        raise BadInput("Choose a scope.")
    for direction,v in zip(("Download","Upload"),values):
        qb.call(path+"set"+direction+"Limit",dict(args,limit=v*1024))


def change(op, p):
    if op=="uploadOnly":
        return rss.upload_only(p)
    if op=="speed":
        return speed(p)
    if op=="bulk":
        return bulk(p)
    if op=="racing":
        return rss.racing(p)
    if op=="guard":
        if type(p["reserve"])!=int:
            raise BadInput("Select a storage reserve.")
        return rss.monitor(p["reserve"])
    if op=="deleteFiles":
        return storage.delete(os.environ.get("BOUNTIX_DOWNLOADS"),qb,p)
    if op == "torrentleech":
        rss.setup(p)
    elif op == "cleanup":
        rss.edit(p)
    elif op in ("pause", "resume", "remove"):
        qb.action(op, str(p.get("hash", "")), delete_files=p.get("deleteFiles", False),
                  added=p.get("added"))
    elif op == "add":
        magnet, content = p.get("magnet", ""), p.get("content", "")
        if bool(magnet) == bool(content):
            raise BadInput("Choose one torrent source.")
        if magnet:
            if len(magnet) > 16384 or not re.fullmatch(r"magnet:\?[^\s]*\bxt=urn:bt(?:ih|mh):[a-z0-9]+[^\s]*", magnet, re.I):
                raise BadInput("Invalid magnet.")
            qb.call("torrents/add", {"urls": magnet})
        else:
            blob = base64.b64decode(content, validate=True)
            if len(blob) > 8388608 or not blob.startswith(b"d") or not blob.endswith(b"e"):
                raise BadInput("Invalid torrent file.")
            qb.call("torrents/add", file=blob)
    elif op == "toggle":
        if type(p["id"]) is not int or p["id"] <= 0 or type(p["enabled"]) is not bool:
            raise BadInput("Invalid toggle.")
        if rss and any(rss.current(i).get("fid")==p["id"] for i in rss.rule_ids()):
            raise BadInput("Use the TorrentLeech rule to change this filter.")
        autobrr(f'filters/{p["id"]}/enabled', {"enabled": p["enabled"]}, "PUT")
    elif op == "new":
        name, pattern = p["name"].strip(), p["match"].strip()
        if not 0 < len(name) <= 70 or not 0 < len(pattern) <= 250 or any(
                not re.search(r"[\w]", part) for part in pattern.split(",")):
            raise BadInput("Use a specific pattern for each match.")
        if p["client"] not in [c["id"] for c in clients(autobrr("downloaders"))]:
            raise BadInput("Select an enabled qBittorrent client.")
        if any(r["name"].casefold() == name.casefold() for r in filters(autobrr("filters"))):
            raise BadInput("Filter name already exists.")
        action = dict(name="Send to qBittorrent", type="QBITTORRENT", enabled=True,
                      client_id=int(p["client"]), tags="bountix-" + secrets.token_hex(8))
        autobrr("filters", dict(name=name, enabled=False, match_releases=pattern, use_regex=False,
                                resolutions=[], codecs=[], sources=[], origins=[], containers=[],
                                actions=[action]), "POST")
    else:
        raise BadInput("Unknown action.")


def verifier(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()


def login(password):
    with lock:
        now = time.monotonic()
        attempts[:] = [t for t in attempts if t > now-60]
        if len(attempts) >= 6:
            raise BadInput("Too many attempts. Wait one minute.")
        attempts.append(now)
        if not hmac.compare_digest(verifier(password, cfg["salt"]), cfg["verifier"]):
            return None
        attempts.clear()
        for key in list(sessions):
            if sessions[key] <= now:
                del sessions[key]
        token = secrets.token_urlsafe(32)
        sessions[token] = now + 43200
        return token


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, status, value, cookie=None):
        html = isinstance(value, bytes)
        body = value if html else json.dumps(value, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", ("text/html" if html else "application/json") + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'sha256-" + SCRIPT_HASH +
                         "'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        if cookie is not None:
            attrs = "; Path=/; HttpOnly; SameSite=Strict"
            if cfg["origin"].startswith("https:"):
                attrs += "; Secure"
            self.send_header("Set-Cookie", "bountix_session=" + cookie + attrs + ("; Max-Age=43200" if cookie else "; Max-Age=0"))
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self):
        self.connection.settimeout(15)
        origin = cfg["origin"]
        if self.headers.get("Host") != urlsplit(origin).netloc or self.headers.get("Origin", origin) != origin:
            return self.send(403, {"error": "Use the configured dashboard address."})
        post = self.command == "POST"
        if self.path == "/" and not post:
            return self.send(200, HTML)
        download = not post and self.path.startswith("/api/file?")
        if (self.headers.get("X-Bountix") != "1" and not download) or not self.path.startswith("/api/"):
            return self.send(404, {"error": "Unknown route."})
        op = self.path[5:]
        token = SimpleCookie(self.headers.get("Cookie", "")).get("bountix_session")
        token = token.value if token else ""
        authenticated = sessions.get(token, 0) > time.monotonic()
        if op == "session" and not post:
            return self.send(200, dict(ok=authenticated))
        if post:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= (12000000 if op == "add" and authenticated else 32768):
                raise BadInput("Invalid request size.")
            if self.headers.get_content_type() != "application/json":
                raise BadInput("JSON required.")
            p = json.loads(self.rfile.read(n))
            if not isinstance(p, dict):
                raise BadInput("Invalid body.")
            if op == "login":
                result = login(p["password"])
                if not result:
                    return self.send(401, dict(error="Incorrect password."))
                return self.send(200, dict(ok=True), result)
        if not authenticated:
            return self.send(401, dict(error="Sign in again."))
        if download:
            args = parse_qs(urlsplit(self.path).query,max_num_fields=2)
            return storage.stream(self,os.environ.get("BOUNTIX_DOWNLOADS"),args["path"][0],args["stamp"][0])
        if op=="update":
            if not post:
                return self.send(200,dict(state=updater.status()))
            if p:
                raise BadInput("Updates only support the official dashboard.")
            try:
                started = updater.request()
            except OSError:
                raise BadInput("Updater unavailable. Run the terminal update once.") from None
            if not started:
                raise BadInput("An installation is already running.")
            return self.send(202,dict(state="running"))
        if post and op=="uploadCheck":
            return self.send(200,upload_check(p or None))
        if post and op=="clearUpload":
            return self.send(200,clear_upload(p))
        if not post and op=="storage":
            return self.send(200,storage.scan(os.environ.get("BOUNTIX_DOWNLOADS"),qb))
        if not post and op=="history":
            return self.send(200,rss.history())
        if not post and op == "state":
            return self.send(200, state())
        if not post:
            return self.send(405, dict(error="POST required."))
        if op == "logout":
            sessions.pop(token, None)
            return self.send(200, dict(ok=True), "")
        change(op, p)
        return self.send(200, dict(ok=True))

    def do_GET(self):
        try:
            self.handle_request()
        except (BadInput, Invalid) as e:
            self.send(400, dict(error=str(e)))
        except (KeyError, TypeError, ValueError, AttributeError):
            self.send(400, dict(error="Invalid input or unexpected service response."))
        except Exception:
            self.send(502, dict(error="Service request failed. Check credentials and permissions."))

    do_POST = do_GET


HTML = (ROOT / "index.html").read_bytes()
SCRIPT_HASH = base64.b64encode(hashlib.sha256(HTML.split(b"<script>")[1].split(b"</script>")[0]).digest()).decode()

if __name__ == "__main__":
    cfg.update(json.loads(CONFIG.read_text()))
    if sys.argv[1:]==["--upload-check"]:
        print(json.dumps(upload_summary(),indent=2))
        sys.exit(0)
    print("Bountix listening on loopback, port 8787", flush=True)
    server = ThreadingHTTPServer(("127.0.0.1", 8787), Handler)
    rss = TorrentLeech(Path(os.environ.get("STATE_DIRECTORY","/var/lib/bountix")) / "rss.sqlite3",
              qb, autobrr, cfg["qb"]+"|"+cfg["user"])
    threading.Thread(target=rss.run, daemon=True).start()
    server.serve_forever()
