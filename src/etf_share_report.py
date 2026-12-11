"""每日沪深交易所 ETF 清算份额报告；只在两日、两所数据完整时发布。"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import threading
from zoneinfo import ZoneInfo

import requests

from src.utils import logger


# 固定样本，避免新上市基金引起历史口径漂移。代码是主键，简称仅用于展示。
FUNDS = {
    '上证50': [('510050', '华夏')],
    '沪深300': [('510300', '华泰柏瑞'), ('510310', '易方达'), ('510330', '华夏'),
               ('159919', '嘉实')],
    '中证500': [('510500', '南方'), ('510510', '广发')],
    '中证1000': [('512100', '南方'), ('159845', '华夏'), ('159633', '易方达')],
    '中证A50': [('563000', '易方达')],
    '中证A500': [('563360', '华泰柏瑞'), ('512050', '华夏'), ('159351', '嘉实'),
                ('159338', '国泰'), ('563800', '广发')],
    '科创50': [('588000', '华夏'), ('588080', '易方达'), ('588050', '工银'),
               ('588090', '华泰柏瑞')],
    '创业板指': [('159915', '易方达'), ('159952', '广发')],
}
CODES = {code for group in FUNDS.values() for code, _ in group}
SSE_CODES = {code for code in CODES if code[0] != '1'}
SZSE_CODES = CODES - SSE_CODES
TZ = ZoneInfo('Asia/Shanghai')
SSE_PAGE = 'https://www.sse.com.cn/market/funddata/volumn/etfvolumn/'
SZSE_PAGE = 'https://www.szse.cn/market/fund/volume/etf/index.html'


class DataIncomplete(ValueError):
    """交易所已有当日记录，但固定样本尚未全部披露。"""


def _amount(value) -> Decimal:
    try:
        amount = Decimal(str(value).replace(',', '').strip())
    except (InvalidOperation, TypeError) as error:
        raise ValueError('交易所份额字段无效') from error
    if not amount.is_finite() or amount < 0:
        raise ValueError('交易所份额字段无效')
    return amount


def _date(value) -> dt.date:
    return dt.date.fromisoformat(str(value)[:10])


class ExchangeShares:
    def __init__(self, session=None):
        self.session = session or requests.Session()
        self.session.headers.update({'User-Agent': 'Mozilla/5.0 (compatible; ETFShareReport/1.0)'})

    def sse(self, day: dt.date) -> dict[str, Decimal]:
        response = self.session.get('https://query.sse.com.cn/commonQuery.do', params={
            'isPagination': 'false', 'sqlId': 'COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L',
            'STAT_DATE': day.isoformat(),
        }, headers={'Referer': SSE_PAGE}, timeout=20)
        response.raise_for_status()
        body = response.json()
        rows = body.get('result') if isinstance(body, dict) else None
        if not isinstance(rows, list):
            raise ValueError('上交所返回结构变化')
        result = {}
        for row in rows:
            code = str(row.get('SEC_CODE', ''))
            if code in SSE_CODES and _date(row['STAT_DATE']) == day:
                if code in result:
                    raise ValueError('上交所代码重复')
                result[code] = _amount(row['TOT_VOL'])
        return result

    def szse(self, code: str, start: dt.date, end: dt.date) -> dict[dt.date, Decimal]:
        response = self.session.get('https://www.szse.cn/api/report/ShowReport/data', params={
            'SHOWTYPE': 'JSON', 'CATALOGID': 'scsj_fund_jjgm', 'TABKEY': 'tab1',
            'jjlb': 'ETF', 'txtDm': code, 'txtStart': start.isoformat(),
            'txtEnd': end.isoformat(), 'PAGENO': 1, 'PAGESIZE': 100,
        }, headers={'Referer': SZSE_PAGE}, timeout=20)
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, list) or not body or not isinstance(body[0], dict):
            raise ValueError('深交所返回结构变化')
        rows = body[0].get('data')
        if not isinstance(rows, list):
            raise ValueError('深交所返回结构变化')
        if int(body[0].get('recordcount', len(rows))) > len(rows):
            raise ValueError('深交所记录超过单页上限')
        result = {}
        for row in rows:
            # 深交所部分新披露记录的代码带尾部空格（如 "159919  "）。
            if str(row.get('fund_code', '')).strip() != code:
                continue
            day = _date(row['size_date'])
            if start <= day <= end:
                if day in result:
                    raise ValueError('深交所日期重复')
                result[day] = _amount(row['current_size'])
        return result

    def latest_pair(self, today: dt.date) -> tuple[dt.date, dt.date, dict, dict] | None:
        # 晚间即可读取当日清算份额，次日早间再获取可能修订的数据。
        end = today
        start = end - dt.timedelta(days=24)
        sh = {}
        for days_back in range(25):
            day = end - dt.timedelta(days=days_back)
            rows = self.sse(day)
            if not rows:
                continue
            missing = SSE_CODES - rows.keys()
            if missing:
                raise DataIncomplete(f'上交所 {day.isoformat()} 缺少样本代码：{",".join(sorted(missing))}')
            sh[day] = rows
            if len(sh) == 2:
                break
        if len(sh) < 2:
            return None
        sz = {code: self.szse(code, start, end) for code in SZSE_CODES}
        current_day, previous_day = sorted(sh, reverse=True)
        missing = [f'{code}@{day.isoformat()}' for code, data in sz.items()
                   for day in (current_day, previous_day) if day not in data]
        if missing:
            raise DataIncomplete('深交所缺少样本代码/日期：' + ','.join(sorted(missing)))
        return (current_day, previous_day,
                {**sh[current_day], **{code: data[current_day] for code, data in sz.items()}},
                {**sh[previous_day], **{code: data[previous_day] for code, data in sz.items()}})

    def close(self, code: str, day: dt.date) -> Decimal:
        if code in SSE_CODES:
            response = self.session.get(f'https://yunhq.sse.com.cn:32042/v1/sh1/dayk/{code}',
                params={'select': 'date,close', 'begin': '-20', 'end': '-1'},
                headers={'Referer': SSE_PAGE}, timeout=20)
            response.raise_for_status()
            body = response.json()
            rows = body.get('kline') if isinstance(body, dict) else None
            if not isinstance(rows, list):
                raise ValueError('上交所行情结构变化')
            matching = [row for row in rows if isinstance(row, list) and len(row) >= 2
                        and str(row[0]).replace('-', '') == day.strftime('%Y%m%d')]
            if len(matching) != 1:
                raise ValueError(f'{code} 缺少同日收盘价')
            price = _amount(matching[0][1])
        else:
            response = self.session.get('https://www.szse.cn/api/market/ssjjhq/getHistoryData',
                params={'cycleType': 32, 'marketId': 1, 'code': code},
                headers={'Referer': 'https://www.szse.cn/market/trend/index.html'}, timeout=20)
            response.raise_for_status()
            body = response.json()
            rows = body.get('data') if isinstance(body, dict) else None
            if isinstance(rows, dict):
                rows = rows.get('picupdata') or rows.get('data')
            if not isinstance(rows, list):
                raise ValueError('深交所行情结构变化')
            matching = [row for row in rows if isinstance(row, list) and len(row) >= 3
                        and str(row[0]).replace('-', '') == day.strftime('%Y%m%d')]
            if len(matching) != 1:
                raise ValueError(f'{code} 缺少同日收盘价')
            _, opening, closing, low, high, *_ = matching[0]
            price = _amount(closing)
            if not (_amount(low) <= min(_amount(opening), price)
                    <= max(_amount(opening), price) <= _amount(high)):
                raise ValueError('深交所行情字段顺序异常')
        if price <= 0:
            raise ValueError('收盘价无效')
        return price


def report_text(current_day, previous_day, current, previous, closes, *, preliminary=False,
                correction=False, reviewed=False) -> str:
    label = ('更正' if correction else '晚间初值·次晨复核' if preliminary else
             '次晨复核·无修订' if reviewed else '正式')
    total_shares, share_change, market_value, money_change = report_totals(current, previous, closes)
    lines = [f'主流宽基ETF份额日报｜{current_day:%Y-%m-%d}｜{label}',
             f'与 {previous_day:%Y-%m-%d} 清算份额比较；共 {len(CODES)} 只固定样本。',
             (f'合计：总份额 {total_shares:,.2f} 亿份，份额变化 {share_change:+,.2f} 亿份；'
              f'收盘市值估算 {market_value:,.2f} 亿元，估算申赎金额 {money_change:+,.2f} 亿元。')]
    for group, funds in FUNDS.items():
        delta = sum((current[code] - previous[code] for code, _ in funds), Decimal(0)) / 10000
        money = sum(((current[code] - previous[code]) * closes[code]
                     for code, _ in funds), Decimal(0)) / 10000
        lines.append(f'{group}：份额 {delta:+,.2f} 亿份，估算申赎金额 {money:+,.2f} 亿元')
    lines.append('估算申赎金额=各ETF份额变化×该ETF当日收盘价后求和；非实际现金流或资产规模涨跌。')
    lines.append('来源：上交所、深交所 ETF 规模及当日官方收盘行情；仅覆盖图中样本。')
    return '\n'.join(lines)


def report_totals(current, previous, closes) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """份额输入单位为万份；四个结果分别为亿份、亿份、亿元、亿元。"""
    total_shares = sum((current[code] for code in CODES), Decimal(0)) / 10000
    share_change = sum((current[code] - previous[code] for code in CODES), Decimal(0)) / 10000
    market_value = sum((current[code] * closes[code] for code in CODES), Decimal(0)) / 10000
    money_change = sum(((current[code] - previous[code]) * closes[code]
                        for code in CODES), Decimal(0)) / 10000
    return total_shares, share_change, market_value, money_change


def report_markdown(current_day, previous_day, current, previous, closes, *, preliminary=False,
                    correction=False, reviewed=False) -> str:
    label = ('更正数据' if correction else '晚间初值 · 次晨复核' if preliminary else
             '次晨复核 · 数据无修订' if reviewed else '已复核')
    total_shares, share_change, market_value, money_change = report_totals(current, previous, closes)
    lines = [
        '# 主流宽基 ETF 份额日报',
        '',
        f'- **份额日期：** {current_day:%Y-%m-%d}',
        f'- **对比日期：** {previous_day:%Y-%m-%d}',
        f'- **数据状态：** {label}',
        f'- **样本范围：** {len(CODES)} 只固定样本',
        '',
        '## 样本汇总',
        '',
        f'- 总份额：{total_shares:,.2f} 亿份',
        f'- 份额净变化：{share_change:+,.2f} 亿份',
        f'- 按收盘价估算的总市值：{market_value:,.2f} 亿元',
        f'- 估算净申赎金额：{money_change:+,.2f} 亿元',
        '',
        '## 分类与单只 ETF 明细',
        '',
    ]
    for group, funds in FUNDS.items():
        delta = sum((current[code] - previous[code] for code, _ in funds), Decimal(0)) / 10000
        money = sum(((current[code] - previous[code]) * closes[code]
                     for code, _ in funds), Decimal(0)) / 10000
        lines.extend([
            f'### {group}',
            '',
            f'- 分类合计：份额变化 {delta:+,.2f} 亿份；估算申赎金额 {money:+,.2f} 亿元。',
        ])
        for code, name in funds:
            change = (current[code] - previous[code]) / 10000
            value = change * closes[code]
            lines.append(
                f'- `{code}` {name}：份额变化 {change:+,.2f} 亿份；'
                f'估算申赎金额 {value:+,.2f} 亿元。')
        lines.append('')
    lines.extend([
        '## 口径说明',
        '',
        '- 仅统计上述固定样本；交易所份额以万份取得并换算为亿份。',
        '- 估算净申赎金额按各 ETF 份额变化乘以当日收盘价后汇总，不代表实际现金流。',
        '- 按收盘价估算的总市值不等同于基金净值口径的资产规模。',
        '',
        '## 数据来源',
        '',
        '- 上海证券交易所、深圳证券交易所 ETF 规模及对应交易日官方收盘行情。',
    ])
    return '\n'.join(lines)


def render_report(path: Path, current_day, previous_day, current, previous, closes, *, preliminary=False,
                  correction=False, reviewed=False) -> None:
    """Save the report as Markdown and render its PNG through the project renderer."""
    markdown_path = path.with_suffix('.md')
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text(
        report_markdown(current_day, previous_day, current, previous, closes,
                        preliminary=preliminary, correction=correction, reviewed=reviewed) + '\n',
        encoding='utf-8',
    )
    from src.live_transcription import LiveTranscriber

    errors: list[str] = []
    LiveTranscriber._write_markdown_image(markdown_path, errors)
    if errors:
        raise RuntimeError(errors[-1])


class ETFShareMonitor:
    def __init__(self, publishers, directory: Path, source=None, clock=None):
        self.publishers = publishers
        self.directory = Path(directory)
        self.source = source or ExchangeShares()
        self.clock = clock or (lambda: dt.datetime.now(TZ))
        self.stop_event = threading.Event()
        self.state_lock = threading.RLock()
        self.thread = threading.Thread(target=self._run, name='etf-share-monitor', daemon=True)

    def start(self):
        self.thread.start()
        logger.info('ETF 份额日报监控已启动，数据齐全后入队；状态见 data/etf_shares/health.json')

    def stop(self):
        self.stop_event.set()

    def _run(self):
        while not self.stop_event.is_set():
            now = self.clock().astimezone(TZ)
            fast_window = (now.hour == 23 or now.hour == 0 or
                           now.hour == 8 and now.minute >= 45 or now.hour == 9)
            try:
                self.run_once(now.date(), now=now)
            except Exception as error:
                detail = str(error) if isinstance(error, DataIncomplete) else type(error).__name__
                self._health(now, '取数失败', detail)
                logger.warning('ETF 份额日报暂未完成（{}），稍后重试', detail)
            wait = 300 if fast_window else 3600
            if now.hour == 22:
                wait = min(wait, (dt.datetime.combine(now.date(), dt.time(23), TZ) - now).total_seconds())
            elif now.hour == 8 and now.minute < 45:
                wait = min(wait, (dt.datetime.combine(now.date(), dt.time(8, 45), TZ) - now).total_seconds())
            self.stop_event.wait(max(1, wait))

    def run_once(self, today: dt.date, *, now: dt.datetime | None = None) -> bool:
        now = (now or self.clock()).astimezone(TZ)
        state_path = self.directory / 'delivery.json'
        state = json.loads(state_path.read_text('utf-8')) if state_path.exists() else {}
        enabled = [p for p in self.publishers if getattr(p, 'enabled', False)]
        if not enabled:
            logger.warning('ETF 份额日报未发送：B站和微信通知渠道均未启用')
            self._health(now, '渠道未启动', '微信推送未就绪')
            return False
        for publisher in enabled:
            task_id = state.get('tasks', {}).get(publisher.channel_name)
            lookup = getattr(publisher, 'delivery_status', None)
            if not task_id or not callable(lookup):
                continue
            actual = lookup(task_id)
            if actual and actual != state.get('statuses', {}).get(publisher.channel_name):
                with self.state_lock:
                    fresh = json.loads(state_path.read_text('utf-8'))
                    if fresh.get('date') == state.get('date') and fresh.get('fingerprint') == state.get('fingerprint'):
                        fresh.setdefault('statuses', {})[publisher.channel_name] = actual
                        self._save_state(state_path, fresh)
                        state = fresh
                if actual in ('failed', 'uncertain'):
                    logger.warning('ETF 份额日报 {} 发送状态为 {}，请人工核对', publisher.channel_name, actual)
        all_queued = all(p.channel_name in state.get('channels', []) for p in enabled)
        review_due = state.get('preliminary') and now >= dt.datetime.combine(
            dt.date.fromisoformat(state['date']) + dt.timedelta(days=1), dt.time(8, 45), TZ)
        legacy_review_missing = bool(
            all_queued and state.get('date') == (today - dt.timedelta(days=1)).isoformat()
            and state.get('preliminary') is False and state.get('checked_on') == today.isoformat()
            and 'review' not in state and not state.get('correction')
        )
        review_pending = bool(review_due or legacy_review_missing)
        if all_queued and state.get('preliminary') and not review_pending:
            return False
        if (all_queued and not review_pending and
                (state.get('date') == today.isoformat() or
                 state.get('checked_on') == today.isoformat())):
            return False
        if (all_queued and not review_pending and not state.get('preliminary') and now.hour < 23
                and state.get('date') == (today - dt.timedelta(days=1)).isoformat()):
            # 昨日已完成且已复核，在本交易日晚间新份额披露前无需重复抓取。
            return False
        self._health(now, '取数中', '正在查询沪深交易所份额')
        pair = self.source.latest_pair(today)
        if pair is None:
            self._health(now, '等待披露', '最近 25 日内没有两个完整的交易日')
            return False
        day, previous_day, current, previous = pair
        if day > today or CODES - current.keys() or CODES - previous.keys():
            raise ValueError('ETF 份额数据日或样本不完整')
        if (today - day).days > 14:
            return False
        key = day.isoformat()
        preliminary = now < dt.datetime.combine(day + dt.timedelta(days=1), dt.time(8, 45), TZ)
        if state.get('date') == key and all_queued and not review_pending:
            return False
        if state.get('date') != key:
            state = {'date': key, 'channels': []}
        self._health(now, '查询行情', f'份额日期 {key}；正在核对 22 只收盘价')
        closes = {code: self.source.close(code, day) for code in CODES}
        fingerprint = hashlib.sha256(json.dumps({
            'current': {code: str(value) for code, value in sorted(current.items())},
            'previous': {code: str(value) for code, value in sorted(previous.items())},
            'closes': {code: str(value) for code, value in sorted(closes.items())},
        }, sort_keys=True).encode()).hexdigest()
        reviewing = bool(review_pending and state.get('date') == key and all_queued)
        correction = reviewing and state.get('fingerprint') != fingerprint
        reviewed = reviewing and not correction
        if reviewing:
            # 次晨复核是一次独立推送，无论是否修订都建立新渠道队列。
            state = {'date': key, 'channels': []}
            if correction:
                state['correction'] = True
            else:
                state['review'] = 'unchanged'
        state.update(fingerprint=fingerprint, preliminary=preliminary)
        if not reviewing and not preliminary and 'review' not in state:
            state['review'] = 'direct-final'
        if reviewing:
            with self.state_lock:
                self._save_state(state_path, state)
        missing = [p for p in enabled if p.channel_name not in state['channels']]
        if not missing:
            return False
        self.directory.mkdir(parents=True, exist_ok=True)
        edition = ('correction' if correction or state.get('correction') else
                   'preliminary' if preliminary else 'final')
        image_path = self.directory / f'{key}-{edition}.png'
        data_path = self.directory / f'{key}-{edition}.json'
        render_report(image_path, day, previous_day, current, previous, closes,
                      preliminary=preliminary, correction=correction or state.get('correction', False),
                      reviewed=reviewed)
        total_shares, share_change, market_value, money_change = report_totals(current, previous, closes)
        data = {'date': key, 'previous_date': previous_day.isoformat(), 'unit': '万份',
                'close_price': {code: str(value) for code, value in closes.items()},
                'preliminary': preliminary, 'correction': correction or state.get('correction', False),
                'reviewed': reviewed,
                'summary': {'total_shares_100m': str(total_shares),
                            'share_change_100m': str(share_change),
                            'market_value_estimate_100m_yuan': str(market_value),
                            'money_change_estimate_100m_yuan': str(money_change)},
                'current': {code: str(value) for code, value in current.items()},
                'previous': {code: str(value) for code, value in previous.items()}}
        data_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        message = report_text(day, previous_day, current, previous, closes,
                              preliminary=preliminary, correction=correction or state.get('correction', False),
                              reviewed=reviewed)
        for publisher in missing:
            try:
                callback = (lambda status, detail, name=publisher.channel_name:
                            self._on_result(key, fingerprint, name, status))
                kwargs = {'on_result': callback} if getattr(publisher, 'supports_result_callback', False) else {}
                if getattr(publisher, 'supports_idempotency_key', False):
                    kwargs['idempotency_key'] = f'etf-share:{key}:{edition}:{fingerprint}'
                accepted = publisher.enqueue(f'ETF 份额日报 {key}', message, [image_path], **kwargs)
                if accepted:
                    with self.state_lock:
                        state = json.loads(state_path.read_text('utf-8')) if state_path.exists() else state
                        if state.get('date') != key:
                            state = {'date': key, 'channels': []}
                        state.update(fingerprint=fingerprint, preliminary=preliminary)
                        if correction:
                            state['correction'] = True
                        if publisher.channel_name not in state['channels']:
                            state['channels'].append(publisher.channel_name)
                        if isinstance(accepted, str) and getattr(publisher, 'delivery_status', None):
                            state.setdefault('tasks', {})[publisher.channel_name] = accepted
                            state.setdefault('statuses', {})[publisher.channel_name] = 'pending'
                        if all(p.channel_name in state['channels'] for p in enabled):
                            state['checked_on'] = today.isoformat()
                        self._save_state(state_path, state)
                    logger.info('ETF 份额日报 {} 已加入 {} 队列', key, publisher.channel_name)
            except Exception as error:
                logger.warning('ETF 份额日报 {} 入队失败（{}）', publisher.channel_name, type(error).__name__)
        self._health(now, '已入队' if state['channels'] else '入队失败',
                     f'{key}；渠道：{",".join(state["channels"]) or "无"}')
        return bool(state['channels'])

    def _health(self, now: dt.datetime, status: str, detail: str) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / 'health.json'
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps({'checked_at': now.isoformat(), 'status': status,
                                         'detail': detail}, ensure_ascii=False), encoding='utf-8')
        temporary.replace(path)

    @staticmethod
    def _save_state(path, state):
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
        temporary.replace(path)

    def _on_result(self, day: str, fingerprint: str, channel: str, status: str):
        if status != '失败':
            return
        path = self.directory / 'delivery.json'
        with self.state_lock:
            if not path.exists():
                return
            state = json.loads(path.read_text('utf-8'))
            if (state.get('date') == day and state.get('fingerprint') == fingerprint
                    and channel in state.get('channels', [])):
                state['channels'].remove(channel)
                state.pop('checked_on', None)
                self._save_state(path, state)
                logger.warning('ETF 份额日报 {} 发布失败，等待下次重试', channel)
