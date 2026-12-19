#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
T4 Sniper Server v3.3  (ADB pool bền cho 20-30 máy)

Chạy:
    python t4-server.py --x 550 --y 2190

Sửa so với v3.2:
  1. KHÔNG kill-server 5037 nữa  -> không giết adb server của phần mềm khác
  2. Mặc định dùng CHUNG adb server 5037 (1 host chỉ được có 1 adb server,
     2 server là 2 thằng giành USB -> máy rớt liên tục)
  3. stderr=DEVNULL thay vì PIPE -> hết deadlock khi adb shell in lỗi nhiều
  4. Mỗi máy có queue + writer thread riêng -> 1 máy treo không làm đứng 24 máy kia
  5. Có watchdog treo ống (>1.5s) -> kill & mở lại
  6. HTTP keep-alive có timeout -> không rò thread

Thêm endpoint:
  /diag   -> xem từng máy: ống sống? bao nhiêu lần fallback? bao nhiêu lệnh bị drop?
  /devices-> danh sách máy + trạng thái adb
"""

import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
try:
    import cv2
    import numpy as np
except ImportError:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "opencv-python", "numpy"])
    import cv2
    import numpy as np

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

ARGS = None
ADB = ["adb"]
LOG = deque(maxlen=1200)
LOG_LOCK = threading.Lock()
LOG_FH = None
T0 = time.time()

LINKS = {}
LINKS_LOCK = threading.Lock()
BAD_LOGGED = set()


# ------------------------------------------------------------------ helpers
def now_ms() -> int:
    return int(time.time() * 1000)


def log(msg: str) -> None:
    line = "%s  %s" % (time.strftime("%H:%M:%S"), msg)
    with LOG_LOCK:
        LOG.append(line)
        fh = LOG_FH
    print(line, flush=True)
    if fh is not None:
        try:
            fh.write(line + "\n")
            fh.flush()
        except Exception:
            pass


def dev_list():
    with LINKS_LOCK:
        return list(LINKS.items())


# ------------------------------------------------------------------ one device
class DevLink:
    """1 máy = 1 adb shell giữ ống + 1 queue + 1 writer thread."""

    def __init__(self, serial: str):
        self.serial = serial
        self.proc = None
        self.q = queue.Queue(maxsize=32)
        self.busy_since = 0.0
        self.fires = 0
        self.fallback = 0
        self.dropped = 0
        self.error = ""
        self.next_try = 0.0
        threading.Thread(target=self._writer, daemon=True).start()

    # ---------- process open/close
    def open(self, quiet: bool = False) -> bool:
        old = self.proc
        self.proc = None
        if old is not None:
            try:
                old.kill()
            except Exception:
                pass
            try:
                if old.stdin:
                    old.stdin.close()
            except Exception:
                pass
        try:
            self.proc = subprocess.Popen(
                ADB + ["-s", self.serial, "shell"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,      # QUAN TRỌNG: không để PIPE không đọc
                creationflags=CREATE_NO_WINDOW,
            )
            self.error = ""
            if not quiet:
                log("[ADB ] mở ống %s (pid %s)" % (self.serial, self.proc.pid))
            return True
        except Exception as e:
            self.error = str(e)
            log("[ADB ] mở ống %s lỗi: %s" % (self.serial, e))
            return False

    def healthy(self) -> bool:
        p = self.proc
        return p is not None and p.poll() is None

    # ---------- writer
    def _writer(self):
        while True:
            item = self.q.get()
            if item is None:
                return
            cmd, enq = item
            self.busy_since = time.monotonic()
            ok = False
            p = self.proc
            if p is not None and p.poll() is None and p.stdin is not None:
                try:
                    p.stdin.write((cmd + "\n").encode("utf-8"))
                    p.stdin.flush()
                    ok = True
                except Exception as e:
                    self.error = str(e)
                    log("[ADB ] đứt ống %s: %s" % (self.serial, e))
                    try:
                        p.kill()
                    except Exception:
                        pass
            if ok:
                self.fires += 1
                lat = (time.monotonic() - enq) * 1000.0
                if lat > 60:
                    log("[ADB ] %s ghi trễ %.0fms (pipe nghẽn)" % (self.serial, lat))
            else:
                self.fallback += 1
                self._force(cmd)
            self.busy_since = 0.0

    def _force(self, cmd: str) -> None:
        """Bắn dự phòng: mở 1 process adb riêng, không chờ."""
        try:
            p = subprocess.Popen(
                ADB + ["-s", self.serial, "shell", cmd],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
            threading.Thread(target=p.wait, daemon=True).start()
        except Exception as e:
            log("[ADB ] fallback %s lỗi: %s" % (self.serial, e))

    def push(self, cmd: str) -> str:
        if not self.healthy():
            self._force(cmd)
            return "fallback"
        try:
            self.q.put_nowait((cmd, time.monotonic()))
            return "pipe"
        except queue.Full:
            self.dropped += 1
            self._force(cmd)
            return "drop"

    def check_stuck(self) -> None:
        b = self.busy_since
        if b and (time.monotonic() - b) > 1.5:
            log("[ADB ] %s ống treo >1.5s -> kill để giải phóng" % self.serial)
            p = self.proc
            if p is not None:
                try:
                    p.kill()
                except Exception:
                    pass
            self.busy_since = 0.0

    def kill(self) -> None:
        p = self.proc
        self.proc = None
        if p is None:
            return
        try:
            p.kill()
        except Exception:
            pass


# ------------------------------------------------------------------ adb watch
def adb_devices():
    """trả dict serial -> state ('device'/'offline'/'unauthorized'...), None nếu lỗi"""
    try:
        out = subprocess.check_output(
            ADB + ["devices"], text=True, stderr=subprocess.DEVNULL, timeout=6
        )
    except Exception as e:
        log("[ADB ] 'adb devices' lỗi: %s" % e)
        return None
    state = {}
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            state[parts[0]] = parts[1]
    return state


def adb_watchdog(interval: float = 2.0):
    fails = 0
    last_report = 0.0
    while True:
        time.sleep(interval)
        state = adb_devices()

        if state is None:
            fails += 1
            if fails >= 3:
                fails = 0
                log("[ADB ] server không trả lời -> 'adb start-server' (KHÔNG kill)")
                try:
                    subprocess.run(ADB + ["start-server"], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=10)
                except Exception as e:
                    log("[ADB ] start-server lỗi: %s" % e)
            continue
        fails = 0

        online = {s for s, st in state.items() if st == "device"}
        bad = {s: st for s, st in state.items() if st != "device"}

        # máy mới
        with LINKS_LOCK:
            known = set(LINKS.keys())
        for s in sorted(online - known):
            d = DevLink(s)
            with LINKS_LOCK:
                LINKS[s] = d
            d.open()
            log("[ADB ] nhận máy mới %s" % s)

        # máy mất hẳn khỏi USB
        for s in sorted(known - set(state.keys())):
            with LINKS_LOCK:
                d = LINKS.pop(s, None)
            if d is not None:
                d.kill()
                log("[USB ] %s rớt khỏi danh sách (rút cáp / hub sụt áp / cable lỏng)" % s)
            BAD_LOGGED.discard(s)

        # từng link
        for s, d in dev_list():
            if s in online:
                BAD_LOGGED.discard(s)
                if not d.healthy() and time.monotonic() >= d.next_try:
                    d.next_try = time.monotonic() + 3.0
                    d.open(quiet=True)
            else:
                if s not in BAD_LOGGED:
                    log("[USB ] %s -> %s" % (s, bad.get(s, "mất")))
                    BAD_LOGGED.add(s)
                if d.healthy():
                    d.kill()
            d.check_stuck()

        nowt = time.monotonic()
        if nowt - last_report > 60:
            last_report = nowt
            links = dev_list()
            alive = sum(1 for _, d in links if d.healthy())
            log("[STAT] %d máy / %d ống khỏe / %d đang lỗi"
                % (len(links), alive, len(links) - alive))


# ------------------------------------------------------------------ broadcast
def push_all(cmd: str):
    links = dev_list()
    c = {"pipe": 0, "fallback": 0, "drop": 0}
    for _, d in links:
        c[d.push(cmd)] += 1
    return c


def push_staggered(cmd: str, batch_size: int = 5, delay_s: float = 0.4):
    links = dev_list()
    c = {"pipe": 0, "fallback": 0, "drop": 0}
    for i, (_, d) in enumerate(links):
        c[d.push(cmd)] += 1
        if (i + 1) % batch_size == 0 and (i + 1) < len(links):
            time.sleep(delay_s)
    return c


# ------------------------------------------------------------------ scheduler
class Job:
    __slots__ = ("session", "at_mono", "at_ms", "room", "action", "seq", "lead_ms")

    def __init__(self, session, at_mono, at_ms, room, action, seq, lead_ms=0.0):
        self.session = session
        self.at_mono = at_mono
        self.at_ms = at_ms
        self.room = room
        self.action = action
        self.seq = seq
        self.lead_ms = lead_ms


class Scheduler(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.cv = threading.Condition()
        self.jobs = {}
        self.seq = 0
        self.fired = 0

    def arm(self, session, in_ms, room, action="tap", lead_ms=0.0):
        in_ms = max(0.0, min(float(in_ms), 600000.0))
        with self.cv:
            self.seq += 1
            old = self.jobs.get(session)
            if old is not None:
                left = (old.at_mono - time.monotonic()) * 1000.0
                if left > -50:
                    self.cv.notify()
                    return {"dedup": True, "in_ms": round(left, 1), "seq": old.seq, "at_ms": old.at_ms}
            at_mono = time.monotonic() + in_ms / 1000.0
            at_ms = now_ms() + int(round(in_ms))
            j = Job(session, at_mono, at_ms, room, action, self.seq, lead_ms)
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
            while True:
                d = j.at_mono - time.monotonic()
                if d <= 0:
                    break
                if d > 0.002:
                    time.sleep(0.0005)

            with self.cv:
                cur = self.jobs.get(j.session)
                if cur is None or cur.seq != seq:
                    continue
                self.jobs.pop(j.session, None)
                self.fired += 1

            drift = (time.monotonic() - j.at_mono) * 1000.0
            try:
                fire(j, drift)
            except Exception as e:
                log("[ERR ] fire lỗi: %s" % e)


SCHED = Scheduler()
def skip(delay_s: float = 2):
    time.sleep(delay_s)
    cmd = "input tap %d %d" % (ARGS.x, ARGS.y)  # thay tọa độ skip vào đây sau
    push_all(cmd)
    time.sleep(0.5)
    push_all(cmd)

def fire(j: Job, drift_ms: float):
    if j.action == "tap":
        cmd = "input tap %d %d" % (ARGS.x, ARGS.y)
        t0 = time.perf_counter()
        c = push_all(cmd)
        dt = (time.perf_counter() - t0) * 1000.0
        left = j.lead_ms - drift_ms
        log("[FIRE] TAP (%d,%d) pipe=%d fb=%d drop=%d enq=%.1fms | còn lại=%+.1fms "
            "(lead=%.0f, drift=%+.1f) | %s"
            % (ARGS.x, ARGS.y, c["pipe"], c["fallback"], c["drop"], dt, left,
               j.lead_ms, drift_ms, j.session))
    elif j.action == "open":
        if not j.room:
            log("[FIRE] OPEN bỏ qua: thiếu room_id")
            return
        cmd = 'am start -a android.intent.action.VIEW -d "snssdk1233://live?room_id=%s"' % j.room
        t0 = time.perf_counter()
        c = push_staggered(cmd, batch_size=5, delay_s=0.4)
        dt = (time.perf_counter() - t0) * 1000.0
        log("[FIRE] OPEN room=%s pipe=%d fb=%d drop=%d trong %.0fms"
            % (j.room, c["pipe"], c["fallback"], c["drop"], dt))

        threading.Thread(
            target=skip,
            args=(2,),  # (delay_s, thr, retries)
            daemon=True,
        ).start()
    # elif j.action == "open":
    #     if not j.room:
    #         log("[FIRE] OPEN bỏ qua: thiếu room_id")
    #         return
    #     cmd = 'am start -a android.intent.action.VIEW -d "snssdk1233://live?room_id=%s"' % j.room
    #     t0 = time.perf_counter()
    #     c = push_staggered(cmd, batch_size=5, delay_s=0.4)
    #     dt = (time.perf_counter() - t0) * 1000.0
    #     log("[FIRE] OPEN room=%s pipe=%d fb=%d drop=%d trong %.0fms"
    #         % (j.room, c["pipe"], c["fallback"], c["drop"], dt))

    #     # Tự đợi 5s sau khi mở live xong rồi dò & bấm rương
    #     threading.Thread(
    #         target=auto_tap_chest_after_open,
    #         args=(5.0, 0.70, 3),  # (delay_s, thr, retries)
    #         daemon=True,
    #     ).start()

CHEST_CACHE = {"x": None, "y": None, "score": 0.0, "ts": 0}

# 3 ô sát nhau từ trái qua phải: (x1, y1, x2, y2) = (trên-trái, dưới-phải)
# Nhớ thay bằng tọa độ thực tế rộng hơn icon rương tầm 10-20px mỗi bên
CHEST_BOXES = [
    (60, 200, 180, 320),   # ô 1 (trái)
    (185, 200, 305, 320),  # ô 2 (giữa)
    (310, 200, 430, 320),  # ô 3 (phải)
]


def find_chest_on_device(serial: str, tpl_path: str = "chest.png", threshold: float = 0.70):
    """Cắt đúng 3 khung (x1, y1, x2, y2) -> chọn ô điểm cao nhất >= threshold -> trả tâm ô."""
    tpl = cv2.imread(tpl_path, cv2.IMREAD_GRAYSCALE)
    if tpl is None:
        return None, None, -1.0

    raw = subprocess.check_output(
        ADB + ["-s", serial, "exec-out", "screencap", "-p"],
        stderr=subprocess.DEVNULL,
        timeout=5,
    )
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None, None, 0.0

    h, w = img.shape[:2]
    th, tw = tpl.shape[:2]

    best_score = -1.0
    best_xy = (None, None)

    for (x1, y1, x2, y2) in CHEST_BOXES:
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(w, x2), min(h, y2)

        crop = img[y1:y2, x1:x2]
        if crop.shape[0] < th or crop.shape[1] < tw:
            continue

        res = cv2.matchTemplate(crop, tpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, _ = cv2.minMaxLoc(res)

        if max_val > best_score:
            best_score = float(max_val)
            best_xy = ((x1 + x2) // 2, (y1 + y2) // 2)

    if best_score < threshold:
        return None, None, best_score

    return best_xy[0], best_xy[1], best_score
def auto_tap_chest_after_open(delay_s: float = 5.0, thr: float = 0.70, retries: int = 3):
    """Đợi live load xong -> dò 1 máy mẫu (thử lại nếu chưa hiện rương) -> tap cả dàn."""
    time.sleep(delay_s)

    healthy = [s for s, d in links if d.healthy()]
    if not healthy:
        log("[CHEST-AUTO] không có máy nào healthy")
        return
    sample = healthy[0]

    for i in range(1, retries + 1):
        try:
            x, y, score = find_chest_on_device(sample, "chest.png", thr)
            if x is not None:
                c = push_all("input tap %d %d" % (x, y))
                log("[CHEST-AUTO] lần %d OK (%d,%d) score=%.3f -> pipe=%d fb=%d drop=%d"
                    % (i, x, y, score, c["pipe"], c["fallback"], c["drop"]))
                return
            log("[CHEST-AUTO] lần %d chưa thấy (score=%.3f < %.2f)" % (i, score, thr))
        except Exception as e:
            log("[CHEST-AUTO] lần %d lỗi: %s" % (i, e))
        time.sleep(2)
# ------------------------------------------------------------------ http
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "T4Sniper/3.3"
    timeout = 20
    disable_nagle_algorithm = True

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Cache-Control", "no-store")

    def _send(self, body: bytes, ctype: str, code=200):
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self._cors()
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True

    def _json(self, obj, code=200):
        self._send(json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", code)

    def _text(self, s, code=200):
        self._send(s.encode("utf-8"), "text/plain; charset=utf-8", code)

    def log_message(self, fmt, *a):
        pass

    def do_OPTIONS(self):
        try:
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()
        except Exception:
            self.close_connection = True

    def do_POST(self):
        self.do_GET()

    def do_GET(self):
        try:
            self._route()
        except Exception as e:
            log("[ERR ] handler: %s" % e)
            self._json({"ok": False, "error": str(e)}, 500)

    def _route(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        p = u.path.rstrip("/") or "/"
        links = dev_list()

        if p in ("/", "/health"):
            alive = sum(1 for _, d in links if d.healthy())
            return self._json({
                "ok": True, "now_ms": now_ms(), "devices": len(links),
                "pipes_alive": alive, "pending": len(SCHED.status()),
                "fired": SCHED.fired, "adb": " ".join(ADB),
                "uptime_s": round(time.time() - T0, 1),
            })

        if p == "/time":
            return self._json({"now_ms": now_ms()})

        if p == "/devices":
            st = adb_devices() or {}
            return self._json({"ok": True, "adb": st,
                               "tracked": [s for s, _ in links]})

        if p == "/diag":
            rows = []
            for s, d in links:
                rows.append({
                    "serial": s, "pipe": d.healthy(),
                    "fires": d.fires, "fallback": d.fallback, "dropped": d.dropped,
                    "busy_ms": round((time.monotonic() - d.busy_since) * 1000.0) if d.busy_since else 0,
                    "queued": d.q.qsize(), "error": d.error,
                })
            return self._json({"ok": True, "n": len(rows), "devices": rows,
                               "uptime_s": round(time.time() - T0, 1)})

        if p == "/reload-adb":
            n = 0
            st = adb_devices() or {}
            for s, state in st.items():
                if state != "device":
                    continue
                d = LINKS.get(s)
                if d is None:
                    d = DevLink(s)
                    with LINKS_LOCK:
                        LINKS[s] = d
                d.open()
                n += 1
            log("[ADB ] reload-adb -> %d ống" % n)
            return self._json({"ok": True, "devices": n})

        if p == "/arm":
            try:
                in_ms = float(q["at_ms"]) - now_ms() if "at_ms" in q else float(q.get("in_ms", "0"))
                lead_ms = float(q.get("lead_ms", "0"))
            except ValueError:
                return self._json({"ok": False, "error": "in_ms/at_ms phải là số"}, 400)
            room = (q.get("room") or "").strip()
            session = (q.get("session") or "default").strip()[:120]
            action = (q.get("action") or "tap").strip()[:20]
            r = SCHED.arm(session, in_ms, room, action, lead_ms)
            log("[ARM ] %s in=%.1fms room=%s%s"
                % (session, r["in_ms"], room or "-", " (dedup)" if r["dedup"] else ""))
            r.update({"ok": True, "now_ms": now_ms()})
            return self._json(r)

        if p == "/cancel":
            n = SCHED.cancel((q.get("session") or "").strip() or None)
            log("[CANC] %d job" % n)
            return self._json({"ok": True, "cancelled": n})

        if p == "/status":
            return self._json({"ok": True, "now_ms": now_ms(), "jobs": SCHED.status()})

        if p in ("/tap", "/open"):
            room = (q.get("room") or "").strip()
            act = "tap" if p == "/tap" else "open"
            j = Job("manual", time.monotonic(), now_ms(), room, act, 0)
            threading.Thread(target=fire, args=(j, 0.0), daemon=True).start()
            return self._json({"ok": True, "fired": act, "room": room})

        if p == "/log":
            try:
                n = max(1, min(int(q.get("n", "60")), 1200))
            except ValueError:
                n = 60
            with LOG_LOCK:
                lines = list(LOG)[-n:]
            return self._text("\n".join(lines) + ("\n" if lines else ""))

        return self._json({"ok": False, "error": "unknown endpoint", "path": p}, 404)


# ------------------------------------------------------------------ main
def main():
    global ARGS, ADB, LOG_FH

    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--adb-port", default="",
                    help="để trống = dùng 5037 chung với phần mềm khác (KHUYÊN DÙNG)")
    ap.add_argument("--adb", default="adb", help="đường dẫn adb")
    ap.add_argument("--x", type=int, default=550, help="toạ độ X cần tap")
    ap.add_argument("--y", type=int, default=2190, help="toạ độ Y cần tap")
    ap.add_argument("--log-file", default="", help="ghi log ra file để soi lúc rớt")
    ARGS = ap.parse_args()

    ADB = [ARGS.adb]
    if ARGS.adb_port.strip():
        ADB += ["-P", ARGS.adb_port.strip()]
        os.environ["ANDROID_ADB_SERVER_PORT"] = ARGS.adb_port.strip()

    if ARGS.log_file:
        try:
            LOG_FH = open(ARGS.log_file, "a", encoding="utf-8", buffering=1)
        except Exception as e:
            print("không mở được log file:", e)

    # chỉ bật server, TUYỆT ĐỐI không kill-server
    try:
        subprocess.run(ADB + ["start-server"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=15)
    except Exception as e:
        log("[ADB ] start-server lỗi: %s" % e)

    st = adb_devices() or {}
    online = [s for s, v in st.items() if v == "device"]
    for s in online:
        d = DevLink(s)
        with LINKS_LOCK:
            LINKS[s] = d
        d.open(quiet=True)
    log("[ADB ] %d máy online, mở sẵn %d ống | adb=%s"
        % (len(online), sum(1 for _, d in dev_list() if d.healthy()), " ".join(ADB)))

    threading.Thread(target=adb_watchdog, args=(2.0,), daemon=True).start()
    SCHED.start()

    try:
        srv = ThreadingHTTPServer((ARGS.host, ARGS.port), Handler)
    except OSError as e:
        log("[ERR ] không bind được %s:%d -> %s (port đang bị chiếm?)"
            % (ARGS.host, ARGS.port, e))
        sys.exit(1)
    srv.daemon_threads = True

    log("T4 Sniper Server v3.3 — http://%s:%d | tap=(%d,%d) | %d máy"
        % (ARGS.host, ARGS.port, ARGS.x, ARGS.y, len(dev_list())))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("bye")
        sys.exit(0)


if __name__ == "__main__":
    main()
