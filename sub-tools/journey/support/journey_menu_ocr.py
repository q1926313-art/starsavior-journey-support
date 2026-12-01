"""Read the title, physical buttons and date from a single game frame / WinOCR call."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from PIL import Image, ImageFilter
from winrt.windows.globalization import Language
from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.storage.streams import DataWriter


@dataclass(frozen=True, slots=True)
class MenuText:
    title: tuple[str, ...]
    choices: tuple[tuple[str, ...], ...]
    dates: tuple[str, ...]


@lru_cache(maxsize=1)
def _korean():
    engine = OcrEngine.try_create_from_language(Language('ko-KR'))
    if engine is None:
        raise RuntimeError('Windows 한국어 OCR 언어 팩이 필요합니다.')
    return engine


def _crop(im, box):
    sx, sy = im.width / 800, im.height / 450
    return im.crop(tuple(round(v * (sx if i % 2 == 0 else sy)) for i, v in enumerate(box)))


def _resized(im, box, scale):
    size = ((box[2] - box[0]) * scale, (box[3] - box[1]) * scale)
    return _crop(im, box).resize(size, Image.Resampling.LANCZOS)


def _strokes(im, box, scale, *, locked=False, title=False):
    rgb = _resized(im, box, scale)
    # Korean glyphs here are neutral white, or neutral gray on a locked row.
    # Threshold colour and scale the original stroke coverage instead of
    # binarizing the Hangul strokes along with the scenery behind the button.
    pixels = np.asarray(rgb)
    light = pixels.min(axis=2)
    base, floor = (150, 170) if title else (52, 67) if locked else (111, 145)
    ink = np.where((light > floor) & (pixels.max(axis=2) - light < (45 if title else 50)),
                   ((light.astype(np.int16) - base) * 3).clip(0, 255), 0).astype(np.uint8)
    # Prices and bright scenery after the text are not part of the button.
    # Keep spaces between words, and consider both lines of a wrapped title.
    columns = np.flatnonzero(np.count_nonzero(ink >= 96, axis=0) >= 2)
    if len(columns):
        gaps = np.flatnonzero(np.diff(columns) > 9 * scale)
        last = columns[gaps[0]] if len(gaps) else columns[-1]
        ink = ink[:, :last + 1]
    return Image.fromarray(ink)


def _bordered_text(gray, size):
    # A bright button outline can join the lettering to background scenery.
    # On small frames estimate the local backdrop beneath the narrow strokes
    # by morphological opening, then lift the faint antialiased edges.
    gray = gray.resize(size, Image.Resampling.LANCZOS)
    values = np.asarray(gray, dtype=np.float32)
    border = (values[[0, -1]] >= 155).mean(axis=1) > .6
    if not border.any():
        return None
    background = np.asarray(gray.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(5)))
    coverage = ((values - background) / np.maximum(1., 255. - background)).clip(0, 1)
    if border[0]:
        coverage[:2] = 0
    if border[1]:
        coverage[-2:] = 0
    return Image.fromarray((255 * coverage ** .65).astype(np.uint8))


def _leading_punctuation(im, y):
    # Tiny baseline marks can merge with the first Hangul syllable. On a
    # native-size single line, enlarge the pictured marks in an extra strip.
    # Both the punctuation and the following letters still go through WinOCR.
    rgb = np.asarray(_crop(im, (554, y - 8, 718, y + 8)))
    low = rgb.min(axis=2)
    ink = (low >= 175) & (rgb.max(axis=2) - low < 55)
    h, w = ink.shape
    runs = np.flatnonzero(np.diff(np.pad(ink.any(axis=0), 1))).reshape(-1, 2)
    ends = []
    for left, right in runs:
        ys = np.flatnonzero(ink[:, left:right].any(axis=1))
        if (ys[0] < h / 2 or ys[-1] - ys[0] + 1 > h / 5 or right - left > h / 5):
            break
        ends.append(int(right))
    if (len(ends) < 2 or len(ends) == len(runs) or runs[0, 0] > h // 2
            or runs[len(ends), 0] - ends[-1] > h // 4):
        return None
    end = ends[-1]
    binary = Image.fromarray(ink.astype(np.uint8) * 255)
    prefix = binary.crop((int(runs[0, 0]), 0, end, h))
    bounds = prefix.getbbox()
    prefix = prefix.crop(bounds)
    scale = 656 / w
    prefix = prefix.resize((max(1, round(prefix.width * scale * 1.3)),
                            max(1, round(prefix.height * scale * 1.3))), Image.Resampling.BICUBIC)
    body = binary.crop((end, 0, w, h)).resize((max(1, round((w - end) * scale)), max(1, round(h * scale))),
                                             Image.Resampling.LANCZOS)
    strip = Image.new('L', (9 + prefix.width + body.width, 24 + body.height))
    strip.paste(prefix, (8, 12 + round(bounds[3] * scale) - prefix.height))
    strip.paste(body, (9 + prefix.width, 12))
    return strip


def _atlas(im, marks):
    # The full title stays available when a shorter contrast strip clips it.
    # A luminance strip retains coloured/antialiased edges on bright artwork.
    title = (97, 90, 287, 110)
    bands = [(0, _strokes(im, title, 2, title=True)),
             (0, _resized(im, (97, 90, 265, 110), 2).convert('L')),
             (0, _resized(im, (98, 92, 222, 107), 3).convert('L').point(
                 lambda level: 255 if level >= 170 else 0))]
    if im.width < 1100:
        bands.append((0, _resized(im, title, 3).convert('L')))
    for slot, (y, locked) in enumerate(marks, 1):
        box = (554, y - 13, 718, y + 13)
        # Preserve both lines at the physical button's full width. Stroke
        # trimming excludes a separated cost/icon at the right of paid choices.
        full = (box[0], box[1], 782, box[3])
        bands.append((slot, _strokes(im, box, 3, locked=locked)))
        bands.append((slot, _strokes(im, full, 2, locked=locked)))
        if im.width < 1100:
            bands.append((slot, _resized(im, box, 3).convert('L')))
            # In small captures a one-pixel gap can distinguish Hangul
            # syllables. Retain it as well as a smoothly enlarged reading.
            gray = _crop(im, box).convert('L')
            w, h = box[2] - box[0], box[3] - box[1]
            bands.append((slot, gray.resize((4 * w, 4 * h), Image.Resampling.LANCZOS)))
            bands.append((slot, gray.resize((3 * w, 3 * h), Image.Resampling.NEAREST)))
            ink = _bordered_text(gray, (w, h))
            if ink is not None:
                bands.append((slot, ink.resize((3 * w, 3 * h), Image.Resampling.LANCZOS)))
                bands.append((slot, ink.resize((4 * w, 4 * h), Image.Resampling.BICUBIC)))
        elif not locked:
            punctuation = _leading_punctuation(im, y)
            if punctuation is not None:
                bands.append((slot, punctuation))
    date = (86, 33, 151, 54)
    bands.append((len(marks) + 1, _strokes(im, date, 2)))
    bands.append((len(marks) + 1, _resized(im, date, 3).convert('L')))
    atlas = Image.new('L', (max(band.width for _, band in bands) + 24,
                            sum(band.height + 20 for _, band in bands) + 8))
    spans = []
    top = 4
    for slot, band in bands:
        atlas.paste(band, (12, top))
        spans.append((top, top + band.height, slot))
        top += band.height + 20
    return atlas, spans


async def _recognize(atlas, spans, count, *, separate_title_art=False):
    # Gray8 avoids making several full-size RGBA images, WinRT bitmaps and
    # language engines. One native request covers all the strips, including
    # wrapped labels; use word boxes, not OCR line count, to recover slots.
    with DataWriter() as writer:
        writer.write_bytes(atlas.tobytes())
        buf = writer.detach_buffer()
    with SoftwareBitmap.create_copy_from_buffer(buf, BitmapPixelFormat.GRAY8, *atlas.size) as bitmap:
        result = await _korean().recognize_async(bitmap)
    words = [[] for _ in spans]
    for line in result.lines:
        for word in line.words:
            rect = word.bounding_rect
            center = rect.y + rect.height / 2
            for band, (top, bottom, _) in enumerate(spans):
                if top <= center < bottom:
                    words[band].append(word)
                    break
    slots = [[] for _ in range(count)]
    for (top, bottom, slot), row in zip(spans, words):
        # The title overlays artwork. A detached shape covering the strip from
        # top to bottom is outside the text line. Keep the full read too.
        if separate_title_art and slot == 0 and len(row) >= 2:
            last, prev = row[-1].bounding_rect, row[-2].bounding_rect
            if (last.y <= top + 1 and last.y + last.height >= bottom - 1
                    and prev.height < .8 * (bottom - top)
                    and last.x - (prev.x + prev.width) > prev.height):
                prefix = ' '.join(word.text for word in row[:-1]).strip()
                if prefix and prefix not in slots[slot]:
                    slots[slot].append(prefix)
        if (text := ' '.join(word.text for word in row).strip()) and text not in slots[slot]:
            slots[slot].append(text)
    return MenuText(tuple(slots[0]), tuple(map(tuple, slots[1:-1])), tuple(slots[-1]))


class MenuOCR:
    def __init__(self):
        self.clear()

    def clear(self):
        self._signature = self._text = None

    async def read(self, im, marks):
        # Compare the exact source pixels *before* resizing, thresholding or
        # constructing the atlas. A dim glyph or a wrap can distinguish menus.
        marks = tuple(marks)
        boxes = [(97, 90, 287, 110), (86, 33, 151, 54),
                 *((554, y - 13, 782, y + 13) for y, _ in marks)]
        signature = (im.size, im.mode, marks, tuple(_crop(im, box).tobytes() for box in boxes))
        if signature != self._signature:
            atlas, spans = _atlas(im, marks)
            text = await _recognize(atlas, spans, len(marks) + 2, separate_title_art=im.width >= 1100)
            self._text, self._signature = text, signature
        return self._text
