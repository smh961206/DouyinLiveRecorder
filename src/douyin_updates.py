"""Poll configured Douyin creator posts independently from live recording."""

from __future__ import annotations

import asyncio
import base64
import configparser
import datetime as dt
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlencode, urlparse
from zoneinfo import ZoneInfo

import requests

from src.background_tasks import BackgroundPool
from src.douyin_profile import fetch_profile_posts, normalize_post, parse_created_at
from src.douyin_media import IMAGE_HOSTS, allowed_media_url, download_video_post, open_trusted_media
from src.live_transcription import LiveTranscriber
from src.room import get_xbogus
from src.utils import logger


USER_PATH = re.compile(r"/user/([A-Za-z0-9_-]+)/?")
POST_API = "https://www.douyin.com/aweme/v1/web/aweme/post/"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
POST_MAX_ATTEMPTS = 3
POST_RETRY_DELAYS = (120, 600)


class DouyinFetchError(ValueError):
    """A safe summary of both retrieval attempts, without request secrets."""


def _is_http_403(error: Exception) -> bool:
    return (isinstance(error, requests.HTTPError)
            and getattr(error.response, "status_code", None) == 403)


class DouyinApiRejected(ValueError):
    def __init__(self, status_code):
        self.status_code = status_code
        super().__init__("抖音作品接口拒绝请求")


def _fetch_failure_reason(error: Exception) -> str:
    if isinstance(error, DouyinApiRejected):
        status = error.status_code
        return (f"作品接口拒绝请求（状态码 {status}）"
                if isinstance(status, int) and not isinstance(status, bool) and 0 <= status <= 999999
                else "作品接口拒绝请求")
    if isinstance(error, requests.HTTPError):
        response = error.response
        status = getattr(response, "status_code", None)
        return f"HTTP {status}" if isinstance(status, int) else "HTTP 错误"
    if isinstance(error, requests.Timeout):
        return "请求超时"
    if isinstance(error, requests.ConnectionError):
        return "连接失败"
    known_errors = {
        "抖音主页跳转到了其他账号或登录页", "抖音主页返回内容过大",
        "抖音主页未返回可识别的作品列表", "抖音作品接口未返回作品列表",
        "抖音作品接口拒绝请求", "指定作品详情不可用",
        "主页链接作品作者无法核实", "主页链接作品元数据不可用",
        "浏览器回退不可用", "浏览器未获取到作品列表", "浏览器未获取到可核实作者的作品",
    }
    if isinstance(error, ValueError):
        reason = str(error)
        return reason if reason in known_errors else "响应格式无法解析"
    return type(error).__name__


def _post_failure_detail(error: Exception) -> str:
    """Keep actionable yt-dlp detail while hiding URLs and credentials."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(error)).strip()
    text = re.sub(r"https?://\S+", "<媒体地址>", text)
    text = re.sub(
        r"(?i)\b(cookie|token|sessionid|sessionid_ss|ms_token|ttwid)=([^;\s]+)",
        r"\1=<已隐藏>",
        text,
    )
    text = " ".join(text.split())
    return f"{type(error).__name__}：{text[:300]}" if text else type(error).__name__


def _cookie_login_age_days(cookie: str, now: float | None = None) -> int | None:
    login_time = next((part.strip().partition("=")[2] for part in cookie.split(";")
                       if part.strip().partition("=")[0] == "login_time"), None)
    created = parse_created_at(login_time)
    if created is None:
        return None
    age = int(((time.time() if now is None else now) - created) // 86400)
    return age if 0 <= age <= 3650 else None


def douyin_profile_id(line: str) -> str | None:
    """Only a Douyin user homepage belongs to the post monitor."""
    candidate = line.lstrip("#").strip().split(",", 1)[0].split("，", 1)[0].strip()
    parsed = urlparse(candidate)
    if parsed.scheme not in ("http", "https") or parsed.hostname not in ("www.douyin.com", "douyin.com"):
        return None
    match = USER_PATH.fullmatch(parsed.path)
    return match.group(1) if match else None


def configured_creators(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return {}
    creators = {}
    for line in lines:
        if line.lstrip().startswith("#"):
            continue
        sec_uid = douyin_profile_id(line)
        if sec_uid:
            alias = re.search(r"[,，]\s*(?:(?:UP主|主播|名称|备注)\s*[:：]\s*)?([^,，]+)", line)
            creators[sec_uid] = alias.group(1).strip() if alias else sec_uid
    return creators


class DouyinUpdateMonitor:
    def __init__(self, *, url_config_path: str, output_root: str, interval_seconds: int,
                 asr_model: str, language: str, hotwords: list[str], api_key: str,
                 api_base_url: str, api_model: str, cookie: str = "",
                 cookie_config_path: str | None = None,
                 proxy_address: str | None = None, publish_dynamic=None,
                 on_stage_event=None, started_at: dt.datetime | None = None,
                 speech_music_separation: bool = True,
                 speech_music_model: str = 'mlx-community/Cocktail-Fork-MRX'):
        self.url_config_path = Path(url_config_path)
        self.output_root = Path(output_root)
        self.output_root.mkdir(parents=True, exist_ok=True)
        self.interval_seconds = max(30, int(interval_seconds))
        self.cutoff = (started_at or dt.datetime.now(ZoneInfo("Asia/Shanghai"))).timestamp()
        self.asr_model, self.language, self.hotwords = asr_model, language, hotwords
        self.speech_music_model = speech_music_model
        self.speech_music_separation = speech_music_separation
        self.api_key, self.api_base_url, self.api_model = api_key, api_base_url, api_model
        self.cookie, self.proxy_address = cookie.strip(), proxy_address
        self.cookie_config_path = Path(cookie_config_path) if cookie_config_path else None
        self.publish_dynamic, self.on_stage_event = publish_dynamic, on_stage_event
        self.state_path = self.output_root / ".douyin_monitor_state.json"
        try:
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
            if not isinstance(self.state, dict):
                self.state = {}
        except (OSError, ValueError):
            self.state = {}
        self.state_lock = threading.RLock()
        self.notification_inflight: set[tuple[str, str]] = set()
        self.stop_event = threading.Event()
        self.pool = BackgroundPool("douyin-post", workers=2, max_pending=128)
        self.thread = threading.Thread(target=self._run, name="douyin-update-monitor", daemon=True)
        self.backoff: dict[str, float] = {}
        retries = self.state.get("__post_retries__")
        if not isinstance(retries, dict):
            self.state["__post_retries__"] = {}

    def start(self):
        self.thread.start()
        logger.info("抖音作品监听已启动，起始时间 {}，间隔 {} 秒",
                    dt.datetime.fromtimestamp(self.cutoff, ZoneInfo("Asia/Shanghai")), self.interval_seconds)

    def stop(self):
        self.stop_event.set()
        self.pool.close()

    def _save_state(self):
        with self.state_lock:
            temp = self.state_path.with_suffix(".tmp")
            try:
                temp.write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")
                os.replace(temp, self.state_path)
            finally:
                temp.unlink(missing_ok=True)

    def _post_retry_record(self, sec_uid: str, post_id: str) -> dict:
        retries = self.state.get("__post_retries__")
        if not isinstance(retries, dict):
            retries = self.state["__post_retries__"] = {}
        account = retries.get(sec_uid)
        if not isinstance(account, dict):
            account = retries[sec_uid] = {}
        record = account.get(post_id)
        return record if isinstance(record, dict) else {}

    def _record_post_failure(self, sec_uid: str, post_id: str, error: Exception) -> dict:
        detail = _post_failure_detail(error)
        with self.state_lock:
            retries = self.state.setdefault("__post_retries__", {})
            if not isinstance(retries, dict):
                retries = self.state["__post_retries__"] = {}
            account = retries.setdefault(sec_uid, {})
            if not isinstance(account, dict):
                account = retries[sec_uid] = {}
            previous = account.get(post_id)
            attempts = int(previous.get("attempts", 0)) + 1 if isinstance(previous, dict) else 1
            terminal = attempts >= POST_MAX_ATTEMPTS
            delay = 0 if terminal else POST_RETRY_DELAYS[min(attempts - 1, len(POST_RETRY_DELAYS) - 1)]
            record = {
                "attempts": attempts,
                "last_error": detail,
                "status": "terminal" if terminal else "waiting",
                "next_retry_at": None if terminal else time.time() + delay,
                "updated_at": time.time(),
            }
            account[post_id] = record
            try:
                self._save_state()
            except Exception:
                logger.warning("抖音失败重试状态保存失败（{}，{}），保留当前内存状态", sec_uid, post_id)
        return record

    def _post_retry_due(self, sec_uid: str, post_id: str) -> bool:
        with self.state_lock:
            record = self._post_retry_record(sec_uid, post_id)
            if not record or record.get("status") == "terminal":
                return False
            next_retry = record.get("next_retry_at")
            return not isinstance(next_retry, (int, float)) or next_retry <= time.time()

    def _clear_post_retry(self, sec_uid: str, post_id: str) -> None:
        retries = self.state.get("__post_retries__")
        if not isinstance(retries, dict):
            return
        account = retries.get(sec_uid)
        if isinstance(account, dict):
            account.pop(post_id, None)

    def _session(self):
        session = requests.Session()
        session.trust_env = False
        session.verify = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE") or True
        if self.proxy_address:
            session.proxies.update({"http": self.proxy_address, "https": self.proxy_address})
        session.headers.update({"User-Agent": USER_AGENT, "Referer": "https://www.douyin.com/",
                                "Accept": "application/json, text/plain, */*"})
        if self.cookie:
            session.headers["Cookie"] = self.cookie
        return session

    def _refresh_cookie(self) -> None:
        if not self.cookie_config_path:
            return
        parser = configparser.RawConfigParser()
        try:
            with self.cookie_config_path.open("r", encoding="utf-8-sig") as handle:
                parser.read_file(handle)
            if not parser.has_option("Cookie", "抖音cookie"):
                return
            updated = parser.get("Cookie", "抖音cookie").strip()
        except (OSError, UnicodeError, configparser.Error):
            logger.warning("抖音 Cookie 配置暂时不可读取，保留当前登录态并在下轮重试")
            return
        if updated != self.cookie:
            self.cookie = updated
            self.backoff.clear()
            logger.info("抖音 Cookie 配置已更新，立即重新检查主页作品")

    def _fetch_posts(self, session, sec_uid: str):
        cursor = 0
        for page in range(10):
            try:
                params = {"sec_user_id": sec_uid, "count": 20, "max_cursor": cursor,
                          "aid": 6383, "device_platform": "webapp", "publish_video_strategy_type": 2}
                url = POST_API + "?" + urlencode(params)
                signature = asyncio.run(get_xbogus(url, {"User-Agent": USER_AGENT}))
                response = session.get(url, params={"X-Bogus": signature}, timeout=(10, 30))
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict):
                    raise ValueError("抖音作品接口未返回作品列表")
                if data.get("status_code") not in (0, None):
                    raise DouyinApiRejected(data["status_code"])
                if not isinstance(data.get("aweme_list"), list):
                    raise ValueError("抖音作品接口未返回作品列表")
            except Exception as error:
                if page == 0:
                    raise
                logger.warning("抖音作品列表第 {} 页获取失败（{}），本轮使用之前成功的页面",
                               page + 1, _fetch_failure_reason(error))
                break
            yield from data["aweme_list"]
            next_cursor = data.get("max_cursor")
            if not data.get("has_more") or next_cursor is None or next_cursor == cursor:
                break
            cursor = next_cursor

    def _fetch_browser_posts(self, sec_uid: str) -> list[dict]:
        """Let the real profile page sign its own post request after a 403."""
        script = Path(__file__).with_name("douyin_browser_posts.mjs")
        try:
            result = subprocess.run(
                ["node", str(script)],
                input=json.dumps({"sec_uid": sec_uid, "cookie": self.cookie,
                                  "proxy": self.proxy_address}),
                text=True, capture_output=True, timeout=60, check=True,
                cwd=script.parent.parent,
            )
            posts = json.loads(result.stdout)
            if not isinstance(posts, list) or not posts:
                raise ValueError("浏览器未获取到作品列表")
            normalized = [normalize_post(item, sec_uid) for item in posts if isinstance(item, dict)]
            verified = [item for item in normalized if item and not item.get("_needs_author_check")]
            if not verified:
                raise ValueError("浏览器未获取到可核实作者的作品")
            return verified
        except (OSError, subprocess.SubprocessError, ValueError, TypeError):
            # The subprocess output and exceptions may contain request credentials.
            raise ValueError("浏览器回退不可用") from None

    def _run(self):
        while not self.stop_event.is_set():
            self._refresh_cookie()
            for sec_uid, creator in configured_creators(self.url_config_path).items():
                if self.stop_event.is_set():
                    break
                self._retry_pending_notifications(sec_uid)
                if time.monotonic() < self.backoff.get(sec_uid, 0):
                    continue
                try:
                    with self._session() as session:
                        self._scan_creator(session, sec_uid, creator)
                    self.backoff.pop(sec_uid, None)
                    self.backoff.pop(sec_uid + ":delay", None)
                except Exception as exc:
                    # Never log the request URL, headers, cookies or response body.
                    delay = min(max(self.interval_seconds * 2, self.backoff.get(sec_uid + ":delay", 0) * 2), 1800)
                    self.backoff[sec_uid + ":delay"] = delay
                    self.backoff[sec_uid] = time.monotonic() + delay
                    reason = str(exc) if isinstance(exc, DouyinFetchError) else _fetch_failure_reason(exc)
                    if "作品接口：HTTP 403" in reason:
                        age = _cookie_login_age_days(self.cookie)
                        if age is not None and age >= 30:
                            reason += f"；配置 Cookie 的登录时间约 {age} 天前，建议核实或更新登录态"
                    logger.warning("抖音作品抓取失败（{}，{}），{} 秒后重试", creator, reason, delay)
            self.stop_event.wait(self.interval_seconds)

    def _scan_creator(self, session, sec_uid: str, creator: str):
        try:
            posts = fetch_profile_posts(session, sec_uid)
            if any(item.get("_needs_author_check") for item in posts):
                posts = [self._verified_profile_post(session, sec_uid, item)
                         if item.get("_needs_author_check") else item for item in posts]
        except Exception as profile_error:
            # The signed feed is a fallback when public HTML lacks usable data.
            try:
                posts = list(self._fetch_posts(session, sec_uid))
            except Exception as feed_error:
                browser_error = None
                if _is_http_403(feed_error):
                    try:
                        posts = self._fetch_browser_posts(sec_uid)
                    except Exception as error:
                        browser_error = error
                    else:
                        feed_error = None
                if feed_error is not None:
                    browser_reason = (f"；浏览器：{_fetch_failure_reason(browser_error)}"
                                      if browser_error else "")
                    raise DouyinFetchError(
                        f"主页：{_fetch_failure_reason(profile_error)}；"
                        f"作品接口：{_fetch_failure_reason(feed_error)}{browser_reason}"
                    ) from None
        if not posts:
            raise ValueError("抖音主页及作品接口均未返回可确认的作品")
        baseline_key = "__baseline__"
        with self.state_lock:
            original_baseline = self.state.get(baseline_key)
            baseline = original_baseline if isinstance(original_baseline, dict) else {}
            first_scan = sec_uid not in baseline or not isinstance(baseline[sec_uid], list)
            if first_scan:
                baseline = dict(baseline)
                baseline[sec_uid] = [str(item.get("aweme_id")) for item in posts if item.get("aweme_id")]
                self.state[baseline_key] = baseline
                try:
                    self._save_state()
                except Exception:
                    if original_baseline is None:
                        self.state.pop(baseline_key, None)
                    else:
                        self.state[baseline_key] = original_baseline
                    raise
            known_at_start = set(baseline[sec_uid])
        for item in posts:
            post_id = str(item.get("aweme_id") or "")
            created = parse_created_at(item.get("create_time"))
            if not post_id:
                continue
            if created is not None:
                item = {**item, "create_time": created}
                if created < self.cutoff:
                    continue
            elif first_scan or post_id in known_at_start:
                # Without publish time, an initial baseline prevents old posts
                # being announced as new. New IDs on later scans are retryable.
                continue
            else:
                with self.state_lock:
                    original_first_seen = self.state.get("__first_seen__")
                    first_seen = original_first_seen if isinstance(original_first_seen, dict) else {}
                    account_seen = first_seen.get(sec_uid, {})
                    if not isinstance(account_seen, dict):
                        account_seen = {}
                    saved = account_seen.get(post_id)
                    if parse_created_at(saved) is None:
                        account_seen = {**account_seen, post_id: time.time()}
                        self.state["__first_seen__"] = {**first_seen, sec_uid: account_seen}
                        try:
                            self._save_state()
                        except Exception:
                            if original_first_seen is None:
                                self.state.pop("__first_seen__", None)
                            else:
                                self.state["__first_seen__"] = original_first_seen
                            raise
                        saved = account_seen[post_id]
                    item = {**item, "create_time": parse_created_at(saved)}
            with self.state_lock:
                seen = self.state.get(sec_uid, [])
                if isinstance(seen, list) and post_id in seen:
                    continue
                retry_record = self._post_retry_record(sec_uid, post_id)
                if retry_record.get("status") == "terminal":
                    continue
                next_retry = retry_record.get("next_retry_at")
                if isinstance(next_retry, (int, float)) and next_retry > time.time():
                    continue
            self.pool.submit((sec_uid, post_id), self._process, sec_uid, creator, item)

    def _fetch_post_detail(self, session, post_id: str) -> dict:
        api = "https://www.douyin.com/aweme/v1/web/aweme/detail/"
        params = {"aweme_id": post_id, "aid": 6383, "device_platform": "webapp"}
        url = api + "?" + urlencode(params)
        signature = asyncio.run(get_xbogus(url, {"User-Agent": USER_AGENT}))
        response = session.get(url, params={"X-Bogus": signature}, timeout=(10, 30))
        response.raise_for_status()
        data = response.json()
        detail = data.get("aweme_detail") if isinstance(data, dict) else None
        if not isinstance(detail, dict) or str(detail.get("aweme_id")) != post_id:
            raise ValueError("指定作品详情不可用")
        return detail

    def _verified_profile_post(self, session, sec_uid: str, item: dict) -> dict:
        detail = self._fetch_post_detail(session, str(item["aweme_id"]))
        author = detail.get("author")
        author_id = (author.get("sec_uid") or author.get("sec_user_id") or author.get("secUid")) if isinstance(author, dict) else None
        if str(author_id or "") != sec_uid:
            raise ValueError("主页链接作品作者无法核实")
        normalized = normalize_post(detail, sec_uid)
        if normalized is None:
            raise ValueError("主页链接作品元数据不可用")
        return normalized

    def _event(self, folder: Path, stage: str, status: str, message: str):
        if self.on_stage_event:
            try:
                self.on_stage_event(str(folder), stage, status, message)
            except Exception:
                logger.warning("抖音作品阶段事件写入失败")

    def _retry_pending_notifications(self, sec_uid: str):
        with self.state_lock:
            all_pending = self.state.get("__pending_notifications__", {})
            pending = all_pending.get(sec_uid, {}) if isinstance(all_pending, dict) else {}
            post_ids = list(pending) if isinstance(pending, dict) else []
        for post_id in post_ids:
            self._send_notification(sec_uid, post_id)

    def _send_notification(self, sec_uid: str, post_id: str):
        if not self.publish_dynamic:
            return
        key = (sec_uid, post_id)
        with self.state_lock:
            all_pending = self.state.get("__pending_notifications__", {})
            pending = all_pending.get(sec_uid, {}) if isinstance(all_pending, dict) else {}
            payload = pending.get(post_id) if isinstance(pending, dict) else None
            if not isinstance(payload, dict) or key in self.notification_inflight:
                return
            self.notification_inflight.add(key)
        try:
            accepted = self.publish_dynamic("", payload["body"], payload["images"], files=payload["files"])
            if accepted is False or accepted == 0:
                raise RuntimeError("通知未入队")
            with self.state_lock:
                pending = self.state["__pending_notifications__"][sec_uid]
                if pending.get(post_id) == payload:
                    pending.pop(post_id)
                    try:
                        self._save_state()
                    except Exception:
                        pending[post_id] = payload
                        raise
        except Exception:
            logger.warning("抖音作品通知入队失败（{}，{}），后续重试", sec_uid, post_id)
        finally:
            with self.state_lock:
                self.notification_inflight.discard(key)

    def _process(self, sec_uid: str, creator: str, item: dict):
        post_id = str(item["aweme_id"])
        safe_creator = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", creator).strip(" .")[:80] or sec_uid
        published = dt.datetime.fromtimestamp(item["create_time"], ZoneInfo("Asia/Shanghai"))
        folder = self.output_root / safe_creator / f"{safe_creator}_{published:%Y-%m-%d_%H-%M-%S}_{post_id}"
        folder.mkdir(parents=True, exist_ok=True)
        kind = "note" if item.get("_kind") == "image" or item.get("images") else "video"
        link = f"https://www.douyin.com/{kind}/{post_id}"
        text = str(item.get("desc") or "").strip()
        title = text.splitlines()[0][:80] if text else "抖音作品"
        try:
            (folder / "动态原文.md").write_text(
                f"# {title}\n\n- UP主：{creator}\n- 发布时间：{published:%Y-%m-%d %H:%M:%S}\n"
                f"- 作品链接：{link}\n\n{text or '（无文字内容）'}\n", encoding="utf-8")
            self._event(folder, "下载", "开始", "抖音作品处理中")
            if item.get("_kind") == "image" and not item.get("images"):
                item = self._resolve_post_detail(post_id)
            if item.get("images"):
                notification = self._process_images(folder, creator, title, text, item["images"], link, published)
            elif item.get("video") or item.get("_kind") == "video":
                notification = self._process_video(folder, creator, title, link, published, item)
            else:
                raise ValueError("尚不支持的抖音作品类型")
            with self.state_lock:
                original_seen = self.state.get(sec_uid)
                if not isinstance(original_seen, list):
                    original_seen = None
                seen = list(original_seen or [])
                if post_id not in seen:
                    seen.append(post_id)
                    self.state[sec_uid] = seen[-1000:]
                    retry_group = self.state.get("__post_retries__", {})
                    account_retries = retry_group.get(sec_uid) if isinstance(retry_group, dict) else None
                    original_retry = (account_retries.get(post_id)
                                      if isinstance(account_retries, dict) else None)
                    if isinstance(account_retries, dict):
                        account_retries.pop(post_id, None)
                    first_seen_group = self.state.get("__first_seen__", {})
                    first_seen = first_seen_group.get(sec_uid, {}) if isinstance(first_seen_group, dict) else {}
                    if not isinstance(first_seen, dict):
                        first_seen = {}
                    first_seen_time = first_seen.pop(post_id, None)
                    pending = None
                    if notification and self.publish_dynamic:
                        all_pending = self.state.setdefault("__pending_notifications__", {})
                        if not isinstance(all_pending, dict):
                            all_pending = self.state["__pending_notifications__"] = {}
                        pending = all_pending.setdefault(sec_uid, {})
                        if not isinstance(pending, dict):
                            pending = all_pending[sec_uid] = {}
                        pending[post_id] = {"body": notification[0], "images": list(notification[1]),
                                            "files": list(notification[2])}
                    try:
                        self._save_state()
                    except Exception:
                        if original_seen is None:
                            self.state.pop(sec_uid, None)
                        else:
                            self.state[sec_uid] = original_seen
                        if isinstance(account_retries, dict) and original_retry is not None:
                            account_retries[post_id] = original_retry
                        if first_seen_time is not None:
                            first_seen[post_id] = first_seen_time
                        if pending is not None:
                            pending.pop(post_id, None)
                        raise
            (folder / "处理状态.md").unlink(missing_ok=True)
            self._event(folder, "总结", "完成", "抖音作品处理完成")
        except Exception as exc:
            retry_record = self._record_post_failure(sec_uid, post_id, exc)
            attempts = retry_record["attempts"]
            terminal = retry_record["status"] == "terminal"
            retry_note = (
                f"自动重试已停止，共失败 {attempts} 次；请人工核对后重新处理。"
                if terminal
                else f"第 {attempts}/{POST_MAX_ATTEMPTS} 次失败，允许后续有限重试。"
            )
            (folder / "处理状态.md").write_text(
                f"# 处理状态\n\n- 失败阶段：抖音作品处理\n- 原因类别：{type(exc).__name__}\n"
                f"- 原因：{retry_record['last_error']}\n- 状态：{retry_note}\n",
                encoding="utf-8")
            self._event(folder, "总结", "失败", f"抖音作品处理失败：{type(exc).__name__}")
            logger.warning("抖音作品处理失败（{}，{}，第 {}/{} 次）：{}",
                           creator, post_id, attempts, POST_MAX_ATTEMPTS,
                           retry_record["last_error"])
            return
        if notification and self.publish_dynamic:
            self._send_notification(sec_uid, post_id)

    def _resolve_post_detail(self, post_id: str) -> dict:
        with self._session() as session:
            detail = self._fetch_post_detail(session, post_id)
        normalized = normalize_post(detail)
        if not normalized or not normalized.get("images"):
            raise ValueError("指定图文作品缺少图片详情")
        return normalized

    def _process_video(self, folder, creator, title, link, published, item):
        play_urls = (item.get("video") or {}).get("play_addr", {}).get("url_list", [])
        existing = download_video_post(link, folder, cookie=self.cookie,
                                       proxy=self.proxy_address, play_urls=play_urls)
        results = []
        processed = LiveTranscriber.process_recorded_video_parts(
            video_parts=[{"page": 1, "title": title, "video_path": existing}],
            output_dir=folder, anchor_name=creator, model_name=self.asr_model,
            language=self.language, hotwords=self.hotwords, api_key=self.api_key,
            api_base_url=self.api_base_url, api_model=self.api_model,
            speech_music_separation=self.speech_music_separation,
            speech_music_model=self.speech_music_model,
            on_final_ready=results.append)
        if not processed or len(results) != 1:
            raise RuntimeError("视频转写或总结未完成")
        result = results[0]
        return (f"{title}_完整总结\nUP主：{creator}\n类型：抖音视频\n"
                f"发布时间：{published:%Y-%m-%d %H:%M:%S}\n原动态：{link}",
                result["images"], result.get("files", ()))

    def _process_images(self, folder, creator, title, text, images, link, published):
        urls = []
        for image in images:
            if isinstance(image, str):
                urls.append(image)
                continue
            if not isinstance(image, dict):
                urls.append(None)
                continue
            url = None
            for value in (image.get("origin_image"), image.get("display_image"),
                          image.get("image"), image.get("download_url"), image):
                if isinstance(value, str):
                    candidates = [value]
                elif isinstance(value, dict):
                    candidates = value.get("url_list") or value.get("urlList") or []
                else:
                    continue
                if isinstance(candidates, list):
                    url = next((candidate for candidate in candidates
                                if isinstance(candidate, str) and allowed_media_url(candidate, IMAGE_HOSTS)), None)
                if url:
                    break
            urls.append(url)
        saved = []
        for index, url in enumerate(urls, 1):
            if not isinstance(url, str) or not allowed_media_url(url, IMAGE_HOSTS):
                continue
            cached = next((path for suffix in (".jpg", ".png", ".webp")
                           if (path := folder / f"图片_{index:03d}{suffix}").is_file()
                           and 0 < path.stat().st_size <= 20_000_000), None)
            if cached:
                saved.append(cached)
                continue
            with self._session() as session:
                session.headers.pop("Cookie", None)
                with open_trusted_media(session, url, IMAGE_HOSTS) as response:
                    response.raise_for_status()
                    content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
                    if content_type not in ("image/jpeg", "image/png", "image/webp"):
                        continue
                    suffix = ".png" if content_type == "image/png" else ".webp" if content_type == "image/webp" else ".jpg"
                    path = folder / f"图片_{index:03d}{suffix}"
                    temp = path.with_suffix(path.suffix + ".part")
                    try:
                        size = 0
                        with temp.open("wb") as handle:
                            for chunk in response.iter_content(256 * 1024):
                                size += len(chunk)
                                if size > 20_000_000:
                                    raise ValueError("单张图片超过 20 MB 上限")
                                handle.write(chunk)
                        if not size:
                            raise ValueError("图片文件为空")
                        os.replace(temp, path)
                    finally:
                        temp.unlink(missing_ok=True)
                    saved.append(path)
        if not urls or len(saved) != len(urls):
            raise RuntimeError("图文作品图片未完整下载")
        with (folder / "动态原文.md").open("a", encoding="utf-8") as handle:
            for path in saved:
                handle.write(f"\n![{path.stem}]({path.name})\n")
        image_inputs = []
        encoded_bytes = 0
        for index, path in enumerate(saved):
            size = path.stat().st_size
            if index < 8 and size <= 4_000_000 and encoded_bytes + size <= 12_000_000:
                media_type = "jpeg" if path.suffix == ".jpg" else path.suffix[1:]
                image_inputs.append(f"data:image/{media_type};base64,"
                                    + base64.b64encode(path.read_bytes()).decode("ascii"))
                encoded_bytes += size
            else:
                image_inputs.append(urls[index])
        LiveTranscriber.summarize_post(
            output_dir=folder, anchor_name=creator, title=title, text=text,
            image_urls=image_inputs, api_key=self.api_key,
            api_base_url=self.api_base_url, api_model=self.api_model, platform='抖音')
        summary = folder / "内容总结.png"
        mindmap = folder / "思维导图.png"
        if not summary.exists() or not mindmap.exists():
            raise RuntimeError("图文总结图片未生成")
        return (f"{title}_完整总结\nUP主：{creator}\n类型：抖音图文\n"
                f"发布时间：{published:%Y-%m-%d %H:%M:%S}\n原动态：{link}",
                [str(summary), str(mindmap)], ())
