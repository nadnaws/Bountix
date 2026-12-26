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


def serve_irc(ctx, listener, announce, second):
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
                if not second.wait(60):
                    return
                for number,flag in [(83,""),(84,"freeleech")]:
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


def dashboard_test(root):
    import shutil
    if shutil.which("setfacl"):
        # Exercise the installer ACL commands as the file owner, with a separate dashboard UID.
        group="nogroup"
        fixture=Path(tempfile.mkdtemp(prefix="test-acl-"))
        os.chown(fixture,65534,65534)
        try:
            cmd=Path("install.sh").read_text()
            calls=cmd.split("  # find must",1)[1].split("\n",1)[1].split("  managed_files=1",1)[0]
            calls=calls.replace("bountix-qb","nobody").replace("g:nobody:","g:nogroup:")
            with tempfile.TemporaryDirectory(prefix="bountix.",dir="/tmp") as private:
                os.chmod(private,0o700)
                subprocess.run(["bash","-eu","-c",'root="$1"\n'+calls,"test",fixture],cwd=private,check=True)
            print("PASS updater inside a private root-only directory")
            subprocess.run(["runuser","-u","nobody","--","bash","-c",'umask 077; mkdir "$1/new"; echo fixture > "$1/new/item"',"test",fixture],check=True)
            subprocess.run(["runuser","-u","www-data","-g",group,"--","bash","-ec",'grep -q fixture "$1/new/item"; rm "$1/new/item"',"test",fixture],check=True)
            print("PASS managed Downloads ACL")
        finally:
            shutil.rmtree(fixture)
    else:
        print("Ubuntu runner has no setfacl installed")
    chrome=shutil.which("google-chrome") or shutil.which("chromium")
    assert chrome, "Chrome unavailable"
    tests=r"""
    <script>
    (async()=>{
        const check=(test,label)=>{if(!test)throw Error(label)}
        const click=(act,id='')=>{
            const sel='[data-act="'+act+'"]'+(id?'[data-id="'+id+'"]':'');
            const button=document.querySelector(sel);
            check(button,sel);
            button.click()
        }
        const fit=()=>{
            check(document.documentElement.scrollWidth<=innerWidth,view+' overflow '+document.documentElement.scrollWidth+'/'+innerWidth);
            check(document.querySelector('nav').scrollWidth<=document.querySelector('nav').clientWidth+1,'nav overflow')
        }
        const page=name=>{click('page',name);fit()}
        check(document.querySelectorAll('.torrentRow.entry').length===12,'transfers');
        if(innerWidth===1024)check(motionOff.matches,'reduced setting');
        if(motionOff.matches){
            check(!document.getElementById('intro'),'reduced motion');
            document.getElementById('replay').click();check(!document.getElementById('intro'),'no replay');
        }else{
            check(document.querySelectorAll('.pulse i').length===35,'intro');
            check(document.querySelector('.signature').getAnimations().length>0,'docking motion');
            document.querySelector('.skip').click();check(!document.querySelector('main').inert,'skip');
            document.getElementById('replay').click();
            check(document.querySelector('#intro'),'replay');
            document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));check(!document.querySelector('#intro'),'dismiss');
            check(getComputedStyle(document.querySelector(innerWidth>700?'aside':'nav')).backdropFilter!=='none','glass');
        }
        // Check the final canvas color independently of theme transition timing.
        document.body.style.setProperty('transition','none','important');
        fit();check(isDark(),'dark default');
        check(getComputedStyle(document.getElementById('dn')).color==='rgb(255, 97, 102)','red download');
        check(getComputedStyle(document.getElementById('ul')).color==='rgb(234, 213, 180)','warm upload');
        check(getComputedStyle(document.body).backgroundColor==='rgb(0, 0, 0)','night');
        click('torrent','1');click('uploadOnly','1');dialog.querySelector('form').requestSubmit()
        await Promise.resolve();await Promise.resolve()
        const partial=data.torrents[0]
        check(partial.state==='Seeding'&&partial.uploadOnly&&partial.down===0&&partial.up>0,'upload only')
        check(document.querySelector('#listing').textContent.includes('Upload only'),'upload only label')
        fit()
        click('torrent','1');click('restoreDownload','1');dialog.querySelector('form').requestSubmit()
        await Promise.resolve();await Promise.resolve()
        check(partial.state==='Downloading'&&!partial.uploadOnly&&partial.down>0,'restore')
        click('uploadCheck');check(dialog.textContent.includes('No active global rate cap'),'global diagnostic');dialog.close();
        data.torrents[0].upLimit=200;
        click('torrent','1');dialog.querySelector('[data-act="uploadCheck"]').click();
        check(dialog.textContent.includes('Upload cap set'),'transfer diagnostic');
        dialog.querySelector('[name=torrent]').click();
        dialog.querySelector('form').requestSubmit();
        check(!data.torrents[0].upLimit,'clear individual cap');dialog.close();
        await Promise.resolve();await Promise.resolve();
        check(!document.querySelector('input.check'),'opt-in selection');
        click('toggleSelect');
        click('pickRow','1');click('pickRow','5');check(chosen.size===2,'selection');
        click('batch','target');check(dialog.open,'target');dialog.close();
        click('batch','pause');check(data.torrents[0].state==='Paused','pause');
        click('speed');check(dialog.querySelector('[name=up]'),'speed');dialog.close();
        click('torrent','1');click('speed','1');check(dialog.textContent.includes('Transfer limits'),'per-torrent');dialog.close();
        page('Automation');click('rss');check(dialog.querySelector('[name=daily]'),'limit');
        check(!dialog.querySelector('[name=erase]').checked,'delete off');
        const scope=dialog.querySelector('[name=scope]');
        check(scope.value==='freeleech'&&!document.querySelector('#scopeHelp').offsetHeight,'freeleech default');
        scope.value='all';
        check(document.querySelector('#scopeHelp').offsetHeight>0,'ratio warning');
        dialog.querySelector('form').requestSubmit();
        await Promise.resolve();await Promise.resolve();
        check(data.rss.scope==='all'&&document.querySelector('#rss').textContent.includes('All new torrents'),'all scope saved');
        click('rss');check(dialog.querySelector('[name=scope]').value==='all','scope reopened');dialog.close();
        click('rule','0');
        const form=dialog.querySelector('form');
        check(form.elements.enabled.value==='0','new rule paused');
        form.elements.namedItem('name').value='TV releases';
        form.elements.categories.value='TV*';
        form.requestSubmit();
        await Promise.resolve();await Promise.resolve();
        check(data.rss.rules[0].name==='TV releases'&&data.rss.scope==='all','independent rule');
        fit();
        click('rule','2');check(dialog.querySelector('[name=categories]').value==='TV*','reopen rule');dialog.close();
        click('racing');
        dialog.querySelector('[name=enabled]').value='1';
        dialog.querySelector('form').requestSubmit();
        await Promise.resolve();await Promise.resolve();
        check(data.rss.racing.enabled&&data.rss.racing.threshold===2,'smart racing');
        click('settings');check(dialog.querySelector('[data-act=update]').disabled,'demo blocks update');dialog.close();
        page('Storage');check(document.querySelector('.capacity'),'storage');
        click('guard');check(dialog.querySelector('[name=reserve]'),'guard');dialog.close();
        click('diskTab','Leftovers');check(document.querySelectorAll('.diskrow').length===3,'leftovers');
        const pathLabel=document.querySelector('.path span');
        check(pathLabel.scrollWidth<=pathLabel.clientWidth+1&&getComputedStyle(pathLabel).whiteSpace==='nowrap','path label');
        click('toggleSelect');
        document.querySelector('.diskrow input').click();click('erase');
        check(dialog.textContent.includes('permanently'),'confirmation');dialog.close();
        page('History');click('days','30');check(document.querySelectorAll('.daily').length===31,'days');
        page('Activity');page('Transfers');click('theme');check(!isDark(),'light')
        document.body.textContent='BROWSER PASS '+innerWidth;
    })().catch(e=>document.body.textContent='BROWSER ERROR '+e.message+' '+e.stack)
    </script>
    """
    html=Path('Bountix-Demo.html').read_text().replace('</body>',tests+'</body>').encode()
    class UI(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type","text/html; charset=utf-8")
            self.end_headers()
            if self.path=="/phone":
                self.wfile.write(b"""<body><iframe src="/" width="375" height="812"></iframe>
                <script>window.onload=()=>{document.body.textContent=document.querySelector('iframe').contentDocument.body.innerText}</script></body>""")
            else:
                self.wfile.write(html)
        def log_message(self,*a): pass
    srv=HTTPServer(("127.0.0.1",0),UI)
    threading.Thread(target=srv.serve_forever,daemon=True).start()
    try:
        for width in [1440,375,824,1024]:
            args=[chrome,"--headless","--no-sandbox","--disable-dev-shm-usage","--disable-gpu",
                  "--user-data-dir="+str(root/("tmp-browser"+str(width))),"--window-size="+str(width)+",900",
                  "--dump-dom","http://127.0.0.1:"+str(srv.server_port)+("/phone" if width==375 else "/")]
            if width==1024: args.insert(1,"--force-prefers-reduced-motion")
            r=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=25)
            result=re.search(r"<body[^>]*>(BROWSER [^<]+)",r.stdout.decode())
            assert result, r.stderr[-300:]
            print(result[1],flush=True)
            assert result[1].strip()=="BROWSER PASS "+str(width)
    finally:
        srv.shutdown()
        srv.server_close()


def partial_test(root):
    import struct
    pack=lambda *v:struct.pack("!"+"I"*len(v),*v)
    q=b.qb.call
    first,second=b"A"*16384,b"B"*16384
    name=b"part.bin"
    info=(b"d6:lengthi32768e4:name8:part.bin12:piece lengthi16384e6:pieces40:"+
          hashlib.sha1(first).digest()+hashlib.sha1(second).digest()+b"7:privatei1ee")
    key=hashlib.sha1(info).hexdigest()
    path=root/"Downloads"/name.decode()
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(first+b"?"*16384)
    q("torrents/add",file=b"d4:info"+info+b"e")
    row=lambda:q("torrents/info?hashes="+key)[0]
    files=lambda:q("torrents/files?hash="+key)
    pieces=lambda:q("torrents/pieceStates?hash="+key)
    def report():
        t=row()
        print("partial",[(k,t.get(k)) for k in ("state","progress","amount_left","size","total_size","completed","completion_on","downloaded")],files(),pieces(),flush=True)
    wait_for(lambda:q("torrents/info?hashes="+key),"partial torrent added")
    wait_for(lambda:row()["state"] in ("stalledDL","downloading") and
             row()["progress"]==.5 and pieces()==[2,0],"qBittorrent verified one of two pieces")
    report()
    assert pieces()==[2,0]
    port=q("app/preferences")["listen_port"]
    def exercise():
        with socket.create_connection(("127.0.0.1",port),timeout=5) as sock:
            def read(n):
                data=b""
                while len(data)<n:
                    more=sock.recv(n-len(data))
                    if not more:raise RuntimeError("peer disconnected")
                    data+=more
                return data
            sock.settimeout(7)
            sock.sendall(b"\x13BitTorrent protocol"+bytes(8)+bytes.fromhex(key)+secrets.token_bytes(20))
            assert read(68)[28:48]==bytes.fromhex(key)
            sock.sendall(pack(2)+b"\x05\x40"+pack(1)+b"\x01"+pack(1)+b"\x02")
            got=False
            until=time.monotonic()+12
            while time.monotonic()<until:
                try:
                    message=read(int.from_bytes(read(4),"big"))
                except socket.timeout:
                    break
                if not message: continue
                print("peer message",message[0],len(message),flush=True)
                if message[0]==6: raise RuntimeError("asked peer for missing data")
                if message[0]==1: sock.sendall(pack(13)+b"\x06"+pack(0,0,16384))
                if message[0]==7:
                    assert message[1:]==pack(0,0)+first
                    got=True
                    sock.settimeout(2)
            assert got,"did not upload"
            assert pieces()==[2,0]
            print("PASS uploaded verified piece while peer offered missing piece")
    item=dict(hash=key,added=row()["added_on"])
    other={t["hash"] for t in q("torrents/info") if t["hash"]!=key}
    b.change("uploadOnly",dict(item,enabled=True))
    def view():
        return next(t for t in b.state()["torrents"] if t["hash"]==key)
    wait_for(lambda:view().get("uploadOnly"),"dashboard displays upload only")
    t=view()
    assert t.get("uploadOnly") and t["progress"]==.5 and t["size"]==32768, (t["state"],t["progress"],t["size"])
    assert all(t["state"] not in ("pausedDL","stoppedDL") for t in q("torrents/info") if t["hash"] in other)
    assert files()[0]["priority"]==0
    report()
    exercise()
    b.change("uploadOnly",dict(item,enabled=False))
    assert files()[0]["priority"]==1
    wait_for(lambda:view()["state"]=="Downloading" and view()["progress"]==.5 and
             not view().get("savedSelection"),"restored download state")
    report()
    assert pieces()==[2,0]
    print("PASS partial restored")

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
    announce,second=threading.Event(),threading.Event()
    listener=socket.create_server(("127.0.0.1",7021))
    threading.Thread(target=serve_irc,args=(ctx,listener,announce,second),daemon=True).start()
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
        state=dict(auto_password=secrets.token_hex(20),password=pw,new_qb=True,init_peer_limits=True)
        provision.login_qb(state,b.cfg)
        prefs=b.qb.call("app/preferences")
        assert all(prefs[k]==-1 for k in ("max_connec","max_connec_per_torrent","max_uploads","max_uploads_per_torrent"))
        assert b.qb.call("transfer/uploadLimit")==0
        b.qb.call("app/setPreferences",{"json":json.dumps({"max_uploads":17})})
        state=json.loads(provision.STATE.read_text())
        provision.login_qb(state,b.cfg)
        assert b.qb.call("app/preferences")["max_uploads"]==17
        print("PASS unlimited connections and slots on first setup, custom limit retained on resume")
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
        check=b.upload_check(item)
        print("CHECK global",check["active"],"normal",check["normal"],"alt",check["alternate"],"torrent",check["torrent"])
        assert check["active"]==333*1024 and check["torrent"]==222*1024
        assert b.upload_summary()["capped"]==1
        b.clear_upload(dict(item,scope="torrent",expected=check["torrent"]))
        b.clear_upload(dict(scope="global",expected=check["active"],alternative=False))
        after=b.state()
        assert after["downLimit"]==444 and after["torrents"][0]["downLimit"]==111
        assert not b.upload_summary()["capped"] and not b.upload_check()["active"]
        b.qb.call("transfer/toggleSpeedLimitsMode",{})
        b.qb.call("transfer/setUploadLimit",dict(limit=202*1024))
        alt=b.upload_check()
        print("CHECK alternate profile",alt["active"],alt["alternate"])
        assert alt["alternative"] and alt["active"]==202*1024
        b.clear_upload(dict(scope="global",expected=alt["active"],alternative=True))
        b.qb.call("transfer/toggleSpeedLimitsMode",{})
        assert not b.upload_check()["active"]
        print("PASS normal, alternate and individual upload caps cleared without changing download limits")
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
        path=Path(torrents[0]["content_path"])
        assert root in path.parents
        path.parent.mkdir(exist_ok=True,parents=True)
        path.write_bytes(b"x")
        b.change("cleanup",dict(item,enabled=True,target=1,hours=0,deleteFiles=True))
        assert b.state()["torrents"][0]["cleanup"]["deleteFiles"]
        # Seed counters cannot accrue on an isolated network. Supply only these metrics.
        real_call=b.qb.call
        def fixture_call(path,fields=None,file=None):
            rows=real_call(path,fields,file)
            if path.startswith("torrents/info"):
                for t in rows:
                    t.update(state="uploading",uploaded=2,downloaded=1,ratio=2,progress=1,amount_left=0)
            return rows
        b.qb.call=fixture_call
        rule.cleanup()
        wait_for(lambda:not path.exists() and not real_call("torrents/info"),"opt-in cleanup of synthetic data")
        b.qb.call=real_call
        fid=rule.current()["fid"]
        try:
            rule.setup(dict(p,scope="all",smart=dict(daily=10)))
        finally:
            saved=tl.one(api(f"filters/{fid}"))
            print("All filter readback",[(k,saved.get(k,"absent")) for k in ("id","enabled","freeleech","announce_types")])
        assert rule.current()["fid"]==fid and rule.inspect({},[])[0]["scope"]=="all"
        rule.monitor(999999)
        assert not rule.details(rule.current())["enabled"]
        rule.monitor(0)
        assert rule.details(rule.current())["enabled"]
        second.set()
        try:
            wait_for(lambda:len(real_call("torrents/info"))==2,"regular and freeleech accepted")
        finally:
            print("All mode fixture IDs requested",Fixture.requests)
        assert sorted(Fixture.requests)==["82","83","84"]
        assert sorted(t["tags"] for t in real_call("torrents/info"))==[rule.current()["prefix"]+n for n in ("83","84")]
        rule.setup(dict(p,scope="freeleech"))
        assert rule.details(rule.current())["freeleech"] and len(tl.items(api("filters")))==1
        print("PASS regular and freeleech announcements, guard, tags, switch back and single filter")
        rule.setup(dict(p,scope="freeleech",smart=dict(maxMB=999)))
        rule.setup(dict(ruleId=0,name="Large",enabled=True,scope="all",target=3,hours=2,smart=dict(minMB=1000)))
        extra=rule.current(2)
        assert extra["prefix"]!=rule.current()["prefix"] and rule.details(extra)["enabled"]
        assert len(tl.items(api("filters")))==2 and extra["target"]==3 and rule.current()["target"]==2
        assert rule.inspect({},[])[0]["rules"][0]["name"]=="Large"
        rule.monitor(999999)
        assert all(not rule.details(r)["enabled"] for r in rule.rules())
        rule.monitor(0)
        assert all(rule.details(r)["enabled"] for r in rule.rules())
        from unittest.mock import patch
        with rule.db() as db:
            for rid in (1,2):
                for i in range(3):
                    db.execute("INSERT INTO races VALUES (?,?,?,?,?)",(rule.client,f"sample-{rid}-{i}",rid,time.time(),rid/3))
        with patch.object(rule.qb,"call",return_value=dict(torrents={"1":dict(state="downloading")},server_state={"free_space_on_disk":100000})):
            rule.racing(dict(enabled=True,threshold=1))
            assert not rule.details(rule.current())["enabled"] and rule.details(extra)["enabled"]
            rule.racing(dict(enabled=False,threshold=1))
            assert rule.details(rule.current())["enabled"] and rule.details(extra)["enabled"]
        print("PASS independent autobrr rules, storage guard and Smart Racing hold and release")
        partial_test(root)
        dashboard_test(root)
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
        units=Path("install.sh").read_text()
        for marker,name in (("SOCKET","bountix-update.socket"),("SERVICE","bountix-update@.service")):
            Path(folder,name).write_text(units.split("<<'"+marker+"' || return 1\n")[1].split("\n"+marker+"\n")[0]+"\n")
        subprocess.run(["systemd-analyze","verify",folder+"/bountix-update.socket",folder+"/bountix-update@.service"],check=True)
        import updater
        from unittest.mock import patch
        with patch.object(updater,"SOCKET",folder+"/test.sock"),patch.object(updater,"LOCK",Path(folder)/"lock"),patch.object(updater,"STATUS",Path(folder)/"state"),patch("updater.snapshot",return_value={k:Path(k).read_bytes() for k in updater.FILES}),patch.object(updater,"APP",Path(folder)),patch("updater.restart") as restart:
            for k in updater.FILES:
                Path(folder,k).write_bytes(b"old")
            with socket.socket(socket.AF_UNIX) as listener:
                listener.bind(updater.SOCKET)
                listener.listen()
                def serve():
                    with listener.accept()[0] as conn:
                        updater.worker(conn)
                t=threading.Thread(target=serve,daemon=True)
                t.start()
                assert updater.request()
                t.join(5)
                assert updater.status()=="updated" and restart.call_count==1
        print("PASS systemd unit validation and local socket updater with synthetic snapshot")
        origin = "https://dashboard.test"
        config = Path(folder,"origin.json")
        config.write_text(json.dumps(dict(origin=origin)))
        server = HTTPServer(("127.0.0.1",8787),b.Handler)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            with patch.dict(b.cfg,origin=origin),patch.object(updater,"CONFIG",config),patch("updater.subprocess.run") as cmd:
                updater.restart(b.HTML)
                assert cmd.call_args.args[0]==["/usr/bin/systemctl","restart","bountix.service"]
        finally:
            server.shutdown()
            server.server_close()
        print("PASS dashboard HTTP health check with configured origin")
        run(Path(folder))
