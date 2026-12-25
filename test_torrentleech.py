import json
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock,patch
import bountix
from torrentleech import TorrentLeech,Invalid,ready,limits,key_from,SERVER,CHANNEL,MACRO

KEY="f"*40
SET=dict(key="a"*20,nick="test_bot",client=4,enabled=True,target=2,hours=0)
SEED=dict(hash=KEY,name="Demo",state="uploading",ratio=2,downloaded=100,
          uploaded=200,progress=1,amount_left=0,seeding_time=3600)


class Auto:
    def __init__(self):
        self.idx=[]
        self.net=[]
        self.f={}
        self.events=[]
        self.broken=False

    def __call__(self,path,p=None,method="GET"):
        if method=="GET":
            return {"downloaders":[dict(id=4,type="QBITTORRENT",enabled=True)],
                    "filters":[self.f] if self.f else [],"indexer":self.idx,
                    "irc":self.net,"filters/9":self.f}[path]
        self.events.append((path,method))
        if path=="indexer":
            self.idx.append(dict(p,id=8))
        elif path=="irc":
            self.net.append(dict(p,id=1,connected=True))
            self.net[0]["channels"][0]["monitoring"]=True
        elif path=="filters":
            self.f=dict(p,id=9)
            return {"data":self.f}
        elif path=="filters/9":
            self.f=dict(p,indexers=self.idx,freeleech=p["freeleech"] and not self.broken)
        elif path=="filters/9/enabled":
            self.f.update(p)
        else:
            raise AssertionError(path)


class NativeCases(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path=temp.name+"/data.db"
        self.q=Mock()
        self.auto=Auto()
        self.rule=TorrentLeech(self.path,self.q,self.auto,"local")

    def managed(self):
        self.rule.setup(SET)
        tag=self.auto.f["actions"][0]["tags"].replace(MACRO,"89")
        t=dict(SEED,tags=tag,added_on=int(time.time()))
        self.q.call.return_value=[t]
        self.rule.cleanup()
        self.q.action.assert_not_called()
        return t

    def test_source_and_filter(self):
        self.rule.setup(SET)
        self.assertEqual(self.auto.events,[("indexer","POST"),("irc","POST"),("filters","POST"),
                                          ("filters/9","PUT"),("filters/9/enabled","PUT")])
        self.assertTrue(self.auto.f["freeleech"])
        self.assertEqual(self.auto.f["announce_types"],["NEW"])
        self.assertEqual(self.auto.f["indexers"][0]["implementation"],"irc")
        self.assertEqual(self.auto.idx[0]["settings"]["rsskey"],SET["key"])
        self.assertEqual(self.auto.net[0]["server"],SERVER)
        self.assertEqual(self.auto.net[0]["channels"][0]["name"],CHANNEL)
        self.assertEqual(self.auto.f["actions"][0]["client_id"],4)
        self.assertTrue(self.auto.f["actions"][0]["tags"].endswith(MACRO))
        info=self.rule.inspect({},[])[0]
        self.assertTrue(info["live"])
        self.assertNotIn(SET["key"],json.dumps(info))
        self.q.call.assert_not_called()

    def test_switch_scope_keeps_action_and_limits(self):
        limits=dict(minMB=25,maxMB=1000,daily=3,categories="TV*")
        self.rule.setup(dict(SET,smart=limits))
        tag=self.auto.f["actions"][0]["tags"]
        self.assertEqual(self.rule.inspect({},[])[0]["scope"],"freeleech")
        self.rule.setup(dict(SET,scope="all"))
        self.assertEqual(self.auto.events[-3:],[("filters/9/enabled","PUT"),("filters/9","PUT"),("filters/9/enabled","PUT")])
        self.assertIs(self.auto.f["freeleech"],False)
        self.assertEqual(self.auto.f["announce_types"],["NEW"])
        self.assertEqual(self.auto.f["actions"][0]["tags"],tag)
        self.assertEqual(self.auto.f["max_downloads"],3)
        self.assertEqual(self.auto.f["match_categories"],"TV*")
        self.assertEqual(self.auto.f["min_size"],"25MB")
        self.assertEqual(self.auto.f["max_size"],"1000MB")
        restarted=TorrentLeech(self.path,self.q,self.auto,"local")
        self.assertEqual(restarted.inspect({},[])[0]["scope"],"all")
        restarted.setup(dict(SET,enabled=False))
        self.assertFalse(self.auto.f["enabled"])
        self.assertFalse(self.auto.f["freeleech"])
        restarted.setup(dict(SET,scope="freeleech"))
        self.assertTrue(self.auto.f["enabled"] and self.auto.f["freeleech"])
        self.assertEqual(self.auto.events.count(("filters","POST")),1)

    def test_all_new_guard_and_existing_cleanup(self):
        self.rule.setup(dict(SET,scope="all"))
        self.assertTrue(self.auto.f["enabled"])
        self.assertFalse(self.auto.f["freeleech"])
        self.q.call.return_value={"server_state":{"free_space_on_disk":0}}
        self.rule.monitor(10)
        self.assertFalse(self.auto.f["enabled"])
        self.rule.monitor(0)
        self.assertTrue(self.auto.f["enabled"])
        self.assertFalse(self.auto.f["freeleech"])
        tag=self.auto.f["actions"][0]["tags"].replace(MACRO,"101")
        t=dict(SEED,tags=tag,added_on=int(time.time()))
        self.q.call.return_value=[t]
        self.rule.cleanup()
        self.rule.setup(dict(SET,scope="freeleech",target=4))
        rows=[dict(hash=KEY)]
        self.rule.inspect({KEY:t},rows)
        self.assertEqual(rows[0]["cleanup"]["target"],2)
        self.assertNotIn("Freeleech",rows[0]["filter"])

    def test_autobrr_omits_false_on_readback(self):
        self.rule.setup(dict(SET,scope="all",enabled=False))
        del self.auto.f["freeleech"]
        self.rule.setup(dict(SET,scope="all"))
        self.assertTrue(self.auto.f["enabled"])
        self.rule.setup(dict(SET,scope="freeleech",enabled=False))
        del self.auto.f["freeleech"]
        with self.assertRaises(Invalid):
            self.rule.setup(SET)
        self.assertFalse(self.auto.f["enabled"])

    def test_unknown_scope_rejected_before_writes(self):
        for value in (False,None,"","ALL","regular",[]):
            with self.assertRaises(Invalid):
                self.rule.setup(dict(SET,scope=value))
        self.assertEqual(self.auto.events,[])

    def test_changed_scope_cannot_resume_until_verified(self):
        self.rule.setup(dict(SET,scope="all"))
        self.auto.broken=True
        with self.assertRaises(Invalid):
            self.rule.setup(dict(SET,scope="freeleech"))
        self.assertFalse(self.auto.f["enabled"])
        self.assertTrue(self.rule.inspect({},[])[0]["problem"])

    def test_unexpected_broadening_does_not_resume(self):
        self.rule.setup(dict(SET,enabled=False))
        self.auto.f["freeleech"]=False
        with self.assertRaises(Invalid):
            self.rule.setup(SET)
        self.assertFalse(self.auto.f["enabled"])

    def test_pause_and_resume(self):
        self.rule.setup(SET)
        self.rule.setup(dict(SET,enabled=False))
        self.assertFalse(self.auto.f["enabled"])
        self.rule.setup(SET)
        self.assertEqual(self.auto.events.count(("filters","POST")),1)
        self.assertTrue(self.auto.f["enabled"])

    def test_never_enable_unrestricted_filter(self):
        self.auto.broken=True
        with self.assertRaises(Invalid):
            self.rule.setup(SET)
        self.assertFalse(self.auto.f["enabled"])
        self.assertNotIn(("filters/9/enabled","PUT"),self.auto.events)

    def test_no_link_if_irc_disconnected(self):
        self.rule.setup(SET)
        self.auto.net[0]["connected"]=False
        status=self.rule.inspect({},[])[0]
        self.assertTrue(status["enabled"])
        self.assertFalse(status["live"])

    def test_invalid_key_nick_client(self):
        for changes in (dict(key="bad"),dict(key="<"+"b"*20+">"),dict(nick=""),dict(client=8)):
            with self.assertRaises(Invalid):
                self.rule.setup(dict(SET,**changes))
        self.assertEqual(self.auto.events,[])
        self.assertEqual(key_from("https://rss.torrentleech.org/"+"b"*20),"b"*20)

    def test_existing_indexer_and_network(self):
        self.auto.idx=[dict(id=8,identifier="torrentleech",implementation="irc",enabled=True)]
        self.auto.net=[dict(server=SERVER,enabled=True,channels=[dict(name=CHANNEL,enabled=True)])]
        self.rule.setup(dict(SET,key="",nick=""))
        self.assertEqual(self.auto.events[0],("filters","POST"))

    def test_migration_and_pending_legacy_task(self):
        with self.rule.db() as db:
            db.execute("CREATE TABLE rule(active INTEGER,target REAL,hours REAL,url TEXT)")
            db.execute("INSERT INTO rule VALUES(1,3,2,'private')")
            db.execute("INSERT INTO tasks VALUES(?,?,NULL,NULL,3,2,'9',?,1)",
                       ("bountix-tl-old",self.rule.client,time.time()))
        rule=TorrentLeech(self.path,self.q,self.auto,"local")
        self.q.call.return_value=[dict(SEED,tags="bountix-tl-old",added_on=int(time.time()))]
        rule.cleanup()
        info=rule.inspect({},[])[0]
        self.assertFalse(info["configured"])
        self.assertEqual((info["target"],info["hours"]),(3,2))
        self.assertNotIn("private",json.dumps(info))
        with rule.db() as db:
            self.assertEqual(db.execute("SELECT active FROM rule").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT hash FROM tasks").fetchone()[0],KEY)
        self.assertFalse(self.auto.events)

    def test_two_simultaneous_matches(self):
        t=self.managed()
        other=dict(t,hash="e"*40,tags=t["tags"][:-2]+"90",ratio=0)
        self.q.call.return_value=[dict(t,ratio=0),other]
        self.rule.cleanup()
        with self.rule.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0],2)

    def test_no_rebind(self):
        t=self.managed()
        self.q.call.return_value=[]
        self.rule.cleanup()
        self.q.call.return_value=[dict(t,added_on=t["added_on"]+1)]
        self.rule.cleanup()
        with self.rule.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0],0)

    def test_invalid_target(self):
        for value in [0,-1,None,True,"2",float("nan"),float("inf")]:
            with self.assertRaises(Invalid): limits(dict(target=value))

    def test_eligibility(self):
        self.assertTrue(ready(SEED,2,1))
        for fields in [dict(progress=.99),dict(state="checkingUP"),dict(ratio=1.9999),
                       dict(amount_left=1),dict(downloaded=0),dict(ratio=9999),dict(seeding_time=3599)]:
            self.assertFalse(ready(dict(SEED,**fields),2,1))

    def test_restart_and_delete(self):
        t=self.managed()
        rule=TorrentLeech(self.path,self.q,self.auto,"local")
        self.q.call.side_effect=[[t],[t],[]]
        rule.cleanup()
        self.q.action.assert_called_once_with("remove",KEY)
        logs=rule.inspect({},[])[1]
        self.assertEqual(logs[0]["status"],"Removed")

    def test_manual_override(self):
        t=self.managed()
        self.rule.setup(dict(SET,target=4))
        view=[dict(hash=KEY)]
        self.rule.inspect({KEY:t},view)
        self.assertEqual(view[0]["cleanup"]["target"],2)
        self.rule.edit(dict(hash=KEY,tag=t["tags"],enabled=True,target=2.5,hours=2))
        self.rule.cleanup()
        self.q.action.assert_not_called()
        self.rule.edit(dict(hash=KEY,tag=t["tags"],enabled=False))
        self.q.call.return_value=[dict(t,ratio=4,seeding_time=9000)]
        self.rule.cleanup()
        self.q.action.assert_not_called()

    def test_readded_or_removed(self):
        t=self.managed()
        self.q.call.return_value=[dict(t,added_on=t["added_on"]+1)]
        self.rule.cleanup()
        self.q.action.assert_not_called()
        with self.rule.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0],0)

    def test_duplicate_tag_or_changed_target(self):
        t=self.managed()
        self.q.call.return_value=[t,dict(t,hash="a"*40)]
        self.rule.cleanup()
        self.q.action.assert_not_called()
        self.q.call.side_effect=[[t],[dict(t,tags="")]]
        self.rule.cleanup()
        self.q.action.assert_not_called()

    def test_unrelated_torrent(self):
        t=self.managed()
        other=dict(t,hash="e"*40,tags="manual",name=t["name"])
        self.q.call.return_value=[other]
        self.rule.cleanup()
        self.q.action.assert_not_called()

    def test_actual_multipart(self):
        q=bountix.Qbit()
        q.cookie="SID=sample"
        bountix.cfg["qb"]="http://127.0.0.1:8080"
        with patch("bountix.fetch",return_value=(b"Ok.",{})) as fetch:
            q.call("torrents/add",{"tags":"bountix-tl-test","ratioLimit":"-1"},file=b"d4:infoee")
            raw=fetch.call_args.args[2]
            self.assertIn(b'name="tags"\r\n\r\nbountix-tl-test\r\n',raw)
            self.assertIn(b'name="ratioLimit"\r\n\r\n-1',raw)
            q.action("remove",KEY)
            self.assertIn(b"deleteFiles=false",fetch.call_args.args[2])

if __name__ == "__main__":
    unittest.main()
