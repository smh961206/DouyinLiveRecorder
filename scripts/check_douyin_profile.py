"""Safely check a configured Douyin creator feed without changing monitor state."""

from __future__ import annotations

import argparse
import configparser
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.douyin_profile import fetch_profile_posts  # noqa: E402
from src.douyin_updates import (DouyinUpdateMonitor, _cookie_login_age_days, _is_http_403,  # noqa: E402
                                _fetch_failure_reason, configured_creators, douyin_profile_id)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="只读检查抖音主页作品抓取，不下载作品")
    parser.add_argument("--profile", help="指定主页 URL；默认检查 URL_config.ini 中第一个抖音主页")
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "config.ini")
    parser.add_argument("--urls", type=Path, default=ROOT / "config" / "URL_config.ini")
    args = parser.parse_args(argv)

    sec_uid = douyin_profile_id(args.profile) if args.profile else next(iter(configured_creators(args.urls)), None)
    if not sec_uid:
        print("未找到有效的抖音主页地址")
        return 2
    config = configparser.RawConfigParser()
    try:
        with args.config.open("r", encoding="utf-8-sig") as handle:
            config.read_file(handle)
        cookie = config.get("Cookie", "抖音cookie", fallback="").strip()
    except (OSError, UnicodeError, configparser.Error):
        print("Cookie 配置无法读取")
        return 2
    age = _cookie_login_age_days(cookie)
    print(f"登录态：{'已配置' if cookie else '未配置'}"
          + (f"（Cookie 中登录时间约 {age} 天前）" if age is not None else ""))

    with tempfile.TemporaryDirectory(prefix="douyin-profile-check-") as temp:
        monitor = DouyinUpdateMonitor(
            url_config_path=str(args.urls), output_root=temp, interval_seconds=30,
            asr_model="", language="zh", hotwords=[], api_key="", api_base_url="", api_model="",
            cookie=cookie, proxy_address=os.environ.get("DOUYIN_PROXY"))
        with monitor._session() as session:
            try:
                posts = fetch_profile_posts(session, sec_uid)
                posts = [monitor._verified_profile_post(session, sec_uid, item)
                         if item.get("_needs_author_check") else item for item in posts]
                print(f"主页：可核实 {len(posts)} 条作品")
                return 0
            except Exception as error:
                print(f"主页：{_fetch_failure_reason(error)}")
            try:
                posts = list(monitor._fetch_posts(session, sec_uid))
                if posts:
                    print(f"作品接口：获取 {len(posts)} 条作品")
                    return 0
                print("作品接口：返回空列表")
            except Exception as error:
                print(f"作品接口：{_fetch_failure_reason(error)}")
                if _is_http_403(error):
                    try:
                        posts = monitor._fetch_browser_posts(sec_uid)
                        print(f"浏览器：获取 {len(posts)} 条已核实作者的作品")
                        return 0
                    except Exception as browser_error:
                        print(f"浏览器：{_fetch_failure_reason(browser_error)}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
