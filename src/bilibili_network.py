"""B 站后台任务使用项目明确配置的代理，不隐式继承系统代理。"""
from __future__ import annotations

import os
from collections.abc import Iterable

import requests


def select_bilibili_proxy(address: str, enabled: bool, platforms: Iterable[str] | None,
                           extra_platforms: Iterable[str] | None) -> str | None:
    """沿用录制模块的域名关键词匹配和额外代理平台规则。"""
    address = address.strip()
    if not address:
        return None
    candidates = [*(platforms or ())] if enabled else []
    candidates.extend(extra_platforms or ())
    urls = ('https://space.bilibili.com', 'https://live.bilibili.com', 'https://api.bilibili.com')
    if any(word.strip() and word.strip() in url for word in candidates for url in urls):
        return address
    return None


def create_bilibili_session(proxy_address: str | None = None) -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    # 禁用隐式代理时仍保留用户配置的证书包，不关闭 HTTPS 校验。
    session.verify = os.environ.get('REQUESTS_CA_BUNDLE') or os.environ.get('CURL_CA_BUNDLE') or True
    if proxy_address:
        session.proxies.update({'http': proxy_address, 'https': proxy_address})
    return session
