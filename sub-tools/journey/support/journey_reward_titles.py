"""Read one reward card's title. Only its physical glyphs and title OCR are evidence."""
from dataclasses import dataclass
from functools import cache
from pathlib import Path
import unicodedata
from zipfile import BadZipFile

import numpy as np
from PIL import Image


REFERENCES = Path(__file__).with_name('journey-reward-titles.npz')
STRIP_SIZE = (134, 17)  # center ± 67, y=175..192 on the 800 × 450 client


# Each row bilinearly combines the nine integer translations to land at one
# (dy, dx) in [-1, 1]². Fractional client crops need quarter-pixel phases.
_AXIS = np.maximum(0, 1 - np.abs(np.arange(-4, 5, dtype=np.float32)[:, None] / 4
                                 - np.arange(-1, 2, dtype=np.float32)))
_PHASES = (_AXIS[:, None, :, None] * _AXIS[None, :, None, :]).reshape(81, 9)

def _glyph_ink(crop: Image.Image) -> np.ndarray | None:
    """Quantized dark ink on paper, without stretching the text to fit."""
    w, h = crop.size
    # The two independently rounded crop endpoints can differ by a pixel.
    # Reject undersampled, narrow WinOCR, padded, or multi-row crops.
    if crop.mode != 'RGB' or w < 120 or h < 15 or abs(h - w * 17 / 134) > 1.15:
        return None
    gray = crop.convert('L')
    if gray.size != STRIP_SIZE:
        gray = gray.resize(STRIP_SIZE, Image.Resampling.LANCZOS)
    pixels = np.asarray(gray, dtype=np.float32)
    dark, paper = np.percentile(pixels, (1, 75))
    contrast = float(paper - dark)
    if paper < 80 or contrast < 48:
        return None
    # The disabled card uses darker paper and ink; neither identifies a title.
    ink = np.clip((float(paper) - pixels - .10 * contrast) / (.90 * contrast), 0, 1)
    strong = ink >= .36
    ys, xs = np.nonzero(strong)
    if not xs.size:
        return None
    left, right = xs.min(), xs.max() + 1
    top, bottom = ys.min(), ys.max() + 1
    width, height = right - left, bottom - top
    if (left == 0 or right == STRIP_SIZE[0] or abs(left + right - STRIP_SIZE[0]) > 7
            or width < 12 or not 1 <= top <= 6 or not 11 <= bottom <= 15
            or not 7 <= height <= 13 or not strong[top:bottom].any(axis=1).all()
            or not .17 <= xs.size / (width * height) <= .72):
        return None
    return np.rint(ink * 31).astype(np.uint8)


def _ocr_key(line: str) -> str:
    # OCR word spacing is not a glyph. Digits, punctuation, case and suffixes are.
    return ''.join(unicodedata.normalize('NFC', line).split())


@dataclass(frozen=True, slots=True)
class _Index:
    titles: tuple[str, ...]
    exact: dict[str, int]
    seen: frozenset[int]
    ids: np.ndarray
    strips: np.ndarray
    unit: np.ndarray
    phase_norms: np.ndarray


def _integer_views(strip):
    return np.lib.stride_tricks.sliding_window_view(np.pad(strip, 1), strip.shape)


def _phase_norms(strip):
    integer = _integer_views(strip).reshape(9, -1)
    # ||w @ integer||² = w @ (integer @ integer.T) @ w.T for each phase.
    # Cache just 81 norms per strip, not 81 full-size raster copies.
    return np.sqrt(((_PHASES @ (integer @ integer.T)) * _PHASES).sum(axis=1))


@cache
def _index() -> _Index | None:
    try:
        with np.load(REFERENCES, allow_pickle=False) as data:
            titles = tuple(data['titles'].tolist())
            ids = data['title_ids']
            strips = data['ink'].astype(np.float32)
    except (OSError, KeyError, ValueError, BadZipFile, EOFError):
        return None
    if (not len(ids) or ids.shape != (len(strips),) or ids.min() < 0 or ids.max() >= len(titles)
            or strips.shape != (len(ids), STRIP_SIZE[1], STRIP_SIZE[0])):
        return None
    exact = {_ocr_key(name): i for i, name in enumerate(titles)}
    matrix = strips.reshape(len(ids), -1)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    if len(exact) != len(titles) or not norms.all():
        return None
    return _Index(titles, exact, frozenset(ids.tolist()), ids, strips, matrix / norms,
                  np.stack([_phase_norms(strip) for strip in strips]))


def _half_steps(three):
    a, b, c = three
    return np.stack((a, (a + b) * .5, b, (b + c) * .5, c))


def _visual(index, ink, fractional):
    # Registration is translation only. Do not resize individual words:
    # a missing narrow suffix must stay missing.
    observed = ink.astype(np.float32)
    offsets = _integer_views(observed)
    if fractional:
        # Rounded endpoints at e.g. 125% DPI put the observed glyphs between
        # reference pixels. They have ALREADY been low-pass sampled. Model
        # that phase on the reference, instead of blurring the query again.
        # <shift(ref, d), query> = <ref, shift(query, -d)> for integer d;
        # interpolate those nine dot products, normalizing the shifted ref.
        matrix = index.strips.reshape(len(index.ids), -1)
        scores = matrix @ offsets[::-1, ::-1].reshape(9, -1).T @ _PHASES.T
        scores /= index.phase_norms * np.linalg.norm(observed)
    else:
        shifts = _half_steps(_half_steps(offsets).swapaxes(0, 1)).reshape(25, -1)
        scores = (index.unit @ shifts.T) / np.linalg.norm(shifts, axis=1)
    ref, phase = np.unravel_index(scores.argmax(), scores.shape)
    best = scores[ref, phase]
    title_id = int(index.ids[ref])
    # Compete against the best *different title*, not duplicate glyph renderings.
    if best < .94:
        return None, False
    runner = scores[index.ids != title_id].max(initial=0.)
    if best < .965 or best - runner < .025:
        return None, True

    # Long names share entire prefixes. Inspect each three-column strip too:
    # losing a numeral/stroke in an otherwise identical line is not a match.
    target = index.strips[ref]
    if fractional:
        target = (_PHASES[phase] @ _integer_views(target).reshape(9, -1)).reshape(ink.shape)
        sample = observed
    else:
        sample = shifts[phase].reshape(ink.shape)
    delta = np.abs(target - sample).sum(axis=0)
    ink_sum = (target + sample).sum(axis=0)
    overall = delta.sum() / ink_sum.sum()
    local = delta[:-2] + delta[1:-1] + delta[2:]
    mass = ink_sum[:-2] + ink_sum[1:-1] + ink_sum[2:]
    if (local / np.maximum(31 * 5, mass)).max() > min(.32, .11 + 2.2 * overall):
        return None, True
    return title_id, True


def resolve_reward_title(title_crop: Image.Image, ocr_text: str) -> str:
    """Return the canonical Korean catalog name, or '' if this card is unverified.

    Pass the original RGB client crop, not the separately padded/upscaled WinOCR
    bitmap. A badge, another slot and any inferred offer order are not titles.
    """
    ink = _glyph_ink(title_crop)
    if ink is None or (index := _index()) is None:
        return ''
    lines = [_ocr_key(line) for line in ocr_text.splitlines() if line.strip()]
    hits = {index.exact[key] for key in lines if key in index.exact}
    if len(hits) > 1:
        return ''
    w, h = title_crop.size
    integer_scale = w % STRIP_SIZE[0] == 0 and h == (w // STRIP_SIZE[0]) * STRIP_SIZE[1]
    visual, close = _visual(index, ink, fractional=not integer_scale)
    if visual is not None:
        return index.titles[visual] if not hits or visual in hits else ''
    # Never break a visual tie with OCR, or accept a lower OCR line as the
    # title. For an untemplated item accept only an exact first-line reading.
    exact = index.exact.get(lines[0]) if lines else None
    if close or exact is None or exact in index.seen:
        return ''
    title = index.titles[exact]
    # A two-syllable name can be very narrow; it cannot explain a whole sentence.
    cols = np.flatnonzero((ink >= 12).any(axis=0))
    width = cols[-1] - cols[0] + 1
    key = _ocr_key(title)
    hangul = sum('가' <= c <= '힣' for c in key)
    if not 7 * hangul - 2 <= width <= 12 * len(key) + 3 * title.count(' '):
        return ''
    return title
