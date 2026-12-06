"""校验模型响应；不猜补被截断的内容，不携带原文或凭证到异常日志。"""
import json
import re
from typing import Any, Callable


class SummaryResponseError(ValueError):
    """可用有限重试恢复的响应格式问题，异常内容只能为固定描述。"""


class SummaryGenerationError(RuntimeError):
    """当前总结没有可靠结果，禁止将错误提示作为正常总结发布。"""


_TIME_REF = re.compile(
    r'【(逐字稿|画面)\s*[:：]?\s*(?:P0*(\d+)\s*)?[:：]?\s*(\d{2}:\d{2}:\d{2})】'
)
_TIMED_SPEECH = re.compile(
    r'^-\s+\*\*(\d{2}:\d{2}:\d{2})(?:\.\d+)?\s*→\s*'
    r'(\d{2}:\d{2}:\d{2})(?:\.\d+)?\*\*'
)
_FRAME_STAMP = re.compile(r'^(?:- )?\[(\d{2}:\d{2}:\d{2})\](?:\s|$)')
_DESCRIPTION_STAMP = re.compile(r'^画面描述：\[(\d{2}:\d{2}:\d{2})\]')
_MINDMAP_SCAFFOLDING = ('视频时间总结指引', '一分钟速览', '关键数据卡片',
                        '观点变化追踪', '重点片段', '疑问与待验证清单',
                        '字幕专有名词校对记录', '观点与数据核准', '外部资料来源', '主要内容')


def validate_summary_time_refs(summary: str, source: str, visual: str,
                               source_page: str = '') -> None:
    """Reject invented playback positions; checking a citation does not verify its claim."""
    source_times, visual_times = _available_time_refs(source, visual, source_page)
    for raw in re.findall(r'【(?:逐字稿|画面)[^】]*】', summary):
        error = _invalid_time_ref(raw, source_times, visual_times, source_page)
        if error:
            raise SummaryResponseError(error)


def normalize_summary_time_refs(summary: str, source: str, visual: str,
                                source_page: str = '') -> str:
    """Canonicalize only citations whose page and timestamp exist in the source."""
    source_times, visual_times = _available_time_refs(source, visual, source_page)

    def replace(match: re.Match[str]) -> str:
        raw = match.group()
        ref = _TIME_REF.fullmatch(raw)
        if not ref or _invalid_time_ref(raw, source_times, visual_times, source_page):
            return raw
        kind, page, stamp = ref.groups()
        return f'【{kind}{f" P{page}" if page else ""} {stamp}】'

    return re.sub(r'【(?:逐字稿|画面)[^】]*】', replace, summary)


def repair_summary_time_refs(summary: str, source: str, visual: str,
                             source_page: str = '') -> str:
    """Replace unsupported citations with an explicit uncertainty marker after retries."""
    source_times, visual_times = _available_time_refs(source, visual, source_page)

    def replace(match: re.Match[str]) -> str:
        raw = match.group()
        if _invalid_time_ref(raw, source_times, visual_times, source_page):
            return '（时间点待核对）'
        return raw

    return re.sub(r'【(?:逐字稿|画面)[^】]*】', replace, summary)


def video_time_guide(summary: str, source: str, visual: str = '',
                     source_page: str = '') -> str:
    """Build a segmented playback guide from verified transcript citations.

    A topic range is accepted only when its summary line cites both the first
    and last relevant speech positions. A single citation is never extended to
    the next topic or the end of the video.
    """
    source_times, _ = _available_time_refs(source, visual, source_page)
    default_page = source_page.lstrip('0') or ('0' if source_page else '')
    has_focus_section = any(
        '重点片段' in match.group(1)
        for line in summary.splitlines()
        if (match := re.match(r'^#{2,6}\s+(.+)', line))
    )
    def collect_items(focus_only: bool) -> list[tuple[str, str, str, str]]:
        heading = ''
        collected: list[tuple[str, str, str, str]] = []
        for line in summary.splitlines():
            title = re.match(r'^#{2,6}\s+(.+)', line)
            if title:
                heading = title.group(1).strip()
            if focus_only and '重点片段' not in heading:
                continue
            refs = []
            for match in _TIME_REF.finditer(line):
                kind, page, stamp = match.groups()
                page = page or default_page
                if kind == '逐字稿' and (page, stamp) in source_times:
                    refs.append((page, stamp))
            if not refs:
                continue

            page, start = refs[0]
            end = ''
            if len(refs) >= 2 and refs[-1][0] == page:
                end = refs[-1][1]
            if end and end < start:
                end = ''
            if not end and '结束时间待核对' not in line:
                continue
            # Keep the complete cited sentence. Taking only the text before the
            # first citation and slicing it at a fixed character count can cut a
            # guide item off mid-phrase.
            label_text = _TIME_REF.sub('', line).strip()
            label_text = re.sub(r'^\s*(?:[-*+]\s+|\d+[.)、]\s*)', '', label_text)
            label_text = re.sub(r'\*\*|__|`|\[[^]]*\]\([^)]*\)', '', label_text)
            label_text = label_text.replace('结束时间待核对', '')
            label = re.sub(r'\s+', ' ', label_text).strip(' ：:，,；;—-')
            sentence_end = re.search(r'[。！？!?]', label)
            if sentence_end:
                label = label[:sentence_end.end()]
            if not label or label in {'重点片段', '视频时间总结指引'}:
                label = heading
            if label:
                collected.append((page, start, end, label))
        return collected

    # Prefer explicitly designated replay highlights. Some otherwise valid
    # summaries place their verified citations in topic paragraphs instead;
    # don't discard those ranges just because a highlight heading is present.
    items = collect_items(focus_only=has_focus_section)
    if not items and has_focus_section:
        items = collect_items(focus_only=False)

    # Remove duplicate citations while keeping summary order stable.
    items = list(dict.fromkeys(items))
    by_page: dict[str, list[tuple[str, str, str]]] = {}
    for page, start, end, label in items:
        by_page.setdefault(page, []).append((start, end, label))
    lines = ['## 视频时间总结指引', '']
    if items:
        for page in sorted(by_page, key=lambda value: int(value or 0)):
            page_items = sorted(by_page[page], key=lambda item: item[0])
            for start, end, label in page_items:
                interval = f'{start}–{end}' if end else f'{start}–结束时间待核对'
                lines.append(
                    f'- {f"P{page} " if page else ""}{interval} — {label}')
    elif source_times:
        # A transcript may be fully timestamped even if the model omitted
        # usable topic citations. Report the verified transcript coverage so
        # the guide remains useful without inventing topic boundaries.
        coverage: dict[str, set[str]] = {}
        for page, stamp in source_times:
            coverage.setdefault(page, set()).add(stamp)
        for page in sorted(coverage, key=lambda value: int(value or 0)):
            stamps = sorted(coverage[page])
            if len(stamps) < 2:
                continue
            lines.append(
                f'- {f"P{page} " if page else ""}{stamps[0]}–{stamps[-1]} — '
                '本段逐字稿可核验范围；总结未提供可核对的主题起止引用。')
        if len(lines) == 2:
            lines.append('- 暂无起止时间均可核对的逐字稿片段。')
    else:
        lines.append('- 暂无起止时间均可核对的逐字稿片段。')
    return '\n'.join(lines)


def _available_time_refs(source: str, visual: str, source_page: str
                         ) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    source_times: set[tuple[str, str]] = set()
    page = source_page.lstrip('0') or ('0' if source_page else '')
    for line in source.splitlines():
        heading = re.match(r'^##\s+P(\d+)\b', line)
        if heading:
            page = heading.group(1).lstrip('0') or '0'
        speech = _TIMED_SPEECH.match(line)
        if speech:
            source_times.add((page, speech.group(1)))
            source_times.add((page, speech.group(2)))

    visual_times: set[tuple[str, str]] = set()
    page = source_page.lstrip('0') or ('0' if source_page else '')
    for line in visual.splitlines():
        heading = re.match(r'^P(\d+)\b', line)
        if heading:
            page = heading.group(1).lstrip('0') or '0'
        stamp = _FRAME_STAMP.match(line) or _DESCRIPTION_STAMP.match(line)
        if stamp:
            visual_times.add((page, stamp.group(1)))

    return source_times, visual_times


def _invalid_time_ref(raw: str, source_times: set[tuple[str, str]],
                      visual_times: set[tuple[str, str]], source_page: str) -> str:
    ref = _TIME_REF.fullmatch(raw)
    if not ref:
        return '总结时间引用格式无效'
    kind, cited_page, stamp = ref.groups()
    positions = source_times if kind == '逐字稿' else visual_times
    default_page = source_page.lstrip('0') or ('0' if source_page else '')
    if (cited_page or default_page, stamp) not in positions:
        return '总结引用的时间点不在对应材料中'
    return ''


def _mindmap_from_summary(summary: str, title: str) -> list[dict[str, Any]]:
    """Keep the existing Markdown-to-map fallback thematic and compact."""
    branches: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    overview: list[str] = []
    in_overview = False

    def label(value: str, limit: int = 28) -> str:
        value = re.sub(r'【[^】]*】|\*\*|`', '', value)
        value = re.sub(r'^\s*(?:[-*+]\s+|\d+[.、]\s*)', '', value)
        value = re.sub(r'\s+', ' ', value).strip().strip('：:。；;')
        return value[:limit].rstrip('，、；： ')

    def add_child(branch: dict[str, Any], value: str) -> None:
        point = label(value)
        children = branch['children']
        if point and point != branch['name'] and point not in {item['name'] for item in children}:
            if len(children) < 4:
                children.append({'name': point, 'children': []})

    for raw_line in summary.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        heading = re.match(r'^(#{1,4})\s+(.+?)\s*#*$', line)
        if heading:
            name = heading.group(2).strip()
            in_overview = '一分钟速览' in name
            current = None
            if (len(heading.group(1)) >= 2 and not any(word in name for word in _MINDMAP_SCAFFOLDING)
                    and len(branches) < 7):
                current = {'name': label(name, 32), 'children': []}
                if current['name']:
                    branches.append(current)
            continue
        if line.startswith('|') or line.startswith('### 外部资料来源'):
            continue
        if in_overview and line.startswith(('-', '*')) and len(overview) < 5:
            overview.append(line)
        if current is not None:
            # Each sentence is a brief leaf; timestamps and report tables are
            # evidence in the summary, not new mind-map topics.
            for sentence in re.split(r'[。；;]', line):
                if sentence.strip():
                    add_child(current, sentence)
                if len(current['children']) >= 4:
                    break

    if not branches:
        branch = {'name': '内容要点', 'children': []}
        for value in overview or summary.splitlines():
            if not value.strip().startswith('|') and not value.strip().startswith('#'):
                add_child(branch, value)
        branches = [branch] if branch['children'] else []
    return branches


def decode_summary_response(
    payload: Any,
    fallback_title: str,
    *,
    on_mindmap_fallback: Callable[[], None] | None = None,
    require_mindmap: bool = False,
) -> tuple[str, str, list]:
    if not isinstance(payload, dict):
        raise SummaryResponseError('接口响应不是对象')
    choices = payload.get('choices')
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise SummaryResponseError('接口响应缺少候选结果')
    choice = choices[0]
    if choice.get('finish_reason') == 'length':
        raise SummaryResponseError('模型输出达到长度上限，被截断')
    if choice.get('finish_reason') not in (None, 'stop'):
        raise SummaryResponseError('模型输出未正常完成')
    message = choice.get('message')
    content = message.get('content') if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise SummaryResponseError('模型返回空内容')
    content = content.strip()
    if content.startswith('```'):
        content = re.sub(r'^```(?:json)?\s*|\s*```$', '', content, flags=re.IGNORECASE).strip()
    try:
        # 兼容完整 JSON 字符串中未经转义的真实换行，保留原文；不修补引号或括号。
        result = json.loads(content, strict=False)
    except (ValueError, RecursionError):
        raise SummaryResponseError('模型 JSON 无效或不完整') from None
    if not isinstance(result, dict):
        raise SummaryResponseError('模型 JSON 顶层不是对象')
    summary = result.get('summary_md')
    mindmap = result.get('mindmap')
    if not isinstance(summary, str) or not summary.strip():
        raise SummaryResponseError('模型缺少有效总结正文')
    if (not isinstance(mindmap, dict) or not isinstance(mindmap.get('branches'), list)
            or not mindmap['branches']):
        if require_mindmap:
            raise SummaryResponseError('模型未返回有效思维导图节点')
        if on_mindmap_fallback:
            on_mindmap_fallback()
        return summary.strip(), fallback_title, _mindmap_from_summary(summary, fallback_title)
    title = mindmap.get('title', fallback_title)
    if not isinstance(title, str) or not title.strip():
        raise SummaryResponseError('思维导图标题无效')
    if require_mindmap and (len(title.strip()) > 36 or title.strip() == fallback_title
                            or any(word in title for word in _MINDMAP_SCAFFOLDING)):
        raise SummaryResponseError('思维导图中心标题不符合主题要求')
    pending = [(node, 1) for node in mindmap['branches']]
    count = 0
    while pending:
        node, depth = pending.pop()
        count += 1
        if count > 256 or depth > 8:
            raise SummaryResponseError('思维导图层级或节点过多')
        if not isinstance(node, dict) or not isinstance(node.get('name'), str) or not node['name'].strip():
            raise SummaryResponseError('思维导图节点无效')
        if require_mindmap:
            name = node['name'].strip()
            if (len(name) > 36 or name.startswith('|') or '【逐字稿' in name
                    or '【画面' in name or any(word in name for word in _MINDMAP_SCAFFOLDING)):
                raise SummaryResponseError('思维导图包含总结栏目、表格或过长节点')
        children = node.get('children', [])
        if not isinstance(children, list):
            raise SummaryResponseError('思维导图子节点无效')
        pending.extend((child, depth + 1) for child in children)
    return summary.strip(), title.strip(), mindmap['branches']
