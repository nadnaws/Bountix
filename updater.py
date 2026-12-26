"""Socket-activated dashboard update. Only the terminal installer can replace this worker."""
import fcntl
import gzip
import http.client
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import tarfile
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

CONFIG = Path("/etc/bountix/config.json")
APP = Path("/opt/bountix")
STATUS = Path("/run/bountix-update.json")
LOCK = Path("/run/bountix-install.lock")
SOCKET = "/run/bountix-update.sock"
SOURCE = "https://codeload.github.com/nadnaws/Bountix/tar.gz/refs/heads/main"
FILES = ("bountix.py", "storage.py", "torrentleech.py", "index.html")


def request():
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(5)
        conn.connect(SOCKET)
        conn.sendall(b"U")
        return conn.recv(1)==b"Y"


def status():
    if not STATUS.exists():
        return "idle"
    result = json.loads(STATUS.read_text())
    if result["state"]=="running" and time.time()-result["time"]>180:
        return "interrupted"
    return result["state"]


def report(state):
    with tempfile.NamedTemporaryFile(dir=STATUS.parent, delete=False) as out:
        out.write(json.dumps(dict(state=state,time=time.time())).encode())
        os.fchmod(out.fileno(),0o644)
    os.replace(out.name,STATUS)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):
        raise ValueError("Unexpected update redirect")


def snapshot():
    with build_opener(ProxyHandler({}),NoRedirect()).open(SOURCE,timeout=20) as response:
        if response.status!=200 or response.geturl()!=SOURCE:
            raise ValueError("Unexpected archive source")
        raw = response.read(8*1024*1024+1)
    if len(raw)>8*1024*1024:
        raise ValueError("Archive too large")
    return unpack(raw)


def unpack(raw):
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
        data = stream.read(32*1024*1024+1)
    if len(data)>32*1024*1024:
        raise ValueError("Archive too large")
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data),mode="r:") as archive:
        for item in archive:
            name = item.name.removeprefix("Bountix-main/")
            if name not in FILES or name==item.name:
                continue
            if name in files or not item.isfile() or not 0<item.size<=2*1024*1024:
                raise ValueError("Invalid update member")
            files[name] = archive.extractfile(item).read()
            if name.endswith(".py"):
                compile(files[name],name,"exec")
    if set(files)!=set(FILES) or b"<script>" not in files["index.html"] or b"</script>" not in files["index.html"]:
        raise ValueError("Incomplete dashboard")
    return files


def restart(expected):
    subprocess.run(["/usr/bin/systemctl","restart","bountix.service"],check=True,timeout=30)
    host = urlsplit(json.loads(CONFIG.read_text())["origin"]).netloc
    for _ in range(20):
        conn = http.client.HTTPConnection("127.0.0.1",8787,timeout=1)
        try:
            conn.request("GET","/",headers={"Host":host})
            res = conn.getresponse()
            if res.status==200 and res.read(len(expected)+1)==expected:
                return
        except (OSError,http.client.HTTPException):
            pass
        finally:
            conn.close()
        time.sleep(.25)
    raise RuntimeError("Dashboard failed health check")


def install(files):
    if set(files)!=set(FILES):
        raise ValueError("Unexpected update files")
    old = {name:(APP/name).read_bytes() for name in FILES}
    if files==old:
        return "current"
    with tempfile.TemporaryDirectory(dir=APP) as tmp:
        stage = Path(tmp)
        for name in FILES:
            os.link(APP/name,stage/(name+".bak"))
            (stage/name).write_bytes(files[name])
            (stage/name).chmod(0o644)
        try:
            for name in FILES:
                os.replace(stage/name,APP/name)
            restart(files["index.html"])
        except Exception:
            for name in FILES:
                os.replace(stage/(name+".bak"),APP/name)
            restart(old["index.html"])
            return "restored"
    return "updated"


def worker(conn):
    conn.settimeout(5)
    if conn.recv(1)!=b"U":
        return
    with open(LOCK,"a") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            conn.sendall(b"N")
            return
        report("running")
        try:
            conn.sendall(b"Y")
            result = install(snapshot())
        except Exception:
            report("failed")
            raise
        report(result)


if __name__=="__main__":
    with socket.socket(fileno=0) as incoming:
        worker(incoming)
