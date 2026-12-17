#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
T4 Sniper Server v3
===================
Đồng hồ nằm ở ĐÂY, đéo phải ở browser. Browser chỉ gửi 1 lần "còn X ms nữa"
(in_ms, tương đối -> khỏi lệch đồng hồ PC), server tự bắn đúng mốc.

Chạy:
    python3 t4-server.py                 # port 8080, nghe 0.0.0.0 (điện thoại trong LAN gọi được)
    python3 t4-server.py --port 8080 --fire-cmd '...' --open-cmd '...'

Endpoint:
    GET /health                      -> {ok, now_ms, pending}
    GET /time                        -> {now_ms}   (dùng để check máy có tới được server không)
    GET /arm?in_ms=842&room=77...&session=<key>   -> hẹn bắn sau in_ms
    GET /arm?at_ms=<epoch_ms>&room=...&session=..
    GET /cancel?session=..           -> huỷ (không truyền session = huỷ hết)
    GET /tap[?room=..]               -> bắn NGAY (test, không phá phiên đang hẹn)
    GET /open?room=..                -> chạy open-cmd ngay (mở 20 máy)
    GET /status                      -> danh sách job đang chờ
    GET /log?n=60                    -> log gần nhất

Fire:
    Nếu có --fire-cmd, server chạy shell command đó với placeholder:
        {room}  {session}  {action}  {drift_ms}  {at_ms}
    Không có --fire-cmd thì chỉ in log [FIRE].

Ví dụ fire-cmd (tuỳ máy mày, đây chỉ là mẫu):
    --fire-cmd 'adb -s emulator-5554 shell input tap 540 1900'
    --fire-cmd 'for d in $(adb devices | awk "NR>1{print \$1}"); do adb -s $d shell input tap 540 1900 & done; wait'
"""

import argparse
import json
import subprocess
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

# ----------------------------------------------------------------------------- config
ARGS = None
LOG = deque(maxlen=400)
LOG_LOCK = threading.Lock()
T0 = time.time()


def now_ms() -> int:
    return int(time.time() * 1000)


def log(msg: str) -> None:
    line = "%s  %s" % (time.strftime("%H:%M:%S", time.localtime()), msg)
    with LOG_LOCK:
        LOG.append(line)
    print(line, flush=True)


# ----------------------------------------------------------------------------- scheduler
class Job:
    __slots__ = ("session", "at_mono", "at_ms", "room", "action", "seq")

    def __init__(self, session, at_mono, at_ms, room, action, seq):
        self.session = session
        self.at_mono = at_mono
        self.at_ms = at_ms
        self.room = room
        self.action = action
        self.seq = seq


class Scheduler(threading.Thread):
    """1 thread duy nhất, ngủ tới mốc rồi bắn. Không bị throttle như browser."""

    def __init__(self):
        super().__init__(daemon=True)
        self.cv = threading.Condition()
        self.jobs = {}          # session -> Job
        self.seq = 0
        self.fired = 0

    # --- api
    def arm(self, session: str, in_ms: float, room: str, action: str = "tap"):
        in_ms = max(0.0, min(float(in_ms), 600000.0))
        with self.cv:
            self.seq += 1
            # cùng session mà đã hẹn rồi -> giữ cái cũ (chống double-arm do reload)
            old = self.jobs.get(session)
            if old is not None:
                left = (old.at_mono - time.monotonic()) * 1000.0
                if left > -50:
                    self.cv.notify()
                    return {"dedup": True, "in_ms": round(left, 1), "seq": old.seq,
                            "at_ms": old.at_ms}
            at_mono = time.monotonic() + in_ms / 1000.0
            at_ms = now_ms() + int(round(in_ms))
            j = Job(session, at_mono, at_ms, room, action, self.seq)
            self.jobs[session] = j
            self.cv.notify()
            return {"dedup": False, "in_ms": round(in_ms, 1), "seq": j.seq, "at_ms": at_ms}

    def cancel(self, session=None):
        with self.cv:
            if session is None:
                n = len(self.jobs)
                self.jobs.clear()
            else:
                n = 1 if self.jobs.pop(session, None) else 0
            self.cv.notify()
            return n

    def status(self):
        with self.cv:
            now = time.monotonic()
            return [
                {"session": j.session, "room": j.room, "action": j.action,
                 "left_ms": round((j.at_mono - now) * 1000.0, 1), "at_ms": j.at_ms}
                for j in sorted(self.jobs.values(), key=lambda x: x.at_mono)
            ]

    # --- loop
    def run(self):
        while True:
            with self.cv:
                while not self.jobs:
                    self.cv.wait()
                j = min(self.jobs.values(), key=lambda x: x.at_mono)
                seq = j.seq

            wait_s = j.at_mono - time.monotonic()
            if wait_s > 0.03:
                time.sleep(min(wait_s - 0.015, 0.25))
                continue
            # 15ms cuối: bận chờ cho chính xác (sleep nhỏ nhất của OS là ~1-15ms)
            while True:
                d = j.at_mono - time.monotonic()
                if d <= 0:
                    break
                if d > 0.004:
                    time.sleep(0.001)

            with self.cv:
                cur = self.jobs.get(j.session)
                if cur is None or cur.seq != seq:
                    continue          # bị cancel / bị thay bằng job mới
                self.jobs.pop(j.session, None)
                self.fired += 1

            drift = (time.monotonic() - j.at_mono) * 1000.0
            fire(j, drift)


SCHED = Scheduler()


def fire(j: Job, drift_ms: float):
    log("[FIRE] %s room=%s session=%s drift=%+.1fms" % (j.action, j.room or "-", j.session, drift_ms))
    cmd_tpl = ARGS.fire_cmd if j.action == "tap" else (ARGS.open_cmd or ARGS.fire_cmd)
    if not cmd_tpl:
        return
    cmd = (cmd_tpl
           .replace("{room}", j.room or "")
           .replace("{session}", j.session or "")
           .replace("{action}", j.action or "")
           .replace("{drift_ms}", "%.1f" % drift_ms)
           .replace("{at_ms}", str(j.at_ms)))
    try:
        subprocess.Popen(cmd, shell=True)
    except Exception as e:                                    # noqa: BLE001
        log("[ERR ] fire cmd: %r" % (e,))


# ----------------------------------------------------------------------------- http
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "T4Sniper/3.0"

    # --- helpers
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Cache-Control", "no-store")

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:                                     # noqa: BLE001
            pass

    def _text(self, s, code=200):
        body = s.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:                                     # noqa: BLE001
            pass

    def log_message(self, fmt, *a):                            # tắt log rác của http.server
        pass

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        self.do_GET()

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        p = u.path.rstrip("/") or "/"

        if p in ("/", "/health"):
            return self._json({"ok": True, "now_ms": now_ms(), "pending": len(SCHED.status()),
                               "fired": SCHED.fired, "uptime_s": round(time.time() - T0, 1)})

        if p == "/time":
            return self._json({"now_ms": now_ms()})

        if p == "/arm":
            try:
                if "at_ms" in q:
                    in_ms = float(q["at_ms"]) - now_ms()
                else:
                    in_ms = float(q.get("in_ms", "0"))
            except ValueError:
                return self._json({"ok": False, "error": "in_ms/at_ms phải là số"}, 400)
            room = (q.get("room") or "").strip()
            session = (q.get("session") or "default").strip()[:120]
            action = (q.get("action") or "tap").strip()[:20]
            r = SCHED.arm(session, in_ms, room, action)
            log("[ARM ] session=%s in=%.1fms room=%s%s" %
                (session, r["in_ms"], room or "-", " (dedup)" if r["dedup"] else ""))
            r.update({"ok": True, "now_ms": now_ms()})
            return self._json(r)

        if p == "/cancel":
            n = SCHED.cancel((q.get("session") or "").strip() or None)
            log("[CANC] %d job" % n)
            return self._json({"ok": True, "cancelled": n})

        if p == "/status":
            return self._json({"ok": True, "now_ms": now_ms(), "jobs": SCHED.status()})

        if p == "/tap":
            room = (q.get("room") or "").strip()
            j = Job("manual", time.monotonic(), now_ms(), room, "tap", 0)
            threading.Thread(target=fire, args=(j, 0.0), daemon=True).start()
            return self._json({"ok": True, "fired": "tap", "room": room})

        if p == "/open":
            room = (q.get("room") or "").strip()
            j = Job("manual", time.monotonic(), now_ms(), room, "open", 0)
            threading.Thread(target=fire, args=(j, 0.0), daemon=True).start()
            return self._json({"ok": True, "fired": "open", "room": room})

        if p == "/log":
            try:
                n = max(1, min(int(q.get("n", "60")), 400))
            except ValueError:
                n = 60
            with LOG_LOCK:
                lines = list(LOG)[-n:]
            return self._text("\n".join(lines) + ("\n" if lines else ""))

        return self._json({"ok": False, "error": "unknown endpoint", "path": p}, 404)


def main():
    global ARGS
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--fire-cmd", default="",
                    help="lệnh chạy khi bắn (placeholder {room} {session} {action} {drift_ms})")
    ap.add_argument("--open-cmd", default="", help="lệnh chạy cho /open (mặc định dùng --fire-cmd)")
    ARGS = ap.parse_args()

    SCHED.start()
    srv = ThreadingHTTPServer((ARGS.host, ARGS.port), Handler)
    srv.daemon_threads = True
    log("T4 Sniper Server v3 — http://%s:%d  (fire-cmd: %s)" %
        (ARGS.host, ARGS.port, ARGS.fire_cmd or "chỉ log"))
    if ARGS.host == "0.0.0.0":
        log("Máy khác trong LAN gọi bằng: http://<IP-PC>:8080  —  KHÔNG dùng 127.0.0.1")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("bye")
        sys.exit(0)


if __name__ == "__main__":
    main()
