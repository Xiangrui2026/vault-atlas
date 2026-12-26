"""Loopback-only lifecycle. The compatibility HTML contains no library data."""

import http.client
import os
import subprocess
import sys
import time

from core import HOME, digest, dump

HOST = "127.0.0.1"
PORT = 17861
BASE = f"http://{HOST}:{PORT}"
INSTANCE = digest(str(HOME))[:20]


def launchpad(k, options):
    if options.get("limit", 250) not in range(1, 2001):
        raise ValueError("Invalid limit")
    if any(not k.one("SELECT 1 FROM nodes WHERE uid=?", u) for u in options.get("focus", [])):
        raise ValueError("未知焦点")
    k.db.execute("INSERT OR REPLACE INTO settings VALUES('viewer_options',?)", (dump(options),))
    html = (HOME / "assets/launch.html").read_bytes()
    path = k.output("graph.html")
    if not path.exists() or path.stat().st_size != len(html) or path.read_bytes() != html:
        k.stage("graph.html", html)
    return dict(path=str(path), url=BASE, bytes=len(html), mode="sqlite")


def running():
    conn = http.client.HTTPConnection(HOST, PORT, timeout=1)
    try:
        conn.request("GET", "/health")
        reply = conn.getresponse()
        if reply.status != 200 or reply.read(100) != INSTANCE.encode():
            raise RuntimeError(f"本地端口 {PORT} 正被另一服务使用，请先释放该端口")
        return True
    except (ConnectionRefusedError, TimeoutError):
        return False
    finally:
        conn.close()


def start():
    if running():
        return BASE
    if not (HOME / "kb.sqlite").is_file():
        raise ValueError("请先清点")
    from core import Store

    k = Store(readonly=True)
    try:
        missing = not k.one("SELECT value FROM settings WHERE key='web_index'")
    finally:
        k.db.close()
    if missing:
        k = Store()
        try:
            launchpad(k, {})
            k.flush()
        finally:
            k.db.close()
    flags = {}
    if os.name == "nt":
        flags["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        flags["start_new_session"] = True
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-B", str(HOME / "scripts/server.py")],
        cwd=HOME,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **flags,
    )
    for _ in range(80):
        time.sleep(0.12)
        if running():
            return BASE
        if proc.poll() is not None:
            break
    raise RuntimeError("未能启动知识星图，请运行 python -B scripts/server.py 查看错误")


def stop():
    if not running():
        return False
    conn = http.client.HTTPConnection(HOST, PORT, timeout=3)
    try:
        conn.request("POST", "/stop", body=b"{}", headers={"X-Vault-Atlas": "1"})
        return conn.getresponse().status == 200
    finally:
        conn.close()
