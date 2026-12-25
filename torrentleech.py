"""TorrentLeech RSS intake and per-transfer cleanup, independent of dashboard polling."""
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import math
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

POLL_SECONDS = 60
CONFIRM_SECONDS = 600
LABEL = "TorrentLeech · Freeleech"
HOSTS = {"torrentleech.org", "www.torrentleech.org", "rss.torrentleech.org"}
DOWNLOAD = re.compile(r"^/(?:rss/)?download/(\d+)(?:/|$)")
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


def address(value, download=False):
    s = value.strip()
    if not download and re.fullmatch(r"[a-zA-Z0-9_.~-]{8,256}", s):
        s = "https://rss.torrentleech.org/" + s
    if len(s) > 2500 or re.search(r"[\s\\\x00-\x1f]", s):
        raise Invalid("Enter your TorrentLeech HTTPS feed link or RSS key.")
    u = urlsplit(s)
    if u.scheme != "https" or u.netloc.lower() not in HOSTS or u.fragment:
        raise Invalid("Use the official TorrentLeech HTTPS feed.")
    if download:
        if not DOWNLOAD.match(u.path):
            raise Invalid("No supported TorrentLeech download link.")
    elif u.hostname != "rss.torrentleech.org" or len(u.path.strip("/")) < 8:
        raise Invalid("Use your complete TorrentLeech RSS URL or RSS key.")
    return s


def local(tag):
    return tag.rsplit("}", 1)[-1].lower()


def flag(item):
    # Structured markers only. No size guesses or free-text substring matches.
    signals = []
    for node in item.iter():
        key = local(node.tag)
        value = (node.text or "").strip().lower()
        if key == "attr":
            key = node.get("name", "").lower()
            value = node.get("value", "").strip().lower()
        if key in ("freeleech", "isfreeleech", "is_freeleech"):
            signals.append(value in ("1", "true", "yes", "100%", "100"))
        elif key == "downloadvolumefactor":
            signals.append(bool(re.fullmatch(r"0(?:\.0+)?", value)))
        elif key in ("freeleechpercent", "freeleech_percent"):
            signals.append(value in ("100", "100%"))
        elif key in ("tag", "category") and value == "freeleech":
            signals.append(True)
        elif key in ("tag", "category") and re.search(r"free.?leech|%|neutral.?leech",value):
            signals.append(False)
    return all(signals) if signals else None


def parse(raw):
    if len(raw) > 4_194_304 or b"<!doctype" in raw.lower() or b"<!entity" in raw.lower() or b"\x00" in raw:
        raise Invalid("Unsupported feed format.")
    root = ET.fromstring(raw)
    if local(root.tag) != "rss" or root.find("channel") is None:
        raise Invalid("No RSS channel returned. Check the key.")
    result = {}
    for item in root.findall("./channel/item"):
        links = [n.get("url") for n in item if local(n.tag) == "enclosure"]
        links += [n.text for n in item if local(n.tag) in ("link","guid","downloadurl")]
        if len(result) > 1000:
            raise Invalid("Feed contains too many entries.")
        for url in links:
            if not url:
                continue
            try:
                url = address(url, True)
            except (Invalid, ValueError):
                continue
            number = DOWNLOAD.match(urlsplit(url).path)[1]
            pub = item.findtext("pubDate")
            try:
                issued = parsedate_to_datetime(pub).timestamp() if pub else None
            except (ValueError, TypeError, OverflowError):
                issued = None
            marked = flag(item)
            if number in result and marked != result[number][1]:
                marked = False
            result[number] = (url, marked, issued)
            break
    if not result:
        raise Invalid("No usable TorrentLeech download links. Check the feed and RSS key.")
    return result


def approved_ids(raw, now):
    """Only exact TorrentLeech IRC IDs with a positive freeleech flag can fill gaps."""
    rows = raw.get("data", []) if isinstance(raw, dict) else raw
    found = {}
    for r in rows or []:
        idx = r.get("indexer") or {}
        if not isinstance(idx, dict) or idx.get("identifier","").lower() != "torrentleech":
            continue
        if str(r.get("implementation","")).lower() != "irc":
            continue
        try:
            dt = datetime.fromisoformat(r["timestamp"]).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
        n = str(r.get("torrent_id") or "")
        if n.isdigit() and 0 <= now-dt <= 3600:
            found[n] = (found.get(n,True) and r.get("freeleech") is True
                        and r.get("freeleech_percent") in (None, "", 0, 100, "100", "100%"))
    return {n for n in found if found[n]}


def ready(t, target, hours):
    r = t.get("ratio")
    return (t.get("state") in ("uploading","stalledUP","forcedUP","pausedUP","stoppedUP","queuedUP")
            and t.get("progress") == 1 and t.get("amount_left", 0) == 0
            and t.get("downloaded", 0) > 0 and t.get("uploaded", 0) > 0
            and type(r) in (float, int) and math.isfinite(r) and target <= r < 9999
            and t.get("seeding_time", 0) >= hours*3600)


class RSS:
    def __init__(self, path, qb, fetch, autobrr, client):
        self.path, self.qb, self.fetch, self.autobrr = path, qb, fetch, autobrr
        self.client = hashlib.sha256(client.encode()).hexdigest()
        self.lock = threading.RLock()
        self.intake_lock = threading.RLock()
        self.last = ""
        self.failure = ""
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS rule (
                    id INTEGER PRIMARY KEY CHECK(id=1), url TEXT, active INTEGER, target REAL,
                    hours REAL, since REAL, checked REAL, note TEXT);
                CREATE TABLE IF NOT EXISTS seen (number TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS pending (number TEXT PRIMARY KEY, deadline REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS tasks (
                    tag TEXT PRIMARY KEY, client TEXT, hash TEXT, added INTEGER, target REAL,
                    hours REAL, number TEXT, created REAL, enabled INTEGER);
                CREATE TABLE IF NOT EXISTS log (at REAL, name TEXT, status TEXT);
            """)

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

    def read(self, url):
        try:
            return parse(self.fetch(address(url))[0])
        except Invalid:
            raise
        except Exception:
            raise Invalid("Could not read the TorrentLeech feed. Check your private RSS link.") from None

    def verify(self, entries):
        if not any(mark is None for _,mark,_ in entries.values()):
            return set(), ""
        try:
            hits = approved_ids(self.autobrr("release?limit=100"), time.time())
        except Exception:
            return set(), "Could not read autobrr releases. Check the API connection."
        if not hits:
            return set(), "No recent freeleech confirmations. Check TorrentLeech IRC in autobrr."
        return hits, f"Recent freeleech confirmations from autobrr: {len(hits)}."

    def setup(self, p):
        target,hours = limits(p)
        active = p.get("enabled")
        if type(active) is not bool:
            raise Invalid("Choose whether to watch the feed.")
        with self.intake_lock:
            with self.db() as db:
                rule = db.execute("SELECT * FROM rule").fetchone()
            url = address(p["feed"]) if p.get("feed") else (rule["url"] if rule else "")
            if not url:
                raise Invalid("Enter a private TorrentLeech RSS link or RSS key.")
            if rule and url == rule["url"] and not (active and not rule["active"]):
                with self.db() as db:
                    db.execute("UPDATE rule SET target=?,hours=?,active=?",(target,hours,active))
                    if not active:
                        db.execute("DELETE FROM pending")
                        db.execute("UPDATE rule SET note=?", ("RSS paused. No releases awaiting confirmation.",))
                        self.last = ""
                return
            entries = self.read(url)
            current = time.time()
            hits, status = self.verify(entries)
            count = sum(m is True or (m is None and n in hits) for n,(_,m,_) in entries.items())
            note = f"Skipped {len(entries)} existing entries. {count} confirmed freeleech."
            if not any(m is not None for _,m,_ in entries.values()):
                note += " No feed markers. " + status
            elif not count:
                note += " Only confirmed new releases qualify."
            with self.db() as db:
                db.execute("DELETE FROM pending")
                db.executemany("INSERT OR IGNORE INTO seen VALUES(?)",[(n,) for n in entries])
                db.execute("INSERT OR REPLACE INTO rule VALUES(1,?,?,?,?,?,?,?)",
                           (url,active,target,hours,current,current,note))
            self.last = ""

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
            rule = db.execute("SELECT * FROM rule").fetchone()
            tasks = db.execute("SELECT * FROM tasks WHERE client=?",(self.client,)).fetchall()
            logs = db.execute("SELECT * FROM log ORDER BY at DESC LIMIT 60").fetchall()
        for task in tasks:
            key = task["hash"]
            if key in indexed and self.same(task,torrents[key]):
                indexed[key].update(filter=LABEL,source="RSS + qBittorrent tag",
                                    cleanup=dict(enabled=bool(task["enabled"]),tag=task["tag"],
                                                 target=task["target"],hours=task["hours"]))
        info = dict(configured=bool(rule),enabled=bool(rule and rule["active"]),
                    target=rule["target"] if rule else None,hours=rule["hours"] if rule else 0,
                    checked=rule["checked"] if rule else None,
                    note=self.last or (rule["note"] if rule else ""),error=self.failure)
        history = [dict(name=x["name"],status=x["status"],filter=LABEL,tracker="TorrentLeech",
                        time=datetime.fromtimestamp(x["at"],timezone.utc).isoformat()) for x in logs]
        return info,history

    def intake(self):
        with self.intake_lock:
            with self.db() as db:
                rule = db.execute("SELECT * FROM rule").fetchone()
            now = time.time()
            if not rule or not rule["active"] or now - rule["checked"] < POLL_SECONDS:
                return
            with self.db() as db:
                db.execute("UPDATE rule SET checked=?",(now,))
            entries = self.read(rule["url"])
            hits, status = self.verify(entries)
            sent = errors = 0
            with self.db() as db:
                skipped = db.execute("DELETE FROM pending WHERE deadline < ?", (now,)).rowcount
                pending = {row["number"] for row in db.execute("SELECT number FROM pending")}
                new = {n for n in entries if not db.execute(
                    "SELECT 1 FROM seen WHERE number=?",(n,)).fetchone()}
            for n,(url,marked,issued) in reversed(entries.items()):
                if n not in new and n not in pending:
                    continue
                # Only retry missing evidence. Never store signed links or replay an add.
                with self.db() as db:
                    db.execute("INSERT OR IGNORE INTO seen VALUES(?)",(n,))
                    if (issued is not None and (issued < rule["since"] or issued > now + 300)
                            or marked is False):
                        db.execute("DELETE FROM pending WHERE number=?", (n,))
                        skipped += 1
                        continue
                    if marked is None and n not in hits:
                        db.execute("INSERT OR IGNORE INTO pending VALUES(?,?)", (n, now+CONFIRM_SECONDS))
                        continue
                    db.execute("DELETE FROM pending WHERE number=?", (n,))
                tag = "bountix-tl-" + secrets.token_hex(12)
                try:
                    raw,_ = self.fetch(url)
                    if not 0 < len(raw) <= 8388608 or not raw.startswith(b"d") or not raw.endswith(b"e"):
                        raise Invalid("Invalid torrent.")
                    with self.db() as db:
                        db.execute("INSERT INTO tasks VALUES(?,?,NULL,NULL,?,?,?,?,1)",
                                   (tag,self.client,rule["target"],rule["hours"],n,time.time()))
                    self.qb.call("torrents/add",{"tags":tag, "ratioLimit":"-1",
                                  "seedingTimeLimit":"-1","inactiveSeedingTimeLimit":"-1"},file=raw)
                    sent += 1
                except Exception:
                    errors += 1
                    with self.db() as db:
                        self.log(db,"Submission failed · #"+n,"Error")
            with self.db() as db:
                waiting = db.execute("SELECT COUNT(*) FROM pending").fetchone()[0]
                note = (f"{len(entries)} in feed · {len(new)} new · {waiting} awaiting confirmation · "
                        f"{sent} submitted · {skipped} skipped · {errors} failed.")
                if not any(m is not None for _,m,_ in entries.values()):
                    note += " No feed markers."
                if status:
                    note += " " + status
                db.execute("UPDATE rule SET note=?",(note,))
            self.last = ""

    @staticmethod
    def same(row,t):
        return (row["tag"] in [s.strip() for s in (t.get("tags") or "").split(",")]
                and row["added"] == t.get("added_on"))

    def cleanup(self):
        with self.lock:
            with self.db() as db:
                tasks = db.execute("SELECT * FROM tasks WHERE client=?",(self.client,)).fetchall()
            if not tasks:
                self.failure=""
                return
            rows = self.qb.call("torrents/info")
            by_id,by_tag = {},{}
            for t in rows:
                by_id[t["hash"]] = t
                for s in (t.get("tags") or "").split(","):
                    if s.strip().startswith("bountix-tl-"):
                        by_tag.setdefault(s.strip(),[]).append(t)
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
        threading.Thread(target=self.watch,daemon=True).start()
        while True:
            try:
                self.cleanup()
            except Exception:
                self.failure = "Cleanup check failed. Check qBittorrent access."
            time.sleep(60)

    def next_poll_delay(self):
        # Schedule from the last feed check, including after a restart or slow fetch.
        with self.db() as db:
            rule = db.execute("SELECT checked FROM rule WHERE active=1").fetchone()
        if not rule:
            return POLL_SECONDS
        remaining = rule["checked"] + POLL_SECONDS - time.time()
        return max(1, min(POLL_SECONDS, remaining))

    def watch(self):
        while True:
            delay = POLL_SECONDS
            try:
                self.intake()
                delay = self.next_poll_delay()
            except Exception:
                self.last = "RSS check failed. Verify your feed. Retrying on the next poll."
            time.sleep(delay)
