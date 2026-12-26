"""Synthetic releases, local services and isolated update fixtures."""
import http.client
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import Mock,patch

import bountix as b
import updater
from test_torrentleech import Auto,SET,SEED
from torrentleech import TorrentLeech,Invalid


class Filters(Auto):
    def __init__(self):
        super().__init__()
        self.filters = {}

    def __call__(self,path,p=None,method="GET"):
        if path=="filters":
            if method=="GET":
                return list(self.filters.values())
            fid = len(self.filters)+9
            self.filters[fid] = dict(p,id=fid)
            return self.filters[fid]
        if path.startswith("filters/"):
            row = self.filters[int(path.split("/")[1])]
            if method=="PUT":
                row.update(p)
                if not path.endswith("/enabled"):
                    row["indexers"] = self.idx
            return dict(row)
        return super().__call__(path,p,method)


class Rules(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.auto,self.q = Filters(),Mock()
        self.r = TorrentLeech(tmp.name+"/db",self.q,self.auto,"local")
        self.r.setup(dict(SET,smart=dict(categories="Movies*")))
        self.tv = dict(enabled=True,target=3,hours=2,scope="all",smart=dict(categories="TV*"))
        self.r.setup(dict(self.tv,ruleId=0,name="Shows"))

    def test_independent_filters_and_restart(self):
        primary = self.r.current()
        self.r.setup(dict(self.tv,ruleId=2,target=4,enabled=False))
        r = TorrentLeech(self.r.path,self.q,self.auto,"local")
        info = r.inspect({},[])[0]
        self.assertEqual(primary,r.current())
        self.assertTrue(info["enabled"])
        self.assertFalse(info["rules"][0]["enabled"])
        self.assertEqual(info["rules"][0]["target"],4)
        self.assertEqual(info["rules"][0]["scope"],"all")
        self.assertNotEqual(r.current()["prefix"],r.current(2)["prefix"])
        self.assertEqual(len(self.auto.idx),1)
        self.assertNotIn(SET["key"],json.dumps(info))

    def test_collision_before_create_or_enable(self):
        for payload in [dict(self.tv,ruleId=0,name="Shows",enabled=False),
                        dict(self.tv,ruleId=0,name="Overlap",smart=dict(categories="TV HD")),
                        dict(self.tv,ruleId=0,name="Everything",smart={}),
                        dict(self.tv,ruleId=99),dict(self.tv,ruleId=True)]:
            with self.assertRaises(Invalid):
                self.r.setup(payload)
        self.assertEqual(len(self.auto.filters),2)
        self.r.setup(dict(self.tv,ruleId=2,enabled=False,smart={}))
        with self.assertRaises(Invalid):
            self.r.setup(dict(self.tv,ruleId=2,enabled=True,smart={}))
        self.assertFalse(self.auto.filters[10]["enabled"])

    def sample(self,n=3):
        now = int(time.time())
        rows = []
        with self.r.db() as db:
            for table in ("native","additional"):
                db.execute(f"UPDATE {table} SET since=?",(now-300,))
        for rid in (1,2):
            for i in range(n):
                rows.append(dict(SEED,hash=f"{rid*10+i:040x}",tags=self.r.current(rid)["prefix"]+str(i),
                                 added_on=now-135,size=1000,uploaded=rid*200,progress=.5,state="downloading"))
        self.q.call.return_value = rows
        self.r.cleanup()
        self.r.cleanup()
        self.sync = dict(torrents={"a":{"state":"downloading"}},server_state={"free_space_on_disk":10**11})
        self.q.call.return_value = self.sync

    def test_ranking_and_guard(self):
        self.sample()
        with self.r.db() as db:
            self.assertEqual([tuple(row) for row in db.execute(
                "SELECT target,hours,count(*) FROM tasks GROUP BY target ORDER BY target")],[(2,0,3),(3,2,3)])
        self.assertEqual(self.r.scores()[1],dict(samples=3,score=.2))
        self.r.monitor()
        self.assertTrue(self.auto.filters[9]["enabled"])
        self.r.racing(dict(enabled=True,threshold=1))
        self.assertFalse(self.auto.filters[9]["enabled"])
        self.assertTrue(self.r.inspect({},[])[0]["raceHeld"])
        self.assertTrue(self.auto.filters[10]["enabled"])
        self.r.monitor(500)
        self.assertFalse(self.auto.filters[10]["enabled"])
        self.r.monitor(0)
        self.assertFalse(self.auto.filters[9]["enabled"])
        self.assertTrue(self.auto.filters[10]["enabled"])
        self.sync["torrents"]={}
        self.r.monitor()
        self.assertTrue(self.auto.filters[9]["enabled"])
        self.q.action.assert_not_called()

    def test_changed_category_relearns_without_reusing_old_transfers(self):
        self.sample()
        self.r.setup(dict(self.tv,ruleId=2,smart=dict(categories="Audio*")))
        self.assertNotIn(2,self.r.scores())
        self.assertEqual(self.r.scores()[1]["samples"],3)

    def test_manual_pause_wins(self):
        self.sample()
        self.r.racing(dict(enabled=True,threshold=1))
        self.r.setup(dict(SET,enabled=False))
        self.r.racing(dict(enabled=False,threshold=1))
        self.assertFalse(self.auto.filters[9]["enabled"])
        self.assertFalse(self.r.options()["raceHeld"])

    def test_learning_and_expiry(self):
        self.sample(2)
        self.r.racing(dict(enabled=True,threshold=1))
        self.assertTrue(self.auto.filters[9]["enabled"])
        with patch("torrentleech.time.time",return_value=time.time()+31*86400):
            self.assertEqual(self.r.scores(),{})
        for n in (0,101,True,2.5):
            with self.assertRaises(Invalid):
                self.r.racing(dict(enabled=True,threshold=n))


class Updates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = Path(tmp.name)
        self.enterContext(patch.object(updater,"APP",self.app))
        self.enterContext(patch.object(updater,"STATUS",self.app/"state"))
        self.files = {k:Path(k).read_bytes() for k in updater.FILES}

    def archive(self,extra=None):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf,mode="w:gz") as tar:
            for name,content in self.files.items():
                entry = tarfile.TarInfo("Bountix-main/"+name)
                entry.size = len(content)
                tar.addfile(entry,io.BytesIO(content))
            if extra:
                tar.addfile(extra)
        return buf.getvalue()

    def test_only_dashboard_payload(self):
        self.assertEqual(updater.unpack(self.archive(tarfile.TarInfo("Bountix-main/updater.py"))),self.files)
        with self.assertRaises(ValueError):
            updater.unpack(self.archive(tarfile.TarInfo("Bountix-main/index.html")))
        self.files.pop("bountix.py")
        with self.assertRaises(ValueError):
            updater.unpack(self.archive())
        self.files["bountix.py"]=b"syntax error"
        with self.assertRaises(SyntaxError):
            updater.unpack(self.archive())

    @patch("updater.restart")
    def test_rollback_update_and_noop(self,restart):
        for name in self.files:
            (self.app/name).write_bytes(b"previous")
        restart.side_effect = [RuntimeError(),None,None]
        self.assertEqual(updater.install(self.files),"restored")
        self.assertTrue(all((self.app/k).read_bytes()==b"previous" for k in self.files))
        self.assertEqual(updater.install(self.files),"updated")
        self.assertEqual(updater.install(self.files),"current")
        self.assertEqual(restart.call_count,3)
        self.assertTrue(all((self.app/k).read_bytes()==v for k,v in self.files.items()))

    def test_credentials_does_not_load_dashboard(self):
        (self.app/"provision.py").write_bytes(Path("provision.py").read_bytes())
        (self.app/"bountix.py").write_text("raise RuntimeError('dashboard import')")
        script = """import runpy,sys
from unittest.mock import patch
sys.argv = ['provision.py','credentials']
with patch('pathlib.Path.read_text',return_value='{}'):
    runpy.run_path('provision.py',run_name='__main__')
"""
        result = subprocess.run([sys.executable,"-I","-B","-c",script],cwd=self.app,
                                capture_output=True,text=True,timeout=10)
        self.assertIn("Use an interactive terminal",result.stderr)

    def test_authenticated_button(self):
        host = "localhost"
        def send(body,session=True):
            payload = json.dumps(body).encode()
            cookie = "Cookie: bountix_session=synthetic\r\n" if session else ""
            client,server = socket.socketpair()
            with client,server:
                client.sendall((f"POST /api/update HTTP/1.0\r\nHost: {host}\r\nX-Bountix: 1\r\n"
                                f"{cookie}Content-Type: application/json\r\nContent-Length: {len(payload)}\r\n\r\n").encode()+payload)
                b.Handler(server,("local",0),None)
                res = http.client.HTTPResponse(client)
                res.begin()
                res.read()
                return res.status
        with patch.dict(b.cfg,origin="http://"+host),patch.dict(b.sessions,synthetic=time.monotonic()+60),patch("updater.request",return_value=True) as req:
            self.assertEqual(send({},False),401)
            self.assertEqual(send(dict(url="external")),400)
            req.assert_not_called()
            self.assertEqual(send({}),202)
            req.assert_called_once_with()

    def test_unix_request(self):
        client,server = socket.socketpair()
        with client,server,patch.object(updater,"LOCK",self.app/"lock"),patch("updater.snapshot",return_value=self.files),patch("updater.install",return_value="current"):
            client.sendall(b"U")
            updater.worker(server)
            self.assertEqual(client.recv(1),b"Y")
            self.assertEqual(updater.status(),"current")
