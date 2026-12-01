"""Identify the highlighted Savior from the game’s own name and edition labels."""
from __future__ import annotations

import asyncio
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

import numpy as np

from journey_deck import has_visible_deck_layout


def _key(text: str) -> str:
    return re.sub(r'[^0-9a-z가-힣]', '', unicodedata.normalize('NFKC', text).casefold())


@dataclass(frozen=True, slots=True)
class Savior:
    id: int
    name: str
    title: str

    @property
    def label(self):
        return f'{self.name}  /  {self.title}' if self.title else self.name


class SaviorReader:
    def __init__(self, rows):
        self.by_name = {}
        self.rows = tuple(Savior(row['id'], row['name'], row['title']) for row in rows)
        for savior in self.rows:
            self.by_name.setdefault(_key(savior.name), []).append(savior)

    def identify(self, names, titles) -> Savior | None:
        keys = {_key(line) for line in names}
        recognized = {row for key in keys for row in self.by_name.get(key, ())}
        labels = {_key(line) for line in titles}
        if len(recognized) == 1:
            return next(iter(recognized))
        if not recognized:
            titles_match = [row for row in self.rows if _key(row.title) and _key(row.title) in labels]
            scores = sorted(((max((SequenceMatcher(None, n, _key(row.name), autojunk=False).ratio()
                                 for n in keys if len(n) >= 2), default=0), row) for row in titles_match),
                            key=lambda p: p[0], reverse=True)
            if scores and scores[0][0] >= (.50 if len(scores[0][1].name) == 2 else .65) and (
                len(scores) == 1 or scores[0][0] - scores[1][0] >= .20):
                return scores[0][1]
            return None
        exact = [r for r in recognized if _key(r.title) and _key(r.title) in labels]
        if len(exact) == 1:
            return exact[0]
        scored = sorted(((max((SequenceMatcher(None, _key(row.title), t, autojunk=False).ratio()
                               for t in labels if len(t) >= 4 and row.title), default=0), row)
                         for row in recognized), key=lambda pair: pair[0], reverse=True)
        return scored[0][1] if scored[0][0] >= .82 and scored[0][0] - scored[1][0] >= .15 else None

    async def read_stage(self, im, ocr, crop) -> str:
        if im.width < 720 or not 1.70 <= im.width / im.height <= 1.86:
            return ''
        # The back arrow must be in the foreground, not dim or blurred
        # behind a dialog whose background still says "여정 시작".
        back = np.asarray(crop(im, (27, 19, 41, 39))).min(axis=2)
        if (back >= 170).mean() < .07:
            return ''
        small, tall = await asyncio.gather(ocr(im, (96, 17, 150, 38)), ocr(im, (96, 18, 156, 35), True))
        if not any('여정시작' in _key(''.join(lines)) for lines in (small, tall)):
            return ''
        if has_visible_deck_layout(im):
            return 'ready'
        blue = np.asarray(crop(im, (653, 410, 690, 430))).astype(np.int16)
        button_is_blue = ((blue[..., 2] - blue[..., 0] > 58) & (blue[..., 1] > 70)).mean() > .45
        if button_is_blue and _key(''.join(await ocr(im, (652, 407, 748, 433)))) == '선택':
            return 'choose'
        auto_equip = _key(''.join(await ocr(im, (662, 380, 744, 403))))
        return 'parents' if any(label in auto_equip for label in ('자동장착', '자동장학')) else ''

    async def read_savior(self, im, ocr) -> Savior | None:
        whole, name, title = await asyncio.gather(
            ocr(im, (76, 111, 211, 148)), ocr(im, (76, 125, 177, 146)), ocr(im, (76, 111, 211, 129)))
        return self.identify((*name, *whole[-1:]), (*title, *whole[:-1]))
