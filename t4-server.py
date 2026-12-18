#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
T4 Sniper Server v3.2 + Persistent ADB Pool (Windows/Linux)
Chạy:
    python t4-server.py --x 550 --y 2190
"""

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

ADB_PORT = "5038"
ADB_BASE = ["adb", "-P", ADB_PORT]
os.environ["ANDROID_ADB_SERVER_PORT"] = ADB_PORT
subprocess.run(["adb", "-P", "5037", "kill-server"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
subprocess.run(ADB_BASE + ["start-server"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

# ----------------------------------------------------------------------------- config
ARGS = None
LOG = deque(maxlen=400)
LOG_LOCK = threading.Lock()
T0 = time.time()

SHELLS = []
boqua = []
ADB_LOCK = threading.Lock()


def now_ms() -> int:
    return int(time.time() * 1000)


def log(msg: str) -> None:
    line = "%s  %s" % (time.strftime("%H:%M:%S", time.localtime()), msg)
    with LOG_LOCK:
        LOG.append(line)
    print(line, flush=True)


# ----------------------------------------------------------------------------- persistent ADB pool
def _get_online_serials() -> list[str]:
    try:
        out = subprocess.check_output(ADB_BASE + ["devices"], text=True, stderr=subprocess.DEVNULL, timeout=4)
    except Exception as e:
        log(f"[ADB ] Lỗi chạy 'adb -P {ADB_PORT} devices': {e}")
        return []
    return [
        line.strip().split()[0]
        for line in out.strip().splitlines()[1:]
        if len(line.strip().split()) == 2 and line.strip().split()[1] == "device"
    ]


def _open_shell(serial: str):
    return subprocess.Popen(
        ADB_BASE + ["-s", serial, "shell"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )


def _close_proc(p) -> None:
    if p is None:
        return
    try:
        p.kill()
    except Exception:
        pass
    for stream in (p.stdin, p.stderr):
        if stream:
            try:
                stream.close()
            except Exception:
                pass


def init_adb() -> int:
    """Mở sẵn đường ống adb shell cho toàn bộ thiết bị đang cắm."""
    global SHELLS
    serials = [s for s in _get_online_serials() if s not in boqua]
    with ADB_LOCK:
        for _, p in SHELLS:
            _close_proc(p)
        SHELLS = []

        for s in serials:
            try:
                SHELLS.append((s, _open_shell(s)))
            except Exception as e:
                log(f"[ADB ] Lỗi mở ống {s}: {e}")

        log(f"[ADB ] Đã mở sẵn đường ống cho {len(SHELLS)} máy (port {ADB_PORT}): {serials}")
        return len(SHELLS)


def adb_watchdog(interval_s: float = 5.0):
    """Chỉ nối lại máy đang thực sự online trên adb devices, tránh spam not found."""
    offline_logged = set()
    while True:
        time.sleep(interval_s)
        online = set(s for s in _get_online_serials() if s not in boqua)

        with ADB_LOCK:
            known = {s for s, _ in SHELLS}

            for i, (serial, p) in enumerate(SHELLS):
                # Máy đang không có trong adb devices -> tạm chờ, không spam mở ống
                if serial not in online:
                    if serial not in offline_logged:
                        log(f"[ADB ] Máy {serial} tạm rớt khỏi ADB (chờ lên lại...)")
                        offline_logged.add(serial)
                    if p is not None and p.poll() is not None:
                        _close_proc(p)
                        SHELLS[i] = (serial, None)
                    continue

                # Máy đã online trở lại
                if serial in offline_logged:
                    offline_logged.discard(serial)

                if p is None or p.poll() is not None:
                    code = p.poll() if p is not None else None
                    err = ""
                    if p is not None and p.stderr:
                        try:
                            err = p.stderr.read().decode("utf-8", errors="ignore").strip()
                        except Exception:
                            pass
                    _close_proc(p)
                    try:
                        SHELLS[i] = (serial, _open_shell(serial))
                        log(f"[ADB ] Tự nối lại {serial} (code={code}, err={err or 'none'})")
                    except Exception as e:
                        log(f"[ADB ] Nối lại {serial} thất bại: {e}")

            # Tự nhận thêm máy mới cắm vào sau khi server đã chạy
            for serial in sorted(online - known):
                try:
                    SHELLS.append((serial, _open_shell(serial)))
                    log(f"[ADB ] Nhận thêm máy mới: {serial}")
                except Exception as e:
                    log(f"[ADB ] Lỗi nhận máy mới {serial}: {e}")


def _fallback_fire(serial: str, cmd_str: str):
    try:
        subprocess.Popen(
            ADB_BASE + ["-s", serial, "shell", cmd_str],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def broadcast_adb(cmd_str: str) -> tuple[int, float]:
    data = (cmd_str.strip() + "\n").encode("utf-8")
    t0 = time.perf_counter()
    ok_count = 0
    with ADB_LOCK:
        for serial, p in SHELLS:
            if p is not None and p.poll() is None and p.stdin:
                try:
                    p.stdin.write(data)
                    p.stdin.flush()
                    ok_count += 1
                    continue
                except Exception as e:
                    log(f"[ADB ] Đứt ống {serial}: {e} -> bắn dự phòng")
            threading.Thread(target=_fallback_fire, args=(serial, cmd_str), daemon=True).start()
    dt_ms = (time.perf_counter() - t0) * 1000.0
    return ok_count, dt_ms
def broadcast_adb_staggered(cmd_str: str, batch_size: int = 5, delay_s: float = 0.4) -> tuple[int, float]:
    """Bơm lệnh theo từng đợt để tránh sụt áp hub khi mở app nặng (như TikTok Live)."""
    data = (cmd_str.strip() + "\n").encode("utf-8")
    t0 = time.perf_counter()
    ok_count = 0

    with ADB_LOCK:
        targets = list(SHELLS)

    for idx, (serial, p) in enumerate(targets):
        if p is not None and p.poll() is None and p.stdin:
            try:
                p.stdin.write(data)
                p.stdin.flush()
                ok_count += 1
            except Exception as e:
                log(f"[ADB ] Đứt ống {serial}: {e} -> bắn dự phòng")
                threading.Thread(target=_fallback_fire, args=(serial, cmd_str), daemon=True).start()
        else:
            threading.Thread(target=_fallback_fire, args=(serial, cmd_str), daemon=True).start()

        # Cứ xong 1 đợt (batch_size máy) thì nghỉ 1 nhịp
        if (idx + 1) % batch_size == 0 and (idx + 1) < len(targets):
            time.sleep(delay_s)

    dt_ms = (time.perf_counter() - t0) * 1000.0
    return ok_count, dt_ms

# ----------------------------------------------------------------------------- scheduler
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

    def arm(self, session: str, in_ms: float, room: str, action: str = "tap", lead_ms: float = 0.0):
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
                if d > 0.004:
                    time.sleep(0.001)

            with self.cv:
                cur = self.jobs.get(j.session)
                if cur is None or cur.seq != seq:
                    continue
                self.jobs.pop(j.session, None)
                self.fired += 1

            drift = (time.monotonic() - j.at_mono) * 1000.0
            fire(j, drift)


SCHED = Scheduler()


def fire(j: Job, drift_ms: float):
    """Hàm bắn đã tối ưu: bơm thẳng vào Persistent ADB Shell."""
    if j.action == "tap":
        count, dt = broadcast_adb(f"input tap {ARGS.x} {ARGS.y}")
        actual_left = j.lead_ms - drift_ms
        log(f"[FIRE] TAP ({ARGS.x},{ARGS.y}) -> {count} máy trong {dt:.2f}ms | còn lại={actual_left:+.1f}ms (lead={j.lead_ms:.0f}, drift={drift_ms:+.1f}ms) | session={j.session}")
    elif j.action == "open":
        if not j.room:
            log("[FIRE] OPEN bị bỏ qua vì thiếu room_id")
            return
        cmd = f'am start -a android.intent.action.VIEW -d "snssdk1233://live?room_id={j.room}"'
        count, dt = broadcast_adb_staggered(cmd, batch_size=5, delay_s=0.4)
        log(f"[FIRE] OPEN (giãn nhịp) room={j.room} -> {count} máy trong {dt:.0f}ms")


# ----------------------------------------------------------------------------- http
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "T4Sniper/3.2-ADB"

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
        except Exception:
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
        except Exception:
            pass

    def log_message(self, fmt, *a):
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
            return self._json({
                "ok": True, "now_ms": now_ms(), "devices": len(SHELLS),
                "pending": len(SCHED.status()), "fired": SCHED.fired,
                "uptime_s": round(time.time() - T0, 1)
            })

        if p == "/time":
            return self._json({"now_ms": now_ms()})

        if p == "/reload-adb":
            n = init_adb()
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
    ap.add_argument("--x", type=int, default=550, help="Tọa độ X cần tap")
    ap.add_argument("--y", type=int, default=2190, help="Tọa độ Y cần tap")
    ARGS = ap.parse_args()

    init_adb()
    threading.Thread(target=adb_watchdog, daemon=True).start()
    SCHED.start()
    srv = ThreadingHTTPServer((ARGS.host, ARGS.port), Handler)
    srv.daemon_threads = True
    log(f"T4 Sniper Server v3.2 (ADB Pool) — http://{ARGS.host}:{ARGS.port} | Tap=({ARGS.x}, {ARGS.y})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("bye")
        sys.exit(0)


if __name__ == "__main__":
    main()