"""Download one Douyin post into the caller's folder for later processing."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests


POST_PATH = re.compile(r"/video/(\d{8,})/?")
MEDIA_HOSTS = ("douyinvod.com", "douyincdn.com", "snssdk.com", "byteimg.com")
IMAGE_HOSTS = ("douyinpic.com", "byteimg.com", "douyincdn.com")
VIDEO_SUFFIXES = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}


class _MediaRedirectError(Exception):
    pass


class _InvalidMedia(Exception):
    pass


def _looks_like_error_body(data: bytes) -> bool:
    head = data[:128].lstrip().lower()
    return head.startswith((b"<!doctype", b"<html", b"<?xml", b"{"))


def allowed_media_url(url: str, hosts=MEDIA_HOSTS) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and not parsed.username and not parsed.password and any(
        host == domain or host.endswith("." + domain) for domain in hosts)


def open_trusted_media(session: requests.Session, url: str, hosts=MEDIA_HOSTS):
    for _ in range(6):
        if not allowed_media_url(url, hosts):
            raise _MediaRedirectError("媒体地址不在可信域名内")
        response = session.get(url, timeout=(10, 90), stream=True, allow_redirects=False)
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        location = response.headers.get("Location", "")
        response.close()
        if not location:
            raise _MediaRedirectError("媒体跳转缺少目标地址")
        url = urljoin(url, location)
    raise _MediaRedirectError("媒体跳转次数过多")


def _existing_video(folder: Path) -> Path | None:
    for path in folder.glob("投稿视频.*"):
        if path.is_file() and path.suffix.lower() in VIDEO_SUFFIXES and path.stat().st_size:
            with path.open("rb") as handle:
                if not _looks_like_error_body(handle.read(128)):
                    return path
    return None


def post_id_from_url(url: str) -> str:
    parsed = urlparse(url)
    match = POST_PATH.fullmatch(parsed.path)
    if parsed.scheme not in ("http", "https") or parsed.hostname not in ("douyin.com", "www.douyin.com") or not match:
        raise ValueError("请输入抖音指定视频作品链接")
    return match.group(1)


def download_video_post(url: str, folder: Path, *, cookie: str = "",
                        proxy: str | None = None, play_urls: list[str] | None = None) -> Path:
    """Prefer a validated media URL, then fetch the exact post with yt-dlp."""
    from yt_dlp import YoutubeDL

    post_id_from_url(url)
    folder.mkdir(parents=True, exist_ok=True)
    existing = _existing_video(folder)
    if existing:
        return existing
    for play_url in play_urls or []:
        if not isinstance(play_url, str) or not allowed_media_url(play_url):
            continue
        temp = folder / "投稿视频.mp4.part"
        try:
            with requests.Session() as session:
                session.trust_env = False
                if proxy:
                    session.proxies.update({"https": proxy})
                session.headers["Referer"] = "https://www.douyin.com/"
                with open_trusted_media(session, play_url) as response:
                    response.raise_for_status()
                    content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
                    if content_type and content_type not in ("video/mp4", "application/octet-stream", "video/quicktime"):
                        continue
                    size = 0
                    with temp.open("wb") as handle:
                        for chunk in response.iter_content(256 * 1024):
                            if size == 0 and _looks_like_error_body(chunk):
                                raise _InvalidMedia("媒体地址返回了错误页面")
                            size += len(chunk)
                            if size > 2_000_000_000:
                                raise ValueError("指定视频超过 2 GB 上限")
                            handle.write(chunk)
            if size > 1024:
                existing = folder / "投稿视频.mp4"
                os.replace(temp, existing)
                return existing
        except (requests.RequestException, OSError, _MediaRedirectError, _InvalidMedia):
            pass
        finally:
            temp.unlink(missing_ok=True)
    options = {"outtmpl": str(folder / "投稿视频.%(ext)s"), "format": "bv*+ba/b",
               "proxy": proxy or "", "quiet": True, "no_warnings": True,
               "continuedl": True, "retries": 5, "socket_timeout": 60, "noplaylist": True}
    cookie_path = None
    try:
        if cookie:
            fd, filename = tempfile.mkstemp(prefix="douyin-", suffix=".cookies.txt")
            cookie_path = Path(filename)
            os.chmod(filename, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write("# Netscape HTTP Cookie File\n")
                for pair in cookie.split(";"):
                    name, sep, value = pair.strip().partition("=")
                    if sep and name and not any(c in name + value for c in "\r\n\t"):
                        handle.write(f".douyin.com\tTRUE\t/\tTRUE\t0\t{name}\t{value}\n")
            options["cookiefile"] = filename
        with YoutubeDL(options) as downloader:
            downloader.download([url])
    finally:
        if cookie_path:
            cookie_path.unlink(missing_ok=True)
    existing = _existing_video(folder)
    if existing is None:
        raise RuntimeError("指定视频下载未生成文件")
    return existing
