"""Pillow rendering fallback when the browser based Markdown renderer cannot start."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont


_FONT_PATHS = (
    '/System/Library/AssetsV2/com_apple_MobileAsset_Font8/86ba2c91f017a3749571a82f2c6d890ac7ffb2fb.asset/AssetData/PingFang.ttc',
    '/System/Library/Fonts/PingFang.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc',
    'C:/Windows/Fonts/msyh.ttc',
)


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in _FONT_PATHS:
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default(size=size)


def _wrap(draw: ImageDraw.ImageDraw, content: str, font: Any, width: int) -> list[str]:
    lines = []
    for paragraph in content.split('\n'):
        line = ''
        for char in paragraph:
            if line and draw.textlength(line + char, font=font) > width:
                lines.append(line)
                line = char
            else:
                line += char
        lines.append(line)
    return lines


def render_markdown_fallback(markdown_path: Path, image_path: Path) -> None:
    """Render Markdown with a local approximation of the project's mdimg theme."""
    markdown = markdown_path.read_text(encoding='utf-8')
    width = 1600
    outer = 40
    card_x, card_top = outer, outer
    card_width = width - outer * 2
    left_border = 8
    pad_x, pad_y = 54, 42
    content_x = card_x + left_border + pad_x
    content_width = card_width - left_border - pad_x * 2
    scratch = Image.new('RGB', (width, 100), '#f5f7fa')
    measure = ImageDraw.Draw(scratch)
    styles = {
        1: (_font(44), '#202b3c', 62),
        2: (_font(33), '#202b3c', 47),
        3: (_font(26), '#202b3c', 38),
        0: (_font(22), '#343b45', 37),
        -1: (_font(19), '#66758c', 32),
    }
    layout: list[tuple[str, int, int, int, bool]] = []
    y = card_top + pad_y
    for raw in markdown.splitlines():
        if not raw.strip():
            y += 12
            continue
        heading = re.match(r'^(#{1,3})\s+(.*)', raw)
        level = len(heading.group(1)) if heading else -1 if raw.startswith('>') else 0
        content = heading.group(2) if heading else re.sub(r'^\s*(?:[-*]\s+|\d+\.\s+|>\s*)', '', raw)
        content = content.replace('**', '').replace('`', '')
        is_bullet = level == 0 and raw.lstrip().startswith(('-', '*', '+'))
        if is_bullet:
            content = '•  ' + content
        font, _, line_height = styles[level]
        indent = 28 if is_bullet else 0
        if level == 1:
            y += 2
        elif level in (2, 3):
            y += 14 if level == 2 else 10
        for line in _wrap(measure, content, font, content_width - indent):
            layout.append((line, level, y, indent, level in (1, 2)))
            y += line_height
        if level in (1, 2):
            y += 8
        elif level in (3, -1):
            y += 7
        else:
            y += 5
    card_bottom = y + pad_y - 12
    canvas = Image.new('RGB', (width, card_bottom + outer), '#f5f7fa')
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle((card_x, card_top, card_x + card_width, card_bottom),
                           radius=16, fill='white')
    draw.line((card_x + left_border // 2, card_top + 16,
               card_x + left_border // 2, card_bottom - 16), fill='#2b4c7e', width=left_border)
    for line, level, top, indent, divider in layout:
        font, color, _ = styles[level]
        draw.text((content_x + indent, top), line, font=font, fill=color,
                  stroke_width=1 if level in (1, 2, 3) else 0)
        if divider:
            rule_y = top + styles[level][2] + 1
            draw.line((content_x, rule_y, card_x + card_width - pad_x, rule_y),
                      fill='#d8dee8', width=1)
    image_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(image_path, 'PNG')


def render_mindmap_fallback(path: Path, title: str, branches: list[dict[str, Any]]) -> None:
    """Render a compact topic tree with explicit parent-child connectors."""
    branches = branches[:8]
    if not branches:
        raise ValueError('思维导图没有有效主题')
    title_font, branch_font, child_font = _font(30), _font(23), _font(18)
    row_heights = [max(128, 82 + 30 * len(branch.get('children', [])[:8])) for branch in branches]
    height = max(600, sum(row_heights) + 120)
    canvas = Image.new('RGB', (1500, height), '#f8fafc')
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle((65, height // 2 - 75, 400, height // 2 + 75), radius=25,
                           fill='#dbeafe', outline='#60a5fa', width=3)
    for n, line in enumerate(_wrap(draw, title, title_font, 290)[:3]):
        draw.text((90, height // 2 - 58 + n * 39), line, font=title_font, fill='#1e3a8a')
    top = 55
    for branch, row_height in zip(branches, row_heights):
        mid = top + row_height // 2
        draw.line((400, height // 2, 450, height // 2), fill='#94a3b8', width=3)
        draw.line((450, height // 2, 450, mid), fill='#94a3b8', width=3)
        draw.line((450, mid, 490, mid), fill='#94a3b8', width=3)
        draw.rounded_rectangle((490, top, 1435, top + row_height - 12), radius=18,
                               fill='white', outline='#cbd5e1', width=2)
        for n, line in enumerate(_wrap(draw, str(branch.get('name', '')), branch_font, 850)[:2]):
            draw.text((520, top + 13 + n * 28), line, font=branch_font, fill='#1e3a8a')
        child_y = top + 59
        for child in branch.get('children', [])[:8]:
            name = child if isinstance(child, str) else child.get('name', '')
            text = '• ' + str(name)
            draw.text((530, child_y), text[:80], font=child_font, fill='#334155')
            child_y += 28
        top += row_height
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path, 'PNG')
