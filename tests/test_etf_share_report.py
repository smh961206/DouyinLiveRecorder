import datetime as dt
from decimal import Decimal
import json
from pathlib import Path

from PIL import Image

from src.etf_share_report import CODES, DataIncomplete, ExchangeShares, ETFShareMonitor, FUNDS, SSE_CODES, TZ


class FakeResponse:
    def __init__(self, value):
        self.value = value

    def raise_for_status(self):
        pass

    def json(self):
        return self.value


class FakeSession:
    def __init__(self, value):
        self.headers = {}
        self.value = value

    def get(self, *args, **kwargs):
        return FakeResponse(self.value)


def test_szse_shares_and_quote_require_exact_day():
    session = FakeSession([{'recordcount': 2, 'data': [
        {'fund_code': '159915  ', 'size_date': '2026-12-04', 'current_size': '123,456.78'},
        {'fund_code': '159915', 'size_date': '2026-12-03', 'current_size': '123,000.00'},
    ]}])
    exchange = ExchangeShares(session)
    result = exchange.szse('159915', dt.date(2026, 12, 3), dt.date(2026, 12, 4))
    assert result[dt.date(2026, 12, 4)] == Decimal('123456.78')
    session.value = {'data': {'picupdata': [['2026-12-04', 1.1, 1.23, 1, 1.3]]}}
    assert exchange.close('159915', dt.date(2026, 12, 4)) == Decimal('1.23')
    session.value = {'data': {'picupdata': [['2026-12-03', 1.1, 1.23, 1, 1.3]]}}
    try:
        exchange.close('159915', dt.date(2026, 12, 4))
        assert False, 'must not silently use a stale price'
    except ValueError:
        pass


def test_report_image_math_and_delivery_retry(tmp_path: Path, monkeypatch):
    assert len(CODES) == 22 and len(FUNDS) == 8
    from src.live_transcription import LiveTranscriber

    def render_image(markdown_path: Path, errors: list[str]) -> None:
        assert markdown_path.is_file()
        Image.new('RGB', (1350, 2710), 'white').save(markdown_path.with_suffix('.png'))

    monkeypatch.setattr(LiveTranscriber, '_write_markdown_image', staticmethod(render_image))
    day, previous_day = dt.date(2026, 12, 4), dt.date(2026, 12, 3)
    current = {code: Decimal('20000') for code in CODES}
    previous = {code: Decimal('10000') for code in CODES}
    current['510050'] = Decimal('5000')

    class Source:
        calls = 0

        def latest_pair(self, today):
            self.calls += 1
            return day, previous_day, current, previous

        def close(self, code, date):
            return Decimal('2')

    class Publisher:
        enabled = True
        supports_result_callback = True

        def __init__(self, name):
            self.channel_name = name
            self.sent = []
            self.accept = True

        def enqueue(self, title, text, images, *, on_result=None):
            if not self.accept:
                return False
            self.sent.append((title, text, images))
            self.on_result = on_result
            return True

    bili, wechat = Publisher('B站'), Publisher('微信')
    wechat.accept = False
    source = Source()
    monitor = ETFShareMonitor([bili, wechat], tmp_path, source=source)
    assert monitor.run_once(dt.date(2026, 12, 5))
    assert len(bili.sent) == 1 and not wechat.sent
    image_path = tmp_path / '2026-12-04-final.png'
    with Image.open(image_path) as image:
        assert image.size == (1350, 2710)
    summary = json.loads((tmp_path / '2026-12-04-final.json').read_text())['summary']
    assert summary == {'total_shares_100m': '42.5', 'share_change_100m': '20.5',
                       'market_value_estimate_100m_yuan': '85',
                       'money_change_estimate_100m_yuan': '41'}
    assert ('合计：总份额 42.50 亿份，份额变化 +20.50 亿份；'
            '收盘市值估算 85.00 亿元，估算申赎金额 +41.00 亿元。') in bili.sent[0][1]
    assert '上证50：份额 -0.50 亿份，估算申赎金额 -1.00 亿元' in bili.sent[0][1]
    wechat.accept = True
    assert monitor.run_once(dt.date(2026, 12, 5))
    assert len(bili.sent) == len(wechat.sent) == 1
    assert not monitor.run_once(dt.date(2026, 12, 5))
    assert source.calls == 2
    bili.on_result('失败', 'explicit rejection')
    assert monitor.run_once(dt.date(2026, 12, 5))
    assert len(bili.sent) == 2 and len(wechat.sent) == 1


def test_sse_does_not_accept_wrong_trading_day():
    session = FakeSession({'result': [
        {'SEC_CODE': '510050', 'STAT_DATE': '2026-12-03', 'TOT_VOL': '10000'}]})
    assert ExchangeShares(session).sse(dt.date(2026, 12, 4)) == {}


def test_missing_sse_sample_stops_early_instead_of_scanning_25_days():
    class Source(ExchangeShares):
        calls = 0

        def sse(self, day):
            self.calls += 1
            return {code: Decimal('10000') for code in SSE_CODES if code != '510050'}

    source = Source(FakeSession({}))
    try:
        source.latest_pair(dt.date(2026, 12, 5))
        assert False, 'a partial exchange disclosure must be reported'
    except DataIncomplete as error:
        assert '510050' in str(error)
        assert source.calls == 1


def test_evening_publish_then_morning_correction(tmp_path):
    day = dt.date(2026, 12, 4)
    current = {code: Decimal('20000') for code in CODES}
    previous = {code: Decimal('10000') for code in CODES}

    class Source:
        calls = 0

        def latest_pair(self, today):
            self.calls += 1
            return day, day - dt.timedelta(days=1), current, previous

        def close(self, code, day):
            return Decimal('2')

    class Publisher:
        enabled = True
        channel_name = '微信'

        def __init__(self):
            self.messages = []

        def enqueue(self, title, text, images):
            self.messages.append(text)
            return True

    source, publisher = Source(), Publisher()
    monitor = ETFShareMonitor([publisher], tmp_path, source=source)
    evening = dt.datetime(2026, 12, 4, 23, 30, tzinfo=TZ)
    morning = dt.datetime(2026, 12, 5, 8, 50, tzinfo=TZ)
    assert monitor.run_once(evening.date(), now=evening)
    assert '晚间初值·次晨复核' in publisher.messages[0]
    initial_image = tmp_path / '2026-12-04-preliminary.png'
    initial_bytes = initial_image.read_bytes()
    assert not monitor.run_once(dt.date(2026, 12, 5), now=dt.datetime(2026, 12, 5, 0, 20, tzinfo=TZ))
    assert source.calls == 1
    current['510050'] += Decimal('10000')
    assert monitor.run_once(morning.date(), now=morning)
    assert len(publisher.messages) == 2 and '｜更正' in publisher.messages[1]
    assert initial_image.read_bytes() == initial_bytes
    assert (tmp_path / '2026-12-04-correction.png').is_file()
    assert not monitor.run_once(morning.date(), now=morning)


def test_morning_review_without_changes_is_pushed_once(tmp_path):
    day = dt.date(2026, 12, 4)
    current = {code: Decimal('20000') for code in CODES}
    previous = {code: Decimal('10000') for code in CODES}

    class Source:
        calls = 0

        def latest_pair(self, today):
            self.calls += 1
            return day, day - dt.timedelta(days=1), current, previous

        def close(self, code, day):
            return Decimal('2')

    class Publisher:
        enabled = True
        channel_name = '微信'

        def __init__(self):
            self.messages = []

        def enqueue(self, title, text, images):
            self.messages.append(text)
            return True

    source, publisher = Source(), Publisher()
    monitor = ETFShareMonitor([publisher], tmp_path, source=source)
    evening = dt.datetime(2026, 12, 4, 23, 30, tzinfo=TZ)
    morning = dt.datetime(2026, 12, 5, 8, 50, tzinfo=TZ)

    assert monitor.run_once(evening.date(), now=evening)
    assert monitor.run_once(morning.date(), now=morning)

    assert len(publisher.messages) == 2
    assert '晚间初值·次晨复核' in publisher.messages[0]
    assert '次晨复核·无修订' in publisher.messages[1]
    assert (tmp_path / '2026-12-04-final.png').is_file()
    state = json.loads((tmp_path / 'delivery.json').read_text())
    assert state['preliminary'] is False
    assert state['review'] == 'unchanged'
    assert state['checked_on'] == '2026-12-05'
    assert not monitor.run_once(morning.date(), now=morning)
    assert source.calls == 2


def test_legacy_reviewed_state_without_morning_push_is_recovered(tmp_path):
    day = dt.date(2026, 12, 4)
    current = {code: Decimal('20000') for code in CODES}
    previous = {code: Decimal('10000') for code in CODES}

    class Source:
        def latest_pair(self, today):
            return day, day - dt.timedelta(days=1), current, previous

        def close(self, code, day):
            return Decimal('2')

    class Publisher:
        enabled = True
        channel_name = '微信'

        def __init__(self):
            self.messages = []

        def enqueue(self, title, text, images):
            self.messages.append(text)
            return True

    publisher = Publisher()
    monitor = ETFShareMonitor([publisher], tmp_path, source=Source())
    evening = dt.datetime(2026, 12, 4, 23, 30, tzinfo=TZ)
    morning = dt.datetime(2026, 12, 5, 14, tzinfo=TZ)
    assert monitor.run_once(evening.date(), now=evening)
    state_path = tmp_path / 'delivery.json'
    legacy = json.loads(state_path.read_text())
    legacy['preliminary'] = False
    legacy['checked_on'] = '2026-12-05'
    legacy.pop('review', None)
    state_path.write_text(json.dumps(legacy), encoding='utf-8')

    assert monitor.run_once(morning.date(), now=morning)

    assert len(publisher.messages) == 2
    assert '次晨复核·无修订' in publisher.messages[1]
    recovered = json.loads(state_path.read_text())
    assert recovered['review'] == 'unchanged'
    assert recovered['checked_on'] == '2026-12-05'


def test_queued_wechat_status_is_not_mistaken_for_delivery(tmp_path):
    day = dt.date(2026, 12, 4)
    shares = {code: Decimal('10000') for code in CODES}

    class Source:
        calls = 0

        def latest_pair(self, today):
            self.calls += 1
            return day, day - dt.timedelta(days=1), shares, shares

        def close(self, code, day):
            return Decimal('1')

    class Publisher:
        enabled = True
        supports_idempotency_key = True
        channel_name = '微信'
        status = 'pending'

        def enqueue(self, title, text, images, *, idempotency_key):
            return 'queue-task-id'

        def delivery_status(self, task_id):
            assert task_id == 'queue-task-id'
            return self.status

    publisher = Publisher()
    source = Source()
    monitor = ETFShareMonitor([publisher], tmp_path, source=source)
    now = dt.datetime(2026, 12, 5, 10, tzinfo=TZ)
    assert monitor.run_once(now.date(), now=now)
    state_path = tmp_path / 'delivery.json'
    state = json.loads(state_path.read_text())
    assert state['statuses']['微信'] == 'pending'
    assert json.loads((tmp_path / 'health.json').read_text())['status'] == '已入队'
    publisher.status = 'done'
    assert not monitor.run_once(now.date(), now=now)
    assert json.loads(state_path.read_text())['statuses']['微信'] == 'done'
    assert source.calls == 1
