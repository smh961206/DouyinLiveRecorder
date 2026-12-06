"""OCR the scanned third edition, including front matter, one UTF-8 file per PDF page.

Run: python3 scripts/index_book.py --pdf data/books/li_daxiao_3/source.pdf
The macOS Vision framework performs OCR locally; the output is not sent online.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PDF = ROOT / 'data/books/li_daxiao_3/source.pdf'
DEFAULT_OUTPUT = ROOT / 'data/books/li_daxiao_3/pages'
DEFAULT_OCR = ROOT / 'data/books/li_daxiao_3/ocr.jsonl'
FRONT_SECTIONS = (
    ('封面与版权', 1, 3),
    ('推荐语', 4, 4),
    ('自序（第三版）', 5, 8),
    ('导读（第三版）', 9, 13),
    ('序（第二版）', 14, 17),
    ('目录', 18, 22),
)

# Divider and subsection title pages are absent from the table of contents.
DIVIDERS = {1: '第一部分导语', 33: '第二部分导语', 49: '第三部分导语',
            93: '第五部分导语', 95: '2007—2023 年股市观点摘录',
            143: '2024 年 2 月—10 月股市观点摘录'}


def _articles(pages: dict[int, dict]) -> list[dict]:
    """Build printed-page article spans from the book's table of contents."""
    starts = dict(DIVIDERS)
    for pdf_page in range(18, 23):
        lines = pages[pdf_page]['lines']
        for index, line in enumerate(lines):
            match = re.search(r'(?:/|／|\b1\s+)\s*(\d{2,3})\s*$', line)
            if not match:
                continue
            number = int(match[1])
            if not 3 <= number <= 234:
                continue
            title = line[:match.start()].strip(' ，,:：./') or (lines[index - 1].strip() if index else '')
            if not title or number in starts:
                raise ValueError(f'目录第 {pdf_page} 页的文章起点异常：{number} {title}')
            starts[number] = title
    if len(starts) < 90 or 234 not in starts:
        raise ValueError('目录文章起点不完整，无法建立整篇索引')
    numbers = sorted(starts)
    return [{'title': starts[start], 'start': start,
             'end': (numbers[index + 1] - 1 if index + 1 < len(numbers) else 235)}
            for index, start in enumerate(numbers)]


def _front_section(pdf_page: int) -> tuple[str, int, int]:
    return next(section for section in FRONT_SECTIONS if section[1] <= pdf_page <= section[2])


def build_index(ocr_jsonl: Path, output: Path, source_pdf: Path) -> list[int]:
    records = [json.loads(line) for line in ocr_jsonl.read_text(encoding='utf-8').splitlines() if line.strip()]
    pages = {int(record['pdf_page']): record for record in records}
    if len(pages) != len(records) or set(pages) != set(range(1, 258)):
        raise ValueError(f'识别页码不完整：缺少 PDF 第 {sorted(set(range(1, 258)) - set(pages))[:15]} 页，或存在重复页')
    empty_pages = [n for n in sorted(pages) if not ''.join(pages[n]['lines']).strip()]
    if any(str(pages[n]['book_page']) != str(n - 22) for n in range(23, 258)):
        raise ValueError('PDF 页码与书页码对应关系异常')
    articles = _articles(pages)

    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='.book-pages-', dir=output.parent))
    try:
        (staging / 'front').mkdir()
        for pdf_page in range(1, 23):
            record = pages[pdf_page]
            name, start, end = _front_section(pdf_page)
            label = (f'{name}第 {pdf_page - start + 1} 页' if start != end else name)
            if pdf_page in empty_pages:
                continue
            body = '\n'.join(line.strip() for line in record['lines'] if line.strip())
            (staging / 'front' / f'{pdf_page:04d}.md').write_text(
                f'# 《李大霄投资战略》第三版 · {label}\n\n'
                f'PDF 第 {pdf_page} 页；原书前置篇章“{name}”，'
                '以下为扫描件 OCR 文字，引用前核对原图。\n\n'
                f'{body}\n', encoding='utf-8',
            )
        for number in range(1, 236):
            record = pages[number + 22]
            if number + 22 in empty_pages:
                continue
            body = '\n'.join(line.strip() for line in record['lines'] if line.strip())
            (staging / f'{number:04d}.md').write_text(
                f'# 《李大霄投资战略》第三版 · 第 {number} 页\n\n'
                f'PDF 第 {number + 22} 页；以下为扫描件 OCR 文字，引用前核对原图。\n\n{body}\n',
                encoding='utf-8',
            )
        with source_pdf.open('rb') as source:
            digest = hashlib.file_digest(source, 'sha256').hexdigest()
        (staging / 'manifest.json').write_text(json.dumps({
            'title': '李大霄投资战略 第3版', 'pdf_sha256': digest,
            'printed_pages': 235, 'pdf_offset': 22, 'extraction': 'macOS Vision OCR',
            'missing_ocr_pdf_pages': empty_pages,
            'complete': not empty_pages,
            'articles': articles,
            'front_matter': [
                {'name': name, 'pdf_pages': list(range(start, end + 1))}
                for name, start, end in FRONT_SECTIONS
            ],
        }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        if output.exists():
            shutil.rmtree(output)
        staging.rename(output)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return empty_pages


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pdf', type=Path, default=DEFAULT_PDF)
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument('--ocr-jsonl', type=Path, help='Use existing OCR JSONL instead of invoking Vision')
    parser.add_argument('--retry-empty', action='store_true', help='Only re-OCR empty pages in the saved cache')
    args = parser.parse_args()
    if not args.pdf.is_file():
        parser.error(f'原书 PDF 不存在：{args.pdf}')
    if args.retry_empty and args.ocr_jsonl:
        parser.error('--retry-empty cannot be combined with --ocr-jsonl')
    with args.pdf.open('rb') as source:
        pdf_sha256 = hashlib.file_digest(source, 'sha256').hexdigest()
    with tempfile.TemporaryDirectory(prefix='book-ocr-') as temporary:
        ocr_jsonl = args.ocr_jsonl or DEFAULT_OCR
        if not args.ocr_jsonl:
            metadata = ocr_jsonl.with_suffix('.meta.json')
            cached = (ocr_jsonl.is_file() and metadata.is_file()
                      and json.loads(metadata.read_text(encoding='utf-8')).get('pdf_sha256') == pdf_sha256)
            if args.retry_empty and not cached:
                parser.error('没有与当前 PDF 匹配的 OCR 缓存，请先运行一次完整索引')
            env = os.environ.copy()
            env.setdefault('CLANG_MODULE_CACHE_PATH', str(Path(temporary) / 'clang-cache'))
            env.setdefault('SWIFT_MODULECACHE_PATH', str(Path(temporary) / 'swift-cache'))
            command = ['swift', str(ROOT / 'scripts/ocr_book.swift'), str(args.pdf)]
            if not cached:
                ocr_jsonl.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(command + [str(ocr_jsonl), '1', '257'], check=True, env=env)
                metadata.write_text(json.dumps({'pdf_sha256': pdf_sha256}) + '\n', encoding='utf-8')
            elif args.retry_empty:
                records = [json.loads(line) for line in ocr_jsonl.read_text(encoding='utf-8').splitlines() if line.strip()]
                by_page = {int(record['pdf_page']): record for record in records}
                if len(by_page) != 257 or set(by_page) != set(range(1, 258)):
                    raise ValueError('OCR 缓存页码不完整或存在重复页，无法只重试空页')
                empty = [int(record['pdf_page']) for record in records if not ''.join(record['lines']).strip()]
                for number in empty:
                    refreshed = Path(temporary) / f'{number}.jsonl'
                    subprocess.run(command + [str(refreshed), str(number), str(number)], check=True, env=env)
                    replacement = json.loads(refreshed.read_text(encoding='utf-8').strip())
                    if ''.join(replacement['lines']).strip():
                        by_page[number] = replacement
                scratch = ocr_jsonl.with_suffix('.jsonl.partial')
                scratch.write_text(''.join(json.dumps(by_page[number], ensure_ascii=False) + '\n'
                                           for number in range(1, 258)), encoding='utf-8')
                scratch.replace(ocr_jsonl)
            else:
                print(f'复用已保存的 OCR 结果：{ocr_jsonl}')
        empty_pages = build_index(ocr_jsonl, args.output, args.pdf)
    if empty_pages:
        print(f'以下 PDF 页面没有识别到文字，未作为原文提供给模型：{empty_pages}')
        print(f'OCR 原始结果已保存：{ocr_jsonl}；可执行 --retry-empty 单独重试这些页')
    print(f'已保存 {257 - len(empty_pages)} 个有文字的书页文件：{args.output}')


if __name__ == '__main__':
    main()
