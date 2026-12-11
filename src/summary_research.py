"""Bounded, optional external evidence for transcript summaries.

The transcript remains the primary source. Provider failures must never block a
recording summary. No credentials or raw provider response bodies are logged.
"""

from __future__ import annotations

import configparser
import datetime as dt
from decimal import Decimal, InvalidOperation
import hashlib
import importlib.util
import re
import queue
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from src.summary_response import SummaryResponseError, build_time_index
from src.utils import logger


CONFIG_PATH = Path(__file__).resolve().parent.parent / 'config' / 'config.ini'
_SEC_TICKERS: dict[str, tuple[float, dict[str, int]]] = {}
_SEC_TICKERS_LOCK = threading.Lock()
_TUSHARE_STOCKS: dict[str, tuple[float, tuple[tuple[str, str, str, str], ...]]] = {}
_TUSHARE_STOCKS_LOCK = threading.Lock()
_LONGBRIDGE_SLOT = threading.BoundedSemaphore(1)
_PROVIDER_PAUSE: dict[tuple[str, str], float] = {}
_PROVIDER_PAUSE_LOCK = threading.Lock()
_LONGBRIDGE_MISSING_WARNED = False


class FactVerdictError(SummaryResponseError):
    """A fact-check row error with a stable user-facing downgrade reason."""

    def __init__(self, detail: str, reason: str) -> None:
        super().__init__(detail)
        self.reason = reason


@dataclass(frozen=True)
class ResearchSettings:
    enabled: bool = False
    proxy_url: str = ''
    tavily_key: str = ''
    brave_key: str = ''
    sec_user_agent: str = ''
    tushare_token: str = ''
    longbridge_app_key: str = ''
    longbridge_app_secret: str = ''
    longbridge_access_token: str = ''
    tushare_realtime: bool = True
    expand_a_share_names: bool = True
    max_web_queries: int = 2
    max_symbols: int = 2
    timeout: float = 6.0
    total_timeout: float = 12.0
    stale_after_minutes: int = 20

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> 'ResearchSettings':
        parser = configparser.RawConfigParser()
        parser.read(path, encoding='utf-8-sig')

        def value(section: str, option: str, default: str = '') -> str:
            return parser.get(section, option, fallback=default).strip()

        def bounded(option: str, default: int, maximum: int) -> int:
            try:
                return min(maximum, max(0, int(value('总结检索', option, str(default)))))
            except ValueError:
                return default

        try:
            timeout = min(10.0, max(1.0, float(value('总结检索', '单次超时秒', '6'))))
        except ValueError:
            timeout = 6.0
        try:
            total_timeout = min(30.0, max(1.0, float(value('总结检索', '总检索预算秒', '12'))))
        except ValueError:
            total_timeout = 12.0
        return cls(
            enabled=value('总结检索', '启用(是/否)', '否').lower() in ('是', 'yes', 'true', '1'),
            proxy_url=value('总结检索', '代理地址'),
            tavily_key=value('Tavily', 'api_key'),
            brave_key=value('BraveSearch', 'api_key'),
            sec_user_agent=value('SEC', 'user_agent'),
            tushare_token=value('Tushare', 'token'),
            longbridge_app_key=value('Longbridge', 'app_key'),
            longbridge_app_secret=value('Longbridge', 'app_secret'),
            longbridge_access_token=value('Longbridge', 'access_token'),
            tushare_realtime=value('Tushare', '尝试盘中实时(是/否)', '是').lower() in ('是', 'yes', 'true', '1'),
            expand_a_share_names=value('Tushare', '扩展A股名称识别(是/否)', '是').lower() in ('是', 'yes', 'true', '1'),
            max_web_queries=bounded('最多网页查询数', 2, 3),
            max_symbols=bounded('最多证券数', 2, 4),
            timeout=timeout,
            total_timeout=total_timeout,
            stale_after_minutes=bounded('行情过时阈值分钟', 20, 1440),
        )


def _remaining(settings: ResearchSettings, deadline: float) -> float:
    return max(0.01, min(settings.timeout, deadline - time.monotonic()))


def _proxy_kwargs(settings: ResearchSettings) -> dict[str, str]:
    """Only use a proxy explicitly assigned to external summary research."""
    return {'proxy': settings.proxy_url} if settings.proxy_url else {}


def _quote_freshness(value: Any, settings: ResearchSettings, *,
                     local_timezone: dt.tzinfo = dt.timezone.utc,
                     now: dt.datetime | None = None) -> str:
    """A provider's last price can be yesterday's close after market hours."""
    try:
        if isinstance(value, dt.datetime):
            quoted_at = value
        elif isinstance(value, (int, float)):
            quoted_at = dt.datetime.fromtimestamp(value, dt.timezone.utc)
        else:
            quoted_at = dt.datetime.fromisoformat(str(value).strip().replace('Z', '+00:00'))
        if quoted_at.tzinfo is None:
            quoted_at = quoted_at.replace(tzinfo=local_timezone)
        fetched_at = now or dt.datetime.now(dt.timezone.utc)
        age_minutes = int((fetched_at - quoted_at.astimezone(dt.timezone.utc)).total_seconds() / 60)
        if age_minutes < -5:
            return '行情时间晚于检索时间，勿视为当前价'
        if age_minutes > settings.stale_after_minutes:
            return f'历史返回行情，距检索约 {age_minutes} 分钟，非当前价'
        return f'报价距检索约 {max(0, age_minutes)} 分钟，仍可能延迟'
    except (ValueError, OverflowError, OSError, TypeError):
        return '行情时间无法核实，勿视为当前价'


def _provider_key(name: str, credential: str) -> tuple[str, str]:
    # Never store or log a provider credential as a circuit-breaker key.
    return name, hashlib.sha256(credential.encode('utf-8')).hexdigest()


def _provider_ready(name: str, credential: str) -> bool:
    with _PROVIDER_PAUSE_LOCK:
        return time.monotonic() >= _PROVIDER_PAUSE.get(_provider_key(name, credential), 0)


def _pause_provider(name: str, credential: str, seconds: float) -> None:
    with _PROVIDER_PAUSE_LOCK:
        _PROVIDER_PAUSE[_provider_key(name, credential)] = time.monotonic() + seconds


def _provider_failure(name: str, credential: str, error: Exception) -> None:
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        if status in (401, 403, 432, 433):
            cooldown = 300.0
        elif status == 429:
            cooldown = 60.0
        elif status == 434 or status >= 500:
            cooldown = 30.0
        else:
            return
    elif isinstance(error, httpx.TransportError):
        cooldown = 30.0
    else:
        return
    _pause_provider(name, credential, cooldown)


def _http_failure_label(error: Exception) -> str:
    """Report a useful status without logging provider URLs or response bodies."""
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        hint = {432: '套餐额度限制', 433: '按量付费额度限制', 434: '内容抓取暂不可用'}.get(status)
        return f'HTTP {status}' + (f'（{hint}）' if hint else '')
    return type(error).__name__


def _longbridge_failure_label(error: Exception) -> str:
    """Expose only a fixed category and numeric code, never the SDK message."""
    kind = str(getattr(error, 'kind', ''))
    code = getattr(error, 'code', None)
    if kind not in ('ErrorKind.Other', 'ErrorKind.Http', 'ErrorKind.OAuth', 'ErrorKind.OpenApi'):
        kind = 'ErrorKind.Unknown'
    if type(code) is int and code == 401004:
        category = 'Access Token 无效或与应用凭据不匹配'
    elif kind == 'ErrorKind.Other' and any(
            marker in str(getattr(error, 'message', '')).casefold()
            for marker in ('connect', 'network', 'dns', 'resolve', 'unreachable')):
        category = '连接失败'
    elif kind == 'ErrorKind.OAuth':
        category = '认证失败'
    elif kind == 'ErrorKind.Http':
        category = '接口拒绝'
    else:
        category = 'SDK 错误'
    return f'{category}（{kind}' + (f'，code={code}' if type(code) is int else '') + '）'


# Only explicit names and exchange-qualified tickers are candidates. Unnamed
# "大盘" or arbitrary numeric levels must not be resolved to an index.
SYMBOLS: tuple[tuple[str, str, str, str], ...] = (
    ('科创50', '000688.SH', '', ''),
    ('创业板指', '399006.SZ', '', ''),
    ('上证指数', '000001.SH', '', ''),
    ('沪深300', '000300.SH', '', ''),
    ('上证50', '000016.SH', '', ''),
    ('中证A50', '930050.CSI', '', ''),
    ('中芯国际', '688981.SH', '', ''),
    ('寒武纪', '688256.SH', '', ''),
    ('海光信息', '688041.SH', '', ''),
    ('贵州茅台', '600519.SH', '', ''),
    ('英伟达', '', 'NVDA.US', 'NVDA'),
    ('苹果公司', '', 'AAPL.US', 'AAPL'),
    ('微软', '', 'MSFT.US', 'MSFT'),
    ('特斯拉', '', 'TSLA.US', 'TSLA'),
    ('腾讯控股', '', '700.HK', ''),
    ('阿里巴巴', '', '9988.HK', ''),
)


def _candidates(source: str, limit: int,
                extra: tuple[tuple[str, str, str, str], ...] = ()) -> list[tuple[str, str, str, str]]:
    matches = [(source.index(item[0]), item) for item in SYMBOLS if item[0] in source]
    for item in extra:
        name = item[0]
        first = source.find(name)
        if first < 0:
            continue
        if len(name) == 3:
            # Three-character stock names can also be ordinary speech. Demand
            # a nearby trading/financial cue instead of a global market hint.
            cues = r'股价|股票|个股|公司|证券|市值|财报|业绩|涨|跌|买入|卖出|持仓|冲高|回落'
            positions = (match.start() for match in re.finditer(re.escape(name), source))
            first = next((position for position in positions if re.search(
                cues, source[max(0, position - 10):position + len(name) + 10])), -1)
            if first < 0:
                continue
        matches.append((first, item))
    for match in re.finditer(r'(?<![A-Za-z0-9])([0-9]{6}\.(?:SH|SZ)|[0-9]{5}\.HK|[A-Z]{1,5}\.US)(?![A-Za-z0-9])', source):
        symbol = match.group(1)
        if symbol.endswith('.HK'):
            symbol = f'{int(symbol[:-3])}.HK'
        matches.append((match.start(), (symbol, symbol if symbol.endswith(('.SH', '.SZ')) else '',
                                        symbol if symbol.endswith(('.US', '.HK')) else '',
                                        symbol[:-3] if symbol.endswith('.US') else '')))
    result = []
    seen = set()
    first_positions = {}
    for position, item in sorted(matches, key=lambda match: match[0]):
        symbol = item[1] or item[2]
        if symbol not in seen:
            seen.add(symbol)
            result.append(item)
            first_positions[symbol] = position
    # The subject of a long live stream may first appear in the middle. Repeated
    # explicit mentions outrank a one-off opening remark; ties keep transcript order.
    result.sort(key=lambda item: (-source.count(item[0]) -
                                  (source.count(item[1] or item[2]) if item[0] != (item[1] or item[2]) else 0),
                                  first_positions[item[1] or item[2]]))
    if limit >= 2 and result:
        # Preserve A-share priority while reserving one slot for an explicitly
        # mentioned overseas security in mixed-market content.
        first_a_share = next((item for item in result if item[1]), None)
        first_foreign = next((item for item in result if item[2]), None)
        if first_a_share and first_foreign:
            selected = [first_a_share, first_foreign]
            selected.extend(item for item in result if item not in selected)
            return selected[:limit]
    return result[:limit]


def _tushare_stock_catalog(settings: ResearchSettings, deadline: float) -> tuple[tuple[str, str, str, str], ...]:
    """Fetch listed A-share names once a day; cache permission failures briefly."""
    with _TUSHARE_STOCKS_LOCK:
        cached = _TUSHARE_STOCKS.get(settings.tushare_token)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    if time.monotonic() >= deadline or not _provider_ready('Tushare', settings.tushare_token):
        return ()
    result: tuple[tuple[str, str, str, str], ...] = ()
    ttl = 900
    try:
        response = httpx.post(
            'https://api.tushare.pro',
            json={'api_name': 'stock_basic', 'token': settings.tushare_token,
                  'params': {'exchange': '', 'list_status': 'L'}, 'fields': 'ts_code,name'},
            timeout=min(2.0, _remaining(settings, deadline)), **_proxy_kwargs(settings),
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get('code') == 0:
            data = payload.get('data') or {}
            fields = data.get('fields') or []
            candidates = []
            for values in data.get('items') or []:
                row = dict(zip(fields, values))
                name, symbol = row.get('name'), row.get('ts_code')
                # Two-character names are too ambiguous. Three-character names
                # require a nearby trading cue when matching the transcript.
                if (isinstance(name, str) and 3 <= len(name) <= 12 and
                        isinstance(symbol, str) and re.fullmatch(r'\d{6}\.(?:SH|SZ|BJ)', symbol)):
                    candidates.append((name, symbol, '', ''))
            result = tuple(candidates)
            if result:
                ttl = 86_400
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as error:
        _provider_failure('Tushare', settings.tushare_token, error)
        if isinstance(error, httpx.HTTPError):
            ttl = 60
    with _TUSHARE_STOCKS_LOCK:
        _TUSHARE_STOCKS[settings.tushare_token] = (time.monotonic() + ttl, result)
    return result


def _queries(source: str, limit: int,
             securities: list[tuple[str, str, str, str]] | None = None) -> list[str]:
    # Prefer concrete financial claims over greetings, repetition and chat.
    # Send short excerpts, never the entire transcript.
    if limit <= 0:
        return []
    chunks = re.split(r'[。！？\n]+', re.sub(r'\*\*\d\d:\d\d:[^*]+\*\*', '', source))
    candidates: list[tuple[int, int, str, str]] = []
    seen = set()
    names = [item[0] for item in securities or []]
    for position, chunk in enumerate(chunks):
        cleaned = re.sub(r'[#<>\[\]{}]', ' ', chunk).strip(' -:，、')
        if not 10 <= len(cleaned) <= 180:
            continue
        market = re.search(r'政策|公告|财报|业绩|利率|降息|关税|ETF|指数|科创|创业板|港股|美股|股价|股票|上市|证券', cleaned, re.I)
        topic = next((name for name in names if name in cleaned), '')
        if not market and not topic:
            continue
        normalized = re.sub(r'\W+', '', cleaned).casefold()[:90]
        if normalized in seen:
            continue
        seen.add(normalized)
        score = (3 if topic else 0) + (2 if market else 0)
        score += 2 if re.search(r'发布|公布|公告|财报|业绩|政策|涨跌|上调|下调|突破|回购', cleaned) else 0
        score += 1 if re.search(r'\d', cleaned) else 0
        candidates.append((score, position, cleaned, topic or (market.group(0) if market else '')))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    chosen = []
    topics = set()
    for _, _, cleaned, topic in candidates:
        if topic and topic in topics:
            continue
        chosen.append(cleaned)
        topics.add(topic)
        if len(chosen) == limit:
            break
    if len(chosen) < limit:
        for _, _, cleaned, _ in candidates:
            if cleaned not in chosen:
                chosen.append(cleaned)
            if len(chosen) == limit:
                break
    return [f'{chunk[:100]} 股市 资料核实' for chunk in chosen]


def _url(url: Any) -> str:
    if not isinstance(url, str) or any(character in url for character in '\r\n\t <>|'):
        return ''
    parsed = urlparse(url)
    return url if parsed.scheme == 'https' and parsed.hostname and not parsed.username else ''


def _plain(value: Any, limit: int) -> str:
    """Keep third-party text on one line so it cannot impersonate a source."""
    flattened = re.sub(r'\s+', ' ', str(value or '')).strip()
    return re.sub(r'【资料\d+】', '〔网页原文编号〕', flattened)[:limit]


def _web(query: str, settings: ResearchSettings, deadline: float) -> list[str]:
    sources = []
    if (settings.tavily_key and time.monotonic() < deadline
            and _provider_ready('Tavily', settings.tavily_key)):
        try:
            response = httpx.post(
                'https://api.tavily.com/search',
                headers={'Authorization': f'Bearer {settings.tavily_key}'},
                json={'query': query, 'search_depth': 'basic', 'max_results': 2,
                      'include_answer': False, 'include_raw_content': True},
                timeout=_remaining(settings, deadline), **_proxy_kwargs(settings),
            )
            response.raise_for_status()
            for item in response.json().get('results', [])[:2]:
                url = _url(item.get('url'))
                if url:
                    raw = item.get('raw_content')
                    snippet = _plain(item.get('content'), 220)
                    content = f'检索摘要：{snippet}'
                    if raw:
                        content += f'；网页正文摘录：{_plain(raw, 400)}'
                    published_date = _plain(item.get('published_date'), 40)
                    published = f'页面日期：{published_date}' if published_date else '页面日期未提供'
                    sources.append(f"Tavily | {_plain(item.get('title'), 80)} | {url} | {published} | {content}")
        except (httpx.HTTPError, ValueError, TypeError, AttributeError) as error:
            _provider_failure('Tavily', settings.tavily_key, error)
            logger.warning('Tavily 检索失败（{}），继续生成总结', _http_failure_label(error))
    if (settings.brave_key and time.monotonic() < deadline
            and _provider_ready('Brave Search', settings.brave_key)):
        try:
            response = httpx.get(
                'https://api.search.brave.com/res/v1/web/search',
                headers={'X-Subscription-Token': settings.brave_key, 'Accept': 'application/json'},
                params={'q': query, 'count': 2}, timeout=_remaining(settings, deadline),
                **_proxy_kwargs(settings),
            )
            response.raise_for_status()
            for item in response.json().get('web', {}).get('results', [])[:2]:
                url = _url(item.get('url'))
                if url:
                    age = _plain(item.get('page_age'), 40)
                    published = f'页面时间标记：{age}' if age else '页面日期未提供'
                    sources.append(f"Brave Search | {_plain(item.get('title'), 80)} | {url} | {published} | 检索摘要：{_plain(item.get('description'), 240)}")
        except (httpx.HTTPError, ValueError, TypeError, AttributeError) as error:
            _provider_failure('Brave Search', settings.brave_key, error)
            logger.warning('Brave Search 检索失败（{}），继续生成总结', _http_failure_label(error))
    return sources


def _tushare(name: str, symbol: str, settings: ResearchSettings, deadline: float) -> str:
    if not _provider_ready('Tushare', settings.tushare_token):
        return ''
    api_name = 'index_daily' if name in {'科创50', '创业板指', '上证指数', '沪深300', '上证50', '中证A50'} else 'daily'
    if settings.tushare_realtime and symbol.endswith(('.SH', '.SZ')) and time.monotonic() < deadline:
        # Both RT endpoints require separate Tushare permissions. Fall back to
        # the latest completed daily bar if this account lacks that permission.
        realtime_api = 'rt_idx_k' if api_name == 'index_daily' else 'rt_k'
        try:
            response = httpx.post(
                'https://api.tushare.pro',
                json={'api_name': realtime_api, 'token': settings.tushare_token,
                      'params': {'ts_code': symbol},
                      'fields': 'ts_code,trade_time,close,pre_close'},
                timeout=_remaining(settings, deadline), **_proxy_kwargs(settings),
            )
            response.raise_for_status()
            payload = response.json()
            if payload.get('code') == 0:
                data = payload.get('data') or {}
                rows = data.get('items') or []
                row = next((item for item in (dict(zip(data.get('fields') or [], values))
                                             for values in rows) if item.get('ts_code') == symbol), {})
                if row.get('trade_time') and row.get('close') is not None:
                    url = ('https://tushare.pro/document/2?doc_id=403' if api_name == 'index_daily'
                           else 'https://tushare.pro/document/2?doc_id=372')
                    freshness = _quote_freshness(row['trade_time'], settings,
                                                 local_timezone=dt.timezone(dt.timedelta(hours=8)))
                    unit = '点' if api_name == 'index_daily' else '元'
                    return (f"Tushare | {name} ({symbol}) | 接口返回价 {row['close']} {unit} "
                            f"昨收 {row.get('pre_close', '未知')} | 行情时间 {row['trade_time']} "
                            f'| {freshness} | {url}')
        except (httpx.HTTPError, ValueError, TypeError, AttributeError, IndexError) as error:
            # A separately licensed RT endpoint may reject this account while
            # the completed daily data endpoint remains available.
            if not (isinstance(error, httpx.HTTPStatusError) and
                    error.response.status_code in (401, 403)):
                _provider_failure('Tushare', settings.tushare_token, error)
    if not _provider_ready('Tushare', settings.tushare_token):
        return ''
    if time.monotonic() >= deadline:
        return ''
    today = dt.datetime.now(dt.timezone.utc).date()
    try:
        response = httpx.post(
            'https://api.tushare.pro',
            json={'api_name': api_name, 'token': settings.tushare_token,
                  'params': {'ts_code': symbol, 'start_date': (today - dt.timedelta(days=20)).strftime('%Y%m%d'),
                             'end_date': (today + dt.timedelta(days=1)).strftime('%Y%m%d')},
                  'fields': 'ts_code,trade_date,close,pct_chg'},
            timeout=_remaining(settings, deadline), **_proxy_kwargs(settings),
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get('code') != 0:
            raise ValueError('provider error')
        data = payload.get('data') or {}
        fields, rows = data.get('fields') or [], data.get('items') or []
        row = max((record for record in (dict(zip(fields, values)) for values in rows)
                   if record.get('ts_code') == symbol),
                  key=lambda item: str(item.get('trade_date', '')), default=None)
        if row and row.get('trade_date') and row.get('close') is not None:
            change = f"涨跌幅 {row['pct_chg']}%" if row.get('pct_chg') is not None else '涨跌幅未返回'
            unit = '点' if api_name == 'index_daily' else '元'
            return (f"Tushare | {name} ({symbol}) | 交易日 {row['trade_date']} 收盘 {row['close']} {unit} "
                    f"{change} | 日线收盘数据，非实时行情 | "
                    'https://tushare.pro/document/2')
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as error:
        _provider_failure('Tushare', settings.tushare_token, error)
        logger.warning('Tushare 查询失败（{}，{}），继续生成总结', name, type(error).__name__)
    return ''


def _sec(name: str, ticker: str, settings: ResearchSettings, deadline: float) -> str:
    # EDGAR is a filings source, not a market quote source. Match ticker using
    # SEC's own mapping rather than guessing a CIK from a company name.
    headers = {'User-Agent': settings.sec_user_agent, 'Accept-Encoding': 'gzip, deflate'}
    if not _provider_ready('SEC', settings.sec_user_agent):
        return ''
    try:
        with _SEC_TICKERS_LOCK:
            cached = _SEC_TICKERS.get(settings.sec_user_agent)
        if cached and cached[0] > time.monotonic():
            mapping = cached[1]
        else:
            mapping_response = httpx.get('https://www.sec.gov/files/company_tickers.json',
                                         headers=headers, timeout=_remaining(settings, deadline),
                                         **_proxy_kwargs(settings))
            mapping_response.raise_for_status()
            mapping = {str(item['ticker']).upper(): int(item['cik_str'])
                       for item in mapping_response.json().values()}
            with _SEC_TICKERS_LOCK:
                _SEC_TICKERS[settings.sec_user_agent] = (time.monotonic() + 86_400, mapping)
        if ticker not in mapping:
            return ''
        if time.monotonic() >= deadline:
            return ''
        cik = f"{mapping[ticker]:010d}"
        url = f'https://data.sec.gov/submissions/CIK{cik}.json'
        response = httpx.get(url, headers=headers, timeout=_remaining(settings, deadline),
                             **_proxy_kwargs(settings))
        response.raise_for_status()
        recent = response.json().get('filings', {}).get('recent', {})
        forms = recent.get('form', [])
        dates = recent.get('filingDate', [])
        if forms and dates:
            return (f'SEC EDGAR | {name} ({ticker}) | 最近申报 {forms[0]}，提交日 {dates[0]} | '
                    f'监管文件，非实时行情 | {url}')
    except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError) as error:
        _provider_failure('SEC', settings.sec_user_agent, error)
        logger.warning('SEC 查询失败（{}，{}），继续生成总结', name, type(error).__name__)
    return ''


def _longbridge_quotes(symbols: list[tuple[str, str]], settings: ResearchSettings) -> list[str]:
    if not symbols:
        return []
    try:
        from longbridge.openapi import Config, QuoteContext  # type: ignore[import-not-found]

        config = Config.from_apikey(settings.longbridge_app_key, settings.longbridge_app_secret,
                                    settings.longbridge_access_token)
        context = QuoteContext(config)
        quotes = context.quote([symbol for _, symbol in symbols])
        names = {symbol: name for name, symbol in symbols}
        results = []
        for quote in quotes:
            symbol = str(quote.symbol)
            if symbol in names:
                timestamp = quote.timestamp
                freshness = _quote_freshness(timestamp, settings)
                if isinstance(timestamp, (int, float)):
                    timestamp = dt.datetime.fromtimestamp(timestamp, dt.timezone.utc).isoformat(timespec='seconds')
                results.append(f'Longbridge | {names[symbol]} ({symbol}) | 接口返回价 {quote.last_done} | '
                               f'行情时间 {timestamp} | {freshness}；按账户行情权限可能延迟 | '
                               'https://open.longbridge.com/docs/quote/pull/quote')
        return results
    except Exception as error:
        cooldown = 300.0 if getattr(error, 'code', None) == 401004 else 30.0
        _pause_provider('Longbridge', settings.longbridge_access_token, cooldown)
        logger.warning('Longbridge 行情查询失败：{}；继续生成总结', _longbridge_failure_label(error))
        return []


def _longbridge(symbols: list[tuple[str, str]], settings: ResearchSettings, deadline: float) -> list[str]:
    """Keep the SDK's connection attempts off the summary thread."""
    if (not symbols or time.monotonic() >= deadline or
            not _provider_ready('Longbridge', settings.longbridge_access_token)):
        return []
    global _LONGBRIDGE_MISSING_WARNED
    if importlib.util.find_spec('longbridge') is None:
        if not _LONGBRIDGE_MISSING_WARNED:
            logger.warning('Longbridge SDK 尚未安装，跳过行情补充；其他总结继续')
            _LONGBRIDGE_MISSING_WARNED = True
        return []
    # A native SDK call can outlive our wait timeout. Avoid accumulating one
    # stuck connection thread for every subsequent segment in the same stream.
    if not _LONGBRIDGE_SLOT.acquire(blocking=False):
        return []
    result: queue.Queue[list[str]] = queue.Queue(maxsize=1)

    def run() -> None:
        try:
            result.put(_longbridge_quotes(symbols, settings))
        finally:
            _LONGBRIDGE_SLOT.release()

    try:
        threading.Thread(target=run, name='summary-longbridge', daemon=True).start()
    except Exception:
        _LONGBRIDGE_SLOT.release()
        return []
    try:
        return result.get(timeout=_remaining(settings, deadline))
    except queue.Empty:
        logger.warning('Longbridge 行情查询超时，继续生成总结')
        return []


def collect_research(source: str, settings: ResearchSettings | None = None) -> str:
    """Return compact, attributed evidence; an empty string means no research."""
    settings = settings or ResearchSettings.load()
    if not settings.enabled or not source.strip():
        return ''
    deadline = time.monotonic() + settings.total_timeout
    evidence: list[str] = []
    securities = _candidates(source, settings.max_symbols)
    extra = ()
    if (settings.tushare_token and settings.expand_a_share_names
            and len(securities) < settings.max_symbols):
        extra = _tushare_stock_catalog(settings, deadline)
        securities = _candidates(source, settings.max_symbols, extra)
    longbridge_symbols = []
    for name, tushare_symbol, longbridge_symbol, ticker in securities:
        if time.monotonic() >= deadline:
            break
        if tushare_symbol and settings.tushare_token:
            item = _tushare(name, tushare_symbol, settings, deadline)
            if item:
                evidence.append(item)
        if ticker and settings.sec_user_agent and time.monotonic() < deadline:
            item = _sec(name, ticker, settings, deadline)
            if item:
                evidence.append(item)
        if longbridge_symbol:
            longbridge_symbols.append((name, longbridge_symbol))
    if all((settings.longbridge_app_key, settings.longbridge_app_secret,
            settings.longbridge_access_token)) and time.monotonic() < deadline:
        evidence.extend(_longbridge(longbridge_symbols, settings, deadline))
    if settings.tavily_key or settings.brave_key:
        for query in _queries(source, settings.max_web_queries, securities):
            if time.monotonic() >= deadline:
                break
            evidence.extend(_web(query, settings, deadline))
    evidence = list(dict.fromkeys(evidence))
    provider_counts: dict[str, int] = {}
    for item in evidence:
        provider = item.split(' | ', 1)[0]
        provider_counts[provider] = provider_counts.get(provider, 0) + 1
    logger.info('外部资料检索完成：{} 条；来源：{}', len(evidence),
                '、'.join(f'{name} {count}' for name, count in provider_counts.items()) or '无')
    if not evidence:
        return ''
    checked_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
    return f'检索时间 UTC {checked_at}。以下是外部资料摘录，仅作相关信息补充，需按来源时效判断：\n' + '\n'.join(
        f'【资料{index}】 {item}' for index, item in enumerate(evidence, 1)
    )


def append_evidence_sources(summary: str, evidence: str) -> str:
    """Attach the retrieved URL for every source marker actually used by the model."""
    if not evidence:
        return summary
    sources = {}
    for match in re.finditer(r'^【资料(\d+)】\s*(.+)$', evidence, re.MULTILINE):
        line = match.group(2)
        links = re.findall(r'https://[^\s|<>]+', line)
        url = _url(links[0]) if links else ''
        if url:
            sources[int(match.group(1))] = (line.split(' | ', 1)[0][:40], url)
    used = {int(index) for index in re.findall(r'【资料(\d+)】', summary)}
    if not used:
        return summary
    if used - sources.keys():
        from src.summary_response import SummaryResponseError

        raise SummaryResponseError('总结引用了不存在的外部资料编号')
    checked_at = re.search(r'检索时间 UTC ([^。\n]+)', evidence)
    timestamp = checked_at.group(1) if checked_at else '时间未提供'
    references = '\n'.join(
        f'- 【资料{index}】[{sources[index][0]}](<{sources[index][1]}>)，检索于 {timestamp} UTC'
        for index in sorted(used)
    )
    return summary.rstrip() + '\n\n### 外部资料来源\n\n' + references


def _spoken_citation_matches(claim: str, source_text: str, source_page: str,
                             subject: str, metric: str, wanted_value: Decimal,
                             wanted_unit: str) -> bool:
    """A decisive citation must point to the actual spoken claim on the right page."""
    citations = re.findall(r'【逐字稿\s+(?:(?:P0*(\d+)\s+))?'
                           r'(\d{2}:\d{2}:\d{2})(?:\.\d{1,3})?】', claim)
    if not citations:
        return False
    index = build_time_index(source_text, source_page=source_page)
    pages = {line.page for line in index.speech_lines}
    metric_words = _metric_words(metric)
    if not metric_words:
        return False
    expected_direction = _value_direction(claim, wanted_value, metric)
    for cited_page, stamp in citations:
        if not cited_page and len(pages) > 1:
            continue
        target_page = (cited_page.lstrip('0') or cited_page) if cited_page else (source_page.lstrip('0') or source_page)
        if not target_page and pages:
            target_page = next(iter(pages))
        for line in index.lines_at_position(target_page, stamp):
            if _fields_share_spoken_clause(
                    line.text, subject, metric_words, wanted_value, wanted_unit,
                    expected_direction):
                return True
    return False


def _metric_words(metric: str) -> set[str]:
    """Terms that genuinely identify the metric inside a spoken sentence."""
    return ({'收盘', '收盘价', '收在', '收报', '报收'} if metric in ('收盘', '收盘价') else
            {'盘中', '盘中价', '现价', '报', '价格', '成交价'}
            if metric in ('盘中价', '盘中价格', '接口返回价') else
            {'涨跌幅', '涨幅', '跌幅', '上涨', '下跌', '涨了', '跌了'}
            if metric == '涨跌幅' else set())


def _spoken_clauses(text: str) -> list[str]:
    """Split enough context boundaries to keep unrelated figures from matching."""
    return [part.strip() for part in re.split(r'[。！？；;，,]', text) if part.strip()]


_CN_DIGITS = {
    '零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4,
    '五': 5, '六': 6, '七': 7, '八': 8, '九': 9,
}
_CN_SMALL_UNITS = {'十': 10, '百': 100, '千': 1000}
_CN_LARGE_UNITS = {'万': 10_000, '亿': 100_000_000}
_AMOUNT_RE = re.compile(
    r'([+-]?)(\d+(?:[.,]\d+)?|[零〇一二两三四五六七八九十百千万亿]+)'
    r'\s*(百分点|%|％|点|元)'
)
_NEGATION_RE = re.compile(r'不|没|未|无|并非|不是|尚未|并未|否认|取消')
_UP_WORDS = re.compile(r'上涨|涨了|涨幅|上升|增加|流入|买入|走高|拉升')
_DOWN_WORDS = re.compile(r'下跌|跌了|跌幅|下降|减少|流出|卖出|走低|回落|跌破')


def _chinese_integer(value: str) -> int:
    """Parse explicit Chinese integers; reject ambiguous zero-unit shortcuts."""
    if not value or any(char not in _CN_DIGITS and char not in _CN_SMALL_UNITS
                        and char not in _CN_LARGE_UNITS for char in value):
        raise ValueError('中文数字格式无效')
    total = section = number = 0
    last_unit = 0
    zero_after_last_unit = False
    for char in value:
        if char in _CN_DIGITS:
            digit = _CN_DIGITS[char]
            zero_after_last_unit = zero_after_last_unit or (digit == 0 and last_unit > 0)
            number = digit
        elif char in _CN_SMALL_UNITS:
            unit = _CN_SMALL_UNITS[char]
            section += (number or 1) * unit
            number = 0
            last_unit = unit
            zero_after_last_unit = False
        else:
            unit = _CN_LARGE_UNITS[char]
            section += number
            number = 0
            total = (total + section) * unit if unit == 100_000_000 else total + section * unit
            section = 0
            last_unit = unit
            zero_after_last_unit = False
    if number and last_unit >= 10 and not zero_after_last_unit:
        # Common spoken form: “一百二”=120, “一万二”=12000.
        number *= last_unit // 10
    return total + section + number


def _parse_amounts(text: str) -> list[tuple[Decimal, str]]:
    amounts = []
    for sign, raw, unit in _AMOUNT_RE.findall(text):
        try:
            number = (Decimal(raw.replace(',', '')) if re.fullmatch(r'\d+(?:\.\d+)?', raw)
                      else Decimal(_chinese_integer(raw)))
        except (InvalidOperation, ValueError):
            continue
        if sign == '-':
            number = -number
        amounts.append((number, unit.replace('％', '%')))
    return amounts


def _parse_single_amount(text: str) -> tuple[Decimal, str] | None:
    match = _AMOUNT_RE.fullmatch(text.strip())
    if not match:
        return None
    amounts = _parse_amounts(text)
    return amounts[0] if len(amounts) == 1 else None


def _direction(text: str) -> str:
    matches = [(match.start(), 'up') for match in _UP_WORDS.finditer(text)]
    matches.extend((match.start(), 'down') for match in _DOWN_WORDS.finditer(text))
    return max(matches, default=(-1, ''))[1]


def _value_direction(text: str, value: Decimal, metric: str) -> str:
    if metric != '涨跌幅':
        return ''
    direction = _direction(text)
    if direction:
        return direction
    return 'down' if value < 0 else 'up' if value > 0 else ''


def _fields_share_spoken_clause(text: str, subject: str, metric_words: set[str],
                                wanted_value: Decimal, wanted_unit: str,
                                expected_direction: str = '') -> bool:
    for clause in _spoken_clauses(text):
        if subject not in clause or not any(word in clause for word in metric_words):
            continue
        if _NEGATION_RE.search(clause):
            continue
        if expected_direction and _direction(clause) != expected_direction:
            continue
        amounts = _parse_amounts(clause)
        for number, unit in amounts:
            normalized = Decimal(number)
            if expected_direction == 'down' and normalized > 0:
                normalized = -normalized
            elif expected_direction == 'up' and normalized < 0:
                normalized = abs(normalized)
            if normalized == wanted_value and unit.replace('％', '%') == wanted_unit:
                return True
    return False


def validate_fact_verdicts(summary: str, evidence: str, source_text: str = '',
                           source_page: str = '') -> None:
    """Require a field-for-field match before publishing a decisive verdict."""
    sources = {int(match.group(1)): match.group(2)
               for match in re.finditer(r'^【资料(\d+)】\s*(.+)$', evidence, re.MULTILINE)}
    for line in summary.splitlines():
        verdict_match = re.search(r'(?:^|[|：:])\s*(资料支持|资料相反)(?=\s|[|，。；;【]|$)', line)
        if not verdict_match:
            continue
        cells = [cell.strip() for cell in line.strip().strip('|').split('|')]
        if len(cells) != 7 or cells[5] not in {'资料支持', '资料相反'}:
            raise FactVerdictError(
                '事实核准必须填写口播主张、对象、指标、数值单位、日期、结论和依据七列',
                '表格字段不全',
            )
        claim, subject, metric, spoken_value, date, verdict, _reference = cells
        if (not subject or not metric or not date or not re.search(r'【逐字稿[^】]+】', claim)):
            raise FactVerdictError(
                '事实核准缺少可追溯口播、对象、指标或数据日期',
                '口播引用或字段不全',
            )
        cited_ids = [int(value) for value in re.findall(r'【资料(\d+)】', line)]
        if not cited_ids:
            raise FactVerdictError(
                '事实核准结论缺少同一行外部资料引用',
                '缺少外部资料引用',
            )
        if any(index not in sources for index in cited_ids):
            raise FactVerdictError(
                '事实核准结论引用了不存在的外部资料编号',
                '外部资料编号不存在',
            )
        cited = [sources[index] for index in cited_ids]
        parsed_value = _parse_single_amount(spoken_value)
        if parsed_value is None:
            raise FactVerdictError(
                '事实核准的数值或单位格式无效，请标待核',
                '口播数值或单位格式无效',
            )
        wanted_value, wanted_unit = parsed_value
        if subject not in claim:
            raise FactVerdictError(
                '事实核准的对象与口播主张未对应，请标待核',
                '对象与口播主张不符',
            )
        spoken_claim = re.sub(r'【(?:逐字稿|画面)[^】]*】', '', claim)
        metric_words = _metric_words(metric)
        if not metric_words:
            raise FactVerdictError(
                '事实核准的指标无法对应，请标待核',
                '口播指标无法对应结构化行情',
            )
        claim_direction = _value_direction(spoken_claim, wanted_value, metric)
        if metric == '涨跌幅' and not claim_direction:
            raise FactVerdictError(
                '事实核准缺少涨跌方向，请标待核',
                '口播缺少涨跌方向',
            )
        if not _fields_share_spoken_clause(
                spoken_claim, subject, metric_words, wanted_value, wanted_unit,
                claim_direction):
            raise FactVerdictError(
                '口播主张未对应：对象、指标、数值和单位未在同一句，请标待核',
                '口播句未同时支持对象、指标、数值和单位',
            )
        if source_text and not _spoken_citation_matches(
                claim, source_text, source_page, subject, metric, wanted_value, wanted_unit):
            raise FactVerdictError(
                '口播位置的对象、指标、数值或单位与主张不符，请标待核',
                '口播内容与主张不符',
            )
        metric_name = ('收盘' if metric in ('收盘', '收盘价') else
                       '接口返回价' if metric in ('盘中价', '盘中价格', '接口返回价') else
                       '涨跌幅' if metric == '涨跌幅' else '')
        date_match = re.search(r'20\d{2}[-/]?\d{2}[-/]?\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?', date)
        if not metric_name or not date_match:
            raise FactVerdictError(
                '事实核准指标或数据日期无法对应结构化行情，请标待核',
                '指标或日期无法对应结构化行情',
            )
        wanted_date = re.sub(r'[-/ T:]', '', date_match.group())
        matched = False
        for source in cited:
            if not source.startswith('Tushare | '):
                continue
            fields = [part.strip() for part in source.split(' | ')]
            if len(fields) < 4:
                continue
            source_name = fields[1].split(' (', 1)[0]
            if subject not in (source_name, source_name + '指数'):
                continue
            source_date = re.search(r'(?:交易日|行情时间)\s*(20\d{2}[-/]?\d{2}[-/]?\d{2}'
                                    r'(?:[ T]\d{2}:\d{2}(?::\d{2})?)?)', source)
            if not source_date or re.sub(r'[-/ T:]', '', source_date.group(1)) != wanted_date:
                continue
            quote = re.search(rf'{metric_name}\s*([+-]?\d+(?:\.\d+)?)\s*(点|元|%|％)', source)
            if not quote or quote.group(2).replace('％', '%') != wanted_unit:
                continue
            try:
                actual_value = Decimal(quote.group(1))
            except InvalidOperation:
                continue
            if (actual_value == wanted_value) == (verdict == '资料支持'):
                matched = True
                break
        if not matched:
            source_names = {
                item.split(' | ', 2)[1].split(' (', 1)[0]
                for item in cited if item.startswith('Tushare | ') and item.count(' | ') >= 2
            }
            source_dates = {
                re.sub(r'[-/ T:]', '', match.group(1))
                for item in cited
                if (match := re.search(r'(?:交易日|行情时间)\s*(20\d{2}[-/]?\d{2}[-/]?\d{2}'
                                       r'(?:[ T]\d{2}:\d{2}(?::\d{2})?)?)', item))
            }
            if not any(subject in (name, name + '指数') for name in source_names):
                raise FactVerdictError(
                    '资料不符：资料对象与口播对象不一致，请标待核',
                    '资料对象与口播不符',
                )
            if source_dates and wanted_date not in source_dates:
                raise FactVerdictError(
                    '资料不符：资料日期与口播主张不一致，请标待核',
                    '资料日期与口播不符',
                )
            raise FactVerdictError(
                '资料不符：指标、数值或单位与口播主张不一致，请标待核',
                '资料指标、数值或单位不符',
            )


def downgrade_invalid_fact_verdicts(summary: str, evidence: str,
                                    source_text: str = '', source_page: str = '') -> tuple[str, bool]:
    """Downgrade only invalid decisive rows; keep the rest of the summary."""
    available = {int(value) for value in re.findall(r'^【资料(\d+)】', evidence, re.MULTILINE)}
    lines = []
    changed = False
    for line in summary.splitlines(keepends=True):
        verdict = re.search(r'(?:^|[|：:])\s*(资料支持|资料相反)(?=\s|[|，。；;【]|$)', line)
        if verdict:
            try:
                validate_fact_verdicts(line, evidence, source_text, source_page)
            except FactVerdictError as error:
                line = line[:verdict.start(1)] + '待核' + line[verdict.end(1):]
                line = re.sub(r'【资料(\d+)】',
                              lambda match: match.group() if int(match.group(1)) in available else '（来源待核）',
                              line)
                reason = error.reason
                if line.rstrip().endswith('|'):
                    at = line.rfind('|')
                    line = line[:at] + f'（待核原因：{reason}） ' + line[at:]
                else:
                    line = line.rstrip('\n') + f'（待核原因：{reason}）' + ('\n' if line.endswith('\n') else '')
                changed = True
        lines.append(line)
    return ''.join(lines), changed


def _numeric_speech_positions(source_text: str) -> set[tuple[str, str]]:
    index = build_time_index(source_text)
    return {
        (line.page, line.start)
        for line in index.speech_lines
        if _parse_amounts(line.text)
    }


def _listed_fact_positions(rows: list[list[str]], source_text: str) -> set[tuple[str, str]]:
    index = build_time_index(source_text)
    pages_by_stamp: dict[str, set[str]] = {}
    for line in index.speech_lines:
        pages_by_stamp.setdefault(line.start, set()).add(line.page)
    listed = set()
    for row in rows:
        for page, stamp in re.findall(
                r'【逐字稿\s+(?:(?:P0*(\d+)\s+))?(\d{2}:\d{2}:\d{2})',
                row[0]):
            if page:
                listed.add((page.lstrip('0') or '0', stamp))
                continue
            candidates = pages_by_stamp.get(stamp, set())
            if len(candidates) == 1:
                listed.add((next(iter(candidates)), stamp))
    return listed


def _spoken_metric(text: str) -> str:
    if any(word in text for word in ('收盘', '收盘价', '收在', '收报', '报收')):
        return '收盘'
    if any(word in text for word in ('涨跌幅', '涨幅', '跌幅', '上涨', '下跌', '涨了', '跌了')):
        return '涨跌幅'
    if any(word in text for word in ('盘中', '盘中价', '现价', '价格', '成交价')):
        return '盘中价'
    return '指标待核对'


def _missing_numeric_fact_rows(source_text: str,
                               listed: set[tuple[str, str]]) -> list[str]:
    rows = []
    index = build_time_index(source_text)
    for line in index.speech_lines:
        key = (line.page, line.start)
        amounts = _parse_amounts(line.text)
        if key in listed or not amounts:
            continue
        number, unit = amounts[0]
        candidates = _candidates(line.text, 1)
        subject = candidates[0][0] if candidates else '对象待核对'
        metric = _spoken_metric(line.text)
        value = format(number.normalize(), 'f') + unit
        citation = f'【逐字稿 {f"P{line.page} " if line.page else ""}{line.start}】'
        claim = re.sub(r'\|', '｜', line.text).strip() + citation
        rows.append(f'| {claim} | {subject} | {metric} | {value} | 日期待核对 | '
                    '待核 | 未进行外部核准 |')
    return rows


def _insert_fact_rows(section: str, rows: list[str]) -> str:
    if not rows:
        return section
    lines = section.splitlines(keepends=True)
    separator = next((
        index for index, line in enumerate(lines)
        if re.match(r'^\s*\|?\s*:?-{3,}', line)
    ), None)
    if separator is not None:
        lines[separator + 1:separator + 1] = [row + '\n' for row in rows]
        return ''.join(lines)
    header = (
        '\n| 口播主张 | 对象 | 指标 | 数值与单位 | 数据日期 | 核准结论 | 依据 |\n'
        '|---|---|---|---|---|---|---|\n'
        + '\n'.join(rows) + '\n'
    )
    return section.rstrip() + header


def add_fact_check_coverage(summary: str, source_text: str = '') -> str:
    """Count only claim rows explicitly listed in the fact-check section."""
    heading = re.search(r'^#{2,3} 观点与数据核准[ \t]*$', summary, re.MULTILINE)
    if not heading:
        return summary
    next_heading = re.search(r'^#{1,3} ', summary[heading.end():], re.MULTILINE)
    end = heading.end() + next_heading.start() if next_heading else len(summary)
    section = summary[heading.end():end]
    section = re.sub(
        r'^本表(?:可核实)?主张 \d+ 条；已逐字段核准 \d+ 条；待核 \d+ 条(?:；核准率 \d+%)?。'
        r'(?:仅统计本表所列主张。|仅统计本表所列主张，不代表逐字稿全部观点均已被抽取。)'
        r'(?:逐字稿检测到 \d+ 个带数值口播时间点，其中 \d+ 个已列入本表。)?\n*',
        '', section, flags=re.MULTILINE,
    )
    def parsed_rows() -> list[list[str]]:
        result = []
        for line in section.splitlines():
            cells = [cell.strip() for cell in line.strip().strip('|').split('|')]
            if len(cells) == 7 and cells[5] in {'资料支持', '资料相反', '待核'}:
                result.append(cells)
        return result

    rows = parsed_rows()
    numeric = _numeric_speech_positions(source_text) if source_text else set()
    listed = _listed_fact_positions(rows, source_text) if source_text and rows else set()
    if source_text:
        section = _insert_fact_rows(
            section, _missing_numeric_fact_rows(source_text, listed))
        rows = parsed_rows()
        listed = _listed_fact_positions(rows, source_text) if rows else set()
    checked = sum(row[5] in {'资料支持', '资料相反'} for row in rows)
    rate = round(checked / len(rows) * 100) if rows else 0
    numeric_note = ''
    if numeric:
        numeric_note = (f'逐字稿检测到 {len(numeric)} 个带数值口播时间点，'
                        f'其中 {len(numeric & listed)} 个已列入本表。')
    scope = (f'\n\n本表主张 {len(rows)} 条；已逐字段核准 {checked} 条；'
             f'待核 {len(rows) - checked} 条；核准率 {rate}%。'
             '仅统计本表所列主张，不代表逐字稿全部观点均已被抽取。'
             f'{numeric_note}\n')
    return summary[:heading.end()] + scope + section.lstrip('\n') + summary[end:]


def validate_mindmap_sources(branches: list[dict[str, Any]], summary: str, evidence: str) -> None:
    """Reject source markers introduced only by the mind map."""
    summary_ids = set(re.findall(r'【资料\d+】', summary))
    evidence_ids = set(re.findall(r'^【资料\d+】', evidence, re.MULTILINE))
    pending = list(branches)
    while pending:
        node = pending.pop()
        for marker in re.findall(r'【资料\d+】', node['name']):
            if marker not in summary_ids or marker not in evidence_ids:
                raise SummaryResponseError('思维导图引用了未在总结中核实的外部资料')
        pending.extend(node.get('children', []))
