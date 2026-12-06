"""Printed-page and front-matter lookup for the local Li Daxiao third edition."""

from __future__ import annotations

import configparser
import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / 'config/config.ini'
DEFAULT_PAGES = ROOT / 'data/books/li_daxiao_3/pages'
NUM = r'[0-9零〇一二两三四五六七八九十百]{1,8}'
RANGE = re.compile(rf'(?:第\s*)?({NUM})\s*(?:至|到|—|－|-|~|～)\s*({NUM})\s*页')
SINGLE = re.compile(rf'(?:第\s*)?({NUM})\s*页')
LIST = re.compile(rf'(?:第\s*)?({NUM}(?:\s*[、，,和]\s*{NUM})+)\s*页')
FRONT_NAMES = (
    ('推荐语', re.compile(r'推荐语')),
    ('自序（第三版）', re.compile(r'自序')),
    ('导读（第三版）', re.compile(r'导读')),
    ('序（第二版）', re.compile(r'第二版的序|(?<![\u4e00-\u9fff])序(?:\s*[（(]第二版[）)])?|序言|前言|(?:本书|原书|书中|书里|这本书)的?序')),
    ('目录', re.compile(r'目录')),
)
FRONT_NUMBER = re.compile(rf'(?:的)?\s*(?:第\s*)?({NUM})\s*页')


def _number(raw: str) -> int | None:
    if raw.isdecimal():
        return int(raw)
    digits = {'零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '三': 3,
              '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}
    if not raw or any(c not in digits and c not in '十百' for c in raw):
        return None
    result, pending = 0, 0
    for character in raw:
        if character == '百':
            result += (pending or 1) * 100
            pending = 0
        elif character == '十':
            result += (pending or 1) * 10
            pending = 0
        else:
            pending = digits[character]
    return result + pending


def mentioned_pages(source: str) -> list[int]:
    pages: set[int] = set()
    for match in RANGE.finditer(source):
        start, end = _number(match[1]), _number(match[2])
        if start and end and 1 <= start <= end <= 235 and end - start < 12:
            pages.update(range(start, end + 1))
    for match in LIST.finditer(source):
        for token in re.split(r'[、，,和\s]+', match[1]):
            number = _number(token)
            if number and 1 <= number <= 235:
                pages.add(number)
    for match in SINGLE.finditer(source):
        # “哪一页/这一页/翻一页” expresses a question or a count, not printed page 1.
        if match[1] == '一' and not match[0].startswith('第'):
            continue
        number = _number(match[1])
        if number and 1 <= number <= 235:
            pages.add(number)
    return sorted(pages)


def mentioned_front_matter(source: str) -> list[str]:
    """Return front-matter headings named in the transcript, in book order."""
    return [name for name, pattern in FRONT_NAMES if pattern.search(source)]


def _front_references(source: str, sections: list[dict]) -> tuple[list[int], str]:
    """Route '自序第2页' to the complete front-matter piece, not main text page 2."""
    found: set[int] = set()
    remaining = source
    for section in sections:
        name = section.get('name')
        pages = section.get('pdf_pages', [])
        pattern = next((p for n, p in FRONT_NAMES if n == name), None)
        if pattern is None:
            continue
        matches = list(pattern.finditer(source))
        if not matches:
            continue
        for match in matches:
            suffix = FRONT_NUMBER.match(source, match.end())
            if suffix:
                number = _number(suffix[1])
                if number and 1 <= number <= len(pages):
                    remaining = remaining[:match.start()] + ' ' * (suffix.end() - match.start()) + remaining[suffix.end():]
        found.update(pages)
    return sorted(found), remaining


def book_context(anchor_name: str, source: str, *, pages_dir: Path | None = None) -> str:
    if '李大霄' not in anchor_name and 'censensr' not in anchor_name.casefold():
        return ''
    if not source or (not mentioned_pages(source) and not mentioned_front_matter(source)):
        return ''
    # A different book explicitly identified in the same item takes precedence.
    other_titles = [name for name in re.findall(r'《([^》]{2,40})》', source)
                    if '李大霄投资战略' not in name]
    if other_titles and '李大霄投资战略' not in source:
        return ''
    if pages_dir is None:
        config = configparser.RawConfigParser()
        config.read(CONFIG, encoding='utf-8-sig')
        setting = config.get('书籍资料', '原书页码目录', fallback='data/books/li_daxiao_3/pages').strip()
        pages_dir = Path(setting).expanduser()
        if not pages_dir.is_absolute():
            pages_dir = ROOT / pages_dir
    if not (pages_dir / 'manifest.json').is_file():
        return ''
    manifest = json.loads((pages_dir / 'manifest.json').read_text(encoding='utf-8'))
    front_pages, remaining = _front_references(source, manifest.get('front_matter', []))
    selected: list[str] = []
    for pdf_page in front_pages:
        page = pages_dir / 'front' / f'{pdf_page:04d}.md'
        if page.is_file():
            selected.append(page.read_text(encoding='utf-8'))
    articles = manifest.get('articles', [])
    seen: set[int] = set()
    for number in mentioned_pages(remaining):
        article = next((item for item in articles
                        if item['start'] <= number <= item['end']), None)
        start, end = ((article['start'], article['end']) if article else (number, number))
        if start in seen:
            continue
        seen.add(start)
        content = [f"原书文章：《{article['title']}》（书第 {start}—{end} 页）"] if article else []
        for book_page in range(start, end + 1):
            page = pages_dir / f'{book_page:04d}.md'
            if page.is_file():
                content.append(page.read_text(encoding='utf-8'))
        if len(content) > (1 if article else 0):
            selected.append('\n\n'.join(content))
    # Keep complete articles; if the prompt budget is reached, omit the next whole article.
    kept: list[str] = []
    size = 0
    for page in selected:
        if size + len(page) > 50000:
            kept.append('（其余已匹配的原书文章超出本次输入长度，未提供模型。）')
            break
        kept.append(page)
        size += len(page) + 2
    return '\n\n'.join(kept)
