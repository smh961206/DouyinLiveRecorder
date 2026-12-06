"""Small atomic runtime snapshot consumed by the optional local dashboard."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

_EVENT_LOCK = threading.Lock()


def publish_dashboard_event(path: str | Path, *, room_id: str, folder: str | Path,
                            stage: str, status: str, message: str, channel: str = "",
                            task_id: str = "") -> None:
    """Append a bounded, credential-free event for the local dashboard."""
    if stage not in {"录制", "下载", "转写", "总结", "推送"} or status not in {"开始", "完成", "失败", "已入队", "待核对"}:
        raise ValueError("invalid dashboard event")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    event = {"at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
             "room_id": room_id[:12], "folder": str(Path(folder).resolve()),
             "stage": stage, "status": status, "message": message[:160],
             "channel": channel if channel in {"B站", "微信"} else "",
             "task_id": task_id if len(task_id) == 64 and all(c in '0123456789abcdef' for c in task_id) else ""}
    event["id"] = hashlib.sha256(json.dumps(event, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]
    with _EVENT_LOCK:
        with target.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        if target.stat().st_size > 1_000_000:
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()[-1000:]
            temp = target.with_suffix(".tmp")
            temp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.replace(temp, target)


def publish_runtime_state(
    path: str | Path,
    *,
    recordings: set[str],
    recording_times: dict[str, Any],
    monitoring: int,
    error_count: int,
    started_at: dt.datetime,
    task_queues: dict[str, int] | None = None,
    queue_oldest_wait_seconds: dict[str, int] | None = None,
    transcription_names: list[str] | None = None,
    room_ids: dict[str, str] | None = None,
    room_config_loaded_at: float | None = None,
) -> None:
    now = dt.datetime.now().astimezone()
    items = []
    for name in sorted(tuple(recordings)):
        value = recording_times.get(name)
        if not isinstance(value, (tuple, list)) or not value:
            continue
        start = value[0]
        if not isinstance(start, dt.datetime):
            continue
        items.append({
            "name": str(name)[:120],
            "room_id": (room_ids or {}).get(str(name)),
            "quality": str(value[1])[:20] if len(value) > 1 else "",
            "started_at": start.astimezone().isoformat(timespec="seconds") if start.tzinfo else start.replace(tzinfo=dt.datetime.now().astimezone().tzinfo).isoformat(timespec="seconds"),
            "duration_seconds": max(0, int((now - start.astimezone() if start.tzinfo else now.replace(tzinfo=None) - start).total_seconds())),
        })
    snapshot = {
        "updated_at": now.timestamp(),
        "updated_iso": now.isoformat(timespec="seconds"),
        "started_at": started_at.isoformat(timespec="seconds"),
        "monitoring": max(0, int(monitoring)),
        "error_count": max(0, int(error_count)),
        "recordings": items,
        "task_queues": {str(key): max(0, int(value)) for key, value in (task_queues or {}).items()},
        "queue_oldest_wait_seconds": {str(key): max(0, int(value)) for key, value in (queue_oldest_wait_seconds or {}).items()},
        "room_config_loaded_at": room_config_loaded_at,
        "transcriptions": [str(name)[:120] for name in (transcription_names or [])[:50]],
    }
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".dashboard-runtime-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(snapshot, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
