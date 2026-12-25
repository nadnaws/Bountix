"""Manage a native autobrr IRC filter and keep cleanup local to qBittorrent."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import math
import re
import secrets
import sqlite3
import threading
import time
from urllib.error import HTTPError

LABEL = "TorrentLeech · Freeleech"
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


def native_filter():
    # Omitted slices become SQL NULL on autobrr's SQLite backend.
    fields = ("origins except_origins bonus resolutions codecs sources containers match_hdr "
              "except_hdr match_other except_other match_release_types formats quality media "
              "match_language except_language").split()
    return dict(name=LABEL,enabled=False,freeleech=True,announce_types=["NEW"],
                **{field:[] for field in fields})


def action_for(prefix, client):
    return dict(name="Send to qBittorrent", type="QBITTORRENT", enabled=True,
                client_id=client, tags=prefix+MACRO, reannounce_delete=False)


def check_filter(f, rule):
    idx, actions = f.get("indexers") or [], f.get("actions") or []
    if (f.get("id") != rule["fid"] or f.get("name") != LABEL or f.get("freeleech") is not True
            or f.get("freeleech_percent") or f.get("announce_types") != ["NEW"]
            or len(idx) != 1 or idx[0].get("id") != rule["idx"]
            or idx[0].get("identifier") != "torrentleech"
            or len(actions) != 1 or actions[0].get("type") != "QBITTORRENT"
            or actions[0].get("enabled") is not True or actions[0].get("reannounce_delete")
            or actions[0].get("client_id") != rule["downloader"]
            or actions[0].get("tags") != rule["prefix"]+MACRO):
        raise Invalid("Check the TorrentLeech filter in autobrr. Expected freeleech only, one IRC indexer and one tagged qBittorrent action.")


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
        self.failure = ""
        self.status = {}
        self.refresh_at = 0
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS native (
                    id INTEGER PRIMARY KEY CHECK(id=1), client TEXT, fid INTEGER,
                    idx INTEGER, downloader INTEGER, prefix TEXT, since INTEGER,
                    target REAL, hours REAL, installed INTEGER);
                CREATE TABLE IF NOT EXISTS claimed (tag TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS tasks (
                    tag TEXT PRIMARY KEY, client TEXT, hash TEXT, added INTEGER, target REAL,
                    hours REAL, number TEXT, created REAL, enabled INTEGER);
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

    def current(self):
        with self.db() as db:
            row = db.execute("SELECT * FROM native").fetchone()
            return dict(row) if row else {}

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
        with self.setup_lock:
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
        rule = self.current()
        if rule and rule["client"] != self.client:
            raise Invalid("qBittorrent account changed. Check the existing filter in autobrr.")
        if not rule.get("fid"):
            downloader = p.get("client")
            if type(downloader) is not int or not any(
                    c.get("id")==downloader and c.get("type")=="QBITTORRENT" and c.get("enabled")
                    for c in items(self.autobrr("downloaders"))):
                raise Invalid("Select an enabled qBittorrent client.")
            if any(f.get("name","").casefold()==LABEL.casefold() for f in items(self.autobrr("filters"))):
                raise Invalid("An unlinked TorrentLeech · Freeleech filter exists. Review it in autobrr before creating another.")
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
            if current.get("name") != LABEL or current.get("enabled"):
                raise Invalid("The new filter changed. Check it in autobrr.")
            if not current.get("actions") and not current.get("indexers"):
                body = dict(native_filter(), id=rule["fid"],indexers=[{"id":rule["idx"]}],
                            actions=[action_for(rule["prefix"],rule["downloader"])])
                self.autobrr(f'filters/{rule["fid"]}',body,"PUT")
            self.details(rule)
            with self.db() as db:
                db.execute("UPDATE native SET installed=1")
        self.set_enabled(rule,enabled,target,hours)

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
            if f.get("name") != LABEL:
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
                    result.update(live=True,note="Listening on #tlannounces. autobrr sends new freeleech releases directly to qBittorrent.")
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
            db.execute("UPDATE tasks SET target=?,hours=?,enabled=? WHERE tag=?",
                       (r,h,enabled,row["tag"]))

    def inspect(self, torrents, summaries):
        indexed = {t["hash"]:t for t in summaries}
        with self.db() as db:
            tasks = db.execute("SELECT * FROM tasks WHERE client=?",(self.client,)).fetchall()
            logs = db.execute("SELECT * FROM log ORDER BY at DESC LIMIT 60").fetchall()
        for task in tasks:
            key = task["hash"]
            if key in indexed and self.same(task,torrents[key]):
                indexed[key].update(filter=LABEL,source="qBittorrent tag",
                                    cleanup=dict(enabled=bool(task["enabled"]),tag=task["tag"],
                                                 target=task["target"],hours=task["hours"]))
        history = [dict(name=x["name"],status=x["status"],filter=LABEL,tracker="TorrentLeech",
                        time=datetime.fromtimestamp(x["at"],timezone.utc).isoformat()) for x in logs]

        rule = self.current()
        if self.refresh_at <= time.monotonic():
            self.status = self.status_info(rule)
            self.refresh_at = time.monotonic()+8
        info = dict(self.status,configured=bool(rule.get("installed")),fid=rule.get("fid"),
                    target=rule.get("target"),hours=rule.get("hours",0),error=self.failure)
        return info,history

    def adopt(self, rule, by_tag):
        # The filter expands TorrentID in its tag. Each tag binds once, even across restarts.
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
            rule = self.current()
            linked = rule.get("installed") and rule["client"] == self.client
            if not tasks and not linked:
                self.failure=""
                return
            rows = self.qb.call("torrents/info")
            by_id,by_tag = {},{}
            for t in rows:
                by_id[t["hash"]] = t
                for s in (t.get("tags") or "").split(","):
                    if s.strip().startswith("bountix-tl-"):
                        by_tag.setdefault(s.strip(),[]).append(t)
            if linked:
                self.adopt(rule,by_tag)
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
                    continue
                if not row["enabled"] or len(by_tag.get(tag,[])) != 1 or not ready(t,row["target"],row["hours"]):
                    continue
                check = self.qb.call("torrents/info?hashes="+key)
                if (len(check) != 1 or check[0].get("hash") != key or not self.same(row,check[0])
                    or not ready(check[0],row["target"],row["hours"])):
                    continue
                self.qb.action("remove",key)
                remaining = self.qb.call("torrents/info?hashes="+key)
                if remaining:
                    continue
                with self.db() as db:
                    db.execute("DELETE FROM tasks WHERE tag=?",(tag,))
                    self.log(db,t["name"]+" · ratio "+str(round(check[0]["ratio"],3)),"Removed")
            self.failure = ""

    def run(self):
        while True:
            try:
                self.cleanup()
            except Exception:
                self.failure = "Cleanup check failed. Check qBittorrent access."
            time.sleep(60)
