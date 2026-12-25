import json
import unittest
from datetime import datetime, timezone
from email.message import Message
from io import BytesIO
from unittest.mock import patch

import bountix

HASH = "a" * 40
T = dict(name="Ubuntu", state="stalledUP", added_on=1770000000, progress=1,
         tracker="https://example.org/secret/passkey", tags="bountix-test")
F = dict(id=3, name="Linux", enabled=True, actions=[{"tags":"bountix-test"}])
R = dict(name="Ubuntu", indexer={"name":"Ubuntu"}, download_url="secret",
         action_status=[dict(status="PUSH_APPROVED", filter="Linux", type="QBITTORRENT")],
         timestamp=datetime.fromtimestamp(T["added_on"], timezone.utc).isoformat())


class Tests(unittest.TestCase):
    def setUp(self):
        bountix.cfg.update(qb="http://127.0.0.1:8080", auto="http://127.0.0.1:7474",
                        user="test", password="secret", token="secret", origin="http://127.0.0.1:8787")
        bountix.sessions.clear()
        bountix.attempts.clear()

    def test_join(self):
        rules = bountix.filters([F])
        recent = bountix.releases({"data":[R]})
        out = bountix.join({HASH:T},rules,recent)[0]
        self.assertEqual((out["filter"],out["source"],out["tracker"]),("Linux","Tag","example.org"))
        self.assertNotIn("secret",json.dumps([out,recent]))
        self.assertEqual(bountix.join({HASH:T},[],recent)[0]["source"],"Inferred")
        self.assertFalse(bountix.join({HASH:T},[],recent*2)[0]["filter"])
        self.assertFalse(bountix.join({HASH:T,"b":T},[],recent)[0]["filter"])
        self.assertFalse(bountix.join({HASH:dict(T,added_on=1)},[],recent)[0]["filter"])
        self.assertFalse(bountix.join({HASH:T},[],[dict(recent[0],status="Rejected")])[0]["filter"])

    def test_states(self):
        for s,v in [("pausedDL","Paused"),("stoppedUP","Paused"),("queuedUP","Queued"),
                    ("missingFiles","Error"),("checkingDL","Checking"),("downloading","Downloading")]:
            self.assertEqual(bountix.status(s,.2),v)

    def test_qbit_versions(self):
        for version, op, expected in [("v4.6.3","pause","pause"),("v5.1","pause","stop"),
                                     ("v5.0","resume","start"),("v4.6","resume","resume")]:
            q = bountix.Qbit()
            with patch.object(q,"call",return_value=version) as call:
                q.action(op,HASH)
                call.assert_called_with("torrents/"+expected,dict(hashes=HASH))
                q.action("remove",HASH)
                call.assert_called_with("torrents/delete",dict(hashes=HASH,deleteFiles="false"))
                with self.assertRaises(bountix.BadInput):
                    q.action("remove","all")

    def test_login_cookie_and_multipart(self):
        q = bountix.Qbit()
        meta = {"Set-Cookie":"SID_8080=example; Path=/"}
        with patch("bountix.fetch",side_effect=[(b"Ok.",meta),(b"Ok.",{})]) as fetch:
            q.call("torrents/add",file=b"d4:infoee")
            args=fetch.call_args.args
            self.assertEqual(args[3]["Cookie"],"SID_8080=example")
            self.assertIn(b'name="torrents"',args[2])
            self.assertIn(b'd4:infoee',args[2])

    def test_inputs(self):
        with patch.object(bountix.qb,"call") as call:
            url="magnet:?xt=urn:btih:"+HASH
            bountix.change("add",dict(magnet=url))
            call.assert_called_with("torrents/add",dict(urls=url))
            for bad in [url+"\nhttp://example.org", "http://example.org", ""]:
                with self.assertRaises(bountix.BadInput):
                    bountix.change("add",dict(magnet=bad))
        with self.assertRaises(bountix.BadInput):
            bountix.change("toggle",dict(id=3,enabled="false"))

    def test_automation(self):
        with patch("bountix.autobrr",side_effect=[[dict(type="QBITTORRENT",id=1,name="Local",enabled=True)],[],None,None]) as api:
            bountix.change("new",dict(name="Linux",match="*ubuntu*",client=1))
            path,body,method=api.call_args.args
            self.assertEqual((path,method,body["enabled"]),("filters","POST",False))
            self.assertTrue(body["actions"][0]["tags"].startswith("bountix-"))
            bountix.change("toggle",dict(id=5,enabled=False))
            api.assert_called_with("filters/5/enabled",dict(enabled=False),"PUT")

    def test_manual_remove_defaults_to_keep(self):
        with patch.object(bountix.qb, "call") as call:
            for args in ({}, {"deleteFiles": False}):
                bountix.change("remove", dict(hash=HASH, **args))
                call.assert_called_once_with("torrents/delete", {"hashes": HASH, "deleteFiles": "false"})
                call.reset_mock()

    def test_manual_delete_requires_explicit_boolean_and_timestamp(self):
        with patch.object(bountix.qb, "call") as call:
            for flag in ("false", "true", 1, 0, [], {}, None):
                with self.assertRaises(bountix.BadInput):
                    bountix.change("remove", dict(hash=HASH, deleteFiles=flag, added=123))
            for added in (None, False, 0, "123"):
                with self.assertRaises(bountix.BadInput):
                    bountix.change("remove", dict(hash=HASH, deleteFiles=True, added=added))
            for key in ("all", HASH+"|"+HASH, "../files"):
                with self.assertRaises(bountix.BadInput):
                    bountix.change("remove", dict(hash=key, deleteFiles=True, added=123))
            call.assert_not_called()

    def test_manual_delete_rechecks_identity(self):
        row = dict(hash=HASH, added_on=123)
        for rows in ([], [row,row], [dict(row,added_on=456)], [dict(row,hash="b"*40)]):
            with patch.object(bountix.qb, "call", return_value=rows) as call:
                with self.assertRaises(bountix.BadInput):
                    bountix.change("remove", dict(hash=HASH, deleteFiles=True, added=123))
                call.assert_called_once_with("torrents/info?hashes="+HASH)

    def test_partial_outage(self):
        with patch.object(bountix.qb,"call",return_value={"torrents":{HASH:T}}), patch("bountix.autobrr",side_effect=TimeoutError):
            result=bountix.state()
            self.assertTrue(result["qb"])
            self.assertFalse(result["auto"])
            self.assertEqual(len(result["torrents"]),1)
            self.assertEqual(len(result["errors"]),3)

    def test_routes(self):
        def route(op,p=None,token="",origin=None):
            h=bountix.Handler.__new__(bountix.Handler)
            h.connection=unittest.mock.Mock()
            h.send=unittest.mock.Mock()
            h.headers=Message()
            h.headers["Host"]="127.0.0.1:8787"
            h.headers["X-Bountix"]="1"
            h.headers["Cookie"]="bountix_session="+token
            if origin: h.headers["Origin"]=origin
            h.path="/api/"+op
            h.command="GET" if p is None else "POST"
            raw=json.dumps(p).encode()
            h.rfile=BytesIO(raw)
            h.headers["Content-Length"]=str(len(raw))
            h.headers["Content-Type"]="application/json"
            h.do_GET()
            return h.send.call_args.args
        bountix.cfg.update(salt="ab"*16,verifier=bountix.verifier("sample","ab"*16))
        self.assertEqual(route("state")[0],401)
        self.assertEqual(route("login",dict(password="wrong"))[0],401)
        token=route("login",dict(password="sample"))[2]
        self.assertEqual(route("session",token=token)[1],{"ok":True})
        self.assertEqual(route("remove",dict(hash=HASH),token,"https://example.org")[0],403)
        self.assertEqual(route("remove",None,token)[0],405)
        with patch.object(bountix.qb, "call", return_value=[dict(hash=HASH,added_on=123,content_path="/tmp/test")]) as call:
            args = dict(hash=HASH,deleteFiles=True,added=123)
            self.assertEqual(route("remove",args)[0],401)
            self.assertEqual(route("remove",args,token,"https://example.org")[0],403)
            call.assert_not_called()
            self.assertEqual(route("remove",args,token)[0],200)
            call.assert_called_with("torrents/delete",dict(hashes=HASH,deleteFiles="true"))
        bountix.sessions[token]=0
        self.assertEqual(route("state",token=token)[0],401)
        token=route("login",dict(password="sample"))[2]
        self.assertEqual(route("logout",{},token)[0],200)
        self.assertEqual(route("session",token=token)[1],{"ok":False})


if __name__ == "__main__":
    unittest.main()
