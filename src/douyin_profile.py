"""Read a creator's public homepage without mixing in live room URLs.

The profile parser and monitor state are separate, following the small-module
layout of Syuanya/douyin_monitor. A blocked or unrelated page is an error, not
an empty feed (which would silently hide new work).
"""

from __future__ import annotations

import datetime as dt
import html
import json
import math
import re
from html.parser import HTMLParser
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo

import requests


PROFILE_HOSTS = {"www.douyin.com", "douyin.com"}
POST_LINK = re.compile(r"/(video|note)/(\d{8,})/?")
SCRIPT = re.compile(r"<script\b[^>]*>(.*?)</script>", re.I | re.S)


class _ProfileLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.posts: dict[str, dict] = {}

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href") or ""
        parsed = urlparse(href)
        if parsed.hostname and parsed.hostname not in PROFILE_HOSTS:
            return
        match = POST_LINK.fullmatch(parsed.path)
        if match:
            kind, post_id = match.groups()
            self.posts.setdefault(post_id, {"aweme_id": post_id, "create_time": None,
                                            "desc": "", "_profile": True,
                                            "_needs_author_check": True,
                                            "_kind": "image" if kind == "note" else "video"})


def parse_created_at(value) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(value)
        if not math.isfinite(number) or number <= 0:
            return None
        seconds = number / 1000 if number > 10_000_000_000 else number
        return seconds if seconds < 4_102_444_800 else None
    except (TypeError, ValueError):
        try:
            parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
            seconds = parsed.timestamp()
            return seconds if 0 < seconds < 4_102_444_800 else None
        except ValueError:
            return None


def normalize_post(raw: dict, sec_uid: str | None = None) -> dict | None:
    author = raw.get("author")
    post_author = (author.get("sec_uid") or author.get("sec_user_id") or author.get("secUid")) if isinstance(author, dict) else None
    if sec_uid and post_author and str(post_author) != sec_uid:
        return None
    post_id = raw.get("aweme_id") or raw.get("awemeId") or raw.get("item_id")
    if not re.fullmatch(r"\d{8,}", str(post_id or "")):
        return None
    kind = str(raw.get("aweme_type") or raw.get("type") or "").lower()
    image_info = raw.get("image_post_info")
    images = raw.get("images") or (image_info.get("images") if isinstance(image_info, dict) else None) or []
    result = {"aweme_id": str(post_id), "create_time": parse_created_at(
        raw.get("create_time") or raw.get("createTime") or raw.get("publish_time")),
        "desc": str(raw.get("desc") or raw.get("title") or ""),
        "_profile": True, "_kind": "image" if images or kind in ("2", "68", "image", "note") else "video"}
    if sec_uid and not post_author:
        result["_needs_author_check"] = True
    if isinstance(images, list):
        result["images"] = images
    if isinstance(raw.get("video"), dict):
        result["video"] = raw["video"]
    return result


def parse_profile_posts(page: str, sec_uid: str | None = None) -> list[dict]:
    """Find post records in hydration JSON, then fall back to visible post links."""
    found: dict[str, dict] = {}
    structured_seen = False
    for script in SCRIPT.findall(page):
        value = html.unescape(script.strip())
        if value.startswith(("%7B", "%5B", "%7b", "%5b")):
            value = unquote(value)
        if not value.startswith(("{", "[")):
            continue
        try:
            data = json.loads(value)
        except (TypeError, ValueError):
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                if re.fullmatch(r"\d{8,}", str(node.get("aweme_id") or node.get("awemeId") or "")):
                    structured_seen = True
                item = normalize_post(node, sec_uid)
                if item:
                    found[item["aweme_id"]] = item
                stack.extend(node.values())
            elif isinstance(node, list):
                stack.extend(node)
    if not structured_seen:
        links = _ProfileLinks()
        links.feed(page)
        found.update(links.posts)
    return list(found.values())


def fetch_profile_posts(session: requests.Session, sec_uid: str) -> list[dict]:
    url = f"https://www.douyin.com/user/{sec_uid}"
    response = session.get(url, timeout=(10, 30))
    response.raise_for_status()
    parsed = urlparse(response.url)
    if parsed.hostname not in PROFILE_HOSTS or parsed.path.rstrip("/") != f"/user/{sec_uid}":
        raise ValueError("抖音主页跳转到了其他账号或登录页")
    if len(response.content) > 8_000_000:
        raise ValueError("抖音主页返回内容过大")
    posts = parse_profile_posts(response.text, sec_uid)
    if not posts:
        raise ValueError("抖音主页未返回可识别的作品列表")
    return posts
