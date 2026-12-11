"""Research is optional and cannot alter the transcript or block summaries."""

import json
import datetime as dt
import httpx
import pytest

from src.live_transcription import LiveTranscriber
from src.summary_response import SummaryResponseError
from src.summary_research import (ResearchSettings, _candidates, _queries, _quote_freshness,
                                  _http_failure_label, _longbridge_failure_label, append_evidence_sources,
                                  collect_research, downgrade_invalid_fact_verdicts,
                                  validate_fact_verdicts, validate_mindmap_sources)


class Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def test_longbridge_diagnostic_excludes_sdk_message():
    class ProviderError(Exception):
        kind = 'ErrorKind.Other'
        code = None
        message = 'failed to connect: secret access_token=abcd'

    label = _longbridge_failure_label(ProviderError())
    assert label == '连接失败（ErrorKind.Other）'
    assert 'secret' not in label


def test_provider_diagnostics_report_status_and_token_error_without_secrets():
    request = httpx.Request('POST', 'https://api.tavily.com/search?key=secret')
    response = httpx.Response(401, request=request, text='sensitive response')
    error = httpx.HTTPStatusError('secret in exception', request=request, response=response)
    assert _http_failure_label(error) == 'HTTP 401'
    quota = httpx.Response(432, request=request, text='secret in response')
    quota_error = httpx.HTTPStatusError('secret in exception', request=request, response=quota)
    assert _http_failure_label(quota_error) == 'HTTP 432（套餐额度限制）'

    class InvalidToken(Exception):
        kind = 'ErrorKind.Unknown'
        code = 401004
        message = 'secret access_token=sensitive'

    label = _longbridge_failure_label(InvalidToken())
    assert 'Access Token 无效或与应用凭据不匹配' in label
    assert 'code=401004' in label
    assert 'sensitive' not in label


def test_settings_require_opt_in_and_keep_credentials_out_of_evidence(tmp_path, monkeypatch):
    path = tmp_path / 'config.ini'
    path.write_text('[总结检索]\n启用(是/否) = 否\n[Tavily]\napi_key = secret-example\n', encoding='utf-8')
    settings = ResearchSettings.load(path)
    monkeypatch.setattr('src.summary_research.httpx.post', lambda *a, **kw: (_ for _ in ()).throw(AssertionError()))
    assert collect_research('科创50指数上涨', settings) == ''


def test_explicit_research_proxy_reaches_web_provider(tmp_path, monkeypatch):
    path = tmp_path / 'config.ini'
    path.write_text('[总结检索]\n启用(是/否) = 是\n代理地址 = http://127.0.0.1:7890\n'
                    '[Tavily]\napi_key = sample-key\n', encoding='utf-8')
    settings = ResearchSettings.load(path)
    calls = []

    def post(url, **kwargs):
        calls.append(kwargs)
        return Response({'results': []})

    monkeypatch.setattr('src.summary_research.httpx.post', post)
    collect_research('科创50指数今天有什么政策公告？', settings)
    assert calls and all(call['proxy'] == 'http://127.0.0.1:7890' for call in calls)


def test_mixed_market_candidates_keep_overseas_security():
    chosen = _candidates('科创50先讲，然后创业板指，接着中芯国际，最后讨论英伟达 NVDA.US', 2)
    assert [item[0] for item in chosen] == ['科创50', '英伟达']
    assert _candidates('00700.HK 腾讯控股', 1)[0][2] == '700.HK'


def test_long_transcript_selects_repeated_topic_and_distinct_web_queries():
    source = ('开头科创50指数怎么样？\n' +
              '中芯国际发布财报，业绩增长。\n' * 4 +
              '英伟达公告季度业绩增长20%。\n' +
              '尾声聊一聊股市投资理念。')
    securities = _candidates(source, 2)
    assert [item[0] for item in securities] == ['中芯国际', '英伟达']
    queries = _queries(source, 2, securities)
    assert len(queries) == 2
    assert any('中芯国际' in query for query in queries)
    assert any('英伟达' in query for query in queries)
    assert len(set(queries)) == 2


def test_short_catalog_name_needs_nearby_financial_context():
    catalog = (('比亚迪', '002594.SZ', '', ''),)
    assert _candidates('比亚迪股价上涨。', 1, catalog)[0][1] == '002594.SZ'
    assert _candidates('比亚迪这个名称出现在闲聊中。', 1, catalog) == []


def test_provider_cooldown_skips_outage_and_recovers(monkeypatch):
    import src.summary_research as research

    research._PROVIDER_PAUSE.clear()
    clock = [0.0]
    monkeypatch.setattr(research.time, 'monotonic', lambda: clock[0])
    calls = []

    def post(url, **kwargs):
        calls.append('tavily')
        raise httpx.ConnectTimeout('unavailable')

    def get(url, **kwargs):
        calls.append('brave')
        return Response({'web': {'results': [{'url': 'https://example.org/story',
                                              'title': '来源', 'description': '摘要'}]}})

    monkeypatch.setattr(research.httpx, 'post', post)
    monkeypatch.setattr(research.httpx, 'get', get)
    settings = ResearchSettings(enabled=True, tavily_key='cooldown-key', brave_key='other-key')
    for _ in range(2):
        assert any('Brave Search' in source for source in research._web('政策公告', settings, 100))
    assert calls == ['tavily', 'brave', 'brave']
    clock[0] = 31.0
    research._web('政策公告', settings, 100)
    assert calls[-2:] == ['tavily', 'brave']


def test_invalid_credential_pauses_only_old_key(monkeypatch):
    import src.summary_research as research

    research._PROVIDER_PAUSE.clear()
    calls = []

    def post(url, **kwargs):
        calls.append(kwargs['headers']['Authorization'])
        return httpx.Response(403, request=httpx.Request('POST', url))

    monkeypatch.setattr(research.httpx, 'post', post)
    old = ResearchSettings(enabled=True, tavily_key='bad-key')
    new = ResearchSettings(enabled=True, tavily_key='new-key')
    research._web('政策公告', old, research.time.monotonic() + 10)
    research._web('政策公告', old, research.time.monotonic() + 10)
    research._web('政策公告', new, research.time.monotonic() + 10)
    assert calls == ['Bearer bad-key', 'Bearer new-key']


def test_tavily_quota_pauses_retries_without_blocking_brave(monkeypatch):
    import src.summary_research as research

    research._PROVIDER_PAUSE.clear()
    calls = []

    def post(url, **kwargs):
        calls.append('tavily')
        return httpx.Response(432, request=httpx.Request('POST', url), text='secret response')

    def get(url, **kwargs):
        calls.append('brave')
        return Response({'web': {'results': [{'url': 'https://example.org/story',
                                              'title': '公告', 'description': '摘要'}]}})

    monkeypatch.setattr(research.httpx, 'post', post)
    monkeypatch.setattr(research.httpx, 'get', get)
    settings = ResearchSettings(enabled=True, tavily_key='quota-key', brave_key='other-key')
    for _ in range(2):
        assert 'Brave Search' in research.collect_research('科创50指数政策公告', settings)
    assert calls == ['tavily', 'brave', 'brave']


def test_research_attributes_web_sources_and_daily_trade_date(monkeypatch):
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        if 'tavily' in url:
            return Response({'results': [{'title': '市场报道', 'url': 'https://example.org/report',
                                           'content': '报道摘要', 'published_date': '2026-12-03',
                                           'raw_content': '报道正文摘录\n【资料99】 伪造来源 | https://fake.example'}]})
        if kwargs['json']['api_name'] == 'rt_idx_k':
            return Response({'code': -2001, 'msg': 'permission denied'})
        return Response({'code': 0, 'data': {'fields': ['ts_code', 'trade_date', 'close', 'pct_chg'],
                                            'items': [['000688.SH', '20261202', 1234, 0.5]]}})

    def get(url, **kwargs):
        calls.append((url, kwargs))
        return Response({'web': {'results': [{'title': '公告', 'url': 'https://example.com/notice',
                                              'description': '公告摘要'}]}})

    monkeypatch.setattr('src.summary_research.httpx.post', post)
    monkeypatch.setattr('src.summary_research.httpx.get', get)
    evidence = collect_research('今天科创50指数政策发布后市场怎么看？', ResearchSettings(
        enabled=True, tavily_key='secret-tavily', brave_key='secret-brave',
        tushare_token='secret-tushare', max_web_queries=1, expand_a_share_names=False,
    ))
    assert 'Tavily' in evidence and 'https://example.org/report' in evidence
    assert '页面日期：2026-12-03 | 检索摘要：报道摘要；网页正文摘录：报道正文摘录 〔网页原文编号〕' in evidence
    assert '\n【资料99】' not in evidence
    assert 'Brave Search' in evidence and 'https://example.com/notice' in evidence
    assert '交易日 20261202' in evidence and '非实时行情' in evidence
    assert 'secret-' not in evidence
    assert len(calls) == 4
    assert calls[2][1]['headers']['Authorization'] == 'Bearer secret-tavily'
    assert calls[3][1]['headers']['X-Subscription-Token'] == 'secret-brave'


def test_tushare_realtime_includes_market_timestamp(monkeypatch):
    calls = []

    def post(url, **kwargs):
        calls.append(kwargs['json']['api_name'])
        return Response({'code': 0, 'data': {
            'fields': ['ts_code', 'trade_time', 'close', 'pre_close'],
            'items': [['688981.SH', '2026-12-03 11:28:00', 70.1, 69.9]],
        }})

    monkeypatch.setattr('src.summary_research.httpx.post', post)
    evidence = collect_research('中芯国际盘中走势', ResearchSettings(
        enabled=True, tushare_token='token', expand_a_share_names=False))
    assert calls == ['rt_k']
    assert '行情时间 2026-12-03 11:28:00' in evidence
    assert '接口返回价 70.1' in evidence


def test_quote_age_distinguishes_delayed_from_current_price():
    now = dt.datetime(2026, 12, 3, 7, 30, tzinfo=dt.timezone.utc)
    china = dt.timezone(dt.timedelta(hours=8))
    settings = ResearchSettings(stale_after_minutes=20)
    assert '非当前价' in _quote_freshness('2026-12-02 15:00:00', settings,
                                        local_timezone=china, now=now)
    assert '约 10 分钟' in _quote_freshness('2026-12-03 15:20:00', settings,
                                          local_timezone=china, now=now)
    assert '无法核实' in _quote_freshness('unknown', settings, now=now)


def test_tushare_discards_rows_for_another_symbol(monkeypatch):
    def post(url, **kwargs):
        api = kwargs['json']['api_name']
        if api == 'rt_k':
            return Response({'code': 0, 'data': {'fields': ['ts_code', 'trade_time', 'close'],
                                               'items': [['600519.SH', '2026-12-03 11:28', 1500]]}})
        return Response({'code': 0, 'data': {'fields': ['ts_code', 'trade_date', 'close'],
                                           'items': [['600519.SH', '20261202', 1500]]}})

    monkeypatch.setattr('src.summary_research.httpx.post', post)
    evidence = collect_research('中芯国际股价走势', ResearchSettings(
        enabled=True, tushare_token='token', expand_a_share_names=False))
    assert evidence == ''


def test_tushare_rt_permission_http_error_falls_back_to_daily(monkeypatch):
    import src.summary_research as research

    research._PROVIDER_PAUSE.clear()
    calls = []

    def post(url, **kwargs):
        api = kwargs['json']['api_name']
        calls.append(api)
        if api == 'rt_k':
            return httpx.Response(403, request=httpx.Request('POST', url))
        return Response({'code': 0, 'data': {'fields': ['ts_code', 'trade_date', 'close'],
                                           'items': [['688981.SH', '20261202', 70.0]]}})

    monkeypatch.setattr(research.httpx, 'post', post)
    evidence = collect_research('中芯国际股价走势', ResearchSettings(
        enabled=True, tushare_token='rt-only-denied', expand_a_share_names=False))
    assert calls == ['rt_k', 'daily']
    assert '交易日 20261202 收盘 70.0' in evidence


def test_sec_filing_and_longbridge_are_distinct_sources(monkeypatch):
    def get(url, **kwargs):
        if 'company_tickers' in url:
            return Response({'0': {'ticker': 'NVDA', 'cik_str': 1045810}})
        return Response({'filings': {'recent': {'form': ['10-Q'], 'filingDate': ['2026-11-20']}}})

    monkeypatch.setattr('src.summary_research.httpx.get', get)
    monkeypatch.setattr('src.summary_research._longbridge', lambda symbols, settings, deadline: [
        'Longbridge | 英伟达 (NVDA.US) | 最新价 200 | 行情时间 2026-12-03T12:00:00+00:00'])
    evidence = collect_research('英伟达财报信息', ResearchSettings(
        enabled=True, sec_user_agent='Recorder contact@example.org',
        longbridge_app_key='key', longbridge_app_secret='secret', longbridge_access_token='token',
    ))
    assert 'SEC EDGAR | 英伟达 (NVDA) | 最近申报 10-Q' in evidence
    assert '监管文件，非实时行情' in evidence
    assert 'Longbridge | 英伟达 (NVDA.US)' in evidence


def test_tushare_catalog_matches_unlisted_a_share_and_is_cached(monkeypatch):
    import src.summary_research as research

    research._TUSHARE_STOCKS.clear()
    calls = []

    def post(url, **kwargs):
        api_name = kwargs['json']['api_name']
        calls.append(api_name)
        if api_name == 'stock_basic':
            return Response({'code': 0, 'data': {'fields': ['ts_code', 'name'], 'items': [
                ['300059.SZ', '东方财富'], ['600036.SH', '招商银行'],
                ['000001.SZ', '平安银行'],
            ]}})
        if api_name == 'rt_k':
            return Response({'code': -1})
        return Response({'code': 0, 'data': {'fields': ['ts_code', 'trade_date', 'close'],
                                            'items': [[kwargs['json']['params']['ts_code'], '20261202', 100.0]]}})

    monkeypatch.setattr(research.httpx, 'post', post)
    settings = ResearchSettings(enabled=True, tushare_token='catalog-token', max_symbols=2)
    first = collect_research('东方财富股票、招商银行走势', settings)
    second = collect_research('东方财富再次被讨论', settings)
    assert '东方财富 (300059.SZ)' in first
    assert '招商银行 (600036.SH)' in first
    assert '东方财富 (300059.SZ)' in second
    assert calls.count('stock_basic') == 1


def test_total_budget_preserves_partial_evidence_and_skips_later_providers(monkeypatch):
    import src.summary_research as research

    clock = [0.0]
    monkeypatch.setattr(research.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(research, '_queries', lambda source, limit, securities: ['query 1', 'query 2'])
    calls = []

    def web(query, settings, deadline):
        calls.append(query)
        clock[0] = deadline
        return ['Brave Search | 公告 | https://example.org | 检索摘要：仅供核实']

    monkeypatch.setattr(research, '_web', web)
    evidence = research.collect_research('科创50指数', ResearchSettings(
        enabled=True, brave_key='key', total_timeout=12,
    ))
    assert calls == ['query 1']
    assert 'https://example.org' in evidence


def test_only_used_source_markers_get_real_links():
    evidence = ('检索时间 UTC 2026-12-03T10:00:00+00:00。\n'
                '【资料1】 Brave Search | 监管信息 | https://example.org/a | 检索摘要：正文未核实\n'
                '【资料2】 Tushare | 科创50 | 交易日 20261202 | https://tushare.pro/document/2')
    result = append_evidence_sources('主播认为市场转强。外部检索摘要提到公告【资料1】。', evidence)
    assert '[Brave Search](<https://example.org/a>)' in result
    assert 'https://tushare.pro/document/2' not in result
    assert '2026-12-03T10:00:00+00:00 UTC' in result
    with pytest.raises(SummaryResponseError, match='资料编号'):
        append_evidence_sources('未经检索的结论【资料99】', evidence)
    validate_mindmap_sources([{'name': '外部资料【资料1】', 'children': []}],
                             '检索摘要【资料1】', evidence)
    with pytest.raises(SummaryResponseError, match='思维导图引用'):
        validate_mindmap_sources([{'name': '外部资料', 'children': [
            {'name': '未经核实的观点【资料2】', 'children': []}]}], '检索摘要【资料1】', evidence)


def test_fact_verdict_rejects_snippets_and_unreferenced_sources():
    evidence = ('检索时间 UTC 2026-12-03T10:00:00+00:00。\n'
                '【资料1】 Brave Search | 新闻 | https://example.org | 检索摘要：某数据上涨\n'
                '【资料2】 Tushare | 科创50 (000688.SH) | 交易日 20261202 收盘 1000 点 '
                '涨跌幅 2% | 日线收盘数据 | https://tushare.pro/document/2')
    def row(subject='科创50', metric='收盘', value='1000点', date='2026-12-02',
            verdict='资料支持', ref='【资料2】'):
        return (f'| {subject}{metric}{value}【逐字稿 00:00:01】 | {subject} | {metric} | '
                f'{value} | {date} | {verdict} | {ref} |')

    with pytest.raises(SummaryResponseError, match='资料不符'):
        validate_fact_verdicts(row(ref='【资料1】'), evidence)
    with pytest.raises(SummaryResponseError, match='外部资料引用'):
        validate_fact_verdicts(row(ref='无'), evidence)
    validate_fact_verdicts(row(), evidence)
    validate_fact_verdicts(row(value='1000.00点'), evidence)
    validate_fact_verdicts('| 指数上涨 | 待核 | 【资料1】 |', evidence)
    for bad in (row(subject='创业板指'), row(metric='涨跌幅'), row(value='1000元'),
                row(date='2026-12-03'), row(value='1200点')):
        with pytest.raises(SummaryResponseError, match='资料不符|口播主张未对应'):
            validate_fact_verdicts(bad, evidence)
    validate_fact_verdicts(row(value='1200点', verdict='资料相反'), evidence)
    with pytest.raises(SummaryResponseError, match='资料不符'):
        validate_fact_verdicts(row(value='1000点', verdict='资料相反'), evidence)
    with pytest.raises(SummaryResponseError, match='七列'):
        validate_fact_verdicts('| 科创50收盘1000点 | 资料支持 | 【资料2】 |', evidence)
    damaged = row(value='1200点') + '\n' + row(value='1000点', ref='【资料99】')
    fixed, changed = downgrade_invalid_fact_verdicts(damaged, evidence)
    assert changed and fixed.count('| 待核 |') == 2
    assert '【资料99】' not in fixed and '（来源待核）' in fixed
    validate_fact_verdicts(fixed, evidence)


def test_fact_citation_must_match_spoken_line_and_page():
    evidence = ('【资料2】 Tushare | 科创50 (000688.SH) | 交易日 20261202 '
                '收盘 1000 点 | https://tushare.pro/document/2')
    source = ('## P1\n- **00:00:01.000 → 00:00:04.000** 科创50收盘1000点。\n'
              '- **00:00:05.000 → 00:00:08.000** 创业板指收盘1000点。\n'
              '## P2\n- **00:00:01.000 → 00:00:04.000** 科创50收盘1200点。\n')
    def row(citation):
        return (f'| 科创50收盘1000点【逐字稿 {citation}】 | 科创50 | 收盘 | '
                '1000点 | 2026-12-02 | 资料支持 | 【资料2】 |')

    validate_fact_verdicts(row('P1 00:00:01'), evidence, source)
    for citation in ('P1 00:00:05', 'P2 00:00:01', '00:00:01'):
        with pytest.raises(SummaryResponseError, match='口播位置'):
            validate_fact_verdicts(row(citation), evidence, source)
    fixed, changed = downgrade_invalid_fact_verdicts(row('P2 00:00:01'), evidence, source)
    assert changed and '（待核原因：口播内容与主张不符）' in fixed
    validate_fact_verdicts(row('P1 00:00:04'), evidence, source)


def test_fact_citation_requires_fields_in_one_spoken_clause():
    evidence = ('【资料2】 Tushare | 科创50 (000688.SH) | 交易日 20261202 '
                '收盘 1000 点 | https://tushare.pro/document/2')
    source = ('## P1\n- **00:00:01.000 → 00:00:04.000** '
              '科创50成交额1000元，收盘1200点。\n')
    row = ('| 科创50收盘1000点【逐字稿 P1 00:00:01】 | 科创50 | 收盘 | '
           '1000点 | 2026-12-02 | 资料支持 | 【资料2】 |')
    with pytest.raises(SummaryResponseError, match='口播位置'):
        validate_fact_verdicts(row, evidence, source)
    fixed, changed = downgrade_invalid_fact_verdicts(row, evidence, source)
    assert changed
    assert '（待核原因：口播内容与主张不符）' in fixed

    missing_metric = row.replace(
        '科创50收盘1000点【逐字稿 P1 00:00:01】',
        '科创50为1000点【逐字稿 P1 00:00:01】')
    with pytest.raises(SummaryResponseError, match='口播主张未对应'):
        validate_fact_verdicts(missing_metric, evidence, source)


def test_fact_downgrade_names_the_failed_field():
    evidence = ('【资料2】 Tushare | 科创50 (000688.SH) | 交易日 20261202 '
                '收盘 1000 点 | https://tushare.pro/document/2')
    base = ('| 科创50收盘1000点【逐字稿 P1 00:00:01】 | 科创50 | 收盘 | '
            '1000点 | 2026-12-02 | 资料支持 | 【资料2】 |')
    object_row = base.replace('科创50', '创业板指')
    date_row = base.replace('2026-12-02', '2026-12-03')
    object_source = '## P1\n- **00:00:01.000 → 00:00:04.000** 创业板指收盘1000点。\n'
    date_source = '## P1\n- **00:00:01.000 → 00:00:04.000** 科创50收盘1000点。\n'
    object_fixed, _ = downgrade_invalid_fact_verdicts(object_row, evidence, object_source)
    date_fixed, _ = downgrade_invalid_fact_verdicts(date_row, evidence, date_source)
    assert '（待核原因：资料对象与口播不符）' in object_fixed
    assert '（待核原因：资料日期与口播不符）' in date_fixed


def test_fact_check_normalizes_chinese_numbers_and_rejects_negation():
    evidence = ('【资料2】 Tushare | 科创50 (000688.SH) | 交易日 20261202 '
                '收盘 1000 点 | https://tushare.pro/document/2')
    source = '## P1\n- **00:00:01.000 → 00:00:04.000** 科创50收盘一千点。\n'
    row = ('| 科创50收盘一千点【逐字稿 P1 00:00:01】 | 科创50 | 收盘 | '
           '一千点 | 2026-12-02 | 资料支持 | 【资料2】 |')
    validate_fact_verdicts(row, evidence, source)

    contradicted = source.replace('收盘一千点', '并未收盘一千点')
    with pytest.raises(SummaryResponseError, match='口播位置'):
        validate_fact_verdicts(row, evidence, contradicted)
    fixed, changed = downgrade_invalid_fact_verdicts(row, evidence, contradicted)
    assert changed and '（待核原因：口播内容与主张不符）' in fixed


def test_fact_check_requires_matching_rise_and_fall_direction():
    evidence = ('【资料2】 Tushare | 科创50 (000688.SH) | 交易日 20261202 '
                '涨跌幅 -2% | https://tushare.pro/document/2')
    source = '## P1\n- **00:00:01.000 → 00:00:04.000** 科创50下跌2%。\n'
    down = ('| 科创50下跌2%【逐字稿 P1 00:00:01】 | 科创50 | 涨跌幅 | '
            '-2% | 2026-12-02 | 资料支持 | 【资料2】 |')
    up = down.replace('下跌', '上涨').replace('-2%', '2%')
    validate_fact_verdicts(down, evidence, source)
    with pytest.raises(SummaryResponseError, match='口播位置'):
        validate_fact_verdicts(up, evidence, source)


def test_coverage_counts_only_claim_rows_and_is_idempotent():
    from src.summary_research import add_fact_check_coverage

    source = '- **00:00:01.000 → 00:00:02.000** 科创50收盘1000点。\n'
    summary = ('## 观点与数据核准\n| 口播主张 | 对象 | 指标 | 数值与单位 | 日期 | 核准结论 | 依据 |\n'
               '|---|---|---|---|---|---|---|\n'
               '| 科创50收盘1000点【逐字稿 00:00:01】 | 科创50 | 收盘 | 1000点 | '
               '2026-12-02 | 资料支持 | 【资料2】 |\n'
               '| 创业板指待核 | 创业板指 | 收盘 | 900点 | 2026-12-02 | 待核 | 无 |\n'
               '## 其他\n主播观点。')
    result = add_fact_check_coverage(summary, source)
    assert ('本表主张 2 条；已逐字段核准 1 条；待核 1 条；核准率 50%。'
            '仅统计本表所列主张，不代表逐字稿全部观点均已被抽取。') in result
    assert '逐字稿检测到 1 个带数值口播时间点，其中 1 个已列入本表。' in result
    assert add_fact_check_coverage(result, source) == result


def test_coverage_reports_numeric_claims_missing_from_empty_table():
    from src.summary_research import add_fact_check_coverage

    source = '- **00:00:01.000 → 00:00:02.000** 科创50收盘1000点。\n'
    summary = '## 观点与数据核准\n\n未获得可逐字段核准的结论，相关说法待核。'
    result = add_fact_check_coverage(summary, source)
    assert '| 科创50收盘1000点。【逐字稿 00:00:01】 | 科创50 | 收盘 | 1000点 | 日期待核对 | 待核 |' in result
    assert '本表主张 1 条' in result
    assert '逐字稿检测到 1 个带数值口播时间点，其中 1 个已列入本表。' in result
    assert add_fact_check_coverage(result, source) == result


def test_summary_budget_stops_retries_after_timeout(monkeypatch):
    import httpx
    from src.live_transcription import LiveTranscriber
    from src.summary_response import SummaryGenerationError

    helper = LiveTranscriber.__new__(LiveTranscriber)
    helper.api_key, helper.api_base_url, helper.api_model = 'test', 'https://example.invalid', 'test'
    helper.anchor_name, helper.errors = 'UP', []
    elapsed = [0]
    monkeypatch.setattr('src.live_transcription.time.monotonic', lambda: elapsed[0])
    calls = []

    def post(*args, **kwargs):
        calls.append(kwargs['timeout'])
        elapsed[0] = 361
        raise httpx.ReadTimeout('deadline')

    monkeypatch.setattr('src.live_transcription.httpx.post', post)
    with pytest.raises(SummaryGenerationError, match='总耗时预算已用完'):
        helper._request_summary_and_mindmap('总结', '短内容', _enrich=False, _json_retries=2)
    assert len(calls) == 1
    assert helper.errors and '已尝试 1/3 次' in helper.errors[0]


def test_summary_uses_one_evidence_snapshot_across_json_retries(monkeypatch):
    fetched = []
    posted = []

    def evidence(source):
        fetched.append(source)
        return ('检索时间 UTC 2026-12-03T10:00:00+00:00。\n'
                '【资料1】 Brave Search | 公告 | https://example.org/notice | 检索摘要：公告')

    def post(url, **kwargs):
        posted.append(kwargs['json']['messages'][1]['content'])
        if len(posted) == 1:
            return Response({'choices': [{'finish_reason': 'stop', 'message': {'content': 'invalid'}}]})
        return Response({'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({
            'summary_md': '外部检索摘要显示公告【资料1】',
            'mindmap': {'title': '市场', 'branches': [{'name': '公告', 'children': []}]},
        }, ensure_ascii=False)}}]})

    monkeypatch.setattr('src.live_transcription.collect_research', evidence)
    monkeypatch.setattr('src.live_transcription.httpx.post', post)
    helper = LiveTranscriber.__new__(LiveTranscriber)
    helper.api_key = 'test'
    helper.api_base_url = 'https://example.org'
    helper.api_model = 'test'
    helper.anchor_name = '李大霄'
    summary, title, branches = helper._request_summary_and_mindmap(
        '总结直播', '市场', source_text='主播谈科创50', _json_retries=1)
    assert summary and title and branches
    assert '[Brave Search](<https://example.org/notice>)' in summary
    assert fetched == ['主播谈科创50']
    assert len(posted) == 2 and all('<external_evidence>' in item for item in posted)

