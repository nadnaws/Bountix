import json
from datetime import datetime,timezone
from email.utils import formatdate
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock,patch

import bountix
from torrentleech import RSS,Invalid,parse,ready,limits,address,approved_ids

URL="https://rss.torrentleech.org/synthetic-token"
KEY="f"*40
SET=dict(feed=URL,enabled=True,target=2,hours=0)
SEED=dict(hash=KEY,added_on=int(time.time()),name="Demo",state="uploading",ratio=2,downloaded=100,
          uploaded=200,progress=1,amount_left=0,seeding_time=3600)

def item(n,flag="<freeleech>true</freeleech>",extra=""):
    return f'<item><title>Freeleech</title><link>https://www.torrentleech.org/rss/download/{n}/private/test.torrent</link>{flag}{extra}</item>'

def feed(*items):
    return ("<rss><channel>"+''.join(items)+"</channel></rss>").encode()


class RSSCases(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path=temp.name+"/data.db"
        self.q=Mock()
        self.source=feed(item(1))
        self.reader=Mock(side_effect=lambda url:(self.source if url==URL else b"d4:infoee",{}))
        self.auto=Mock(return_value={"data":[]})
        self.rule=RSS(self.path,self.q,self.reader,self.auto,"local")
        self.rule.setup(SET)

    def poll(self,*items):
        with self.rule.db() as db:
            db.execute("UPDATE rule SET checked=0")
        self.source=feed(item(1),*items)
        self.rule.intake()

    def managed(self):
        self.poll(item(2))
        tag=self.q.call.call_args.args[1]["tags"]
        t=dict(SEED,tags=tag,added_on=int(time.time()))
        self.q.call.return_value=[t]
        self.rule.cleanup()
        self.q.action.assert_not_called()
        return t

    def test_one_minute_poll_and_deduplication(self):
        with self.rule.db() as db:
            db.execute("UPDATE rule SET checked=1000, since=1000")
        self.reader.reset_mock()
        self.source = feed(item(1), item(2))
        with patch("torrentleech.time.time") as clock:
            clock.return_value = 1059.99
            self.rule.intake()
            self.reader.assert_not_called()
            clock.return_value = 1060
            self.rule.intake()
            self.q.call.assert_called_once()
            self.assertEqual(self.rule.next_poll_delay(), 60)
            clock.return_value = 1067
            restarted = RSS(self.path, self.q, self.reader, self.auto, "local")
            self.assertEqual(restarted.next_poll_delay(), 53)
            clock.return_value = 1120
            restarted.intake()
            self.assertEqual(sum(c.args[0] == URL for c in self.reader.call_args_list), 2)
            self.q.call.assert_called_once()

    def test_paused_rule_does_not_poll(self):
        self.rule.setup(dict(SET, enabled=False))
        self.reader.reset_mock()
        self.poll(item(2))
        self.reader.assert_not_called()
        self.assertEqual(self.rule.next_poll_delay(), 60)

    def test_feed_url(self):
        self.assertEqual(address("synthetic-token"),URL)
        for url in ["https://rss.torrentleech.org.example.org/key12345","https://user@rss.torrentleech.org/abcdefgh",
                    "http://rss.torrentleech.org/abcdefgh","https://localhost/abcd1234","https://example.org:443/abcdefgh"]:
            with self.assertRaises(Invalid): address(url)
        for raw in [feed(item(42).replace("www.torrentleech.org","example.net")),b'<!DOCTYPE rss><rss/>',b'<html/>']:
            with self.assertRaises(Invalid): parse(raw)

    def test_initial_and_repeat(self):
        self.q.call.assert_not_called()
        self.poll(item(2),item(2))
        self.poll(item(2))
        self.q.call.assert_called_once()
        args=self.q.call.call_args
        self.assertEqual(args.args[0],"torrents/add")
        self.assertTrue(args.args[1]["tags"].startswith("bountix-tl-"))
        self.assertEqual(args.kwargs["file"],b"d4:infoee")
        self.assertNotIn("synthetic-token",json.dumps(self.rule.inspect({},[])))

    def test_only_verified(self):
        self.poll(item(2,""),item(3,"<freeleech>0</freeleech>"),
                  item(4,'<attr name="downloadvolumefactor" value="0.5"/>'),
                  item(5,"<freeleech>1</freeleech><freeleech_percent>50</freeleech_percent>"),
                  item(6,"<category>Freeleech</category>"),
                  item(7,extra="<pubDate>"+formatdate(time.time()-86400)+"</pubDate>"))
        self.q.call.assert_called_once()
        self.assertIn("/6/",self.reader.call_args.args[0])

    def test_irc_fallback(self):
        now=datetime.now(timezone.utc).isoformat()
        r=dict(indexer=dict(identifier="torrentleech"),implementation="IRC",torrent_id="7",freeleech=True,timestamp=now)
        self.auto.return_value=dict(data=[r,dict(r,torrent_id="8"),dict(r,torrent_id="9",implementation="rss")])
        self.poll(item(7,""),item(8,"<freeleech>0</freeleech>"),item(9,""))
        self.q.call.assert_called_once()
        self.assertIn("/7/",self.reader.call_args.args[0])
        self.assertFalse(approved_ids([dict(r,freeleech=False)],time.time()))

    def test_late_irc_confirmations_survive_restart_and_add_once(self):
        self.rule.setup(dict(SET,feed='synthetic-token'))
        self.poll(item(2,""),item(3,""))
        self.q.call.assert_not_called()
        self.assertIn("2 awaiting confirmation",self.rule.inspect({},[])[0]["note"])
        self.rule=RSS(self.path,self.q,self.reader,self.auto,"local")
        self.auto.return_value={"data":[dict(indexer=dict(identifier="torrentleech"),
            implementation="IRC",torrent_id=n,freeleech=True,timestamp=datetime.now(timezone.utc).isoformat())
            for n in ("1","2","3")]}
        self.poll(item(2,""))
        self.q.call.assert_called_once()
        self.poll(item(2,""),item(3,""))
        self.poll(item(2,""),item(3,""))
        self.assertEqual(self.q.call.call_count,2)
        self.assertIn("0 awaiting confirmation", self.rule.inspect({},[])[0]["note"])

    def test_update_preserves_old_seen_ids_and_rule(self):
        with self.rule.db() as db:
            db.execute("DROP TABLE pending")
            db.execute("INSERT INTO seen VALUES('42')")
        self.rule=RSS(self.path,self.q,self.reader,self.auto,"local")
        self.poll(item(42),item(43,""))
        self.q.call.assert_not_called()
        self.assertIn("1 awaiting confirmation",self.rule.inspect({},[])[0]["note"])
        self.assertEqual(self.rule.inspect({},[])[0]["target"],SET["target"])

    def test_pending_deadline_never_extends(self):
        with patch("torrentleech.time.time") as clock:
            clock.return_value=1000
            self.poll(item(8,""),item(9,""))
            clock.return_value=1540
            self.poll(item(8,""),item(9,""))
            clock.return_value=1600
            self.poll(item(8),item(9,""))
            self.q.call.assert_called_once()
            clock.return_value=1660
            self.poll(item(8),item(9))
            self.assertIn("1 skipped",self.rule.inspect({},[])[0]["note"])
            self.q.call.assert_called_once()

    def test_negative_marker_and_pause_cancel_pending(self):
        self.poll(item(2,""),item(3,""))
        self.poll(item(2,"<freeleech>false</freeleech>"),item(3,""))
        self.poll(item(2),item(3,""))
        self.rule.setup(dict(SET,enabled=False))
        self.source=feed(item(1))
        self.rule.setup(SET)
        self.poll(item(2),item(3))
        self.q.call.assert_not_called()

    def test_markerless_feed_status_and_api_outage(self):
        self.auto.side_effect=ValueError("private-token")
        self.source=feed(item(1,""),item(2,""))
        with self.rule.db() as db:
            db.execute("UPDATE rule SET checked=0")
        self.rule.intake()
        note=self.rule.inspect({},[])[0]["note"]
        self.assertIn("2 in feed · 1 new · 1 awaiting confirmation",note)
        self.assertIn("No feed markers. Could not read autobrr releases",note)
        self.assertNotIn("private-token",note)
        self.q.call.assert_not_called()

    def test_pause_and_reenable(self):
        self.rule.setup(dict(SET,enabled=False))
        self.poll(item(2))
        self.rule.setup(SET)
        self.poll(item(2))
        self.q.call.assert_not_called()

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
        rule=RSS(self.path,self.q,self.reader,self.auto,"local")
        self.q.call.side_effect=[[t],[t],[]]
        rule.cleanup()
        self.q.action.assert_called_once_with("remove",KEY)
        logs=rule.inspect({},[])[1]
        self.assertEqual(logs[0]["status"],"Removed")
        self.assertEqual(logs[1]["status"],"Approved")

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
