"""Read visible result receipts, not selection previews or potential list state."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import re
import unicodedata

import numpy as np
from PIL import Image


@dataclass(frozen=True, slots=True)
class ScreenEffect:
    name: str
    kind: str
    detail: str


# These boxes use the client's 800x450 coordinate model. The caption appears
# over the same translucent strip during inheritance, training and events.
_ICON = (370, 284, 433, 345)
_CAPTION = (256, 247, 544, 279)
_TIGHT_CAPTION = (246, 257, 554, 270)
_BADGE_RGB = (395, 286, 429, 299)
_BADGE_GRAY = (398, 285, 431, 300)
_DISCOUNT_NAME = (312, 256, 390, 270)
_AMOUNT = (378, 333, 423, 352)
_TIGHT_AMOUNT = (384, 334, 416, 350)

# Directed glyph confusions observed in 800x450 Korean Windows OCR. An
# inexact reading must identify just one catalog name and recur across crops.
_OCR_GLYPHS = {'혼': '흔', '송': '솜', '노': '도', '동': '통', '참': '찰'}
_NAMED = re.compile(r'[잠장참]재력([0-9a-z가-힣]+?)(?:을를|[을를])(획득했다|습득했다)')
_DISCOUNT_END = r'할인율이([0-9]{1,3}%?)?증가했다'
_DISCOUNT = re.compile(r'^([0-9a-z가-힣%]+?)' + _DISCOUNT_END)
_RECEIPT_END = re.compile(r'획득했다|습득했다|' + _DISCOUNT_END)
_PERCENT = re.compile(r'([1-9][0-9]{0,2})%')
_PP_GAIN = re.compile(r'[잠장참]재력포인트[을를]획[득특]했다')
_TRAJECTORY_NAME = re.compile(r'SI_POTEN_NAME_JOURNEY_SCENARIO_01_HARD_([A-HX]X)@@([1-9][0-9]*)')
_TRAJECTORY_OCR = re.compile(r'별빛의[가-힣]{1,2}적([a-hx]x[1-9][0-9]*|xxx)호')


def potential_display_name(name: str) -> str:
    """Resolve the archived Korean STRING_COMMON format key and its argument."""
    if not name.startswith('SI_'):
        return name
    # Each localized AX..HX and XX key has the format 별빛의 궤적-<series>{0}호.
    # Only expand a key supplied by the potential catalog, including its actual argument.
    match = _TRAJECTORY_NAME.fullmatch(name)
    return f'별빛의 궤적-{match[1]}{match[2]}호' if match else ''


def _compact(text):
    return re.sub(r'[^0-9a-z가-힣%]', '', unicodedata.normalize('NFKC', text).casefold())


def _model_crop(im, box):
    left, top, right, bottom = box
    if im.size == (800, 450):
        return im.crop(box)
    sx, sy = im.width / 800, im.height / 450
    return im.crop((round(left*sx), round(top*sy), round(right*sx), round(bottom*sy))).resize(
        (right-left, bottom-top), Image.Resampling.BILINEAR)


def _supported_size(im):
    return im.width >= 720 and 1.70 <= im.width / im.height <= 1.86


def _caption_band(im):
    # Detect the thin dark strip on either side of the caption plus the extra
    # fine white strokes inside it. This can become readable before the square
    # reaches its settled color/size; it is only a reason to try OCR.
    pixels = np.asarray(_model_crop(im, (245, 246, 555, 282)).convert('L'), dtype=np.int16)
    wings = np.concatenate((pixels[:, 20:87], pixels[:, 222:289]), axis=1)
    above = wings[6:8].mean(axis=0) - wings[10:12].mean(axis=0)
    below = wings[28:30].mean(axis=0) - wings[24:26].mean(axis=0)
    if min((above >= 3).mean(), (below >= 3).mean()) < 0.30:
        return False
    center = pixels[:, 65:245]
    edges = np.abs(np.diff(center, axis=1)) > 31
    return edges[11:23].mean() - max(edges[:8].mean(), edges[29:].mean()) >= 0.055


def _receipt_icon(im):
    # The settled gold square is a useful sampling cue, not proof of a receipt
    # or permission to interpret whatever text OCR sees.
    x0, y0, _, _ = _ICON
    pixels = np.asarray(_model_crop(im, _ICON).convert('RGB'), dtype=np.int16)
    r, g, b = pixels.transpose(2, 0, 1)
    rg = r-g
    gold = (r >= 125) & (rg >= 24) & (rg <= 106) & (g-b >= 29)
    for x, y, right, bottom in ((374, 298, 383, 331), (418, 300, 427, 332), (383, 330, 420, 341)):
        if gold[y-y0:bottom-y0, x-x0:right-x0].mean() < 0.55:
            return False
    return True


def _discount_badge(im):
    # The red percentage badge is separate from the receipt caption. Don't
    # OCR scenery at its position when the caption is visible first.
    patch = _model_crop(im, (395, 284, 432, 303)).convert('RGB')
    r, g, b = np.asarray(patch, dtype=np.int16).transpose(2, 0, 1)
    return ((r >= 130) & (r-g >= 52) & (r-b >= 40) & (b >= 37)).mean() >= 0.45


def potential_name_index(potentials):
    """Index displayed SE names, preserving collisions between distinct spellings."""
    names = {}
    for row in potentials:
        name = potential_display_name(row['name'])
        key = _compact(name)
        if key and key != '포인트':
            names.setdefault(key, set()).add(name)
    return names


def _name_key(key, names, *, clipped=False):
    readings = (key, key[1:]) if clipped else (key,)
    for candidate in readings:
        if candidate in names:
            return candidate, True
    matches = set()
    for reading in readings:
        # The Korean stem can blur while the complete printed series and
        # number survive. Require a catalog member and corroboration across
        # crops, just as for other inexact OCR. Never correct the identifier.
        trajectory = _TRAJECTORY_OCR.fullmatch(reading)
        if trajectory:
            # Keep even an unlisted identifier as conflicting evidence when
            # another crop reads a different number. _one_name checks membership.
            matches.add(f'별빛의궤적{trajectory[1]}호')
        for known in names:
            target = known
            # A discount caption can also lose one leading character. Only
            # consider that edge on the original OCR line, never both edges.
            if clipped and reading == key and len(reading) >= 4 and len(known) == len(reading) + 1:
                target = known[1:]
            if len(target) == len(reading) and all(
                    a == b or _OCR_GLYPHS.get(a) == b for a, b in zip(reading, target)):
                matches.add(known)
    return (next(iter(matches)), False) if len(matches) == 1 else (None, False)


def corroborated_potential_name(scans, names):
    """Resolve one potential's name crops against a potential_name_index."""
    matches = []
    for scan in scans:
        readings = {_name_key(_compact(line), names) for line in scan}
        matches.extend((key, exact) for key, exact in readings if key)
    return _one_name(matches, names)


def _one_name(matches, names):
    # A caption proves its displayed name. Two IDs with the same spelling are
    # fine; distinct names that collapse to the same OCR key remain ambiguous.
    keys = {key for key, _ in matches}
    if len(keys) != 1:
        return None
    key = next(iter(keys))
    if len(names.get(key, ())) != 1 or not (any(exact for _, exact in matches) or len(matches) > 1):
        return None
    return next(iter(names[key]))


def _numeric_direction(im):
    # Round stat/resource icon: blue up or red down chevron at its top right.
    patch = _model_crop(im, (417, 292, 433, 308)).convert('RGB')
    r, g, b = np.asarray(patch, dtype=np.int16).transpose(2, 0, 1)
    up = ((b-r > 80) & (g-r > 50)).sum() >= 90
    down = ((r-b > 45) & (r-g > 18)).sum() >= 90
    return (1 if up else -1) if up != down else 0


def has_receipt_signal(im) -> bool:
    """Cheap sampling hint; never use this alone to record an effect."""
    return _supported_size(im) and bool(_caption_band(im) or _receipt_icon(im) or _numeric_direction(im))


def _amount_detail(digits, tight, up):
    # Different crops can clip or append a digit. Keep direction, never invent a total.
    amounts = [re.fullmatch(r'([+-]?)([1-9]\d{0,3})', ''.join(scan).strip(" `")) for scan in (digits, tight)]
    sign = '+' if up else '-'
    exact = all(m and m[1] in ('', sign) for m in amounts) and amounts[0][2] == amounts[1][2]
    return sign + amounts[0][2] if exact else ('증가 · 수치 미확인' if up else '감소 · 수치 미확인')


async def _numeric_receipt(im, ocr, direction):
    up = direction > 0
    captions, narrow, digits, tight = await asyncio.gather(
        ocr(im, (280, 254, 520, 273), True), ocr(im, (299, 256, 501, 271)),
        ocr(im, _AMOUNT), ocr(im, _TIGHT_AMOUNT))
    verb = r'(?:[올을]랐다|회복[됐됬퇸]|획[득특]했다|증가했다)' if up else r'(?:떨어졌다|감소했다|소모했다)'
    field = r'(잠재력포인트|오래된주화|스태미나|힘|체력|인내|집중|보호)[이가을를]'
    names = {m[1] for caption in (*captions, *narrow) if (m := re.search(field + verb, _compact(caption)))}
    if len(names) != 1:
        return ()
    name = names.pop()
    kind = '능력치' if name in ('힘', '체력', '인내', '집중', '보호') else '자원'
    name = {'오래된주화': '오래된 주화', '잠재력포인트': '잠재력 포인트'}.get(name, name)
    return (ScreenEffect(name, kind, _amount_detail(digits, tight, up)),)


async def read_screen_effects(im, ocr, potentials) -> tuple[ScreenEffect, ...]:
    """Read a visible receipt; callers decide whether to link it to a choice."""
    if not _supported_size(im):
        return ()
    gold = _receipt_icon(im)
    # Gold square pixels overlap the round icon's red-arrow sampling box.
    if not gold and (direction := _numeric_direction(im)):
        if effects := await _numeric_receipt(im, ocr, direction):
            return effects
    if not gold and not _caption_band(im):
        return ()

    scans = await asyncio.gather(
        ocr(im, _CAPTION), ocr(im, _CAPTION, True), ocr(im, _TIGHT_CAPTION))
    names = potential_name_index(potentials)
    named_matches = []
    named_verbs = set()
    discount_matches = []
    caption_rates = []
    unidentified_rates = []
    discount_notice = False
    for scan in scans:
        named, discounts = set(), set()
        lines = set(map(_compact, scan))
        # The archived strip identifies one result. Do not take the first
        # readable name or borrow its rate from an overlapping second notice.
        if sum(len(_RECEIPT_END.findall(line)) for line in lines) > 1:
            return ()
        for text in lines:
            for match in _NAMED.finditer(text):
                named_verbs.add(match[2])
                key, exact = _name_key(match[1], names)
                if key:
                    named.add((key, exact))
            if match := _DISCOUNT.match(text):
                discount_notice = True
                key, exact = _name_key(match[1], names, clipped=True)
                if key:
                    discounts.add((key, exact))
                if (rate := _PERCENT.fullmatch(match[2] or '')) and int(rate[1]) <= 100:
                    (caption_rates if key else unidentified_rates).append(int(rate[1]))
        named_matches.extend(named)
        discount_matches.extend(discounts)

    if named_verbs and discount_notice:
        return ()  # Alternative OCR readings of this single caption disagree.
    if named_matches:
        name = _one_name(named_matches, names)
        if not name or len(named_verbs) != 1:
            return ()
        # The game's "획득했다" notice can still leave this potential 미습득
        # with a separate PP purchase button. It is not a learned skill.
        kind = '습득' if '습득했다' in named_verbs else '잠재력 제공/해금'
        return (ScreenEffect(name, kind, ''),)
    if not discount_notice:
        # Training and other PP awards use a round star without a blue arrow
        # (j01-training-home). The completed caption supplies the direction.
        if any(_PP_GAIN.search(_compact(text)) for scan in scans for text in scan):
            digits, tight = await asyncio.gather(ocr(im, _AMOUNT), ocr(im, _TIGHT_AMOUNT))
            return (ScreenEffect('잠재력 포인트', '자원', _amount_detail(digits, tight, True)),)
        return ()

    if discount_matches:
        name = _one_name(discount_matches, names)
    else:
        # This narrower name crop is only meaningful after reading the completed
        # discount notice. In particular it reads 속도의 재능 in j02-next-ready.
        name = corroborated_potential_name((await ocr(im, _DISCOUNT_NAME),), names)
        caption_rates = unidentified_rates
    if not name:
        return ()

    badge_rates = set()
    if _discount_badge(im):
        badge = await asyncio.gather(ocr(im, _BADGE_RGB), ocr(im, _BADGE_GRAY, True))
        badge_rates = {int(match[1]) for scan in badge for line in scan
                       if (match := _PERCENT.fullmatch(_compact(line))) and int(match[1]) <= 100}
    # A settled badge can settle competing readings (10%/100%). If it hasn't
    # appeared yet, two caption variants must agree, not just one OCR reading.
    rates = set(caption_rates)
    if badge_rates:
        rate = next(iter(badge_rates)) if len(badge_rates) == 1 and badge_rates <= rates else None
    else:
        rate = next(iter(rates)) if len(rates) == 1 and len(caption_rates) >= 2 else None
    return (ScreenEffect(name, '할인', f'{rate}% 증가' if rate is not None else ''),)
