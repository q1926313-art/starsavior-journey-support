"""Identify physical Arcana cards on journey prep and event screens.

References are the exact 278314 ArcanaImg sprites, linked by ArcanaId in
CLIENT_ARCANA_TEMPLET; see generate_journey_arcana_thumbnails.py. Card order,
character and preset are not identity evidence. EMPTY_SLOT is a visible
placeholder; None means that slot could not be read.
"""

from math import cos, radians, sin
from pathlib import Path

import numpy as np
from PIL import Image


REFERENCES = Path(__file__).with_name('journey-arcana-thumbnails.npz')
FACE_SIZE = (36, 68)
EMPTY_SLOT = 0
UNKNOWN_DECK = (None,) * 5

# Art rectangle, not card border, on the 800 x 450 game screen. Pillow QUAD
# takes upper-left, lower-left, lower-right, upper-right (x, y) pairs.
SLOT_QUADS = (
    (436.8, 145.5, 444.6, 235.0, 491.8, 231.8, 484.7, 141.7),
    (501.5, 155.2, 499.3, 250.5, 547.2, 251.5, 547.9, 157.4),
    (564.0, 164.7, 562.0, 256.0, 614.0, 257.6, 614.7, 162.5),
    (629.0, 144.6, 624.0, 237.3, 674.0, 239.4, 680.0, 144.6),
    (698.3, 154.9, 681.0, 250.0, 734.4, 259.4, 751.8, 162.3),
)

# The upper-left event badge is tilted, unlike the numbered deck slots.
# Coordinates are measured on the 1586 x 892 game client, without chrome.
_EVENT_QUAD = (78, 133, 102, 252, 165, 239, 141, 121)
_EVENT_CLIENT_SIZE = (1586, 892)

# The gold frame and shaded footer are UI overlays, not sprite evidence.
_EVENT_ROWS, _EVENT_COLS = np.mgrid[3:52, 4:32].reshape(2, -1)
_EVENT_OFFSETS = np.arange(-2, 3)
_EVENT_SAMPLE_ROWS = _EVENT_ROWS + np.repeat(_EVENT_OFFSETS, len(_EVENT_OFFSETS))[:, None]
_EVENT_SAMPLE_COLS = _EVENT_COLS + np.tile(_EVENT_OFFSETS, len(_EVENT_OFFSETS))[:, None]
_EVENT_MIN_CORRELATION = .82
_EVENT_MIN_MARGIN = .20
_EVENT_MAX_RGB_ERROR = 28.

# The prep page has a white preset-edit button and two carousel arrows.
# They stay visible when the start button is disabled or all five slots
# are empty, but disappear (or dim) behind pickers and dialogs.
_ARROW_Y, _ARROW_X = np.ogrid[:20, :16]
_ARROW = (2 <= _ARROW_Y) & (_ARROW_Y < 17) & (
    np.abs(_ARROW_X - (3 + np.abs(_ARROW_Y - 9))) <= 2)


def _light_patch(im: Image.Image, box):
    sx, sy = im.width / 800, im.height / 450
    x1, y1, x2, y2 = box
    patch = im.crop((round(x1 * sx), round(y1 * sy), round(x2 * sx), round(y2 * sy)))
    size = x2 - x1, y2 - y1
    if patch.mode != 'RGB':
        patch = patch.convert('RGB')
    if patch.size != size:
        patch = patch.resize(size, Image.Resampling.BILINEAR)
    return np.asarray(patch).min(axis=2)


def has_visible_deck_layout(im: Image.Image) -> bool:
    if im.width < 720 or not 1.70 <= im.width / im.height <= 1.86:
        return False
    edit_fill = (_light_patch(im, (572, 98, 591, 116)) >= 195).mean()
    if not .54 <= edit_fill <= .86:
        return False
    left = _light_patch(im, (418, 191, 434, 211)) >= 170
    right = _light_patch(im, (754, 191, 770, 211))[:, ::-1] >= 170
    return all(np.count_nonzero(arrow & _ARROW) >= 14
               and np.count_nonzero(arrow & ~_ARROW) <= 32 for arrow in (left, right))


def _is_empty(face: np.ndarray) -> bool:
    # The rectified placeholder shows a thin pale plus over a charcoal
    # background. Accept small offsets and antialiasing in the cross arms.
    center = face[24:45, 8:28]
    if (center.max(axis=2) < 76).mean() < .75:
        return False
    mark = center.min(axis=2) >= 90
    horizontal = mark[5:14] | mark[6:15]
    vertical = mark[:, 6:14] | mark[:, 7:15]
    crosses = horizontal[:, 6:14] | horizontal[:, 7:15]
    return bool((crosses & (horizontal.sum(axis=1) >= 12)[:, None] & (vertical.sum(axis=0) >= 12)).any())

# Do not match the icon column, level/rank text, or dark footer gradient.
_y, _x = np.ogrid[:FACE_SIZE[1], :FACE_SIZE[0]]
_ROWS, _COLS = np.nonzero((5 <= _y) & (_y < 43) & (_x <= 31)
                          & ((_x >= 11) | ((_x >= 5) & (_y >= 25))))
# On real preset transitions the cards move a few pixels independently.
_offsets = np.arange(-4, 5, 2)
_SAMPLE_ROWS = _ROWS[None, :] + np.repeat(_offsets, len(_offsets))[:, None]
_SAMPLE_COLS = _COLS[None, :] + np.tile(_offsets, len(_offsets))[:, None]
_fine = np.arange(-4, 5)
_FINE_ROWS = _ROWS[None, :] + np.repeat(_fine, len(_fine))[:, None]
_FINE_COLS = _COLS[None, :] + np.tile(_fine, len(_fine))[:, None]

# A populated card also rocks and changes apparent size. Fit these poses only
# on a miss; include all reference cards as competitors across the whole fit.
def _moving_quads(quad):
    points = np.asarray(quad).reshape(4, 2)
    center = points.mean(axis=0)
    for zoom in (1., 1.06, .94):
        for angle in (-4, 0, 4):
            c, s = cos(radians(angle)), sin(radians(angle))
            yield tuple(((points - center) @ np.array(((c, s), (-s, c))) * zoom + center).ravel())


_MOVING = tuple(tuple(_moving_quads(q)) for q in SLOT_QUADS)

MIN_CORRELATION = 0.70
MIN_MARGIN = 0.16
MAX_RGB_ERROR = 39.0


def unit_vectors(rgb):
    centered = rgb - rgb.mean(axis=-2, keepdims=True)
    vector = centered.reshape(*centered.shape[:-2], -1)
    vector /= np.maximum(np.linalg.norm(vector, axis=-1, keepdims=True), 1.)
    return vector


class DeckReader:
    def __init__(self, cards):
        self._card_ids = frozenset(card['id'] for card in cards)
        with np.load(REFERENCES, allow_pickle=False) as bundle:
            self._ids = tuple(map(int, bundle['ids']))
            images = bundle['images']
        if (len(self._ids) < 2 or len(set(self._ids)) != len(self._ids)
                or images.shape != (len(self._ids), FACE_SIZE[1], FACE_SIZE[0], 3)
                or images.dtype != np.uint8):
            raise ValueError('Invalid journey Arcana thumbnail data')
        # Include every reference as a competitor even when the caller's
        # catalog is incomplete, but only emit IDs the caller knows.
        self._colors = np.ascontiguousarray(images[:, _ROWS, _COLS], dtype=np.float32)
        self._vectors = unit_vectors(self._colors)
        self._event_colors = np.ascontiguousarray(images[:, _EVENT_ROWS, _EVENT_COLS], dtype=np.float32)
        self._event_vectors = unit_vectors(self._event_colors)

    def event_card(self, im: Image.Image) -> int | None:
        """Read the artwork in the event badge on a game-client image."""
        if im.width < 720 or not 1.70 <= im.width / im.height <= 1.86:
            return None
        scale = (im.width / _EVENT_CLIENT_SIZE[0], im.height / _EVENT_CLIENT_SIZE[1])
        coords = tuple(v * scale[i % 2] for i, v in enumerate(_EVENT_QUAD))
        patch = im.transform(FACE_SIZE, Image.Transform.QUAD, coords, Image.Resampling.BILINEAR)
        if patch.mode != 'RGB':
            patch = patch.convert('RGB')
        colors = np.asarray(patch)[_EVENT_SAMPLE_ROWS, _EVENT_SAMPLE_COLS].astype(np.float32)
        poses = unit_vectors(colors) @ self._event_vectors.T
        scores = poses.max(axis=0)
        best = scores.argmax()
        card = self._ids[best]
        if (card not in self._card_ids or scores[best] < _EVENT_MIN_CORRELATION
                or scores[best] - np.partition(scores, -2)[-2] < _EVENT_MIN_MARGIN):
            return None
        aligned = colors[poses[:, best].argmax()]
        if np.abs(aligned - self._event_colors[best]).mean() <= _EVENT_MAX_RGB_ERROR:
            return card
        return None

    def _scores(self, face, rows=_SAMPLE_ROWS, cols=_SAMPLE_COLS):
        colors = face[rows, cols].astype(np.float32)
        scores = unit_vectors(colors) @ self._vectors.T
        best_scores = scores.max(axis=0)
        best = best_scores.argmax()
        aligned = colors[scores[:, best].argmax()]
        error = np.abs(aligned - self._colors[best]).mean()
        return best_scores, best, error

    def _match(self, scores, best, error):
        card = self._ids[best]
        if (card in self._card_ids and scores[best] >= MIN_CORRELATION and error <= MAX_RGB_ERROR
                and scores[best] - np.partition(scores, -2)[-2] >= MIN_MARGIN):
            return card
        return None

    def read(self, im: Image.Image) -> tuple[int | None, ...]:
        """Return five left-to-right slot observations; never shift gaps."""
        if not has_visible_deck_layout(im):
            return UNKNOWN_DECK
        if im.mode != 'RGB':
            im = im.convert('RGB')
        scale = (im.width / 800, im.height / 450)
        result = []
        def rectify(quad):
            coords = tuple(v * scale[i % 2] for i, v in enumerate(quad))
            return np.asarray(im.transform(FACE_SIZE, Image.Transform.QUAD, coords, Image.Resampling.BILINEAR))

        for quad, moving in zip(SLOT_QUADS, _MOVING):
            face = rectify(quad)
            if _is_empty(face):
                result.append(EMPTY_SLOT)
                continue
            scores, best, error = self._scores(face)
            card = self._match(scores, best, error)
            if card is None:
                for pose in moving:
                    other, candidate, rgb_error = self._scores(rectify(pose), _FINE_ROWS, _FINE_COLS)
                    if other[candidate] > scores[best]:
                        best, error = candidate, rgb_error
                    np.maximum(scores, other, out=scores)
                card = self._match(scores, best, error)
            result.append(card)
        return tuple(result)
