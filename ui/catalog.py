"""Read-only session catalog built from recorder output folders."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path

MEDIA = {".mp4", ".mkv", ".ts", ".flv", ".mp3", ".m4a"}
VISIBLE = MEDIA | {".md", ".png", ".jpg", ".jpeg", ".webp"}


def _role(path: Path) -> str:
    name = path.name
    if path.suffix.lower() in MEDIA:
        return "录制" if path.suffix.lower() not in {".mp3", ".m4a"} else "音频"
    if "状态" in name and path.suffix.lower() == ".md":
        return "状态"
    if "逐字稿" in name or "转写" in name:
        return "逐字稿"
    if "思维导图" in name:
        return "思维导图"
    if "总结" in name:
        return "总结"
    if any(token in name for token in ("原文", "原始内容", "动态内容")):
        return "原始内容"
    return "附件"


def _key(label: str, relative: str) -> str:
    return ("@custom/" if label == "自定义目录" else "@default/") + relative


def _failure_reason(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")[:10000].casefold()
    except OSError:
        return "状态文件无法读取"
    if not any(word in text for word in ("失败", "未配置", "超时", "异常", "error", "timeout", "未完成", "跳过")):
        return ""
    if "api_key" in text or "api key" in text or "未配置" in text:
        return "模型或渠道配置缺失"
    if "timeout" in text or "超时" in text:
        return "网络或模型请求超时"
    if "connection" in text or "连接失败" in text or "网络异常" in text:
        return "网络连接异常"
    return "处理未完成，请查看状态文件"


def sessions(roots: list[tuple[str, Path]], live: list[dict] | None = None,
             index_path: Path | None = None) -> list[dict]:
    """Incrementally index visible file metadata; rebuild from local files on restart."""
    found: list[dict] = []
    live = live or []
    db = None
    seen: set[str] = set()
    if index_path is not None:
        try:
            index_path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(index_path, timeout=2)
            db.execute("CREATE TABLE IF NOT EXISTS sessions (folder TEXT PRIMARY KEY, mtime_ns TEXT, scanned REAL, payload TEXT)")
        except sqlite3.Error:
            if db:
                db.close()
            db = None
    for source, root in roots:
        if not root.is_dir():
            continue
        try:
            folders = root.rglob("*")
            for folder in folders:
                if folder.is_symlink() or not folder.is_dir():
                    continue
                if any(other != root and other.is_relative_to(root) and folder.is_relative_to(other) for _, other in roots):
                    continue
                try:
                    folder_key = str(folder.resolve())
                    seen.add(folder_key)
                    entries = [p for p in folder.iterdir() if p.is_file() and not p.is_symlink() and p.suffix.lower() in VISIBLE]
                    if not entries:
                        if db:
                            db.execute("DELETE FROM sessions WHERE folder=?", (folder_key,))
                        continue
                    metadata = {p: p.stat() for p in entries}
                    signature = hashlib.sha256(json.dumps(sorted(
                        (p.name, st.st_size, st.st_mtime_ns) for p, st in metadata.items()),
                        ensure_ascii=False).encode()).hexdigest()
                    cached = None
                    if db:
                        entry = db.execute("SELECT mtime_ns, scanned, payload FROM sessions WHERE folder=?", (folder_key,)).fetchone()
                        if entry and entry[0] == signature:
                            try:
                                cached = json.loads(entry[2])
                            except ValueError:
                                pass
                    if cached:
                        active = any(str(item.get("name", "")) in (cached["creator"], cached["name"])
                                     for item in live)
                        cached["active"] = active
                        if cached["status"] == "录制中" and not active:
                            cached["status"] = "录制已保存" if cached["stages"]["录制"] == "完成" else "内容已保存"
                        elif active and cached["status"] in {"录制已保存", "内容已保存"}:
                            cached["status"] = "录制中"
                        cached["stages"]["录制"] = "进行中" if active else cached["stages"]["录制"] if cached["stages"]["录制"] != "进行中" else "无文件"
                        found.append(cached)
                        continue
                    files = []
                    for path in entries:
                        file_stat = metadata[path]
                        role = _role(path)
                        files.append({"name": path.name, "path": _key(source, path.relative_to(root).as_posix()),
                                      "role": role, "kind": path.suffix.lower().lstrip("."), "size": file_stat.st_size,
                                      "failure_reason": _failure_reason(path) if role == "状态" else "",
                                      "modified": dt.datetime.fromtimestamp(file_stat.st_mtime).astimezone().isoformat(timespec="seconds")})
                    files.sort(key=lambda f: (f["role"], f["name"]))
                    relative = folder.relative_to(root)
                    parts = relative.parts
                    platform = parts[0] if parts else "其他"
                    creator = parts[1] if len(parts) > 1 else folder.name
                    if platform in ("B站动态", "抖音动态") and len(parts) > 2:
                        creator = parts[1]
                    name = folder.name
                    active = next((item for item in live if str(item.get("name", "")) in (creator, name)
                                   or creator in str(item.get("name", "")) and creator != ""), None)
                    roles = {f["role"] for f in files}
                    errors = [f for f in files if f["failure_reason"]]
                    image_dynamic = platform in ("B站动态", "抖音动态") and not roles & {"录制", "音频"}
                    stage = "异常" if errors else "总结已生成" if "总结" in roles else "转写已生成" if "逐字稿" in roles else "录制中" if active else "录制已保存" if roles & {"录制", "音频"} else "内容已保存"
                    newest = max(f["modified"] for f in files)
                    dated = re.search(r"20\d{2}-\d{2}-\d{2}", name)
                    session_date = dated.group(0) if dated else newest[:10]
                    row = {"id": hashlib.sha256(str(folder.resolve()).encode()).hexdigest()[:16],
                                  "name": name, "creator": creator, "platform": platform, "source": source,
                                  "path": relative.as_posix(), "folder": str(folder.resolve()), "modified": newest,
                                  "date": session_date,
                                  "status": stage, "active": bool(active), "error": bool(errors),
                                  "failure_reason": errors[0]["failure_reason"] if errors else "", "files": files,
                                  "stages": {"监听": "未关联", "录制": "不适用" if image_dynamic else "进行中" if active else "完成" if roles & {"录制", "音频"} else "无文件",
                                             "转写": "不适用" if image_dynamic else "完成" if "逐字稿" in roles else "未发现",
                                             "总结": "完成" if "总结" in roles else "未发现",
                                             "推送": "未记录"}}
                    found.append(row)
                    if db:
                        db.execute("INSERT OR REPLACE INTO sessions VALUES (?,?,?,?)",
                                   (folder_key, signature, time.time(), json.dumps(row, ensure_ascii=False)))
                except OSError:
                    continue
        except OSError:
            continue
    if db:
        for (folder_key,) in db.execute("SELECT folder FROM sessions"):
            if folder_key not in seen:
                db.execute("DELETE FROM sessions WHERE folder=?", (folder_key,))
        db.commit()
        db.close()
    return sorted(found, key=lambda item: item["modified"], reverse=True)


def list_sessions(rows: list[dict], *, query: str = "", platform: str = "", status: str = "",
                  date_from: str = "", date_to: str = "", offset: int = 0, limit: int = 30) -> dict:
    query = query.casefold().strip()
    filtered = [row for row in rows if
                (not query or query in f"{row['creator']} {row['name']} {row['path']}".casefold())
                and (not platform or platform == row["platform"])
                and (not status or status == row["status"])
                and (not date_from or row["date"] >= date_from)
                and (not date_to or row["date"] <= date_to)]
    return {"total": len(filtered), "items": [{k: v for k, v in row.items() if k not in {"files", "folder"}}
                                                for row in filtered[offset:offset + limit]],
            "platforms": sorted({row["platform"] for row in rows})}


def recent_events(rows: list[dict], limit: int = 20) -> list[dict]:
    events = []
    for row in rows:
        for file in row["files"]:
            if file["role"] in {"状态", "逐字稿", "总结", "录制"}:
                events.append({"session_id": row["id"], "title": row["creator"],
                               "message": f"{file['role']}文件更新：{file['name']}", "at": file["modified"],
                               "kind": "error" if file["failure_reason"] else "file", "source": "本地文件"})
    return sorted(events, key=lambda event: event["at"], reverse=True)[:limit]
