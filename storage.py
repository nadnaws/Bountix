"""File access for the managed Downloads directory only."""
from collections import Counter
from contextlib import contextmanager
import hashlib
import os
import stat
from pathlib import PurePosixPath as Path
from urllib.parse import quote

from torrentleech import Invalid

DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
CHANGED = "Files changed or are unavailable. Refresh Storage and try again."


def fingerprint(s):
    fields = s.st_dev, s.st_ino, s.st_size, s.st_ctime_ns
    return hashlib.sha256(str(fields).encode()).hexdigest()[:24]


def valid(part):
    return (part and not part.startswith(".") and "/" not in part
            and part.isprintable() and "\\" not in part)


@contextmanager
def parent(root, path):
    parts = path.split("/")
    if not root or len(parts)>64 or not all(map(valid,parts)):
        raise Invalid("Invalid download path.")
    fd = None
    try:
        fd = os.open(root, DIR)
        for part in parts[:-1]:
            child = os.open(part, DIR, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd, parts[-1]
    except OSError:
        raise Invalid(CHANGED) from None
    finally:
        if fd is not None:
            os.close(fd)


def ownership(rows):
    result = {}
    if not isinstance(rows,list):
        raise Invalid("Cannot verify transfer paths.")
    for t in rows:
        content = t.get("content_path")
        if not content or not Path(content).is_absolute() or ".." in Path(content).parts:
            raise Invalid("Waiting for qBittorrent to report all file paths.")
        path = Path(content)
        locations = {path}
        if t.get("download_path"):
            locations.add(Path(t["download_path"]) / path.name)
        for loc in locations:
            result[loc] = "Seeding" if t.get("progress")==1 and t.get("state") in (
                "uploading","stalledUP","forcedUP") else "Downloading" if t.get("progress",0)<1 else "Managed"
    return result


def status(path, owned):
    path = Path(str(path).removesuffix(".!qB"))
    return next((owned[p] for p in (path,*path.parents) if p in owned), "Leftovers")


def scan(root, qb):
    owned = ownership(qb.call("torrents/info"))
    files, totals, sizes, seen = [], Counter(), Counter(), set()
    def walk(fd, prefix):
        if prefix.count("/")>=64:
            raise Invalid("Too many nested folders.")
        with os.scandir(fd) as entries:
            for item in entries:
                if not valid(item.name):
                    continue
                path = prefix + item.name
                s = item.stat(follow_symlinks=False)
                if stat.S_ISDIR(s.st_mode):
                    child = os.open(item.name, DIR, dir_fd=fd)
                    try:
                        walk(child, path+"/")
                    finally:
                        os.close(child)
                elif stat.S_ISREG(s.st_mode):
                    if len(files)>=50000:
                        raise Invalid("This Downloads folder exceeds the 50,000 file browser limit.")
                    state = status(Path(root)/path,owned)
                    inode = s.st_dev,s.st_ino
                    if inode not in seen:
                        totals[state] += s.st_blocks*512
                        seen.add(inode)
                    sizes[s.st_size] += 1
                    files.append(dict(path=path,size=s.st_size,stamp=fingerprint(s),state=state,
                                      modified=int(s.st_mtime),shared=s.st_nlink>1))
    with parent(root,"scan") as (fd,_):
        walk(fd,"")
    for f in files:
        f["similar"] = f["size"]>0 and sizes[f["size"]]>1
    return dict(files=files,totals=totals)


def delete(root,qb,p):
    files = p.get("files")
    if (p.get("confirm") is not True or type(files)!=list or not 1<=len(files)<=100
            or len({f["path"] for f in files})!=len(files)):
        raise Invalid("Confirm deletion of 1 to 100 files.")
    owned = ownership(qb.call("torrents/info"))
    # Validate the full selection before removing anything. Reopen without following links.
    for remove in (False,True):
        for f in files:
            with parent(root,f["path"]) as (fd,name):
                s = os.stat(name,dir_fd=fd,follow_symlinks=False)
                if status(Path(root)/f["path"],owned)!="Leftovers":
                    raise Invalid("Remove the transfer in qBittorrent first.")
                if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or fingerprint(s)!=f["stamp"]:
                    raise Invalid(CHANGED)
                if remove:
                    os.unlink(name,dir_fd=fd)


def stream(handler,root,path,stamp):
    with parent(root,path) as (fd,name):
        raw = os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
        with os.fdopen(raw,"rb") as file:
            s = os.fstat(raw)
            if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or fingerprint(s)!=stamp:
                raise Invalid(CHANGED)
            handler.send_response(200)
            handler.send_header("Content-Type","application/octet-stream")
            handler.send_header("Content-Disposition","attachment; filename*=UTF-8''"+quote(name))
            handler.send_header("Cache-Control","private, no-store")
            handler.send_header("X-Content-Type-Options","nosniff")
            handler.send_header("Content-Security-Policy","default-src 'none'; sandbox")
            handler.send_header("Content-Length",str(s.st_size))
            handler.end_headers()
            remaining = s.st_size
            try:
                while remaining:
                    block = file.read(min(remaining,256*1024))
                    if not block:
                        break
                    handler.wfile.write(block)
                    remaining -= len(block)
            except OSError:
                handler.close_connection = True
