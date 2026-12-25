"""Run only on a disposable, network-isolated Ubuntu GitHub runner."""
import hashlib
import re
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError

import bountix as b
import provision
import torrentleech as tl


def wait_for(fn, label, timeout=24):
    for _ in range(timeout*4):
        try:
            value=fn()
            if value:
                print("PASS",label,flush=True)
                return value
        except OSError:
            pass
        time.sleep(.25)
    raise RuntimeError(label)


def serve_irc(ctx, listener, announce):
    sock,_=listener.accept()
    with ctx.wrap_socket(sock,server_side=True) as conn:
        def send(s):
            conn.sendall((s+"\r\n").encode())
        nick=""
        for raw in conn.makefile("rb"):
            words=raw.decode().strip().split()
            if not words:
                continue
            print("Fixture IRC",words[0])
            if words[0]=="CAP" and words[1]=="LS":
                send(":fixture CAP * LS :")
            elif words[0]=="NICK":
                nick=words[1].lstrip(":")
            elif words[0]=="PING":
                send("PONG "+words[-1])
            elif words[0]=="USER":
                send(f":fixture 001 {nick} :Welcome")
                send(f":fixture 376 {nick} :End of MOTD")
            elif words[0]=="JOIN":
                ch=tl.CHANNEL
                send(f":{nick}!test@localhost JOIN :{ch}")
                send(f":fixture 353 {nick} = {ch} :{nick} _AnnounceBot_")
                send(f":fixture 366 {nick} {ch} :End")
                if not announce.wait(40):
                    return
                for number,flag in [(81,""),(82,"freeleech")]:
                    send(f":_AnnounceBot_!bot@localhost PRIVMSG {ch} :New Torrent Announcement: <PC :: Iso>  Name:'Linux.Fixture.{number}' uploaded by 'Anonymous' {flag} -  https://www.torrentleech.org/torrent/{number}")
                    time.sleep(.6)


class Fixture(BaseHTTPRequestHandler):
    requests=[]
    def log_message(self,*args):
        pass

    def do_GET(self):
        number=self.path.split("/")[3]
        self.requests.append(number)
        name=("Linux.Fixture."+number).encode()
        data=b"d4:infod6:lengthi1e4:name"+str(len(name)).encode()+b":"+name+b"12:piece lengthi16384e6:pieces20:"+hashlib.sha1(b"x").digest()+b"7:privatei1eee"
        self.send_response(200)
        self.send_header("Content-Type","application/x-bittorrent")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def run(root):
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.listdir("/sys/class/net")==["lo"]
    assert all(socket.gethostbyname(h)=="127.0.0.1" for h in (tl.SERVER,"www.torrentleech.org"))
    cert=root/"fixture.crt"
    pem=root/"fixture.key"
    subprocess.run(["openssl","req","-new","-x509","-newkey","rsa:2048","-nodes","-days","1",
                    "-keyout",pem,"-out",cert,"-subj","/CN=localhost","-addext",
                    "subjectAltName=DNS:irc.torrentleech.org,DNS:www.torrentleech.org"],check=True,stderr=subprocess.DEVNULL)
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert,pem)
    announce=threading.Event()
    listener=socket.create_server(("127.0.0.1",7021))
    threading.Thread(target=serve_irc,args=(ctx,listener,announce),daemon=True).start()
    server=HTTPServer(("127.0.0.1",443),Fixture)
    server.socket=ctx.wrap_socket(server.socket,server_side=True)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    env=dict(os.environ,HOME=str(root),XDG_CONFIG_HOME=str(root/".config"),SSL_CERT_FILE=str(cert))
    pw=secrets.token_hex(19)
    qb=root/".config/qBittorrent/qBittorrent.conf"
    qb.parent.mkdir(parents=True)
    qb.write_text(provision.qb_config(pw))
    provision.STATE=root/"setup.json"
    b.CONFIG=root/"config.json"
    b.cfg.update(auto="http://127.0.0.1:7474",qb="http://127.0.0.1:8080",user="admin",password=pw)
    clients=[]
    try:
        out=(root/"qb-output").open("wb")
        for args in [["stdbuf","-oL","qbittorrent-nox","--webui-port=8080"],["/opt/bountix/autobrr","--config="+str(root/"autobrr")]]:
            proc=subprocess.Popen(args,env=env,stdin=subprocess.PIPE,stdout=out if args[0]=="stdbuf" else subprocess.DEVNULL,stderr=subprocess.STDOUT)
            clients.append(proc)
            proc.stdin.write(b"y\n")
            proc.stdin.flush()
        for port in (8080,7474):
            wait_for(lambda:socket.create_connection(("127.0.0.1",port),.5),"Local service "+str(port))
        temp=re.search(r"temporary password is provided for this session:\s*(\S+)",(root/"qb-output").read_text())
        if temp:
            b.cfg["password"]=temp[1]
            b.Qbit().call("app/setPreferences",{"json":json.dumps({"web_ui_password":pw})})
            b.cfg["password"]=pw
        print("qBittorrent",b.qb.call("app/version"))
        state=dict(auto_password=secrets.token_hex(20),password=pw)
        # Simulate the pre-IRC installer and its original limited API token.
        provision.SCOPES=["downloaders:read","filters:write","releases:read"]
        provision.connect(state,provision.session_api(b.cfg["auto"]))
        state.pop("native_tracker",None)
        provision.save(provision.STATE,state)
        provision.save(b.CONFIG,b.cfg)
        # The isolated fixture launches the two daemons directly, without systemd.
        provision.verify_listener=lambda name,port: None
        provision.upgrade_tracker()
        b.cfg.update(json.loads(b.CONFIG.read_text()))
        assert b.cfg.get("tracker_token")
        print("PASS migrated scoped API key and registered client")
        client=b.clients(b.autobrr("downloaders"))[0]["id"]
        def api(path,payload=None,method="GET"):
            try:
                return b.autobrr(path,payload,method)
            except HTTPError as exc:
                print(method,path,exc.code)
                if path.startswith("filters"):
                    print(re.sub(r"[A-Za-z0-9_-]{16,}","[redacted]",exc.read(350).decode(errors="replace")))
                raise
        rule=tl.TorrentLeech(root/"test.db",b.qb,api,"test")
        p=dict(key=secrets.token_hex(10),nick="local_bot",client=client,enabled=True,target=2,hours=0)
        try:
            b.rss=rule
            b.change("torrentleech",p)
            assert rule.details(rule.current())["enabled"]
        except Exception:
            row=rule.current()
            if row.get("fid"):
                f=tl.one(api("filters/"+str(row["fid"])))
                print("Filter", {k:f.get(k) for k in ("id","enabled","freeleech","announce_types")})
                print("Indexers",[(x.get("id"),x.get("identifier")) for x in f.get("indexers") or []])
                print("Actions",[(x.get("type"),x.get("client_id"),x.get("tags","").endswith(tl.MACRO)) for x in f.get("actions") or []])
            raise
        print("PASS saved native filter and validated action")
        try:
            wait_for(lambda: (tl.channel(rule.sources()[1]) or {}).get("monitoring"),"Mock IRC joined")
        finally:
            net=rule.sources()[1] or {}
            print("Connected",net.get("connected"),"channels",[(c["name"],c.get("state"),c.get("monitoring")) for c in net.get("channels") or []])
        rule.setup(dict(enabled=False,target=2,hours=0))
        rule.setup(dict(enabled=True,target=2,hours=0))
        assert rule.status_info(rule.current())["live"]
        rule.setup(dict(p,smart=dict(minMB=1,maxMB=3000,categories="PC*",daily=3)))
        assert rule.details(rule.current())["max_downloads"]==3
        rule.setup(dict(p,smart=dict(daily=3)))
        rule.monitor(999999)
        assert rule.options()["held"] and not rule.details(rule.current())["enabled"]
        rule.monitor(0)
        assert rule.details(rule.current())["enabled"] and rule.history()
        print("PASS smart freeleech, history, guard pause and resume")
        announce.set()
        try:
            torrents=wait_for(lambda:b.qb.call("torrents/info"),"IRC → autobrr → qBittorrent")
        finally:
            print("Fixture IDs requested",Fixture.requests)
            for r in tl.items(api("release?limit=10")):
                print("Release",r.get("torrent_id"),r.get("freeleech"),r.get("filter_status"),r.get("push_status"))
        assert Fixture.requests==["82"] and len(torrents)==1
        tag=torrents[0]["tags"]
        assert tag==rule.current()["prefix"]+"82", "Tag macro did not expand"
        rule.cleanup()
        assert rule.inspect({torrents[0]["hash"]:torrents[0]},torrents)[0]["enabled"]
        assert torrents[0]["cleanup"]["target"]==2
        view=b.state()
        assert p["key"] not in json.dumps(view)
        assert view["rss"]["live"] and view["torrents"][0]["cleanup"]["target"]==2
        assert not view["filters"]
        print("PASS Bountix state and private key redaction")
        item=dict(hash=torrents[0]["hash"],added=torrents[0]["added_on"],tag=tag)
        b.change("speed",dict(scope="global",upLimit=333,downLimit=444))
        b.change("speed",dict(item,scope="torrent",upLimit=222,downLimit=111))
        b.change("bulk",dict(items=[item],action="target",target=3,hours=5))
        b.change("bulk",dict(items=[item],action="pause"))
        wait_for(lambda:b.state()["torrents"][0]["state"]=="Paused","bulk pause")
        view=b.state()
        assert view["upLimit"]==333 and view["downLimit"]==444, (view["upLimit"],view["downLimit"])
        assert view["torrents"][0]["upLimit"]==222 and view["torrents"][0]["downLimit"]==111
        assert view["torrents"][0]["cleanup"]["target"]==3
        b.change("bulk",dict(items=[item],action="resume"))
        disk=root/"Downloads"
        disk.mkdir(exist_ok=True)
        os.environ["BOUNTIX_DOWNLOADS"]=str(disk)
        tmp=disk/"synthetic.txt"
        tmp.write_text("synthetic")
        f=next(x for x in b.storage.scan(disk,b.qb)["files"] if x["path"]==tmp.name)
        b.change("deleteFiles",dict(confirm=True,files=[f]))
        assert not tmp.exists()
        print("PASS storage, global and per-transfer limits, bulk targets and resume")
        rule.setup(dict(p,enabled=False))
        assert not rule.details(rule.current())["enabled"]
        assert len(tl.items(api("filters")))==1
        print("PASS only freeleech accepted, target attached, pause without duplication")
    finally:
        for proc in clients:
            proc.terminate()
        for proc in clients:
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        out.close()
        server.shutdown()
        server.server_close()
        listener.close()

if __name__=="__main__":
    subprocess.run(["bash","install.sh","--check"],check=True)
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder))
