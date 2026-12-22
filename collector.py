"""Standalone read-only Telegram group message collector (Telethon).

Chỉ đọc tin nhắn (strictly read-only):
- KHÔNG gửi tin nhắn, KHÔNG reaction, KHÔNG typing, KHÔNG đánh dấu đã đọc (read ack).
- Tắt luồng update thụ động (receive_updates=False) để giảm tối đa dấu vết và băng thông.
- Lấy tin nhắn trong khoảng `window_s` giây gần nhất (mặc định 30s), lặp lại mỗi `poll_interval_s` giây (mặc định 30s).
- Lưu dạng JSONL (mỗi dòng 1 JSON object) để dễ đọc, an toàn khi tắt đột ngột và dễ tích hợp xử lý sau này.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import re
import sys
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from urllib.parse import parse_qs, urlparse

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "tg_config.json"


def _now_str() -> str:
    return datetime.now().strftime("%H:%M:%S")


def log(tag: str, msg: str) -> None:
    print(f"{_now_str()}  [{tag:<4}] {msg}", flush=True)


@dataclass
class CollectorConfig:
    api_id: int
    api_hash: str
    chat_id: int | str
    poll_interval_s: float = 30.0
    window_s: float = 10.0
    filter_keyword: str = "Rương ít view, có thể treo"
    fetch_limit: int = 50
    output_file: str = "messages.jsonl"
    session_name: str = "tg_session"
    device_model: str = "Desktop"
    system_version: str = "Windows 10"
    app_version: str = "4.16.8"

    @classmethod
    def load(cls, path: Path) -> "CollectorConfig":
        if not path.exists():
            raise FileNotFoundError(f"Không tìm thấy file cấu hình: {path}")
        raw = json.loads(path.read_text(encoding="utf-8"))

        chat_id_raw = raw.get("chat_id", "")
        chat_id: int | str = chat_id_raw
        if isinstance(chat_id_raw, str):
            stripped = chat_id_raw.strip()
            if stripped and (stripped.isdigit() or (stripped.startswith("-") and stripped[1:].isdigit())):
                chat_id = int(stripped)
            else:
                chat_id = stripped

        return cls(
            api_id=int(raw.get("api_id") or 0),
            api_hash=str(raw.get("api_hash") or "").strip(),
            chat_id=chat_id,
            poll_interval_s=max(1.0, float(raw.get("poll_interval_s", 30))),
            window_s=max(1.0, float(raw.get("window_s", 10))),
            filter_keyword=str(raw.get("filter_keyword", "Rương ít view, có thể treo") or "").strip(),
            fetch_limit=max(1, min(200, int(raw.get("fetch_limit", 50)))),
            output_file=str(raw.get("output_file") or "messages.jsonl"),
            session_name=str(raw.get("session_name") or "tg_session"),
            device_model=str(raw.get("device_model") or "Desktop"),
            system_version=str(raw.get("system_version") or "Windows 10"),
            app_version=str(raw.get("app_version") or "4.16.8"),
        )

    def validate(self, require_chat_id: bool = True) -> list[str]:
        errors: list[str] = []
        if self.api_id <= 0:
            errors.append("Chưa điền 'api_id' (lấy tại https://my.telegram.org).")
        if not self.api_hash:
            errors.append("Chưa điền 'api_hash' (lấy tại https://my.telegram.org).")
        if require_chat_id and (self.chat_id == "" or self.chat_id == 0):
            errors.append(
                "Chưa điền 'chat_id' của nhóm. Bạn có thể chạy thêm cờ --list-chats sau khi điền api_id/api_hash để xem ID các nhóm."
            )
        return errors

    def resolve_path(self, rel_or_abs: str, base_dir: Path) -> Path:
        p = Path(rel_or_abs)
        return p if p.is_absolute() else (base_dir / p)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def extract_urls_and_buttons(msg: Any) -> tuple[list[str], list[dict[str, str]]]:
    """Trích xuất URL từ text entities và inline keyboard buttons (nếu có)."""
    urls: list[str] = []
    seen_urls: set[str] = set()
    buttons: list[dict[str, str]] = []

    def _add_url(u: Optional[str]) -> None:
        if u and u not in seen_urls:
            seen_urls.add(u)
            urls.append(u)

    text = getattr(msg, "raw_text", None) or getattr(msg, "message", None) or ""
    entities = getattr(msg, "entities", None) or []
    for ent in entities:
        ent_url = getattr(ent, "url", None)
        if ent_url:
            _add_url(str(ent_url))
            continue
        cls_name = type(ent).__name__
        if cls_name == "MessageEntityUrl":
            offset = getattr(ent, "offset", None)
            length = getattr(ent, "length", None)
            if isinstance(offset, int) and isinstance(length, int) and offset >= 0 and length > 0:
                _add_url(text[offset : offset + length])

        # Cũng trích link ngắn i.junb.io.vn bằng regex (tránh lệch offset UTF-16 do emoji)
        for m in _JUNB_SHORT_RE.finditer(text):
            _add_url("https://i.junb.io.vn/l/?sb=5#" + m.group(1))

    reply_markup = getattr(msg, "reply_markup", None)
    rows = getattr(reply_markup, "rows", None) or []
    for row in rows:
        for btn in getattr(row, "buttons", None) or []:
            btn_text = str(getattr(btn, "text", "") or "")
            btn_url = getattr(btn, "url", None)
            if btn_url:
                btn_url_str = str(btn_url)
                buttons.append({"text": btn_text, "url": btn_url_str})
                _add_url(btn_url_str)

    return urls, buttons


def extract_message_record(msg: Any, chat_id: int | str, collected_ts: float) -> dict[str, Any]:
    """Chuyển 1 Telethon Message sang dict gọn, sạch để lưu JSONL."""
    dt_utc = _ensure_utc(msg.date)
    dt_local = dt_utc.astimezone()
    text = getattr(msg, "raw_text", None)
    if text is None:
        text = getattr(msg, "message", None) or ""

    urls, buttons = extract_urls_and_buttons(msg)

    reply_to = getattr(msg, "reply_to", None)
    reply_to_msg_id = getattr(reply_to, "reply_to_msg_id", None) if reply_to is not None else None

    return {
        "id": int(msg.id),
        "chat_id": chat_id,
        "date_utc": dt_utc.isoformat(),
        "date_local": dt_local.strftime("%Y-%m-%d %H:%M:%S"),
        "date_ts": int(dt_utc.timestamp()),
        "collected_ts": round(collected_ts, 3),
        "sender_id": getattr(msg, "sender_id", None),
        "reply_to_msg_id": reply_to_msg_id,
        "text": text,
        "urls": urls,
        "buttons": buttons,
    }


_JUNB_SHORT_RE = re.compile(
    r"(?:https?:?//|ttps?://)?i\.junb\.io\.vn/l/\?[^#\s]*#([A-Za-z0-9_-]{8,})"
)
_TIME_LINE_RE = re.compile(r"TIME\s*:\s*(\d{2}):(\d{2})s", re.IGNORECASE)


def extract_junb_token(text: str, urls: Optional[Iterable[str]] = None) -> Optional[str]:
    """Trích xuất token `t` (phần sau dấu #) từ link i.junb.io.vn/l/?...#<t>."""
    if text:
        m = _JUNB_SHORT_RE.search(text)
        if m:
            return m.group(1)
    for u in urls or ():
        m = _JUNB_SHORT_RE.search(str(u))
        if m:
            return m.group(1)
    # Fallback: lấy apd_token từ link box-countdown/index4.html?r=<base64>
    payload = extract_countdown_payload(urls or ())
    if payload and payload.get("apd_token"):
        return str(payload["apd_token"]).strip()
    return None


def extract_countdown_payload(urls: Iterable[str]) -> Optional[dict[str, Any]]:
    """Giải mã tham số ?r=<base64_json> từ link box-countdown/index4.html (nếu có)."""
    for u in urls:
        us = str(u or "")
        if "box-countdown" not in us or "r=" not in us:
            continue
        try:
            q = parse_qs(urlparse(us).query)
            r_vals = q.get("r")
            if not r_vals:
                continue
            b64 = r_vals[0].strip()
            pad = "=" * ((4 - len(b64) % 4) % 4)
            decoded = base64.b64decode(b64 + pad).decode("utf-8")
            obj = json.loads(decoded)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    return None


def extract_box_info(record: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Trích xuất thông tin kèo (token, end_time_ms, coins, can_open, ...) từ 1 bản ghi tin nhắn."""
    text = str(record.get("text") or "")
    urls = record.get("urls") or []
    token = extract_junb_token(text, urls)
    if not token:
        return None

    payload = extract_countdown_payload(urls) or {}
    end_time_ms: Optional[int] = None
    if payload.get("end_time"):
        try:
            end_time_ms = int(payload["end_time"])
        except (TypeError, ValueError):
            end_time_ms = None

    if end_time_ms is None:
        m = _TIME_LINE_RE.search(text)
        date_ts = record.get("date_ts")
        if m and date_ts:
            mins = int(m.group(1))
            secs = int(m.group(2))
            end_time_ms = int((float(date_ts) + mins * 60 + secs) * 1000)

    first_line = text.splitlines()[0].strip() if text else ""
    return {
        "msg_id": int(record.get("id") or 0),
        "token": token,
        "end_time_ms": end_time_ms,
        "coins": payload.get("coins"),
        "can_open": payload.get("can_open"),
        "is_less_view": payload.get("is_less_view"),
        "win_token": str(payload.get("win_token") or "").strip(),
        "customer_id": str(payload.get("customer_id") or "").strip(),
        "header": first_line,
        "date_local": record.get("date_local", ""),
        "date_ts": record.get("date_ts", 0),
    }


def matches_filter(text: str, keyword: str) -> bool:
    """Kiểm tra tin nhắn có chứa từ khóa lọc hay không (không phân biệt hoa/thường)."""
    kw = (keyword or "").strip()
    if not kw:
        return True
    return kw.lower() in (text or "").lower()


def filter_recent_messages(
    messages: Iterable[Any],
    now_utc: datetime,
    window_s: float,
    filter_keyword: str = "",
) -> list[Any]:
    """Giữ các tin nhắn có thời gian >= (now_utc - window_s) và khớp từ khóa lọc, sắp xếp cũ -> mới."""
    cutoff = _ensure_utc(now_utc) - timedelta(seconds=window_s)
    recent = []
    for m in messages:
        dt = getattr(m, "date", None)
        if dt is None or _ensure_utc(dt) < cutoff:
            continue
        text = getattr(m, "raw_text", None)
        if text is None:
            text = getattr(m, "message", None) or ""
        if filter_keyword and not matches_filter(text, filter_keyword):
            continue
        recent.append(m)
    recent.sort(key=lambda m: (m.date, m.id))
    return recent


class JsonlMessageStore:
    """Lưu tin nhắn dạng JSONL (append-only) kèm khử trùng lặp theo message.id."""

    def __init__(self, path: Path, max_seen: int = 5000) -> None:
        self.path = path
        self._max_seen = max_seen
        self._seen_set: set[int] = set()
        self._seen_order: deque[int] = deque()
        self._load_recent_ids()

    def _remember(self, msg_id: int) -> None:
        if msg_id in self._seen_set:
            return
        self._seen_set.add(msg_id)
        self._seen_order.append(msg_id)
        while len(self._seen_order) > self._max_seen:
            old = self._seen_order.popleft()
            self._seen_set.discard(old)

    def _load_recent_ids(self) -> None:
        if not self.path.exists():
            return
        try:
            with self.path.open("r", encoding="utf-8") as f:
                tail = deque(f, maxlen=self._max_seen)
            for line in tail:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                    if "id" in rec:
                        self._remember(int(rec["id"]))
                except (ValueError, TypeError):
                    continue
        except OSError as exc:
            log("WARN", f"Không đọc được file cũ {self.path.name}: {exc}")

    def is_seen(self, msg_id: int) -> bool:
        return msg_id in self._seen_set

    def append_many(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Chỉ ghi các bản ghi chưa từng lưu, trả về danh sách bản ghi mới đã ghi."""
        new_records = [r for r in records if not self.is_seen(int(r["id"]))]
        if not new_records:
            return []
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            for rec in new_records:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                self._remember(int(rec["id"]))
        return new_records


class TelegramMessageCollector:
    """Bộ gom tin nhắn Telegram chỉ đọc (dễ gắn callback để ghép vào server sau này)."""

    def __init__(
        self,
        config: CollectorConfig,
        base_dir: Path = BASE_DIR,
        on_messages: Optional[Callable[[list[dict[str, Any]]], None]] = None,
    ) -> None:
        self.config = config
        self.base_dir = base_dir
        self.on_messages = on_messages
        self.store = JsonlMessageStore(config.resolve_path(config.output_file, base_dir))
        self.session_path = config.resolve_path(config.session_name, base_dir)
        self._client: Any = None
        self._entity: Any = None

    def _build_client(self) -> Any:
        try:
            from telethon import TelegramClient
        except ImportError as exc:
            raise RuntimeError(
                "Chưa cài đặt thư viện 'telethon'. Hãy chạy: pip install -r tg_collector/requirements.txt"
            ) from exc

        # receive_updates=False: chỉ lấy dữ liệu khi poll, không giữ luồng update,
        # không gửi read-ack, không đánh dấu online/typing.
        return TelegramClient(
            str(self.session_path),
            self.config.api_id,
            self.config.api_hash,
            receive_updates=False,
            device_model=self.config.device_model,
            system_version=self.config.system_version,
            app_version=self.config.app_version,
        )

    async def connect(self) -> None:
        self._client = self._build_client()
        await self._client.start()
        me = await self._client.get_me()
        username = getattr(me, "username", None) or getattr(me, "first_name", "unknown")
        log("AUTH", f"Đã đăng nhập Telegram (chế độ chỉ đọc): {username}")

    async def disconnect(self) -> None:
        if self._client is not None:
            await self._client.disconnect()
            self._client = None

    async def list_chats(self) -> None:
        """Liệt kê nhóm/kênh đã tham gia để người dùng lấy chat_id."""
        log("LIST", "Đang tải danh sách nhóm / kênh...")
        dialogs = await self._client.get_dialogs(limit=100)
        print("\n--- DANH SÁCH NHÓM / KÊNH ---")
        for d in dialogs:
            if d.is_group or d.is_channel:
                kind = "CHANNEL" if d.is_channel and not d.is_group else "GROUP"
                print(f"  [{kind:<7}] chat_id={d.id:<16} | {d.name}")
        print("-----------------------------\n")

    async def resolve_target(self) -> None:
        target = self.config.chat_id
        try:
            self._entity = await self._client.get_entity(target)
        except ValueError:
            # Nếu chưa có trong cache entity, nạp nhẹ dialogs 1 lần rồi tìm lại
            await self._client.get_dialogs(limit=100)
            self._entity = await self._client.get_entity(target)

        title = getattr(self._entity, "title", None) or getattr(self._entity, "username", str(target))
        log("CHAT", f"Đang theo dõi (chỉ đọc): {title} (chat_id={self.config.chat_id})")

    async def fetch_once(self) -> list[dict[str, Any]]:
        """Lấy toàn bộ tin nhắn trong `window_s` giây gần nhất và lưu vào JSONL."""
        now_utc = datetime.now(timezone.utc)
        collected_ts = time.time()

        # Chỉ dùng get_messages (read-only GetHistoryRequest), tuyệt đối không send_read_acknowledge
        messages = await self._client.get_messages(self._entity, limit=self.config.fetch_limit)
        recent = filter_recent_messages(
            messages,
            now_utc=now_utc,
            window_s=self.config.window_s,
            filter_keyword=self.config.filter_keyword,
        )
        records = [extract_message_record(m, self.config.chat_id, collected_ts) for m in recent]
        saved = self.store.append_many(records)

        if saved:
            log("POLL", f"Lưu mới {len(saved)} tin nhắn (trong {int(self.config.window_s)}s gần nhất) -> {self.store.path.name}")
            for rec in saved:
                preview = rec["text"].replace("\n", " ").strip()
                if len(preview) > 90:
                    preview = preview[:87] + "..."
                url_note = f" | urls={len(rec['urls'])}" if rec["urls"] else ""
                log("MSG ", f"#{rec['id']} [{rec['date_local']}] {preview}{url_note}")
            if self.on_messages is not None:
                self.on_messages(saved)
        else:
            log("POLL", f"Không có tin nhắn mới trong {int(self.config.window_s)}s gần nhất.")

        return saved

    async def run_forever(self) -> None:
        from telethon.errors import FloodWaitError

        await self.resolve_target()
        log(
            "RUN ",
            f"Bắt đầu gom tin nhắn: mỗi {self.config.poll_interval_s:.0f}s lấy 1 lần, "
            f"cửa sổ {self.config.window_s:.0f}s gần nhất. Nhấn Ctrl+C để dừng.",
        )

        loop = asyncio.get_running_loop()
        while True:
            cycle_start = loop.time()
            try:
                await self.fetch_once()
            except FloodWaitError as exc:
                wait_s = int(getattr(exc, "seconds", 30)) + 2
                log("WAIT", f"Telegram yêu cầu chờ FloodWait {wait_s}s...")
                await asyncio.sleep(wait_s)
                continue
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log("ERR ", f"Lỗi khi lấy tin nhắn: {exc}")

            elapsed = loop.time() - cycle_start
            sleep_s = max(0.0, self.config.poll_interval_s - elapsed)
            await asyncio.sleep(sleep_s)


async def _async_main(args: argparse.Namespace) -> int:
    config_path = Path(args.config).resolve()
    config = CollectorConfig.load(config_path)
    errors = config.validate(require_chat_id=not args.list_chats)
    if errors:
        log("CONF", f"Cấu hình chưa đầy đủ tại {config_path}:")
        for err in errors:
            print(f"  - {err}")
        return 1

    collector = TelegramMessageCollector(config=config, base_dir=config_path.parent)
    await collector.connect()
    try:
        if args.list_chats:
            await collector.list_chats()
            return 0
        if args.once:
            await collector.resolve_target()
            await collector.fetch_once()
            return 0
        await collector.run_forever()
        return 0
    finally:
        await collector.disconnect()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Telegram read-only group message collector")
    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
        help="Đường dẫn tới file tg_config.json",
    )
    parser.add_argument(
        "--list-chats",
        action="store_true",
        help="Liệt kê danh sách nhóm/kênh cùng chat_id rồi thoát",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Chỉ lấy 1 lượt tin nhắn trong 30s gần nhất rồi thoát",
    )
    args = parser.parse_args(argv)

    try:
        return asyncio.run(_async_main(args))
    except KeyboardInterrupt:
        log("STOP", "Đã dừng collector.")
        return 0
    except Exception as exc:
        log("ERR ", str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
