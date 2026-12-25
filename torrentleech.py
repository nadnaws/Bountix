"""Manage a native autobrr IRC filter and keep cleanup local to qBittorrent."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
import re
import secrets
import sqlite3
import threading
import time
from urllib.error import HTTPError

FILTER_NAMES = {"freeleech": "TorrentLeech · Freeleech", "all": "TorrentLeech · All new torrents"}
MANAGED = "TorrentLeech · Managed"
SERVER = "irc.torrentleech.org"
CHANNEL = "#tlannounces"
MACRO = "{{.TorrentID}}"
ID = re.compile(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?")
RATIO = "Select a positive ratio up to 9998 and a nonnegative minimum seed time."


class Invalid(Exception):
    pass


def limits(p):
    r, h = p.get("target"), p.get("hours", 0)
    if not all(type(n) in (float, int) and math.isfinite(n) for n in (r, h)):
        raise Invalid(RATIO)
    if not 0 < r <= 9998 or not 0 <= h <= 87600:
        raise Invalid(RATIO)
    return r, h


def key_from(value):
    match = re.fullmatch(r"(?:https://rss\.torrentleech\.org/)?([A-Fa-f0-9]{20})/?", value.strip())
    if not match:
        raise Invalid("Use the 20-character TorrentLeech RSS key without brackets.")
    return match[1]


def items(result):
    if isinstance(result, dict):
        result = result.get("data")
    if not isinstance(result, list):
        raise Invalid("Unexpected response from autobrr. Check your version and permissions.")
    return result


def one(result):
    if isinstance(result, dict):
        return result.get("data", result)
    raise Invalid("autobrr did not return the saved settings.")


def find_indexer(rows):
    found = [i for i in items(rows) if i.get("identifier") == "torrentleech"
             and i.get("implementation") == "irc" and not i.get("archived")]
    if len(found) > 1:
        raise Invalid("Multiple TorrentLeech IRC indexers found. Resolve duplicates in autobrr.")
    return found[0] if found else None


def network(rows):
    found = [n for n in items(rows) if n.get("server","").lower() == SERVER]
    if len(found) > 1:
        raise Invalid("Multiple TorrentLeech networks found. Check IRC in autobrr.")
    return found[0] if found else None


def channel(net):
    return next((c for c in net.get("channels") or []
                 if c.get("name","").lower() == CHANNEL and c.get("enabled")), None)


def smart(p):
    low, high, count = [p.get(k,0) for k in ("minMB","maxMB","daily")]
    categories = p.get("categories","").strip()
    if not all(type(v)==int and 0<=v<=100000000 for v in (low,high,count)) or count>10000 or (high and low>high):
        raise Invalid("Check minimum, maximum and daily limit.")
    if len(categories)>300 or (categories and any(not x.strip() or not re.fullmatch(
            r"[\w *?&/().+:-]+",x) for x in categories.split(","))):
        raise Invalid("Enter category names separated by commas.")
    return dict(min_size=f"{low}MB" if low else "",max_size=f"{high}MB" if high else "",
                match_categories=categories,max_downloads=count,max_downloads_unit="DAY",
                max_downloads_period=1,max_downloads_window_type="FIXED")


def deletion(p):
    value = p.get("deleteFiles",False)
    if type(value)!=bool:
        raise Invalid("Select a valid cleanup choice.")
    return value


def native_filter():
    # Omitted slices become SQL NULL on autobrr's SQLite backend.
    fields = ("origins except_origins bonus resolutions codecs sources containers match_hdr "
              "except_hdr match_other except_other match_release_types formats quality media "
              "match_language except_language").split()
    return dict(name=FILTER_NAMES["freeleech"],enabled=False,freeleech=True,announce_types=["NEW"],
                **{field:[] for field in fields})


def action_for(prefix, client):
    return dict(name="Send to qBittorrent", type="QBITTORRENT", enabled=True,
                client_id=client, tags=prefix+MACRO, reannounce_delete=False)


def check_filter(f, rule):
    idx, actions = f.get("indexers") or [], f.get("actions") or []
    scope = rule.get("scope", "freeleech")
    # autobrr 1.94 omits false on readback. A freeleech-only rule still requires explicit True.
    if (f.get("id") != rule["fid"] or f.get("name") != FILTER_NAMES[scope]
            or f.get("freeleech", False) is not (scope == "freeleech")
            or f.get("freeleech_percent") or f.get("announce_types") != ["NEW"]
            or len(idx) != 1 or idx[0].get("id") != rule["idx"]
            or idx[0].get("identifier") != "torrentleech"
            or len(actions) != 1 or actions[0].get("type") != "QBITTORRENT"
            or actions[0].get("enabled") is not True or actions[0].get("reannounce_delete")
            or actions[0].get("client_id") != rule["downloader"]
            or actions[0].get("tags") != rule["prefix"]+MACRO):
        raise Invalid("Check the TorrentLeech filter in autobrr. Verify its download scope, IRC indexer and tagged qBittorrent action.")


def ready(t, target, hours):
    r = t.get("ratio")
    return (t.get("state") in ("uploading","stalledUP","forcedUP","pausedUP","stoppedUP","queuedUP")
            and t.get("progress") == 1 and t.get("amount_left", 0) == 0
            and t.get("downloaded", 0) > 0 and t.get("uploaded", 0) > 0
            and type(r) in (float, int) and math.isfinite(r) and target <= r < 9999
            and t.get("seeding_time", 0) >= hours*3600)


class TorrentLeech:
    def __init__(self, path, qb, autobrr, client):
        self.path, self.qb, self.autobrr = path, qb, autobrr
        self.client = hashlib.sha256(client.encode()).hexdigest()
        self.lock = threading.RLock()
        self.setup_lock = threading.Lock()
        self.partial_missing = {}
        self.failure = self.monitor_error = ""
        self.status = {}
        self.refresh_at = 0
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS native (
                    id INTEGER PRIMARY KEY CHECK(id=1), client TEXT, fid INTEGER,
                    idx INTEGER, downloader INTEGER, prefix TEXT, since INTEGER,
                    target REAL, hours REAL, installed INTEGER);
                CREATE TABLE IF NOT EXISTS partial (
                    client TEXT, hash TEXT, added INTEGER, progress REAL, size INTEGER, priorities TEXT,
                    PRIMARY KEY(client,hash,added));
                CREATE TABLE IF NOT EXISTS claimed (tag TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS tasks (
                    tag TEXT PRIMARY KEY, client TEXT, hash TEXT, added INTEGER, target REAL,
                    hours REAL, number TEXT, created REAL, enabled INTEGER);
                CREATE TABLE IF NOT EXISTS options(client TEXT PRIMARY KEY, prefs TEXT);
                CREATE TABLE IF NOT EXISTS erase(tag TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS history(client TEXT, day TEXT, down INTEGER, up INTEGER,
                    PRIMARY KEY(client,day));
                CREATE TABLE IF NOT EXISTS counters(client TEXT PRIMARY KEY, down INTEGER, up INTEGER);
                CREATE TABLE IF NOT EXISTS log (at REAL, name TEXT, status TEXT);
            """)
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rule'").fetchone():
                # Never reuse the private feed credential or reactivate an old poller on rollback.
                db.execute("UPDATE rule SET active=0")
                db.execute("""INSERT OR IGNORE INTO native (id,client,target,hours,installed)
                              SELECT 1,?,target,hours,0 FROM rule""",(self.client,))

    @contextmanager
    def db(self):
        con = sqlite3.connect(self.path,timeout=8)
        con.row_factory = sqlite3.Row
        try:
            with con:
                yield con
        finally:
            con.close()

    def log(self, db, name, status):
        db.execute("INSERT INTO log VALUES(?,?,?)",(time.time(),name,status))
        db.execute("DELETE FROM log WHERE rowid NOT IN (SELECT rowid FROM log ORDER BY rowid DESC LIMIT 100)")

    def options(self):
        with self.db() as db:
            row = db.execute("SELECT prefs FROM options WHERE client=?",(self.client,)).fetchone()
            return json.loads(row[0]) if row else {}

    def update_options(self, **changes):
        prefs = dict(self.options(),**changes)
        with self.db() as db:
            db.execute("INSERT OR REPLACE INTO options VALUES(?,?)",(self.client,json.dumps(prefs)))
        self.refresh_at = 0

    def history(self):
        with self.db() as db:
            return [dict(row) for row in db.execute("""SELECT day,down,up FROM history WHERE client=?
                    AND day>=date('now','-89 days') ORDER BY day DESC""",(self.client,))]

    def record(self, stats):
        d,u = stats.get("alltime_dl"),stats.get("alltime_ul")
        if not all(type(x)==int and x>=0 for x in (d,u)):
            return
        with self.db() as db:
            old = db.execute("SELECT down,up FROM counters WHERE client=?",(self.client,)).fetchone()
            db.execute("INSERT OR REPLACE INTO counters VALUES(?,?,?)",(self.client,d,u))
            db.execute("""INSERT INTO history VALUES(?,date('now'),?,?)
                          ON CONFLICT(client,day) DO UPDATE SET down=down+excluded.down,up=up+excluded.up""",
                       (self.client,max(0,d-old[0]) if old else 0,max(0,u-old[1]) if old else 0))
            db.execute("DELETE FROM history WHERE day<date('now','-89 days')")

    @staticmethod
    def low(free, reserve):
        return bool(reserve and (type(free)!=int or free<reserve*1024**3))

    def monitor(self, reserve=None):
        if reserve is not None and (type(reserve)!=int or not 0<=reserve<=1000000):
            raise Invalid("Enter the reserve in whole GiB. Zero disables the guard.")
        with self.setup_lock:
            try:
                stats = self.qb.call("sync/maindata?rid=0")["server_state"]
            except Exception:
                stats = {}
            self.record(stats)
            prefs = self.options()
            if reserve is not None:
                self.update_options(reserve=reserve)
            else:
                reserve = prefs.get("reserve",0)
            rule = self.current()
            if rule.get("installed") and rule["client"]==self.client and (reserve or prefs.get("held")):
                hold = self.low(stats.get("free_space_on_disk"),reserve)
                if hold and self.details(rule).get("enabled"):
                    self.set_enabled(rule,False,rule["target"],rule["hours"])
                    self.update_options(held=True)
                elif not hold and prefs.get("held"):
                    self.set_enabled(rule,True,rule["target"],rule["hours"])
                    self.update_options(held=False)
            self.monitor_error = "" if stats else "Cannot read disk space or traffic counters."

    def current(self):
        with self.db() as db:
            row = db.execute("SELECT * FROM native").fetchone()
            return dict(row, scope=self.options().get("scope", "freeleech")) if row else {}

    def sources(self):
        return find_indexer(self.autobrr("indexer")), network(self.autobrr("irc"))

    def details(self, rule):
        f = one(self.autobrr(f'filters/{rule["fid"]}'))
        check_filter(f, rule)
        return f

    def configure_source(self, p):
        idx, net = self.sources()
        key = key_from(p["key"]) if p.get("key") else ""
        nick = p.get("nick", "").strip()
        if not net and not re.fullmatch("[a-zA-Z][a-zA-Z0-9_-]{1,29}",nick):
            raise Invalid("Enter an IRC bot nickname, for example username_bot.")
        if net and (not net.get("enabled") or not channel(net)):
            raise Invalid("Enable TorrentLeech IRC and #tlannounces in autobrr first.")
        if idx:
            if not idx.get("enabled"):
                raise Invalid("Enable the TorrentLeech IRC indexer in autobrr first.")
            if key:
                raise Invalid("An indexer already exists. Update its key in autobrr.")
        else:
            if not key:
                raise Invalid("Enter your current TorrentLeech RSS key.")
            self.autobrr("indexer", dict(name="TorrentLeech",identifier="torrentleech",
                enabled=True,implementation="irc",base_url="https://www.torrentleech.org/",
                settings={"rsskey":key}), "POST")
            idx = find_indexer(self.autobrr("indexer"))
            if not idx or not idx.get("enabled"):
                raise Invalid("Check the TorrentLeech indexer in autobrr.")
        if not net:
            self.autobrr("irc", dict(name="TorrentLeech.org",server=SERVER,port=7021,
                tls=True,tls_skip_verify=False,enabled=True,nick=nick,bouncer_replay=False,
                auth={"mechanism":"NICKSERV"},channels=[dict(name=CHANNEL,enabled=True)]), "POST")
        return idx["id"]

    def setup(self, p):
        with self.setup_lock, self.lock:
            try:
                self.save(p)
            except HTTPError as exc:
                if exc.code in (401,403):
                    raise Invalid("Check the autobrr key permissions for indexers, IRC and filters.") from None
                raise Invalid(f"autobrr returned HTTP {exc.code}. Check its indexer, IRC and filters.") from None
            finally:
                self.refresh_at = 0

    def save(self, p):
        enabled = p.get("enabled")
        if type(enabled) is not bool:
            raise Invalid("Select a filter state.")
        target,hours = limits(p)
        prefs = self.options()
        scope = p.get("scope", prefs.get("scope", "freeleech"))
        if not isinstance(scope, str) or scope not in FILTER_NAMES:
            raise Invalid("Choose Freeleech only or All new torrents.")
        settings = p.get("smart",prefs.get("smart",{}))
        if not isinstance(settings,dict):
            raise Invalid("Check the download limits.")
        fields = smart(settings)
        erase = deletion(p) if "deleteFiles" in p else prefs.get("deleteFiles",False)
        rule = self.current()
        if rule and rule["client"] != self.client:
            raise Invalid("qBittorrent account changed. Check the existing filter in autobrr.")
        if not rule.get("fid"):
            downloader = p.get("client")
            if type(downloader) is not int or not any(
                    c.get("id")==downloader and c.get("type")=="QBITTORRENT" and c.get("enabled")
                    for c in items(self.autobrr("downloaders"))):
                raise Invalid("Select an enabled qBittorrent client.")
            names = {v.casefold() for v in FILTER_NAMES.values()}
            if any(f.get("name","").casefold() in names for f in items(self.autobrr("filters"))):
                raise Invalid("An unlinked TorrentLeech filter exists. Review it in autobrr before creating another.")
            idx = self.configure_source(p)
            # autobrr 1.94 POST creates the row. PUT attaches the indexer and actions.
            created = one(self.autobrr("filters", native_filter(), "POST"))
            fid = created.get("id")
            if type(fid) is not int or fid < 1:
                raise Invalid("autobrr did not confirm the new filter ID.")
            with self.db() as db:
                db.execute("INSERT OR REPLACE INTO native VALUES(1,?,?,?,?,?,?,?,?,0)",
                           (self.client,fid,idx,downloader,"bountix-tl-"+secrets.token_hex(10)+"-",
                            int(time.time()),target,hours))
            rule = self.current()
        if not rule["installed"]:
            current = one(self.autobrr(f'filters/{rule["fid"]}'))
            if current.get("name") != FILTER_NAMES["freeleech"] or current.get("enabled"):
                raise Invalid("The new filter changed. Check it in autobrr.")
            if not current.get("actions") and not current.get("indexers"):
                body = dict(native_filter(), **fields, id=rule["fid"],indexers=[{"id":rule["idx"]}],
                            actions=[action_for(rule["prefix"],rule["downloader"])])
                self.autobrr(f'filters/{rule["fid"]}',body,"PUT")
            self.details(rule)
            with self.db() as db:
                db.execute("UPDATE native SET installed=1")
        # Reuse the original filter, action IDs and release tag. Never broaden a live rule.
        path = f'filters/{rule["fid"]}'
        f = one(self.autobrr(path))
        requested = dict(rule, scope=scope)
        try:
            check_filter(f, rule)
        except Invalid:
            # A previous PUT may have succeeded before we could record its readback.
            if f.get("enabled") is not False or scope == rule["scope"]:
                raise
            check_filter(f, requested)

        def matches(f):
            return all((f.get(k) or "")==(v or "") for k,v in fields.items()
                       if not k.startswith("max_downloads_") or fields["max_downloads"])

        if scope != rule["scope"] or ("smart" in p and not matches(f)):
            if f.get("enabled"):
                self.set_enabled(rule,False,rule["target"],rule["hours"])
            body = dict(native_filter(),**f)
            if "smart" in p:
                body.update(fields)
            body.update(name=FILTER_NAMES[scope],freeleech=scope=="freeleech",
                        enabled=False,indexers=[{"id":rule["idx"]}])
            self.autobrr(path,body,"PUT")
            saved = self.details(requested)
            if saved.get("enabled") is not False or ("smart" in p and not matches(saved)):
                raise Invalid("autobrr did not confirm the paused rule and download limits.")
            rule = requested
            self.update_options(scope=scope,held=False)
        hold = False
        if enabled and prefs.get("reserve"):
            free = self.qb.call("sync/maindata?rid=0")["server_state"].get("free_space_on_disk")
            hold = self.low(free,prefs["reserve"])
        self.set_enabled(rule,enabled and not hold,target,hours)
        self.update_options(smart={k:settings[k] for k in ("minMB","maxMB","daily","categories") if k in settings},
                            held=hold, deleteFiles=erase,
                            eraseAfter=prefs.get("eraseAfter",0) if prefs.get("deleteFiles") else int(time.time())+1)

    def set_enabled(self, rule, enabled, target, hours):
        path = f'filters/{rule["fid"]}'
        if enabled:
            f = self.details(rule)
            idx, net = self.sources()
            if (not idx or idx["id"]!=rule["idx"] or not idx.get("enabled")
                    or not net or not net.get("enabled") or not channel(net)):
                raise Invalid("Check the TorrentLeech indexer and #tlannounces in autobrr. Retry after IRC connects.")
            if not any(c.get("id")==rule["downloader"] and c.get("enabled") and c.get("type")=="QBITTORRENT"
                       for c in items(self.autobrr("downloaders"))):
                raise Invalid("The linked qBittorrent client is unavailable in autobrr.")
        else:
            f = one(self.autobrr(path))
            if f.get("name") != FILTER_NAMES[rule["scope"]]:
                raise Invalid("Filter name changed. Pause the filter in autobrr.")
        if f.get("enabled") is not enabled:
            self.autobrr(path+"/enabled",{"enabled":enabled},"PUT")
            if one(self.autobrr(path)).get("enabled") is not enabled:
                raise Invalid("autobrr did not confirm the filter change.")
        with self.db() as db:
            db.execute("UPDATE native SET target=?,hours=?",(target,hours))

    def status_info(self, rule):
        result = dict(enabled=False,live=False,hasIndexer=False,hasNetwork=False,
                      note="Connect TorrentLeech to autobrr for live IRC announcements.")
        try:
            if rule.get("installed"):
                f = self.details(rule)
                result["enabled"] = f.get("enabled") is True
            idx, net = self.sources()
            result.update(hasIndexer=bool(idx),hasNetwork=bool(net))
            if rule.get("fid") and not rule.get("installed"):
                result["note"] = "Setup incomplete. Save again to finish connecting the filter."
            elif rule.get("installed"):
                if not idx or not idx.get("enabled") or idx.get("id")!=rule["idx"]:
                    result["note"]="Check the TorrentLeech IRC indexer in autobrr."
                elif not result["enabled"]:
                    result["note"]="New downloads paused. Existing seeding targets still apply."
                elif not net or not net.get("connected") or not (channel(net) or {}).get("monitoring"):
                    result["note"]="Filter enabled. Waiting for #tlannounces. Check Settings → IRC in autobrr if this persists."
                else:
                    note = ("All matching new releases go to qBittorrent. Regular downloads can count against your ratio."
                            if rule["scope"] == "all" else "autobrr sends new freeleech releases directly to qBittorrent.")
                    result.update(live=True,note=note)
            elif rule:
                result["note"]="RSS polling retired. Your targets are saved. Set up IRC to resume new downloads."
        except Invalid as exc:
            result.update(note=str(exc),problem=True)
        except Exception:
            result.update(note="Cannot verify autobrr. Check its connection and indexer, IRC and filter permissions.",problem=True)
        return result

    def edit(self, p):
        enabled = p.get("enabled")
        if type(enabled) is not bool:
            raise Invalid("Select a cleanup mode.")
        with self.lock,self.db() as db:
            row = db.execute("SELECT * FROM tasks WHERE hash=? AND client=? AND tag=?",
                             (p["hash"],self.client,p["tag"])).fetchone()
            if not row:
                raise Invalid("No matching managed torrent.")
            r,h = limits(p) if enabled else (row["target"],row["hours"])
            if "deleteFiles" in p:
                db.execute("DELETE FROM erase WHERE tag=?",(row["tag"],))
                if deletion(p) and enabled:
                    db.execute("INSERT INTO erase VALUES(?)",(row["tag"],))
            db.execute("UPDATE tasks SET target=?,hours=?,enabled=? WHERE tag=?",
                       (r,h,enabled,row["tag"]))

    def upload_only(self, p):
        """Keep the torrent running, temporarily selecting no files for download."""
        key, added, enable = p.get("hash"), p.get("added"), p.get("enabled")
        if (not isinstance(key,str) or not ID.fullmatch(key) or type(added) is not int
                or added <= 0 or type(enable) is not bool):
            raise Invalid("Reopen this transfer and try again.")

        def live():
            rows = self.qb.call("torrents/info?hashes="+key)
            if len(rows)!=1 or rows[0]["hash"]!=key or rows[0]["added_on"]!=added:
                raise Invalid("This transfer changed. Refresh before editing it.")
            return rows[0]

        def priorities():
            files = self.qb.call("torrents/files?hash="+key)
            result = {}
            for f in files:
                index, priority = f.get("index"), f.get("priority")
                if (type(index) is not int or index<0 or str(index) in result
                        or type(priority) is not int or priority not in (0,1,6,7)):
                    raise Invalid("Cannot safely save this file selection.")
                result[str(index)] = priority
            if not result:
                raise Invalid("No files found. Wait for metadata and retry.")
            return result

        def apply(target):
            current = priorities()
            if current.keys()!=original.keys():
                raise Invalid("The file list changed. Check qBittorrent.")
            for priority in (0,1,6,7):
                ids = [i for i,v in target.items() if v==priority and current[i]!=v]
                if ids:
                    live()
                    self.qb.call("torrents/filePrio",dict(hash=key,id="|".join(ids),priority=priority))
            for _ in range(12):
                if priorities()==target:
                    return
                time.sleep(.1)
            raise Invalid("qBittorrent did not confirm the file priorities.")

        # Serialize with cleanup, removal and other edits. Commit the recovery
        # record before touching qBittorrent, so restart or timeout is recoverable.
        with self.lock, self.qb.guard:
            t = live()
            identity = (self.client,key,added)
            with self.db() as db:
                saved = db.execute("SELECT priorities FROM partial WHERE client=? AND hash=? AND added=?",
                                   identity).fetchone()
            if not enable and not saved:
                return
            if enable:
                if saved:
                    raise Invalid("Restore the saved file selection first.")
                if (t["state"] not in ("downloading","stalledDL","forcedDL") or not 0<t["progress"]<1
                        or t["amount_left"]<=0 or 2 not in self.qb.call("torrents/pieceStates?hash="+key)):
                    raise Invalid("Choose a running download with at least one verified piece.")
                prefs = self.qb.call("app/preferences")
                if prefs.get("autorun_enabled") or prefs.get("temp_path_enabled"):
                    raise Invalid("Check completion scripts and the incomplete folder in qBittorrent first. Upload only can trigger completion actions.")
                if prefs.get("max_ratio_act",0) != 0 or t.get("share_limit_action",0) not in (-1,0):
                    raise Invalid("Check qBittorrent's share limit action. Automatic removal could affect this partial transfer.")
                original = priorities()
                if not any(original.values()):
                    raise Invalid("No files are selected for download.")
                with self.db() as db:
                    db.execute("INSERT INTO partial VALUES(?,?,?,?,?,?)",
                               (*identity,t["progress"],t["size"],json.dumps(original)))
                try:
                    apply(dict.fromkeys(original,0))
                    for _ in range(20):
                        row = live()
                        if (row["amount_left"]==0 and row["size"]==0
                                and row["state"] in ("uploading","stalledUP","forcedUP")):
                            return
                        time.sleep(.1)
                except Exception:
                    pass  # Restore below, including after a partial or rejected update.
            else:
                original = json.loads(saved[0])
            try:
                apply(original)
                live()
            except Exception as exc:
                raise Invalid("File selection saved. Retry Restore download or check qBittorrent.") from exc
            with self.db() as db:
                db.execute("DELETE FROM partial WHERE client=? AND hash=? AND added=?",identity)
            if enable:
                raise Invalid("Upload only was unavailable. Original file selection restored.")

    def inspect(self, torrents, summaries):
        indexed = {t["hash"]:t for t in summaries}
        with self.db() as db:
            tasks = db.execute("SELECT * FROM tasks WHERE client=?",(self.client,)).fetchall()
            deleting = {x[0] for x in db.execute("SELECT tag FROM erase")}
            partial = db.execute("SELECT hash,added,progress,size FROM partial WHERE client=?",(self.client,)).fetchall()
            logs = db.execute("SELECT * FROM log ORDER BY at DESC LIMIT 60").fetchall()
        for saved in partial:
            t = indexed.get(saved["hash"])
            if not t or t.get("added")!=saved["added"]:
                continue
            raw = torrents[saved["hash"]]
            t["savedSelection"] = True
            if raw.get("size")==0:
                t.update(progress=saved["progress"],size=saved["size"])
                if raw.get("state") in ("uploading","stalledUP","forcedUP"):
                    t.update(state="Seeding",uploadOnly=True)
        for task in tasks:
            key = task["hash"]
            if key in indexed and self.same(task,torrents[key]):
                indexed[key].update(filter=MANAGED,source="qBittorrent tag",
                                    cleanup=dict(deleteFiles=task["tag"] in deleting,enabled=bool(task["enabled"]),tag=task["tag"],
                                                 target=task["target"],hours=task["hours"]))
        history = [dict(name=x["name"],status=x["status"],filter=MANAGED,tracker="TorrentLeech",
                        time=datetime.fromtimestamp(x["at"],timezone.utc).isoformat()) for x in logs]

        rule = self.current()
        if self.refresh_at <= time.monotonic():
            self.status = self.status_info(rule)
            self.refresh_at = time.monotonic()+8
        info = dict(self.status,configured=bool(rule.get("installed")),fid=rule.get("fid"),
                    target=rule.get("target"),hours=rule.get("hours",0),error=self.failure)
        info.update(self.options())
        info.setdefault("scope","freeleech")
        if info.get("held"):
            info.update(live=False,note="Storage guard paused new downloads. They resume when space recovers.")
        info["error"] = self.failure or self.monitor_error
        return info,history

    def adopt(self, rule, by_tag):
        # The filter expands TorrentID in its tag. Each tag binds once, even across restarts.
        prefs = self.options()
        pattern = re.compile(re.escape(rule["prefix"])+r"([0-9]{1,20})")
        with self.db() as db:
            for tag, matches in by_tag.items():
                match = pattern.fullmatch(tag)
                if not match or len(matches) != 1:
                    continue
                t = matches[0]
                if (not ID.fullmatch(t["hash"]) or t.get("added_on",0) < rule["since"]
                        or sum(s.strip().startswith("bountix-tl-") for s in t["tags"].split(","))!=1):
                    continue
                if db.execute("INSERT OR IGNORE INTO claimed VALUES(?)",(tag,)).rowcount:
                    if prefs.get("deleteFiles") and t["added_on"]>=prefs["eraseAfter"]:
                        db.execute("INSERT INTO erase VALUES(?)",(tag,))
                    db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,1)",
                        (tag,self.client,t["hash"],t["added_on"],rule["target"],rule["hours"],match[1],time.time()))

    @staticmethod
    def same(row,t):
        return (row["tag"] in [s.strip() for s in (t.get("tags") or "").split(",")]
                and row["added"] == t.get("added_on"))

    def cleanup(self):
        with self.lock:
            with self.db() as db:
                tasks = db.execute("SELECT * FROM tasks WHERE client=?",(self.client,)).fetchall()
                protected = set(map(tuple,db.execute("SELECT hash,added FROM partial WHERE client=?",(self.client,))))
            rule = self.current()
            linked = rule.get("installed") and rule["client"] == self.client
            if not tasks and not linked and not protected:
                self.failure=""
                return
            rows = self.qb.call("torrents/info")
            by_id,by_tag = {},{}
            for t in rows:
                by_id[t["hash"]] = t
                for s in (t.get("tags") or "").split(","):
                    if s.strip().startswith("bountix-tl-"):
                        by_tag.setdefault(s.strip(),[]).append(t)
            # qBittorrent can briefly return a partial or empty list on startup.
            # Drop confirmed replacements immediately, but allow ten minutes for
            # missing transfers to reappear before discarding their priorities.
            now = time.monotonic()
            missing = protected - {(t["hash"],t.get("added_on")) for t in rows}
            self.partial_missing = {pair:self.partial_missing.get(pair,now) for pair in missing}
            stale = [pair for pair,since in self.partial_missing.items()
                     if now-since >= 600 or by_id.get(pair[0],{}).get("added_on",0)>0]
            if stale:
                with self.db() as db:
                    db.executemany("DELETE FROM partial WHERE client=? AND hash=? AND added=?",
                                   [(self.client,k,a) for k,a in stale])
            if linked:
                self.adopt(rule,by_tag)
            blocked = False
            for row in tasks:
                tag = row["tag"]
                if not row["hash"]:
                    matches = by_tag.get(tag,[])
                    if not matches and time.time()-row["created"] < 600:
                        continue
                    with self.db() as db:
                        if (len(matches) == 1 and ID.fullmatch(matches[0]["hash"])
                                and row["created"]-2 <= matches[0].get("added_on",0) <= row["created"]+600):
                            t=matches[0]
                            db.execute("UPDATE tasks SET hash=?,added=? WHERE tag=?",(t["hash"],t["added_on"],tag))
                            self.log(db,t.get("name","RSS submission"),"Approved")
                        else:
                            db.execute("DELETE FROM tasks WHERE tag=?",(tag,))
                            self.log(db,"Unconfirmed add · #"+row["number"],"Error")
                    continue
                key = row["hash"]
                t = by_id.get(key)
                if not t or not self.same(row,t):
                    with self.db() as db:
                        db.execute("DELETE FROM tasks WHERE tag=?",(tag,))
                        db.execute("DELETE FROM erase WHERE tag=?",(tag,))
                    continue
                if (key,row["added"]) in protected:
                    continue
                if not row["enabled"] or len(by_tag.get(tag,[])) != 1 or not ready(t,row["target"],row["hours"]):
                    continue
                check = self.qb.call("torrents/info?hashes="+key)
                if (len(check) != 1 or check[0].get("hash") != key or not self.same(row,check[0])
                    or not ready(check[0],row["target"],row["hours"])):
                    continue
                with self.db() as db:
                    erase = bool(db.execute("SELECT 1 FROM erase WHERE tag=?",(tag,)).fetchone())
                if erase:
                    try:
                        self.qb.action("remove",key,delete_files=True,added=row["added"])
                    except Exception:
                        blocked = True
                        continue
                else:
                    self.qb.action("remove",key)
                remaining = self.qb.call("torrents/info?hashes="+key)
                if remaining:
                    continue
                with self.db() as db:
                    db.execute("DELETE FROM tasks WHERE tag=?",(tag,))
                    db.execute("DELETE FROM erase WHERE tag=?",(tag,))
                    self.log(db,t["name"]+(" · delete files" if erase else " · files kept")+" · ratio "+str(round(check[0]["ratio"],3)),"Removed")
            self.failure = "File cleanup blocked. Check shared paths and qBittorrent permissions." if blocked else ""

    def run(self):
        while True:
            try:
                self.monitor()
            except Exception:
                self.monitor_error = "Check storage guard and autobrr access."
            try:
                self.cleanup()
            except Exception:
                self.failure = "Cleanup check failed. Check qBittorrent access."
            time.sleep(60)
