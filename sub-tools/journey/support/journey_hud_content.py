"""Typeset detected choice explanations in the game's unused scenery."""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import isfinite
from numbers import Integral

from PIL import Image, ImageDraw, ImageFont

from journey_live_engine import IS_ARCHIVE, REST, Row, Snapshot
from journey_typeface import pil_font


_EVENT = (16, 122, 516, 340)
_REST = (146, 85, 380, 370)
_REST_LABELS = tuple(label for label, *_ in REST)
_REST_COSTS = {label: cost for label, cost, *_ in REST}

_PAPER = '#1B2028'
_HEADER = '#151920'
_RULE = '#606B7B'
_INK = '#F6F7F9'
_BRASS = '#F4D598'
_MUTED = '#BBC2CE'
_RECOMMENDED = '#99CEFF'
_MORE = '전체 설명은 서포터에서'


def hud_region(snapshot: Snapshot) -> tuple[int, int, int, int] | None:
    """Return a safe (left, top, right, bottom) rectangle in 800×450 units."""
    if snapshot.evidence.startswith(IS_ARCHIVE):
        return None
    rows, centers = snapshot.rows, snapshot.choice_centers
    if snapshot.screen == '휴식':
        if (snapshot.status in ('추천', '결과 확인') and not centers
                and tuple(row.label for row in rows) == _REST_LABELS
                and all(row.reward.strip() for row in rows)):
            return _REST
    elif snapshot.screen == '여정 이벤트':
        # Mirror the detector's bottom-aligned right-hand choice anchors. Never
        # number a source-table list or an unmatched set of OCR-only labels.
        if (snapshot.status in ('추천', '결과 확인', '부분 판독', '보상 후보', '판독 중')
                and 1 <= len(centers) == len(rows) <= 8
                and all(isinstance(y, Integral) and 109 <= y <= 331 for y in centers)
                and 314 <= centers[-1] <= 330
                and all(25 <= b - a <= 44 for a, b in zip(centers, centers[1:]))
                and all(row.label.strip() and row.reward.strip() for row in rows)
                and any(row.reward != '보상 미확인' for row in rows)):
            return _EVENT
    return None


def _width(font: ImageFont.FreeTypeFont, text: str) -> int:
    return font.getbbox(text, anchor='lt')[2]


def _wrap(text: str, width: int, font: ImageFont.FreeTypeFont) -> tuple[str, ...]:
    """Honor reward branches and hang wrapped bullet text under its own group."""
    lines = []
    for paragraph in text.expandtabs(4).splitlines():
        content = paragraph.lstrip()
        if not content:
            continue
        prefix = indent = paragraph[:len(paragraph) - len(content)]
        if content.startswith('· '):
            prefix += '· '
            indent += '  '
            content = content[2:]
        line = ''
        for word in content.split():
            candidate = f'{line} {word}' if line else word
            if _width(font, prefix + candidate) <= width:
                line = candidate
                continue
            if line:
                lines.append(prefix + line)
                prefix = indent
                if _width(font, prefix + word) <= width:
                    line = word
                    continue
            line = ''
            for char in word:
                if line and _width(font, prefix + line + char) > width:
                    lines.append(prefix + line)
                    prefix = indent
                    line = ''
                line += char
        if line:
            lines.append(prefix + line)
    return tuple(lines)


def _failure_heading(line: str) -> bool:
    return line == '실패' or line.startswith('실패 ')


def _effects(row: Row, rest: bool) -> tuple[tuple[str, str], ...]:
    if rest:
        cost = _REST_COSTS[row.label]
        price = f'주화 {cost} 필요' if cost else '무료'
        # The engine's cost sentence repeats the price we place beside the
        # effect. Keep all of its remaining regional and chance qualifiers.
        detail = row.detail.removeprefix(f'{price}. ')
        effect = (f'{price} · {row.reward}', _INK)
        return (effect, (detail, _MUTED)) if detail else (effect,)
    return tuple((line, _BRASS if _failure_heading(line) else _INK)
                 for line in row.reward.splitlines() if line.strip()) + (
                     ((row.detail, _MUTED),) if row.detail.strip() else ())


def _summary(row: Row, rest: bool, width: int, font: ImageFont.FreeTypeFont) -> str:
    # Never show a fragment of a reward when it would separate the payoff
    # from its source conditions, a cost, or an alternative/failure result.
    if row.reward == '보상 미확인':
        return row.reward
    notes = []
    if rest:
        cost = _REST_COSTS[row.label]
        notes.append(f'주화 {cost} 필요' if cost else '무료')
    sections = row.reward.splitlines()
    if row.uncertainty == '후보' or any(line.strip() == '가능한 보상:' for line in sections):
        notes.append('후보')
    if any(_failure_heading(line) for line in sections):
        notes.append('실패')
    if row.detail.strip():
        if (not rest and len(row.detail.splitlines()) == 1 and ' · ' not in row.detail
                and row.detail.endswith((' 이상 필요', ' 소모'))):
            condition = ' · '.join((row.detail, *notes))
            if _width(font, condition) <= width:
                return condition
        notes.append('소모' if row.detail.endswith(' 소모') else '조건')
    return '·'.join(notes) + ' 상세' if notes else '효과 상세 확인'


def _short_label(label: str, suffix: str, width: int, font: ImageFont.FreeTypeFont) -> tuple[str, ...]:
    label = ' '.join(label.split())
    following: tuple[str, ...] = ()
    if suffix and _width(font, label[:1] + '…' + suffix) > width:
        # Even a very narrow column must keep the choice identifiable and its
        # recommendation/uncertainty visible, not overflow on the suffix alone.
        following = _wrap(suffix.removeprefix(' · '), width, font)
        suffix = ''
    if _width(font, label + suffix) <= width:
        return (label + suffix, *following)
    tail = '…' + suffix
    prefix = ''
    for char in label:
        if _width(font, prefix + char + tail) > width:
            break
        prefix += char
    return (prefix.rstrip() + tail, *following)


@dataclass(frozen=True, slots=True)
class _Choice:
    number: str
    label: tuple[str, ...]
    effects: tuple[tuple[str, str], ...]
    color: str


def _column(rows: tuple[Row, ...], first: int, recommend: int, width: int, height: int,
            body: ImageFont.FreeTypeFont, bold: ImageFont.FreeTypeFont,
            label_step: int, body_step: int, gap: int, rest: bool, summary: bool) -> tuple[_Choice, ...] | None:
    choices = []
    full_effects = []
    used = gap * (len(rows) - 1)
    for index, row in enumerate(rows, first):
        recommended = index == recommend
        suffix = (' · 추천' if recommended else '') + (f' · {row.uncertainty}' if row.uncertainty else '')
        label = _wrap(row.label + suffix, width, bold)
        full = tuple((line, color) for text, color in _effects(row, rest) for line in _wrap(text, width, body))
        effects = full
        if summary:
            brief = _wrap(_summary(row, rest, width, body), width, body)
            if len(brief) < len(full):
                effects = tuple((line, _MUTED) for line in brief)
        choices.append(_Choice(f'{index:02d}', label, effects, _RECOMMENDED if recommended else _INK))
        full_effects.append(full)
        used += label_step * len(label) + body_step * len(effects)
        if not summary and used > height:
            return None
    if summary and used > height:
        for i, (choice, row) in enumerate(zip(choices, rows)):
            if len(choice.label) > 1:
                suffix = (' · 추천' if first + i == recommend else '') + (
                    f' · {row.uncertainty}' if row.uncertainty else '')
                short = _short_label(row.label, suffix, width, bold)
                if len(short) >= len(choice.label):
                    continue
                choices[i] = replace(choice, label=short)
                used -= label_step * (len(choice.label) - len(short))
                if used <= height:
                    break
        if used > height:
            return None
    # Keep whole explanations in the compact layout wherever they fit.
    if summary:
        for i, (choice, full) in enumerate(zip(choices, full_effects)):
            extra = body_step * (len(full) - len(choice.effects))
            if 0 < extra <= height - used:
                choices[i] = replace(choice, effects=full)
                used += extra
    return tuple(choices)


def _render(snapshot: Snapshot, width: int, height: int, scale: float, *,
            rest: bool, compact: bool, split: bool, summary: bool) -> Image.Image | None:
    body = pil_font(max(14, round((14 if compact else 15) * scale)))
    bold = pil_font(max(15, round((15 if compact else 17) * scale)), True)
    title = pil_font(max(15, round((15 if compact else 16) * scale)), True)
    pad = max(7, round((8 if compact else 11) * scale))
    gap = max(2, round((2 if summary else 4 if compact else 7) * scale))
    gutter = max(10, round(18 * scale))
    rail = _width(body, '00') + max(5, round(8 * scale))
    body_step = body.size + (max(1, round(scale)) if summary else max(3, round(4 * scale)))
    label_step = bold.size + (max(1, round(scale)) if summary else max(3, round(5 * scale)))
    title_x = pad + max(14, round(16 * scale))
    header = '휴식 안내' if rest else '선택지 안내'
    header_bottom = 2 * pad + title.size
    top = header_bottom + (pad // 2 if summary else pad)
    text_width = ((width - 2 * pad - gutter) // 2 if split else width - 2 * pad) - rail
    if text_width < _width(bold, '선택지'):
        return None
    footer = _wrap(_MORE, width - 2 * pad, body) if summary else ()
    available = height - top - pad - (gap + len(footer) * body_step if footer else 0)

    recommendations = tuple(i for i, row in enumerate(snapshot.rows, 1) if row.label == snapshot.headline)
    recommend = recommendations[0] if snapshot.status == '추천' and len(recommendations) == 1 else 0
    if split:
        mid = (len(snapshot.rows) + 1) // 2
        groups = (snapshot.rows[:mid], snapshot.rows[mid:])
    else:
        groups = (snapshot.rows,)
    columns = []
    number = 1
    right = title_x + _width(title, header)
    bottom = top
    x = pad
    for group in groups:
        choices = _column(group, number, recommend, text_width, available, body, bold,
                          label_step, body_step, gap, rest, summary)
        if choices is None:
            return None
        columns.append((x, choices))
        end = x + rail + max(
            max(max(_width(bold, line) for line in choice.label),
                max((_width(body, line) for line, _ in choice.effects), default=0))
            for choice in choices)
        right = max(right, end)
        bottom = max(bottom, top + gap * (len(choices) - 1) + sum(
            label_step * len(choice.label) + body_step * len(choice.effects) for choice in choices))
        number += len(group)
        x = end + gutter
    footer_y = bottom + gap
    if footer:
        right = max(right, pad + max(_width(body, line) for line in footer))
        bottom = footer_y + len(footer) * body_step
    size = (right + pad, bottom + pad)
    if size[0] > width or size[1] > height:
        return None

    image = Image.new('RGB', size, _PAPER)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, size[0] - 1, header_bottom - 1), fill=_HEADER)
    draw.line((0, header_bottom - 1, size[0] - 1, header_bottom - 1), fill=_RULE)
    # Single small compass point, drawn so it does not depend on a font glyph.
    cx, cy = pad + max(4, round(5 * scale)), pad + title.size // 2
    dx, dy = max(3, round(4 * scale)), max(5, round(7 * scale))
    draw.polygon(((cx, cy - dy), (cx + dx, cy), (cx, cy + dy), (cx - dx, cy)), fill=_BRASS)
    draw.text((title_x, pad), header, _INK, font=title, anchor='lt')
    for x, choices in columns:
        y = top
        for choice in choices:
            number_color = _RECOMMENDED if choice.color == _RECOMMENDED else _MUTED
            draw.text((x, y + 1), choice.number, number_color, font=body, anchor='lt')
            for line in choice.label:
                draw.text((x + rail, y), line, choice.color, font=bold, anchor='lt')
                y += label_step
            for line, color in choice.effects:
                draw.text((x + rail, y), line, color, font=body, anchor='lt')
                y += body_step
            y += gap
    for line in footer:
        draw.text((pad, footer_y), line, _MUTED, font=body, anchor='lt')
        footer_y += body_step
    return image


def render_hud(snapshot: Snapshot, width_px: int, height_px: int, scale: float) -> Image.Image | None:
    """Return an RGB HUD cropped to its content, or None if it cannot fit legibly."""
    region = hud_region(snapshot)
    if region is None or min(width_px, height_px) <= 0 or not isfinite(scale) or scale <= 0:
        return None
    rest = region == _REST
    splittable = not rest and len(snapshot.rows) >= 4
    # Try the scenery to the left of the character first. Use the wider safe
    # region before reducing type or abridging any outcome.
    widths = (width_px,)
    portrait_clear = round(308 * scale)
    if not rest and len(snapshot.rows) <= 3 and 0 < portrait_clear < width_px:
        widths = (portrait_clear, width_px)
    try:
        for compact, summary in ((False, False), (True, False), (True, True)):
            for split in ((True, False) if splittable and summary else (False, True) if splittable else (False,)):
                for width in widths:
                    image = _render(snapshot, width, height_px, scale, rest=rest, compact=compact,
                                    split=split, summary=summary)
                    if image is not None:
                        return image
    except OSError:
        # Leave the game unobscured rather than drawing unreadable missing glyphs.
        return None
    return None
