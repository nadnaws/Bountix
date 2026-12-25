from io import BytesIO
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import bountix as b
import provision
import storage
from test_torrentleech import Auto, SET, SEED, KEY
from torrentleech import TorrentLeech, Invalid

ITEM = dict(hash=KEY,added=12)
LIVE = dict(hash=KEY,added_on=12,content_path="/test/a")


class PanelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.auto = Auto()
        self.qb = Mock()
        self.rule = TorrentLeech(self.root/"rules",self.qb,self.auto,"test")
        self.folder = self.root/"Downloads"
        self.folder.mkdir()

    def test_guard_remembers_only_its_own_pause(self):
        self.rule.setup(SET)
        self.qb.call.return_value = {"server_state":{"free_space_on_disk":1}}
        self.rule.monitor(2)
        self.assertFalse(self.auto.f["enabled"])
        self.assertTrue(self.rule.options()["held"])
        self.qb.call.return_value["server_state"]["free_space_on_disk"]=3*1024**3
        self.rule.monitor()
        self.assertTrue(self.auto.f["enabled"])
        self.rule.setup(dict(SET,enabled=False))
        self.rule.monitor()
        self.assertFalse(self.auto.f["enabled"])

    def test_guard_decline_resume_during_hold(self):
        self.rule.setup(SET)
        self.qb.call.return_value = {"server_state":{}}
        self.rule.monitor(10)
        self.rule.setup(dict(SET,enabled=False))
        self.rule.monitor(0)
        self.assertFalse(self.auto.f["enabled"])

    def test_history_reset_and_restart(self):
        for d,u in [(30,40),(34,43),(1,2),(2,5)]:
            self.rule.record(dict(alltime_dl=d,alltime_ul=u))
        rows=TorrentLeech(self.root/"rules",self.qb,self.auto,"test").history()
        self.assertEqual((rows[0]["down"],rows[0]["up"]),(5,6))

    def test_smart_filter(self):
        self.rule.setup(SET)
        self.rule.setup(dict(SET,smart=dict(minMB=30,maxMB=4000,categories="TV*,Movies*",daily=4)))
        self.assertEqual(self.auto.f["min_size"],"30MB")
        self.assertEqual(self.auto.f["max_downloads"],4)
        self.assertEqual(self.auto.f["max_downloads_unit"],"DAY")
        self.assertTrue(self.auto.f["freeleech"])
        for bad in (dict(minMB=20,maxMB=1),dict(daily=-2),dict(categories=",,,")):
            with self.assertRaises(Invalid):
                self.rule.setup(dict(SET,smart=bad))
        self.rule.setup(dict(SET,smart={}))
        self.assertEqual(self.auto.f["max_downloads"],0)

    def test_cleanup_only_new_with_consent(self):
        self.rule.setup(SET)
        self.rule.setup(dict(SET,deleteFiles=True))
        tag=self.rule.current()["prefix"]
        old=dict(SEED,tags=tag+"1",added_on=self.rule.current()["since"])
        new=dict(SEED,tags=tag+"2",hash="e"*40,added_on=int(time.time())+2)
        self.qb.call.return_value=[old,new]
        self.rule.cleanup()
        self.rule.inspect({KEY:old,new["hash"]:new},[old,new])
        self.assertFalse(old["cleanup"]["deleteFiles"])
        self.assertTrue(new["cleanup"]["deleteFiles"])
        self.qb.call.side_effect=[[old,new],[old],[],[new],[]]
        self.rule.cleanup()
        self.qb.action.assert_any_call("remove",KEY)
        self.qb.action.assert_any_call("remove",new["hash"],delete_files=True,added=new["added_on"])

    def test_paths_and_stale_files(self):
        self.qb.call.return_value=[]
        (self.folder/"link").symlink_to(self.root)
        (self.folder/"file").write_bytes(b"ok")
        files=storage.scan(self.folder,self.qb)["files"]
        self.assertEqual(len(files),1)
        for path in ["../rules","link/rules","/etc/passwd",".config/file","file/.."]:
            with self.assertRaises(Invalid),storage.parent(self.folder,path):
                pass
        (self.folder/"file").write_bytes(b"changed")
        with self.assertRaises(Invalid):
            storage.delete(self.folder,self.qb,dict(confirm=True,files=files))
        self.assertTrue((self.folder/"file").exists())

    def test_download_regular_only(self):
        self.qb.call.return_value=[]
        path=self.folder/"movie 1.bin"
        path.write_bytes(b"fixture")
        f=storage.scan(self.folder,self.qb)["files"][0]
        response=Mock(wfile=BytesIO())
        storage.stream(response,self.folder,f["path"],f["stamp"])
        self.assertEqual(response.wfile.getvalue(),b"fixture")
        response.send_header.assert_any_call("Content-Disposition","attachment; filename*=UTF-8''movie%201.bin")
        path.unlink()
        path.symlink_to(self.root/"rules")
        with self.assertRaises(Invalid):
            storage.stream(response,self.folder,f["path"],f["stamp"])

    def test_active_and_partial_are_protected(self):
        (self.folder/"a").mkdir()
        (self.folder/"a"/"one").write_bytes(b"one")
        (self.folder/"two.!qB").write_bytes(b"two")
        (self.folder/"free").write_bytes(b"test")
        self.qb.call.return_value=[dict(content_path=str(self.folder/n)) for n in ("a","two")]
        files=storage.scan(self.folder,self.qb)["files"]
        free=next(f for f in files if f["path"]=="free")
        for f in files:
            if f!=free:
                self.assertTrue(f["similar"])
                with self.assertRaises(Invalid):
                    storage.delete(self.folder,self.qb,dict(confirm=True,files=[free,f]))
        storage.delete(self.folder,self.qb,dict(confirm=True,files=[free]))
        self.assertFalse((self.folder/"free").exists())

    def test_bulk_and_speed(self):
        with patch.object(b.qb,"call",return_value=[LIVE]) as call:
            b.bulk(dict(action="remove",items=[ITEM]))
            call.assert_called_with("torrents/delete",{"hashes":KEY,"deleteFiles":"false"})
            b.speed(dict(ITEM,scope="torrent",upLimit=100,downLimit=0))
            call.assert_called_with("torrents/setUploadLimit",{"hashes":KEY,"limit":102400})
            with self.assertRaises(b.BadInput):
                b.bulk(dict(action="remove",items=[dict(ITEM,added=1)]))
            call.return_value=[LIVE,dict(LIVE,hash="d"*40)]
            with self.assertRaises(b.BadInput):
                b.bulk(dict(action="remove",items=[ITEM],deleteFiles=True))
            with self.assertRaises(b.BadInput):
                b.speed(dict(scope="global",downLimit=-5,upLimit=1))

    def test_installer_menu(self):
        for values,expected in [(["3"],provision.LOCAL),(["1","","y"],"https://1.1.1.1"),
                                (["1","n","8.8.8.8","y"],"https://8.8.8.8"),
                                (["2","seed.example.org","y"],"https://seed.example.org")]:
            with patch("builtins.input",side_effect=values),patch.object(provision,"detect_ipv4",return_value="1.1.1.1"), \
                    patch.object(provision,"check_ports"),patch.object(Path,"exists",return_value=False):
                self.assertEqual(provision.choose_origin(),expected)


class UploadChecks(unittest.TestCase):
    def setUp(self):
        self.cap=8192
        self.writes=[]

    def client(self,path,fields=None):
        if fields is not None:
            self.writes.append((path,fields))
            self.cap=fields['limit']
            return
        return {'app/preferences':dict(listen_port=53535,up_limit=self.cap,alt_up_limit=2048,
                                         web_ui_password='private',proxy_password='private'),
                'transfer/info':dict(connection_status='firewalled'),
                'transfer/speedLimitsMode':0,'transfer/uploadLimit':self.cap,
                'torrents/info?hashes='+KEY:[dict(LIVE,state='queuedUP',up_limit=self.cap,
                                                  num_leechs=0,tracker='private')]}[path]

    def test_only_approved_fields(self):
        with patch.object(b.qb,'call',side_effect=self.client):
            report=b.upload_check(ITEM)
            self.assertNotIn('private',str(report))
            self.assertEqual(report['peers'],0)
            self.assertEqual(report['connection'],'firewalled')
            self.assertEqual(report['active'],8192)

    def test_stale_limits_and_replaced_torrent(self):
        with patch.object(b.qb,'call',side_effect=self.client):
            for req in [dict(scope='global',alternative=True,expected=8192),
                        dict(scope='global',alternative=False,expected=8191),
                        dict(ITEM,scope='torrent',added=11,expected=8192)]:
                with self.assertRaises(b.BadInput):
                    b.clear_upload(req)
            self.assertFalse(self.writes)

    def test_clear_only_active_upload(self):
        with patch.object(b.qb,'call',side_effect=self.client):
            out=b.clear_upload(dict(scope='global',alternative=False,expected=8192))
            self.assertEqual(out['active'],0)
            self.assertEqual(self.writes,[('transfer/setUploadLimit',dict(limit=0))])
