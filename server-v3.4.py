#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
T4 Sniper Server v3.4  (ADB pool bền cho 20-30 máy + SmartAutoClicker OpenCV)

Chạy:
    python server-v3.4.py --x 550 --y 2190

Sửa so với v3.3:
  1. Tích hợp SmartAutoClicker-Backup (OpenCV template matching nhẹ CPU,
     tự scale theo độ phân giải từng máy, tự chạy sau khi hàm skip() kết thúc,
     bấm 2-3 lần cách nhau 0.5s khi thấy rương)
  2. Khóa session đã /cancel -> tuyệt đối không tap hoặc bị auto-arm bắn lại

Endpoint cũ giữ nguyên:
  /diag   -> xem từng máy: ống sống? bao nhiêu lần fallback? bao nhiêu lệnh bị drop?
  /devices-> danh sách máy + trạng thái adb
"""

import argparse
import glob
import json
import os
import queue
import subprocess
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

try:
    import cv2
    import numpy as np
    cv2.setNumThreads(1)  # Tránh OpenCV tự tạo nhiều thread gây giật/lag máy khi quét song song
    HAS_CV2 = True
    CV2_ERR = ""
except Exception as e:
    cv2 = None
    np = None
    HAS_CV2 = False
    CV2_ERR = str(e)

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
    CANCEL_TTL_S = 900.0  # nhớ session đã huỷ 15 phút để chặn auto-arm/tap muộn

    def __init__(self):
        super().__init__(daemon=True)
        self.cv = threading.Condition()
        self.jobs = {}
        self.cancelled = {}  # session -> monotonic timestamp
        self.seq = 0
        self.fired = 0

    def _prune_cancelled_locked(self, now: float):
        expired = [k for k, ts in self.cancelled.items() if (now - ts) > self.CANCEL_TTL_S]
        for k in expired:
            self.cancelled.pop(k, None)

    def is_cancelled(self, session: str) -> bool:
        if not session:
            return False
        with self.cv:
            now = time.monotonic()
            self._prune_cancelled_locked(now)
            return session in self.cancelled

    def arm(self, session, in_ms, room, action="tap", lead_ms=0.0, force: bool = False):
        in_ms = max(0.0, min(float(in_ms), 600000.0))
        with self.cv:
            now = time.monotonic()
            self._prune_cancelled_locked(now)
            if session in self.cancelled:
                if force:
                    self.cancelled.pop(session, None)
                else:
                    return {
                        "dedup": False, "cancelled": True, "ignored": True,
                        "in_ms": round(in_ms, 1), "seq": self.seq, "at_ms": now_ms(),
                    }
            self.seq += 1
            old = self.jobs.get(session)
            if old is not None:
                left = (old.at_mono - now) * 1000.0
                if left > -50:
                    self.cv.notify()
                    return {"dedup": True, "in_ms": round(left, 1), "seq": old.seq, "at_ms": old.at_ms}
            at_mono = now + in_ms / 1000.0
            at_ms = now_ms() + int(round(in_ms))
            j = Job(session, at_mono, at_ms, room, action, self.seq, lead_ms)
            self.jobs[session] = j
            self.cv.notify()
            return {"dedup": False, "in_ms": round(in_ms, 1), "seq": j.seq, "at_ms": at_ms}

    def cancel(self, session=None):
        with self.cv:
            now = time.monotonic()
            self._prune_cancelled_locked(now)
            if session is None:
                n = len(self.jobs)
                for s in list(self.jobs.keys()):
                    self.cancelled[s] = now
                self.jobs.clear()
            else:
                self.cancelled[session] = now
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
                if cur is None or cur.seq != seq or j.session in self.cancelled:
                    self.jobs.pop(j.session, None)
                    continue
                self.jobs.pop(j.session, None)
                self.fired += 1

            drift = (time.monotonic() - j.at_mono) * 1000.0
            try:
                fire(j, drift)
            except Exception as e:
                log("[ERR ] fire lỗi: %s" % e)


SCHED = Scheduler()


# ------------------------------------------------------------------ SmartAutoClicker (OpenCV)
SCAN_GEN_LOCK = threading.Lock()
SCAN_GEN = 0
SAC_ENGINE = None


def bump_scan_gen() -> int:
    global SCAN_GEN
    with SCAN_GEN_LOCK:
        SCAN_GEN += 1
        return SCAN_GEN


def get_scan_gen() -> int:
    with SCAN_GEN_LOCK:
        return SCAN_GEN


class SACCondition:
    __slots__ = (
        "cond_id", "event_id", "priority", "name", "path",
        "area", "min_score", "detection_type",
        "ref_w", "ref_h", "bgr", "mask", "click_pos", "_cache",
    )

    def __init__(self, cond_id, event_id, priority, name, path,
                 area, min_score, detection_type, ref_w, ref_h, bgr, mask, click_pos=None):
        self.cond_id = cond_id
        self.event_id = event_id
        self.priority = priority
        self.name = name
        self.path = path
        self.area = area              # (left, top, right, bottom) trong hệ tọa độ ref_w x ref_h
        self.min_score = min_score    # 0.0 .. 1.0 (TM_CCOEFF_NORMED)
        self.detection_type = detection_type  # 1=EXACT, 2=WHOLE_SCREEN, 3=IN_AREA
        self.ref_w = ref_w
        self.ref_h = ref_h
        self.bgr = bgr
        self.mask = mask
        self.click_pos = click_pos    # None -> tap giữa vùng nhận diện; (x,y) -> tap cố định
        self._cache = {}              # (scr_w, scr_h) -> (scaled_bgr, scaled_mask)

    def get_scaled(self, scr_w: int, scr_h: int):
        if scr_w == self.ref_w and scr_h == self.ref_h:
            return self.bgr, self.mask
        key = (scr_w, scr_h)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        sx = scr_w / float(self.ref_w)
        sy = scr_h / float(self.ref_h)
        th, tw = self.bgr.shape[:2]
        nw = max(8, int(round(tw * sx)))
        nh = max(8, int(round(th * sy)))
        interp = cv2.INTER_AREA if (nw < tw or nh < th) else cv2.INTER_LINEAR
        sbgr = cv2.resize(self.bgr, (nw, nh), interpolation=interp)
        smask = cv2.resize(self.mask, (nw, nh), interpolation=cv2.INTER_NEAREST)
        cached = (sbgr, smask)
        self._cache[key] = cached
        return cached


class SmartAutoClickerEngine:
    """Đọc SmartAutoClicker-Backup (JSON + PNG) và nhận diện qua ADB screencap + OpenCV."""

    def __init__(self, backup_dir: str, score_override=None):
        self.backup_dir = backup_dir
        self.score_override = score_override
        self.conditions = []
        self.last_results = {}
        self.lock = threading.Lock()
        self.load()

    def has_conditions(self) -> bool:
        return HAS_CV2 and len(self.conditions) > 0

    @staticmethod
    def _build_mask(img_unchanged):
        """Tạo mask hình elip + lọc alpha để loại bỏ nền video live thay đổi ở 4 góc."""
        h, w = img_unchanged.shape[:2]
        mask = np.zeros((h, w), dtype=np.uint8)
        cv2.ellipse(mask, (w // 2, h // 2), (max(1, int(w * 0.42)), max(1, int(h * 0.42))),
                    0, 0, 360, 255, -1)
        if img_unchanged.ndim == 3 and img_unchanged.shape[2] == 4:
            alpha = img_unchanged[:, :, 3]
            mask = cv2.bitwise_and(mask, (alpha > 200).astype(np.uint8) * 255)
        if int(mask.sum()) == 0:
            mask[:] = 255
        return mask

    def load(self) -> int:
        self.conditions = []
        if not HAS_CV2:
            log("[SAC ] thiếu OpenCV/NumPy (%s) | python=%s" % (CV2_ERR, sys.executable))
            return 0
        if not self.backup_dir or not os.path.isdir(self.backup_dir):
            log("[SAC ] không thấy thư mục backup: %s" % self.backup_dir)
            return 0

        json_files = sorted(glob.glob(os.path.join(self.backup_dir, "**", "*.json"), recursive=True))
        loaded = []
        for jf in json_files:
            try:
                with open(jf, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception as e:
                log("[SAC ] lỗi đọc %s: %s" % (jf, e))
                continue

            ref_w = int(data.get("screenWidth") or 1080)
            ref_h = int(data.get("screenHeight") or 2400)
            scen = (data.get("scenario") or {})
            events = scen.get("events") or []
            base_dir = os.path.dirname(jf)

            for ev_wrap in events:
                ev = ev_wrap.get("event") or {}
                ev_id = ev.get("id", 0)
                ev_prio = ev.get("priority", 0)

                # Kiểm tra action CLICK (mặc định tap vào giữa condition)
                click_by_cond = {}
                for act_wrap in (ev_wrap.get("actions") or []):
                    act = act_wrap.get("action") or {}
                    if act.get("type") != "CLICK":
                        continue
                    for fg in (act_wrap.get("gestureFingers") or []):
                        for m in (fg.get("motions") or []):
                            if m.get("motionType") == "PRESS":
                                cid = m.get("conditionId")
                                if m.get("xCoordinateType") == "CONDITION":
                                    click_by_cond[cid] = None
                                elif "x" in m and "y" in m:
                                    click_by_cond[cid] = (int(m["x"]), int(m["y"]))

                for c in (ev_wrap.get("conditions") or []):
                    if c.get("type") != "ON_IMAGE_DETECTED":
                        continue
                    if c.get("shouldBeDetected") is False:
                        continue
                    rel_path = c.get("path") or ""
                    img_path = os.path.join(base_dir, rel_path)
                    if not os.path.isfile(img_path):
                        log("[SAC ] thiếu ảnh mẫu: %s" % img_path)
                        continue
                    raw = cv2.imdecode(np.fromfile(img_path, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
                    if raw is None:
                        log("[SAC ] không giải mã được ảnh: %s" % img_path)
                        continue
                    bgr = raw[:, :, :3].copy() if raw.ndim == 3 else cv2.cvtColor(raw, cv2.COLOR_GRAY2BGR)
                    mask = self._build_mask(raw)

                    # SmartAutoClicker threshold=20 (lệch màu 20%) tương đương TM_CCOEFF_NORMED ~0.55
                    # (icon rương TikTok có hiệu ứng lắc/sáng/đếm ngược nên score thực tế hay ở mức 0.60-0.95)
                    thr_pct = float(c.get("threshold", 20))
                    min_score = self.score_override if self.score_override is not None else max(0.45, min(0.90, 1.0 - (thr_pct * 2.25) / 100.0))

                    area = (
                        int(c.get("areaLeft", 0)),
                        int(c.get("areaTop", 0)),
                        int(c.get("areaRight", ref_w)),
                        int(c.get("areaBottom", ref_h)),
                    )
                    cid = c.get("id", 0)
                    loaded.append(SACCondition(
                        cond_id=cid,
                        event_id=ev_id,
                        priority=(ev_prio, c.get("priority", 0)),
                        name="%s#%s" % (os.path.basename(rel_path), cid),
                        path=img_path,
                        area=area,
                        min_score=min_score,
                        detection_type=int(c.get("detectionType", 1)),
                        ref_w=ref_w,
                        ref_h=ref_h,
                        bgr=bgr,
                        mask=mask,
                        click_pos=click_by_cond.get(cid, None),
                    ))

        loaded.sort(key=lambda x: x.priority)
        self.conditions = loaded
        log("[SAC ] đã nạp %d mẫu ảnh từ %s" % (len(self.conditions), self.backup_dir))
        return len(self.conditions)

    def _match_in_roi(self, frame, cond: SACCondition, x1: int, y1: int, x2: int, y2: int,
                      min_score: float, downscale: float = 1.0):
        H, W = frame.shape[:2]
        x1 = max(0, min(x1, W))
        y1 = max(0, min(y1, H))
        x2 = max(0, min(x2, W))
        y2 = max(0, min(y2, H))

        tpl, mask = cond.get_scaled(W, H)
        th, tw = tpl.shape[:2]
        if (x2 - x1) < tw or (y2 - y1) < th:
            return None

        roi = frame[y1:y2, x1:x2]
        if downscale < 1.0:
            rh, rw = roi.shape[:2]
            roi_s = cv2.resize(roi, (max(8, int(rw * downscale)), max(8, int(rh * downscale))),
                               interpolation=cv2.INTER_AREA)
            tpl_s = cv2.resize(tpl, (max(8, int(tw * downscale)), max(8, int(th * downscale))),
                               interpolation=cv2.INTER_AREA)
            mask_s = cv2.resize(mask, (tpl_s.shape[1], tpl_s.shape[0]),
                                interpolation=cv2.INTER_NEAREST)
            if roi_s.shape[0] < tpl_s.shape[0] or roi_s.shape[1] < tpl_s.shape[1]:
                return None
            res = cv2.matchTemplate(roi_s, tpl_s, cv2.TM_CCOEFF_NORMED, mask=mask_s)
        else:
            res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED, mask=mask)

        res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        score = float(max_val)
        mx = x1 + int(round(max_loc[0] / downscale))
        my = y1 + int(round(max_loc[1] / downscale))
        if cond.click_pos is not None:
            sx = W / float(cond.ref_w)
            sy = H / float(cond.ref_h)
            cx = int(round(cond.click_pos[0] * sx))
            cy = int(round(cond.click_pos[1] * sy))
        else:
            cx = mx + tw // 2
            cy = my + th // 2
        return (score >= min_score, score, cx, cy, cond, min_score)

    def detect(self, frame):
        """
        Trả về (hit, dbg):
          - hit = (score, tap_x, tap_y, cond, pass_name) nếu khớp, ngược lại None
          - dbg = dict chứa kích thước ảnh + điểm cao nhất ở Pass 1 & Pass 2 để dễ gỡ lỗi
        """
        H, W = frame.shape[:2]
        dbg = {"size": "%dx%d" % (W, H), "p1": None, "p2": None}

        # Pass 1: vùng ưu tiên quanh tọa độ trong backup (nhanh + chính xác nhất)
        best_hit = None
        best_p1 = None
        for cond in self.conditions:
            sx = W / float(cond.ref_w)
            sy = H / float(cond.ref_h)
            if cond.detection_type == 2:  # WHOLE_SCREEN
                x1, y1, x2, y2 = 0, 0, W, H
            else:
                al, at, ar, ab = cond.area
                pad_left = int(round(120 * sx))
                pad_right = int(round(320 * sx))  # nới sang phải để bắt luôn vị trí thứ 3-4 nếu bị chèn icon trước
                pad_y = int(round(180 * sy))
                x1 = int(round(al * sx)) - pad_left
                y1 = int(round(at * sy)) - pad_y
                x2 = int(round(ar * sx)) + pad_right
                y2 = int(round(ab * sy)) + pad_y
            m = self._match_in_roi(frame, cond, x1, y1, x2, y2, cond.min_score, downscale=1.0)
            if m is None:
                continue
            ok, sc, cx, cy, c, thr = m
            if best_p1 is None or sc > best_p1[0]:
                best_p1 = (sc, cx, cy, c.name, thr)
            if ok and (best_hit is None or sc > best_hit[0]):
                best_hit = (sc, cx, cy, c, "P1")
        dbg["p1"] = best_p1
        if best_hit is not None:
            return best_hit, dbg

        # Pass 2: fallback tìm rộng hơn (0..65% chiều rộng, 15%..85% chiều cao) ở tỷ lệ 0.5x cho nhẹ CPU
        best_p2 = None
        for cond in self.conditions:
            if cond.detection_type == 2:
                continue
            strict_score = max(cond.min_score + 0.05, 0.60)
            m = self._match_in_roi(
                frame, cond,
                0, int(H * 0.15), int(W * 0.65), int(H * 0.85),
                strict_score,
                downscale=0.5,
            )
            if m is None:
                continue
            ok, sc, cx, cy, c, thr = m
            if best_p2 is None or sc > best_p2[0]:
                best_p2 = (sc, cx, cy, c.name, thr)
            if ok and (best_hit is None or sc > best_hit[0]):
                best_hit = (sc, cx, cy, c, "P2")
        dbg["p2"] = best_p2
        return best_hit, dbg


def adb_screencap(serial: str, timeout: float = 6.0):
    """Chụp màn hình 1 máy bằng `adb exec-out screencap -p` -> (frame, err)."""
    try:
        raw = subprocess.check_output(
            ADB + ["-s", serial, "exec-out", "screencap", "-p"],
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return None, "timeout >%.1fs" % timeout
    except subprocess.CalledProcessError as e:
        err = (e.stderr or b"").decode("utf-8", "replace").strip()[:120]
        return None, "rc=%s %s" % (e.returncode, err)
    except Exception as e:
        return None, str(e)
    if not raw or len(raw) < 100:
        return None, "empty (%d bytes)" % len(raw or b"")
    arr = np.frombuffer(raw, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return None, "imdecode lỗi (%d bytes, header=%r)" % (len(raw), raw[:8])
    return img, ""


def _fmt_dbg(dbg: dict) -> str:
    parts = [dbg.get("size", "?")]
    for key in ("p1", "p2"):
        v = dbg.get(key)
        if v is not None:
            sc, cx, cy, name, thr = v
            parts.append("%s=%.3f@(%d,%d)[>=%.2f %s]" % (key.upper(), sc, cx, cy, thr, name))
    return " | ".join(parts)


def _tap_multi(d: DevLink, cx: int, cy: int, count: int, gap_s: float, scan_gen: int):
    """Bấm lặp 2-3 lần cách nhau ~0.5s mà không giữ luồng worker quét ảnh."""
    cmd = "input tap %d %d" % (cx, cy)
    for i in range(1, count):
        time.sleep(gap_s)
        if scan_gen and scan_gen != get_scan_gen():
            return
        d.push(cmd)


def _scan_one_device(serial: str, d: DevLink, scan_gen: int, retries: int, retry_delay: float):
    taps = max(1, ARGS.sac_taps)
    tap_gap = max(0.1, ARGS.sac_tap_gap)
    for attempt in range(1, retries + 1):
        if scan_gen and scan_gen != get_scan_gen():
            return {"serial": serial, "status": "aborted"}
        t_cap = time.perf_counter()
        frame, err = adb_screencap(serial)
        cap_ms = (time.perf_counter() - t_cap) * 1000.0
        if frame is None:
            log("[SAC ] %s lần %d/%d lỗi screencap (%.0fms): %s"
                % (serial, attempt, retries, cap_ms, err))
        else:
            t_det = time.perf_counter()
            hit, dbg = SAC_ENGINE.detect(frame)
            det_ms = (time.perf_counter() - t_det) * 1000.0
            del frame
            if hit is not None:
                score, cx, cy, cond, pass_name = hit
                if scan_gen and scan_gen != get_scan_gen():
                    return {"serial": serial, "status": "aborted"}
                mode = d.push("input tap %d %d" % (cx, cy))
                if taps > 1:
                    threading.Thread(
                        target=_tap_multi,
                        args=(d, cx, cy, taps, tap_gap, scan_gen),
                        daemon=True,
                    ).start()
                log("[SAC ] %s HIT %s (%s, %s) score=%.3f -> tap (%d,%d) x%d [%s, lần %d/%d, cap=%.0fms det=%.0fms]"
                    % (serial, cond.name, pass_name, dbg["size"], score, cx, cy, taps, mode, attempt, retries, cap_ms, det_ms))
                return {
                    "serial": serial, "status": "hit", "cond": cond.name,
                    "score": round(score, 3), "x": cx, "y": cy, "attempt": attempt,
                }
            log("[SAC ] %s lần %d/%d MISS (cap=%.0fms det=%.0fms) | %s"
                % (serial, attempt, retries, cap_ms, det_ms, _fmt_dbg(dbg)))
        if attempt < retries:
            time.sleep(retry_delay)
    log("[SAC ] %s không thấy rương sau %d lần quét" % (serial, retries))
    return {"serial": serial, "status": "miss", "attempt": retries}


def run_sac_scan(scan_gen: int = 0, reason: str = "manual"):
    if SAC_ENGINE is None or not SAC_ENGINE.has_conditions():
        log("[SAC ] bỏ qua quét (%s): chưa có mẫu ảnh / thiếu OpenCV" % reason)
        return
    links = dev_list()
    if not links:
        log("[SAC ] bỏ qua quét (%s): chưa có máy online" % reason)
        return
    workers = max(1, min(ARGS.sac_workers, len(links)))
    retries = max(1, ARGS.sac_retries)
    retry_delay = max(0.2, ARGS.sac_interval)
    t0 = time.perf_counter()
    log("[SAC ] bắt đầu quét %d máy (%s, retries=%d, workers=%d)"
        % (len(links), reason, retries, workers))

    hits = 0
    misses = 0
    aborted = 0
    results = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {
            pool.submit(_scan_one_device, s, d, scan_gen, retries, retry_delay): s
            for s, d in links
        }
        for fut in as_completed(futs):
            s = futs[fut]
            try:
                r = fut.result()
            except Exception as e:
                r = {"serial": s, "status": "error", "error": str(e)}
            results[s] = r
            st = r.get("status")
            if st == "hit":
                hits += 1
            elif st == "aborted":
                aborted += 1
            else:
                misses += 1

    with SAC_ENGINE.lock:
        SAC_ENGINE.last_results = results
    dt = time.perf_counter() - t0
    log("[SAC ] xong (%s) trong %.1fs: hit=%d miss=%d aborted=%d"
        % (reason, dt, hits, misses, aborted))


def skip(delay_s: float = 6, scan_gen: int = 0):
    time.sleep(delay_s)
    if scan_gen and scan_gen != get_scan_gen():
        return
    cmd = "input tap %d %d" % (677, 675)
    push_all(cmd)
    time.sleep(0.5)
    if scan_gen and scan_gen != get_scan_gen():
        return
    push_all(cmd)
    log("[SKIP] đã bấm skip xong (gen=%d)" % scan_gen)
    # time.sleep(0.5)
    # push_all(cmd)

    # Sau khi skip() chạy xong -> nhận diện rương theo SmartAutoClicker-Backup và tap
    if ARGS.no_sac:
        log("[SAC ] đang tắt (--no-sac)")
        return
    if SAC_ENGINE is None or not SAC_ENGINE.has_conditions():
        bdir = SAC_ENGINE.backup_dir if SAC_ENGINE else "-"
        log("[SAC ] không chạy: HAS_CV2=%s (python=%s, err=%s) | dir=%s (exists=%s) | mẫu=%d"
            % (HAS_CV2, sys.executable, CV2_ERR or "-", bdir,
               os.path.isdir(bdir) if SAC_ENGINE else False,
               len(SAC_ENGINE.conditions) if SAC_ENGINE else 0))
        return
    if ARGS.sac_delay > 0:
        time.sleep(ARGS.sac_delay)
    if scan_gen and scan_gen != get_scan_gen():
        return
    run_sac_scan(scan_gen=scan_gen, reason="after-skip")


def fire(j: Job, drift_ms: float):
    if j.action == "tap":
        if j.session and j.session != "manual" and SCHED.is_cancelled(j.session):
            log("[FIRE] bỏ qua TAP %s (đã bị cancel)" % j.session)
            return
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
        gen = bump_scan_gen()
        cmd = 'am start -a android.intent.action.VIEW -d "snssdk1233://live?room_id=%s"' % j.room
        t0 = time.perf_counter()
        c = push_staggered(cmd, batch_size=5, delay_s=0.4)
        dt = (time.perf_counter() - t0) * 1000.0
        log("[FIRE] OPEN room=%s pipe=%d fb=%d drop=%d trong %.0fms"
            % (j.room, c["pipe"], c["fallback"], c["drop"], dt))

        threading.Thread(
            target=skip,
            args=(6, gen),
            daemon=True,
        ).start()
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
            force = q.get("force") == "1"
            r = SCHED.arm(session, in_ms, room, action, lead_ms, force=force)
            if r.get("ignored"):
                log("[ARM ] bỏ qua %s (đã bị cancel trước đó)" % session)
            else:
                log("[ARM ] %s in=%.1fms room=%s%s"
                    % (session, r["in_ms"], room or "-", " (dedup)" if r["dedup"] else ""))
            r.update({"ok": True, "now_ms": now_ms()})
            return self._json(r)

        if p == "/cancel":
            sess = (q.get("session") or "").strip() or None
            n = SCHED.cancel(sess)
            log("[CANC] %d job (session=%s)" % (n, sess or "ALL"))
            return self._json({"ok": True, "cancelled": n, "session": sess})

        if p == "/status":
            return self._json({"ok": True, "now_ms": now_ms(), "jobs": SCHED.status()})

        if p in ("/tap", "/open"):
            room = (q.get("room") or "").strip()
            sess = (q.get("session") or "").strip()[:120]
            force = q.get("force") == "1"
            act = "tap" if p == "/tap" else "open"
            if act == "tap" and sess and not force and SCHED.is_cancelled(sess):
                log("[TAP ] bỏ qua %s (đã bị cancel)" % sess)
                return self._json({"ok": True, "ignored": True, "cancelled": True, "fired": None})
            j = Job("manual" if force else (sess or "manual"), time.monotonic(), now_ms(), room, act, 0)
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
    global ARGS, ADB, LOG_FH, SAC_ENGINE

    default_sac_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "SmartAutoClicker-Backup")

    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--adb-port", default="",
                    help="để trống = dùng 5037 chung với phần mềm khác (KHUYÊN DÙNG)")
    ap.add_argument("--adb", default="adb", help="đường dẫn adb")
    ap.add_argument("--x", type=int, default=550, help="toạ độ X cần tap")
    ap.add_argument("--y", type=int, default=2190, help="toạ độ Y cần tap")
    ap.add_argument("--log-file", default="", help="ghi log ra file để soi lúc rớt")
    ap.add_argument("--sac-dir", default=default_sac_dir,
                    help="thư mục SmartAutoClicker-Backup chứa JSON + PNG")
    ap.add_argument("--sac-score", type=float, default=None,
                    help="ghi đè ngưỡng khớp OpenCV (0.0-1.0), để trống = lấy theo JSON")
    ap.add_argument("--sac-delay", type=float, default=2,
                    help="chờ bao nhiêu giây sau khi skip() xong mới bắt đầu quét ảnh")
    ap.add_argument("--sac-retries", type=int, default=3,
                    help="số lần chụp/quét tối đa cho mỗi máy")
    ap.add_argument("--sac-interval", type=float, default=1.5,
                    help="giây nghỉ giữa các lần quét lại nếu chưa thấy rương")
    ap.add_argument("--sac-workers", type=int, default=4,
                    help="số luồng chụp/quét song song (mặc định 4 để nhẹ CPU & USB)")
    ap.add_argument("--sac-taps", type=int, default=3,
                    help="số lần bấm khi nhận diện trúng rương (mặc định 3)")
    ap.add_argument("--sac-tap-gap", type=float, default=0.5,
                    help="khoảng cách (giây) giữa các lần bấm rương (mặc định 0.5s)")
    ap.add_argument("--no-sac", action="store_true",
                    help="tắt tự động quét SmartAutoClicker sau skip()")
    ARGS = ap.parse_args()

    SAC_ENGINE = SmartAutoClickerEngine(ARGS.sac_dir, score_override=ARGS.sac_score)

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

    log("T4 Sniper Server v3.4 — http://%s:%d | tap=(%d,%d) | %d máy | SAC=%d mẫu"
        % (ARGS.host, ARGS.port, ARGS.x, ARGS.y, len(dev_list()),
           len(SAC_ENGINE.conditions) if SAC_ENGINE else 0))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("bye")
        sys.exit(0)


if __name__ == "__main__":
    main()
