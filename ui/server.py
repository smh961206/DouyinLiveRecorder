"""Loopback-only dashboard server. API responses deliberately omit credentials and URLs."""

from __future__ import annotations

import configparser
import datetime as dt
import hashlib
import json
import os
import mimetypes
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import threading
import uuid
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

try:
    from .catalog import sessions, list_sessions, recent_events
except ImportError:  # Direct launch: python ui/server.py
    from catalog import sessions, list_sessions, recent_events

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "config.ini"
ROOMS_FILE = ROOT / "config" / "URL_config.ini"
DOWNLOADS = ROOT / "downloads"
RUNTIME_FILE = ROOT / "data" / "dashboard_runtime.json"
WECHAT_DB = ROOT / "data" / "wechat" / "state.sqlite3"
EVENT_FILE = ROOT / "data" / "dashboard_events.jsonl"
SETTINGS_STATE = ROOT / "data" / "dashboard_settings_state.json"
CONFIG_HISTORY = ROOT / "data" / "dashboard_config_history.jsonl"
ROOM_CHANGE_FILE = ROOT / "data" / "dashboard_room_change.json"
QUEUE_OBSERVATION_FILE = ROOT / "data" / "dashboard_queue_observation.json"
UI_DIR = Path(__file__).resolve().parent
PORT = 8765
FILE_LOCK = threading.RLock()
RETRY_LOCK = threading.Lock()
RETRY_RUNNING: set[str] = set()
CATALOG_LOCK = threading.Lock()
CATALOG_CACHE: tuple[float, list[dict]] = (0, [])

PLATFORMS = (
    ("douyin", "抖音"), ("tiktok", "TikTok"), ("kuaishou", "快手"),
    ("huya", "虎牙"), ("douyu", "斗鱼"), ("bilibili", "哔哩哔哩"),
    ("xiaohongshu", "小红书"), ("twitch", "Twitch"), ("youtube", "YouTube"),
    ("sooplive", "SOOP"), ("pandalive", "PandaTV"), ("winktv", "WinkTV"),
)
SETTING_KEYS = {
    "video_format": ("录制设置", "视频保存格式ts|mkv|flv|mp4|mp3音频|m4a音频"),
    "quality": ("录制设置", "原画|超清|高清|标清|流畅"),
    "poll_interval": ("录制设置", "循环时间(秒)"),
    "transcription_enabled": ("直播转写总结", "实时转写与总结(是/否)"),
    "speech_music_separation": ("直播转写总结", "是否启用语音/歌曲分离模型(是/否)"),
    "transcription_model": ("直播转写总结", "语音识别模型"),
    "conversion_enabled": ("录制设置", "录制完成后自动转为mp4格式"),
    "segment_enabled": ("录制设置", "分段录制是否开启"),
    "segment_seconds": ("录制设置", "视频分段时间(秒)"),
    "disk_threshold": ("录制设置", "录制空间剩余阈值(gb)"),
    "concurrency": ("录制设置", "同一时间访问网络的线程数"),
    "asr_language": ("直播转写总结", "语音识别语言(zh留空自动)"),
    "refine_model": ("直播转写总结", "分段复核模型"),
    "wechat_enabled": ("微信推送", "启用微信推送"),
    "start_push": ("推送配置", "开播推送开启(是/否)"),
    "end_push": ("推送配置", "关播推送开启(是/否)"),
    "notify_only": ("推送配置", "只推送通知不录制(是/否)"),
    "live_push_channels": ("推送配置", "直播状态推送渠道"),
}
SAFE_CONFIG_KEYS = {
    "video_format": ["ts", "mkv", "flv", "mp4", "mp3音频", "m4a音频"],
    "quality": ["原画", "蓝光", "超清", "高清", "标清", "流畅"],
    "transcription_enabled": ["是", "否"],
    "speech_music_separation": ["是", "否"],
    "transcription_model": ["auto", "tiny", "base", "small", "medium", "large-v1", "large-v2", "large-v3", "large-v3-turbo"],
    "conversion_enabled": ["是", "否"],
    "segment_enabled": ["是", "否"],
    "asr_language": ["", "zh", "en", "ja", "ko"],
    "refine_model": ["auto", "", "tiny", "base", "small", "medium", "large-v1", "large-v2", "large-v3", "large-v3-turbo"],
    "wechat_enabled": ["是", "否"],
    "start_push": ["是", "否"],
    "end_push": ["是", "否"],
    "notify_only": ["是", "否"],
}


def _lines() -> list[str]:
    if not ROOMS_FILE.exists():
        return []
    return ROOMS_FILE.read_text(encoding="utf-8-sig", errors="replace").splitlines()


def _parse_room(line: str, index: int) -> dict[str, object] | None:
    stripped = line.strip()
    enabled = not stripped.startswith("#")
    candidate = stripped if enabled else stripped[1:].strip()
    match = re.search(r"https?://[^\s,，]+", candidate)
    if not match:
        return None
    url = match.group(0).rstrip("，,;；")
    host = (urlparse(url).hostname or "").lower()
    if host == "space.bilibili.com" and re.search(r"/\d+", urlparse(url).path):
        return None
    if host in ("www.douyin.com", "douyin.com") and re.fullmatch(r"/user/[A-Za-z0-9_-]+/?", urlparse(url).path):
        return None
    platform = next((label for needle, label in PLATFORMS if needle in host), "其他平台")
    suffix = candidate[match.end():].strip(" ,，")
    prefix = candidate[:match.start()].strip(" ,，")
    quality = prefix if prefix in {"原画", "蓝光", "超清", "高清", "标清", "流畅"} else "默认"
    if quality != "默认":
        prefix = ""
    name = re.sub(r"^(?:主播|名称|备注)\s*[:：]\s*", "", suffix or prefix).strip() or f"{platform}直播间"
    return {
        "id": hashlib.sha256(url.encode()).hexdigest()[:12],
        "line": index,
        "name": name[:80],
        "platform": platform,
        "quality": quality,
        "enabled": enabled,
        "url": url,
    }


def _rooms() -> list[dict[str, object]]:
    return [room for i, line in enumerate(_lines()) if (room := _parse_room(line, i))]


def _parse_creator(line: str, index: int) -> dict[str, object] | None:
    enabled = not line.strip().startswith("#")
    raw = line.lstrip("#").strip()
    url = re.split(r"[,，]", raw, maxsplit=1)[0].strip()
    parsed = urlparse(url)
    douyin = re.fullmatch(r"/user/([A-Za-z0-9_-]+)/?", parsed.path)
    bilibili = re.fullmatch(r"/(\d+)/?", parsed.path)
    if parsed.hostname in ("www.douyin.com", "douyin.com") and douyin:
        platform, mid = "抖音", douyin.group(1)
    elif parsed.hostname == "space.bilibili.com" and bilibili:
        platform, mid = "B站", bilibili.group(1)
    else:
        return None
    alias = re.search(r"[,，]\s*([^,，]+)", raw)
    name = re.sub(r"^(?:UP主|主播|名称|备注)\s*[:：]\s*", "", alias.group(1)).strip() if alias else mid
    return {"id": hashlib.sha256(f'{platform}:{mid}'.encode()).hexdigest()[:12], "mid": mid, "platform": platform,
            "name": name[:80], "enabled": enabled, "line": index}


def _creators() -> list[dict[str, object]]:
    return [creator for i, line in enumerate(_lines()) if (creator := _parse_creator(line, i))]


def _save_room_lines(lines: list[str]) -> None:
    temp = ROOMS_FILE.with_suffix(".ini.tmp")
    temp.write_text("\ufeff" + "\n".join(lines) + "\n", encoding="utf-8")
    if ROOMS_FILE.exists():
        temp.chmod(stat.S_IMODE(ROOMS_FILE.stat().st_mode))
    os.replace(temp, ROOMS_FILE)
    try:
        ROOM_CHANGE_FILE.parent.mkdir(parents=True, exist_ok=True)
        ROOM_CHANGE_FILE.write_text(json.dumps({"changed_at": dt.datetime.now().timestamp()}), encoding="utf-8")
    except OSError:
        pass


def _creator_change(creator_id: str, *, enabled: bool | None = None, name: str | None = None) -> None:
    if name is not None and (len(name.strip()) > 80 or any(c in name for c in "\r\n,，")):
        raise ValueError("UP 主名称不能含逗号或换行，且不得超过 80 字")
    with FILE_LOCK:
        lines = _lines()
        for i, line in enumerate(lines):
            item = _parse_creator(line, i)
            if item and item["id"] == creator_id:
                active = bool(item["enabled"]) if enabled is None else enabled
                alias = str(item["name"]) if name is None else name.strip()
                base = ("https://www.douyin.com/user/" if item['platform'] == "抖音"
                        else "https://space.bilibili.com/")
                if item['platform'] == "抖音" and not alias:
                    alias = str(item['mid'])
                lines[i] = ("" if active else "#") + base + str(item['mid']) + (f",UP主: {alias}" if alias else "")
                _save_room_lines(lines)
                return
    raise KeyError("UP 主监听项已不存在")


def _add_creator(value: str, name: str) -> None:
    value = value.strip()
    match = (re.fullmatch(r"\d+", value) or
             re.fullmatch(r"https?://space\.bilibili\.com/(\d+)/?", value) or
             re.fullmatch(r"https?://(?:www\.)?douyin\.com/user/([A-Za-z0-9_-]+)/?", value))
    if not match:
        raise ValueError("请输入 B 站空间地址、数字 UID 或抖音用户主页地址")
    platform = "抖音" if "douyin.com/user/" in value else "B站"
    mid = match.group(1) if "http" in value else value
    if not 1 <= len(mid) <= (128 if platform == "抖音" else 20) or len(name.strip()) > 80 or any(c in name for c in "\r\n,，"):
        raise ValueError("UID 或显示名称无效")
    with FILE_LOCK:
        if any(item["mid"] == mid and item["platform"] == platform for item in _creators()):
            raise ValueError("此 UP 主已在监听配置中")
        lines = _lines()
        base = "https://www.douyin.com/user/" if platform == "抖音" else "https://space.bilibili.com/"
        alias = name.strip() or mid if platform == "抖音" else name.strip()
        lines.append(f"{base}{mid}" + (f",UP主: {alias}" if alias else ""))
        _save_room_lines(lines)


def _runtime() -> dict[str, object]:
    try:
        return json.loads(RUNTIME_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _recorded_events() -> list[dict]:
    if not EVENT_FILE.is_file():
        return []
    try:
        lines = EVENT_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-1000:]
    except OSError:
        return []
    events = []
    seen = set()
    for line in lines:
        try:
            item = json.loads(line)
            if (isinstance(item, dict) and item.get("stage") in {"录制", "下载", "转写", "总结", "推送"}
                    and item.get("status") in {"开始", "完成", "失败", "已入队", "待核对"}
                    and isinstance(item.get("folder"), str) and isinstance(item.get("at"), str)):
                item["folder"] = str(Path(item["folder"]).resolve())
                identity = item.get("id") or (item["folder"], item["at"], item["stage"], item["status"], item.get("message"))
                if identity in seen:
                    continue
                seen.add(identity)
                events.append(item)
        except json.JSONDecodeError:
            continue
    return events


def _wechat_counts() -> dict[str, int] | None:
    if not WECHAT_DB.is_file():
        return None
    try:
        uri = f"file:{WECHAT_DB.as_posix()}?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=0.5) as db:
            rows = db.execute("SELECT status, count(*) FROM outbox GROUP BY status").fetchall()
        counts = {str(status): int(count) for status, count in rows}
        return {
            "微信待发送": sum(counts.get(status, 0) for status in ("pending", "preparing", "sending")),
            "微信待核对": sum(counts.get(status, 0) for status in ("uncertain", "failed", "waiting_login")),
        }
    except (sqlite3.Error, OSError):
        return None


def _wechat_task_states(task_ids: set[str]) -> dict[str, dict]:
    if not task_ids or not WECHAT_DB.is_file():
        return {}
    try:
        with sqlite3.connect(f"file:{WECHAT_DB.as_posix()}?mode=ro", uri=True, timeout=0.5) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(outbox)")}
            stamp = "updated" if "updated" in columns else "created"
            results = {}
            for task_id in task_ids:
                row = db.execute(f"SELECT status, {stamp} FROM outbox WHERE id=?", (task_id,)).fetchone()
                if row:
                    status = {"done": "接口确认", "uncertain": "结果不明", "failed": "失败",
                              "pending": "待发送", "preparing": "准备中", "sending": "发送中",
                              "waiting_login": "等待登录", "waiting_context": "等待会话"}.get(row[0], "待核对")
                    results[task_id] = {"status": status,
                                        "updated_at": dt.datetime.fromtimestamp(row[1]).astimezone().isoformat(timespec="seconds") if stamp == "updated" and row[1] else None}
            return results
    except (sqlite3.Error, OSError, ValueError):
        return {}


def _queue_observed_age(pending: int, process_started: str = "") -> int | None:
    """Time since an observed queue-size decrease; this is not per-task wait time."""
    now = dt.datetime.now().timestamp()
    with FILE_LOCK:
        try:
            previous = json.loads(QUEUE_OBSERVATION_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = {}
        prior_count = previous.get("count")
        since = previous.get("since")
        if (not isinstance(prior_count, int) or not isinstance(since, (int, float))
                or now < since or prior_count > pending or pending == 0
                or previous.get("process_started") != process_started):
            since = now
        if (previous.get("count") != pending or previous.get("since") != since
                or previous.get("process_started") != process_started):
            try:
                QUEUE_OBSERVATION_FILE.parent.mkdir(parents=True, exist_ok=True)
                temp = QUEUE_OBSERVATION_FILE.with_suffix(".tmp")
                temp.write_text(json.dumps({"count": pending, "since": since,
                                            "process_started": process_started}), encoding="utf-8")
                os.replace(temp, QUEUE_OBSERVATION_FILE)
            except OSError:
                return None
        return max(0, int(now - since)) if pending else 0


def _settings() -> dict[str, str]:
    parser = configparser.RawConfigParser()
    parser.read(CONFIG, encoding="utf-8-sig")
    values: dict[str, str] = {}
    for key, (section, option) in SETTING_KEYS.items():
        fallback = "是" if key == "speech_music_separation" else ""
        values[key] = parser.get(section, option, fallback=fallback)
    return values


def _config_history() -> list[dict]:
    try:
        lines = CONFIG_HISTORY.read_text(encoding="utf-8").splitlines()[-100:]
    except OSError:
        return []
    result = []
    for line in reversed(lines):
        try:
            entry = json.loads(line)
            if isinstance(entry, dict) and isinstance(entry.get("changes"), dict):
                result.append(entry)
        except json.JSONDecodeError:
            continue
    return result


def _update_config_batch(values: dict[str, str], *, action: str = "保存") -> None:
    if not values or any(key not in SETTING_KEYS for key in values):
        raise ValueError("设置项无效")
    normalized = dict(values)
    for key, value in normalized.items():
        value = str(value).strip()
        if action == "撤销" and value == "":
            normalized[key] = ""
            continue
        if key in SAFE_CONFIG_KEYS and value not in SAFE_CONFIG_KEYS[key]:
            raise ValueError(f"{key} 的值不在允许范围内")
        if key in {"poll_interval", "segment_seconds", "concurrency"}:
            try:
                number = int(value)
            except ValueError as exc:
                raise ValueError(f"{key} 需为整数") from exc
            lower, upper = {"poll_interval": (3, 3600), "segment_seconds": (10, 86400),
                            "concurrency": (1, 100)}[key]
            if not lower <= number <= upper:
                raise ValueError(f"{key} 范围为 {lower}–{upper}")
            value = str(number)
        if key == "disk_threshold":
            try:
                number = float(value)
            except ValueError as exc:
                raise ValueError("磁盘阈值需为数字") from exc
            if not 0 <= number <= 10000 or not number < float("inf"):
                raise ValueError("磁盘阈值范围为 0–10000 GB")
            value = str(number)
        if key == "live_push_channels":
            channels = [item.strip().upper() for item in re.split(r"[,，]", value) if item.strip()]
            allowed = {"微信", "钉钉", "邮箱", "TG", "BARK", "NTFY", "PUSHPLUS"}
            if any(item not in allowed for item in channels):
                raise ValueError("推送渠道仅支持微信、钉钉、邮箱、TG、BARK、NTFY、PUSHPLUS")
            value = ",".join(dict.fromkeys(channels))
        if len(value) > 80 or any(char in value for char in "\r\n"):
            raise ValueError("设置值过长或包含换行")
        normalized[key] = value
    if not CONFIG.exists():
        raise FileNotFoundError("找不到 config/config.ini")
    with FILE_LOCK:
        before = _settings()
        lines = CONFIG.read_text(encoding="utf-8-sig").splitlines()
        current_section = ""
        updated: set[str] = set()
        option_to_key = {option.lower(): key for key, (_, option) in SETTING_KEYS.items()}
        for i, line in enumerate(lines):
            section_match = re.match(r"\s*\[([^]]+)\]\s*$", line)
            if section_match:
                current_section = section_match.group(1)
                continue
            option_match = re.match(r"\s*([^=]+?)\s*=", line)
            if not option_match:
                continue
            key = option_to_key.get(option_match.group(1).strip().lower())
            if key in normalized and SETTING_KEYS[key][0] == current_section:
                lines[i] = f"{SETTING_KEYS[key][1]} = {normalized[key]}"
                updated.add(key)
        missing = set(normalized) - updated
        if missing:
            raise KeyError("配置项不存在：" + ", ".join(sorted(missing)))
        temp = CONFIG.with_suffix(".ini.tmp")
        temp.write_text("\ufeff" + "\n".join(lines) + "\n", encoding="utf-8")
        temp.chmod(stat.S_IMODE(CONFIG.stat().st_mode))
        os.replace(temp, CONFIG)
        changes = {key: {"before": before.get(key, ""), "after": value}
                   for key, value in normalized.items() if before.get(key, "") != value}
        if changes:
            entry = {"id": uuid.uuid4().hex[:16], "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                     "action": action, "changes": changes}
            try:
                CONFIG_HISTORY.parent.mkdir(parents=True, exist_ok=True)
                with CONFIG_HISTORY.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except OSError:
                pass
        try:
            SETTINGS_STATE.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS_STATE.write_text(json.dumps({"saved_at": dt.datetime.now().timestamp()}), encoding="utf-8")
        except OSError:
            pass  # The config was saved; the optional banner must not report a failed save.


def _restart_required(runtime: dict) -> bool:
    try:
        saved = json.loads(SETTINGS_STATE.read_text(encoding="utf-8"))["saved_at"]
        started = dt.datetime.fromisoformat(str(runtime.get("started_at", ""))).timestamp()
        fresh = isinstance(runtime.get("updated_at"), (int, float)) and dt.datetime.now().timestamp() - runtime["updated_at"] < 20
        return not fresh or float(saved) > started
    except (ValueError, KeyError, TypeError):
        return SETTINGS_STATE.is_file()
    except (OSError, json.JSONDecodeError):
        return False


def _room_config_status(runtime: dict, fresh: bool) -> str:
    if not fresh:
        return "主程序未连接，配置已写入本机"
    try:
        changed = float(json.loads(ROOM_CHANGE_FILE.read_text(encoding="utf-8"))["changed_at"])
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return "主程序已连接"
    loaded = runtime.get("room_config_loaded_at")
    return "主程序已读取新配置" if isinstance(loaded, (int, float)) and loaded >= changed else "已写入，等待主程序轮询"


def _undo_last_config(entry_id: str) -> None:
    with FILE_LOCK:
        history = _config_history()
        if not history or history[0].get("id") != entry_id or history[0].get("action") != "保存":
            raise ValueError("仅可撤销最近一次设置保存")
        changes = history[0]["changes"]
        current = _settings()
        if any(key not in SETTING_KEYS or current.get(key) != item.get("after") for key, item in changes.items()):
            raise ValueError("配置已在其他位置修改，不能自动撤销")
        _update_config_batch({key: str(item["before"]) for key, item in changes.items()}, action="撤销")


def _update_room(room_id: str, enabled: bool) -> None:
    with FILE_LOCK:
        lines = _lines()
        for index, line in enumerate(lines):
            room = _parse_room(line, index)
            if room and room["id"] == room_id:
                current = line.strip()
                raw = current.lstrip("#").strip()
                lines[index] = raw if enabled else f"#{raw}"
                _save_room_lines(lines)
                return
    raise KeyError("直播间已不存在，请刷新后重试")


def _add_room(url: str, name: str = "") -> None:
    url = url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or any(c in url for c in "\r\n"):
        raise ValueError("请填写有效的 http 或 https 直播间链接")
    if parsed.hostname in ("www.douyin.com", "douyin.com") and re.fullmatch(r"/user/[A-Za-z0-9_-]+/?", parsed.path):
        raise ValueError("这是抖音主页，请在 UP 主动态监听中添加；直播间请填写 live.douyin.com 地址")
    if len(url) > 2048 or len(name) > 80 or any(c in name for c in "\r\n,，"):
        raise ValueError("链接过长，或名称包含逗号、换行及超过 80 字")
    with FILE_LOCK:
        lines = _lines()
        known = {str(room["url"]).rstrip("/") for room in _rooms()}
        if url.rstrip("/") in known:
            raise ValueError("这个直播间已在配置中")
        line = f"{url},{name.strip()}" if name.strip() else url
        lines.append(line)
        _save_room_lines(lines)


def _edit_room(room_id: str, name: str, quality: str) -> None:
    if quality not in {"默认", "原画", "蓝光", "超清", "高清", "标清", "流畅"}:
        raise ValueError("画质无效")
    name = name.strip()
    if len(name) > 80 or any(c in name for c in "\r\n,，"):
        raise ValueError("名称不能包含逗号或换行，且不得超过 80 字")
    with FILE_LOCK:
        lines = _lines()
        for index, line in enumerate(lines):
            room = _parse_room(line, index)
            if room and room["id"] == room_id:
                parts = [str(room["url"])]
                if quality != "默认":
                    parts.insert(0, quality)
                if name:
                    parts.append(f"主播: {name}")
                lines[index] = ("" if room["enabled"] else "#") + ",".join(parts)
                _save_room_lines(lines)
                return
    raise KeyError("直播间已不存在，请刷新后重试")


def _output_roots() -> list[tuple[str, Path]]:
    """Mirror the live recording path while retaining default B站 dynamic output."""
    parser = configparser.RawConfigParser()
    parser.read(CONFIG, encoding="utf-8-sig")
    configured = parser.get("录制设置", "直播保存路径(不填则默认)", fallback="").strip()
    roots = [("默认目录", DOWNLOADS.resolve())]
    if configured:
        custom = Path(configured).expanduser()
        custom = (custom if custom.is_absolute() else ROOT / custom).resolve()
        if custom != roots[0][1]:
            roots.append(("自定义目录", custom))
    return roots


def _asset_path(key: str) -> Path:
    roots = _output_roots()
    if key.startswith("@custom/"):
        if len(roots) < 2:
            raise ValueError("自定义目录已变更")
        root, relative = roots[1][1], key[len("@custom/"):]
    else:
        root = roots[0][1]
        relative = key[len("@default/"):] if key.startswith("@default/") else key
    target = (root / relative).resolve()
    if not relative or not target.is_relative_to(root):
        raise ValueError("路径无效")
    return target


def _item_key(label: str, relative: str) -> str:
    return ("@custom/" if label == "自定义目录" else "@default/") + relative


def _catalog_rows() -> list[dict]:
    global CATALOG_CACHE
    with CATALOG_LOCK:
        if dt.datetime.now().timestamp() - CATALOG_CACHE[0] < 5:
            return CATALOG_CACHE[1]
    runtime = _runtime()
    fresh = isinstance(runtime.get("updated_at"), (int, float)) and dt.datetime.now().timestamp() - float(runtime["updated_at"]) < 20
    live = [item for item in runtime.get("recordings", []) if isinstance(item, dict)] if fresh and isinstance(runtime.get("recordings"), list) else []
    try:
        rows = sessions(_output_roots(), live, ROOT / "data" / "dashboard_catalog.sqlite3")
    except (sqlite3.Error, ValueError):
        rows = sessions(_output_roots(), live)
    by_folder = {row["folder"]: row for row in rows}
    events = _recorded_events()
    wechat_states = _wechat_task_states({event["task_id"] for event in events
                                         if event.get("channel") == "微信" and event.get("task_id")})
    for event in events:
        row = by_folder.get(event["folder"])
        if not row:
            continue
        row.setdefault("events", []).append({k: event[k] for k in ("at", "stage", "status", "message", "channel") if k in event})
        if event.get("room_id"):
            row["room_id"] = event["room_id"]
        if event["stage"] == "下载":
            row["stages"]["下载"] = event["status"]
        if event["stage"] == "转写" and event["status"] == "待核对":
            row["stages"]["转写"] = "音频中断，等待录像接力或收尾补转写"
        elif event["stage"] == "转写" and event["status"] == "开始" and "接力" in event["message"]:
            row["stages"]["转写"] = "本地录像接力中"
        elif event["stage"] in {"转写", "总结"} and event["status"] == "完成":
            row["stages"][event["stage"]] = "完成"
            if row["stages"].get("转写") == "完成" and row["stages"].get("总结") == "完成":
                row["status"] = "总结已生成"
                row["error"] = False
                row["failure_reason"] = ""
        if event["stage"] == "推送":
            if event.get("channel") in {"B站", "微信"}:
                row.setdefault("channels", {})[event["channel"]] = {
                    "status": "平台接口确认" if event["status"] == "完成" else event["status"],
                    "updated_at": event["at"], "message": event["message"]}
                if event["channel"] == "微信" and event.get("task_id") in wechat_states:
                    observed = wechat_states[event["task_id"]]
                    row["channels"]["微信"] = {"status": observed["status"],
                        "updated_at": observed["updated_at"] or event["at"],
                        "message": "微信接口回执；结果不明时先核对，避免重复发送"}
            if event["status"] == "完成":
                row["stages"]["推送"] = "B站平台确认过；其他通知待核对"
            elif event["status"] in {"失败", "待核对"}:
                row["stages"]["推送"] = "结果待核对"
            elif row["stages"]["推送"] == "未记录":
                row["stages"]["推送"] = "已入队，待核对"
        elif event["stage"] in {"下载", "转写", "总结"} and event["status"] == "失败" and row["stages"].get(event["stage"]) != "完成":
            row["stages"][event["stage"]] = "失败"
            row["status"] = "异常"
            row["error"] = True
            row["failure_reason"] = str(event.get("message", "处理失败"))[:160]
        elif event["stage"] == "录制" and event["status"] == "失败":
            row["stages"]["录制"] = "异常结束"
            row["status"] = "异常"
            row["error"] = True
            row["failure_reason"] = str(event.get("message", "录制失败"))[:160]
    configured_rooms = _rooms()
    for row in rows:
        row["events"] = sorted(row.get("events", []), key=lambda item: item["at"], reverse=True)[:30]
        channel_states = [item["status"] for item in row.get("channels", {}).values()]
        if channel_states and all(status in {"平台接口确认", "接口确认"} for status in channel_states):
            row["stages"]["推送"] = "平台接口确认；客户端接收未知"
        elif channel_states:
            row["stages"]["推送"] = "部分渠道待处理或待核对"
        room = next((item for item in configured_rooms if item["id"] == row.get("room_id")), None)
        if room is None and not row.get("room_id"):
            room = next((item for item in configured_rooms if item["name"] == row["creator"]
                         and item["platform"] in row["platform"]), None)
        if room:
            row["stages"]["监听"] = "已启用" if room["enabled"] else "已停用"
            row["room_id"] = room["id"]
    with CATALOG_LOCK:
        CATALOG_CACHE = (dt.datetime.now().timestamp(), rows)
    return rows


def _events(rows: list[dict], limit: int = 20) -> list[dict]:
    file_events = recent_events(rows, 100)
    live_events = [{"session_id": row["id"], "title": row["creator"],
                    "message": f"{event['stage']} · {event.get('channel') or '本机'} · {event['status']}：{event.get('message', '')}",
                    "at": event["at"], "kind": "error" if event["status"] == "失败" else "event",
                    "source": "主程序"} for row in rows for event in row.get("events", [])]
    return sorted(file_events + live_events, key=lambda event: event["at"], reverse=True)[:limit]


def _retry_live_summary(row: dict) -> None:
    """Regenerate one missing local live summary; never publish externally."""
    global CATALOG_CACHE
    folder = Path(row["folder"])
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from src.dashboard_state import publish_dashboard_event
        from src.live_transcription import (LiveTranscriber, _saved_part_summary_fallback,
                                            _summary_with_video_guide,
                                            mark_final_summary_recovered)
        from src.video_visuals import visual_prompt_excerpt
        parser = configparser.RawConfigParser()
        parser.read(CONFIG, encoding="utf-8-sig")
        api_key = parser.get("DeepSeek", "api_key", fallback="").strip()
        if not api_key:
            raise ValueError("请先配置 DeepSeek API Key")
        transcript = (folder / "直播逐字稿.md").read_text(encoding="utf-8")
        body = transcript.split("\n\n", 2)[-1].strip()
        if not body or body == "（未识别到语音内容）":
            raise ValueError("逐字稿没有可总结内容")
        destination = folder / "整场直播总结.md"
        if destination.exists():
            raise ValueError("总结已经存在，未覆盖")
        helper = LiveTranscriber.__new__(LiveTranscriber)
        helper.anchor_name = row["creator"]
        helper.api_key = api_key
        helper.api_base_url = parser.get("DeepSeek", "base_url", fallback="https://api.deepseek.com").rstrip("/")
        helper.api_model = parser.get("DeepSeek", "model", fallback="deepseek-chat")
        helper.errors = []
        part_notes = _saved_part_summary_fallback(
            folder, '*_逐段逐字稿.md', '_逐段逐字稿.md', '_逐段总结.md')
        visual_sections = [f'第 {index} 段\n{path.read_text(encoding="utf-8")}'
                           for index, path in enumerate(sorted(folder.glob('*_画面证据.md')), 1)]
        summary, title, branches = helper._request_summary_and_mindmap(
            '总结整场直播，按主题与时间脉络覆盖每个有实质内容的分段。'
            '保留关键事实、主播判断和时间，不补造事实。',
            f"{row['creator']} 整场直播总结", source_text=body,
            summary_chars=3000, fallback_source_text=part_notes,
            visual_text=visual_prompt_excerpt(visual_sections),
        )
        with tempfile.TemporaryDirectory(prefix='summary-retry-', dir=folder) as staging:
            temp = Path(staging) / '整场直播总结.md'
            temp_map = Path(staging) / '整场直播思维导图.png'
            temp.write_text(
                f"# {row['creator']} 整场直播总结\n\n{_summary_with_video_guide(summary, body)}\n",
                encoding="utf-8")
            helper._write_markdown_image(temp, helper.errors)
            helper._write_mindmap(temp_map, title, branches)
            temp_image = temp.with_suffix('.png')
            if helper.errors or not temp_image.is_file() or not temp_map.is_file():
                raise RuntimeError('总结附件未完整生成，请查看日志后重试')
            os.replace(temp_image, destination.with_suffix('.png'))
            os.replace(temp_map, folder / '整场直播思维导图.png')
            os.replace(temp, destination)
        try:
            mark_final_summary_recovered(folder)
        except OSError:
            pass  # The summary is complete even if the historical status file cannot be updated.
        publish_dashboard_event(EVENT_FILE, room_id=row.get("room_id", ""), folder=folder,
                                stage="总结", status="完成", message="本地总结重试完成；未自动推送")
    except Exception as exc:
        reason = str(exc)[:120] if isinstance(exc, (ValueError, FileNotFoundError)) else "本地总结重试失败，请检查模型或网络配置"
        from src.dashboard_state import publish_dashboard_event
        publish_dashboard_event(EVENT_FILE, room_id=row.get("room_id", ""), folder=folder,
                                stage="总结", status="失败", message=reason)
    finally:
        with RETRY_LOCK:
            RETRY_RUNNING.discard(row["id"])
        with CATALOG_LOCK:
            CATALOG_CACHE = (0, [])


def _content_items() -> list[dict[str, object]]:
    allowed = {".md", ".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mkv", ".ts", ".flv", ".mp3", ".m4a"}
    items: list[dict[str, object]] = []
    roots = _output_roots()
    for label, root in roots:
        if not root.is_dir():
            continue
        try:
            for path in root.rglob("*"):
                if path.is_symlink() or not path.is_file() or path.suffix.lower() not in allowed:
                    continue
                if any(other != root and other.is_relative_to(root) and path.is_relative_to(other) for _, other in roots):
                    continue
                try:
                    stat = path.stat()
                    relative = path.relative_to(root).as_posix()
                except OSError:
                    continue
                items.append({
                    "name": path.name,
                    "path": _item_key(label, relative),
                    "display_path": relative,
                    "source": label,
                    "kind": path.suffix.lower().lstrip("."),
                    "modified": dt.datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="minutes"),
                    "size": stat.st_size,
                })
                if len(items) >= 1000:
                    break
        except OSError:
            continue
    return sorted(items, key=lambda item: str(item["modified"]), reverse=True)[:300]


def _tasks() -> list[dict[str, object]]:
    """Summarize existing artifacts; never imply an in-memory queue position."""
    rows: list[dict[str, object]] = []
    roots = _output_roots()
    for label, root in roots:
        if not root.is_dir():
            continue
        try:
            for folder in root.rglob("*"):
                if folder.is_symlink() or any(other != root and other.is_relative_to(root) and folder.is_relative_to(other) for _, other in roots):
                    continue
                if not folder.is_dir():
                    continue
                try:
                    files = list(folder.iterdir())
                    relevant = [item for item in files if not item.is_symlink() and item.is_file() and item.suffix.lower() in {".md", ".png", ".mp4", ".ts", ".mkv", ".flv"}]
                    if not relevant:
                        continue
                    status_file = next((item for item in relevant if item.name in {"转写状态.md", "处理状态.md"}), None)
                    if status_file:
                        try:
                            status_text = status_file.read_text(encoding="utf-8", errors="replace").lower()
                        except OSError:
                            status_text = ""
                        if any(word in status_text for word in ("api_key", "api key", "未配置")):
                            status = "缺少模型配置"
                        elif any(word in status_text for word in ("timeout", "超时")):
                            status = "网络请求超时"
                        elif any(word in status_text for word in ("connection", "连接失败", "网络异常")):
                            status = "网络连接异常"
                        else:
                            status = "存在处理状态记录"
                    elif any(item.suffix.lower() in {".ts", ".mp4", ".mkv", ".flv"} for item in relevant):
                        status = "包含录制文件"
                    elif any("总结" in item.name or "思维导图" in item.name for item in relevant):
                        status = "已生成内容"
                    else:
                        status = "已保存内容"
                    newest = max(item.stat().st_mtime for item in relevant)
                    rows.append({
                        "name": folder.name[:100],
                        "path": folder.relative_to(root).as_posix(),
                        "source": label,
                        "status": status,
                        "file_count": len(relevant),
                        "modified": dt.datetime.fromtimestamp(newest).astimezone().isoformat(timespec="minutes"),
                        "status_file": _item_key(label, status_file.relative_to(root).as_posix()) if status_file else None,
                        "folder": str(folder.resolve()),
                    })
                except OSError:
                    continue
                if len(rows) >= 200:
                    break
        except OSError:
            continue
    return sorted(rows, key=lambda row: str(row["modified"]), reverse=True)[:30]


def _health() -> dict[str, object]:
    runtime = _runtime()
    updated_at = runtime.get("updated_at")
    alive = False
    if isinstance(updated_at, (int, float)):
        alive = (dt.datetime.now().timestamp() - updated_at) < 20
    try:
        live_root = _output_roots()[-1][1]
        disk_root = live_root
        while not disk_root.exists() and disk_root != disk_root.parent:
            disk_root = disk_root.parent
        usage = shutil.disk_usage(disk_root)
        free_gb = round(usage.free / (1024 ** 3), 1)
    except OSError:
        free_gb = None
    parser = configparser.RawConfigParser()
    parser.read(CONFIG, encoding="utf-8-sig")
    try:
        threshold = parser.getfloat("录制设置", "录制空间剩余阈值(gb)", fallback=1.0)
    except ValueError:
        threshold = 1.0
    deepseek_ready = bool(parser.get("DeepSeek", "api_key", fallback="").strip())
    transcription_enabled = parser.get("直播转写总结", "实时转写与总结(是/否)", fallback="否") == "是"
    bilibili_watched = any("space.bilibili.com/" in line and not line.strip().startswith("#") for line in _lines())
    bilibili_ready = "bili_jct=" in parser.get("Cookie", "b站cookie", fallback="")
    wechat_enabled = parser.get("微信推送", "启用微信推送", fallback="否") == "是"
    diagnostics = [
        {"label": "主程序心跳", "status": "正常" if alive else "未连接", "ok": alive,
         "hint": "检查主程序是否仍在运行；历史内容可继续查看" if not alive else ""},
        {"label": "磁盘空间", "status": f"剩余 {free_gb} GB" if free_gb is not None else "无法读取", "ok": free_gb is not None and free_gb >= threshold,
         "hint": "检查保存目录空间或调整磁盘阈值" if free_gb is None or free_gb < threshold else "", "page": "settings"},
        {"label": "配置文件", "status": "可读取" if CONFIG.is_file() and ROOMS_FILE.is_file() else "缺失", "ok": CONFIG.is_file() and ROOMS_FILE.is_file(),
         "hint": "检查 config.ini 与 URL_config.ini 是否存在" if not CONFIG.is_file() or not ROOMS_FILE.is_file() else ""},
        {"label": "DeepSeek 总结", "status": "未启用" if not transcription_enabled else "已配置" if deepseek_ready else "缺少 API Key", "ok": not transcription_enabled or deepseek_ready,
         "hint": "在本机 config.ini 的 [DeepSeek] 配置 api_key" if transcription_enabled and not deepseek_ready else ""},
        {"label": "B站发布凭证", "status": "未监听动态" if not bilibili_watched else "已配置" if bilibili_ready else "缺少 Cookie", "ok": not bilibili_watched or bilibili_ready,
         "hint": "在本机 config.ini 的 [Cookie] 配置 B站cookie" if bilibili_watched and not bilibili_ready else ""},
        {"label": "微信推送开关", "status": "已启用" if wechat_enabled else "未启用", "ok": True},
    ]
    wechat_counts = _wechat_counts() if wechat_enabled else None
    if wechat_counts:
        needs_review = wechat_counts.get("微信待核对", 0)
        diagnostics.append({"label": "微信发送结果", "status": f"{needs_review} 项需核对" if needs_review else "无待核对项",
                            "ok": needs_review == 0})
    queues = runtime.get("task_queues", {}) if alive else {}
    pending = sum(max(0, int(n)) for n in queues.values() if isinstance(n, int)) if isinstance(queues, dict) else 0
    measured = runtime.get("queue_oldest_wait_seconds") if alive else None
    actual_age = max((n for n in measured.values() if isinstance(n, int) and n >= 0), default=0) if isinstance(measured, dict) else None
    observed_age = _queue_observed_age(pending, str(runtime.get("started_at", ""))) if alive else None
    age = actual_age if actual_age is not None else observed_age
    queue_status = ("等待主程序连接" if not alive else
                    f"{pending} 项待处理，最老等待 {age // 60} 分钟" if pending and actual_age is not None and age >= 300 else
                    f"{pending} 项待处理，数量至少 {age // 60} 分钟未下降" if pending and age is not None and age >= 300 else
                    f"{pending} 项待处理，最老等待 {age} 秒" if pending and actual_age is not None else
                    f"{pending} 项待处理，已观察 {age} 秒" if pending and age is not None else
                    f"{pending} 项待处理，等待采样" if pending else "空闲")
    diagnostics.append({"label": "后台队列", "status": queue_status, "ok": alive and (age is None or age < 300)})
    errors = [event for event in _events(_catalog_rows(), 100) if event["kind"] == "error"]
    return {
        "main_process": "运行中" if alive else "未连接",
        "runtime_fresh": alive,
        "error_count": runtime.get("error_count", 0) if alive else None,
        "free_gb": free_gb,
        "config_readable": CONFIG.is_file() and ROOMS_FILE.is_file(),
        "diagnostics": diagnostics,
        "recent_errors": errors[:10],
        "queue_observed_age_seconds": age if alive else None,
        "queue_age_source": "队列时间戳" if actual_age is not None else "数量观察" if alive else "未提供",
        "updated_at": runtime.get("updated_iso"),
    }


def _state() -> dict[str, object]:
    rooms = _rooms()
    creators = _creators()
    runtime = _runtime()
    catalog = _catalog_rows()
    fresh = isinstance(runtime.get("updated_at"), (int, float)) and dt.datetime.now().timestamp() - float(runtime["updated_at"]) < 20
    live_names = [item for item in runtime.get("recordings", []) if isinstance(item, dict)] if fresh else []
    for room in rooms:
        label = str(room["name"])
        current = next((item for item in live_names if item.get("room_id") == room["id"]), None)
        if current is None:
            current = next((item for item in live_names if not item.get("room_id") and label
                            and label in str(item.get("name", ""))), None)
        room["runtime"] = current if current and room["enabled"] else None
        latest = next((row for row in catalog if row.get("room_id") == room["id"]), None)
        if latest is None:
            latest = next((row for row in catalog if label and
                           (label == row["creator"] or label in row["name"]) and
                           not row.get("room_id") and
                           room["platform"] in row["platform"]), None)
        room["session"] = {"id": latest["id"], "status": latest["status"],
                           "stages": latest["stages"]} if latest else None
        room.pop("url", None)
    roots = _output_roots()
    root_dirs = [p for _, root in roots if root.is_dir() for p in root.iterdir()
                 if p.is_dir() and not any(p == other for _, other in roots if other != root)]
    queues = dict(runtime.get("task_queues", {})) if fresh and isinstance(runtime.get("task_queues"), dict) else {}
    wechat_counts = _wechat_counts()
    if wechat_counts:
        queues.update(wechat_counts)
    return {
        "rooms": rooms,
        "creators": creators,
        "room_count": len(rooms),
        "enabled_count": sum(bool(room["enabled"]) for room in rooms),
        "output_folders": len(root_dirs),
        "runtime_connected": fresh,
        "room_config_status": _room_config_status(runtime, fresh),
        "restart_required": _restart_required(runtime),
        "runtime": runtime if fresh else {},
        "task_queues": queues,
        "active_recordings": runtime.get("recordings", []) if fresh else [],
        "updated_at": runtime.get("updated_iso") if fresh else None,
    }


class DashboardHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(UI_DIR), **kwargs)

    def _json(self, status: int, payload: object) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict[str, object]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 16384:
            raise ValueError("请求内容无效")
        result = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(result, dict):
            raise ValueError("请求格式无效")
        return result

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/":
            self.path = "/dashboard.html"
            return super().do_GET()
        if path == "/api/state":
            return self._json(200, _state())
        if path == "/api/settings":
            return self._json(200, {"settings": _settings()})
        if path == "/api/settings/history":
            return self._json(200, {"history": _config_history()[:10]})
        if path == "/api/library":
            return self._json(200, {"items": _content_items()})
        if path == "/api/tasks":
            return self._json(200, {"tasks": _tasks()})
        if path == "/api/health":
            return self._json(200, _health())
        if path == "/api/sessions":
            query = parse_qs(urlparse(self.path).query)
            value = lambda key: query.get(key, [""])[0][:100]
            try:
                offset = max(0, int(value("offset") or 0))
            except ValueError:
                offset = 0
            return self._json(200, list_sessions(_catalog_rows(), query=value("query"), platform=value("platform"),
                                                 status=value("status"), date_from=value("from"), date_to=value("to"),
                                                 offset=offset, limit=30))
        if path == "/api/session":
            session_id = parse_qs(urlparse(self.path).query).get("id", [""])[0]
            row = next((item for item in _catalog_rows() if item["id"] == session_id), None)
            return self._json(200, row) if row else self._json(404, {"error": "场次不存在"})
        if path == "/api/events":
            return self._json(200, {"events": _events(_catalog_rows())})
        if path == "/api/file":
            query = parse_qs(urlparse(self.path).query)
            relative = unquote(query.get("path", [""])[0])
            try:
                target = _asset_path(relative)
            except ValueError:
                return self._json(403, {"error": "路径无效"})
            if target.suffix.lower() != ".md" or not target.is_file():
                return self._json(404, {"error": "仅支持预览 Markdown 文件"})
            try:
                body = target.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return self._json(404, {"error": "文件暂时无法读取"})
            return self._json(200, {"content": body[:200_000], "name": target.name})
        if path == "/api/asset":
            query = parse_qs(urlparse(self.path).query)
            relative = unquote(query.get("path", [""])[0])
            try:
                target = _asset_path(relative)
            except ValueError:
                return self._json(403, {"error": "路径无效"})
            if target.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mkv", ".mp3", ".m4a"} or not target.is_file():
                return self._json(404, {"error": "文件不存在或类型不支持预览"})
            try:
                stat = target.stat()
                self.send_response(200)
                self.send_header("Content-Type", mimetypes.guess_type(target.name)[0] or "application/octet-stream")
                self.send_header("Content-Length", str(stat.st_size))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                with target.open("rb") as stream:
                    shutil.copyfileobj(stream, self.wfile)
            except OSError:
                return
            return
        return super().do_GET()

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            host = self.headers.get("Host", "")
            origin = self.headers.get("Origin", "")
            if host not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}") or origin not in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
                return self._json(403, {"error": "只允许从本机工作台提交更改"})
            body = self._body()
            if path == "/api/rooms":
                _add_room(str(body.get("url", "")), str(body.get("name", "")))
                return self._json(201, {"ok": True})
            if path == "/api/rooms/toggle":
                _update_room(str(body.get("id", "")), bool(body.get("enabled")))
                return self._json(200, {"ok": True})
            if path == "/api/rooms/edit":
                _edit_room(str(body.get("id", "")), str(body.get("name", "")), str(body.get("quality", "默认")))
                return self._json(200, {"ok": True})
            if path == "/api/creators":
                _add_creator(str(body.get("value", "")), str(body.get("name", "")))
                return self._json(201, {"ok": True})
            if path == "/api/creators/toggle":
                _creator_change(str(body.get("id", "")), enabled=bool(body.get("enabled")))
                return self._json(200, {"ok": True})
            if path == "/api/creators/edit":
                _creator_change(str(body.get("id", "")), name=str(body.get("name", "")))
                return self._json(200, {"ok": True})
            if path == "/api/retry/summary":
                row = next((item for item in _catalog_rows() if item["id"] == str(body.get("id", ""))), None)
                if not row:
                    raise ValueError("场次不存在")
                folder = Path(row["folder"])
                if not (folder / "直播逐字稿.md").is_file() or (folder / "整场直播总结.md").exists():
                    raise ValueError("仅支持对有逐字稿、尚无整场总结的直播场次重试")
                parser = configparser.RawConfigParser()
                parser.read(CONFIG, encoding="utf-8-sig")
                if not parser.get("DeepSeek", "api_key", fallback="").strip():
                    raise ValueError("先在本机配置 DeepSeek API Key，再重试总结")
                with RETRY_LOCK:
                    if row["id"] in RETRY_RUNNING:
                        raise ValueError("该场次正在重试")
                    RETRY_RUNNING.add(row["id"])
                try:
                    threading.Thread(target=_retry_live_summary, args=(row,), daemon=True).start()
                except RuntimeError:
                    with RETRY_LOCK:
                        RETRY_RUNNING.discard(row["id"])
                    raise
                return self._json(202, {"ok": True, "message": "本地总结已开始重试，不会自动推送"})
            if path == "/api/settings/batch":
                raw_values = body.get("values")
                if not isinstance(raw_values, dict) or any(not isinstance(value, (str, int)) for value in raw_values.values()):
                    return self._json(400, {"error": "设置内容无效"})
                _update_config_batch({str(key): str(value) for key, value in raw_values.items()})
                return self._json(200, {"ok": True, "restart_required": True})
            if path == "/api/settings/undo":
                _undo_last_config(str(body.get("id", "")))
                return self._json(200, {"ok": True, "restart_required": True})
            return self._json(404, {"error": "接口不存在"})
        except (ValueError, KeyError, OSError, RuntimeError, json.JSONDecodeError) as exc:
            return self._json(400, {"error": str(exc)[:180]})

    def log_message(self, _format: str, *_args: object) -> None:
        pass


if __name__ == "__main__":
    print(f"DouyinLiveRecorder 工作台：http://127.0.0.1:{PORT}")
    print("仅监听本机；API 不返回直播间 URL、Cookie 或密钥。")
    ThreadingHTTPServer(("127.0.0.1", PORT), DashboardHandler).serve_forever()
