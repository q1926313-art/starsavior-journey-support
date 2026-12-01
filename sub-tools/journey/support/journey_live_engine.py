"""Read-only Star Savior window recognition and reward comparison.

No game input, process memory, network, or frame persistence. Two distinct
window captures must agree before a recommendation; archived images are a
separate, clearly labelled source. The extractor's build is not a live check.
"""
from __future__ import annotations

import asyncio
import ctypes as C
from ctypes import wintypes as W
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from pathlib import Path
import json
import re
import sys
import unicodedata

import numpy as np
from PIL import Image, ImageOps
import psutil
import winocr

from journey_choice_positions import position_match
from journey_deck import EMPTY_SLOT, DeckReader
from journey_gear import recommended_charms
from journey_identity import SaviorReader
from journey_menu_ocr import MenuOCR
from journey_result import (ScreenEffect, corroborated_potential_name, potential_display_name,
                            potential_name_index, read_screen_effects)
from journey_reward_text import catalog_skill_name, condition_text, player_name, project_choice
from journey_reward_titles import resolve_reward_title


HERE = Path(__file__).resolve().parent
CATALOG = HERE / 'journey-event-rewards.json'
BUILD = 278314
GOALS = ('안전', '잠재 포인트', '기력', '여정 주화', '힘', '체력', '인내', '집중', '보호')
STATS = GOALS[4:]
GOAL_INDEX = {'기력': 0, '잠재 포인트': 1, '여정 주화': 2, **{k: i for i, k in enumerate(STATS, 3)}}
WINDOW = 'starsavior.exe'
REF_SIZE = (800, 450)
REST = (
    ('노숙', 0, 30, '기력 +30', '해로운 여정 상태가 드물게 발동할 수 있음.'),
    ('숙소', 30, 30, '기력 +30~50 · 컨디션 +1~2', '주화 30 필요. 성공 단계별 보상 범위.'),
    ('명상실', 60, 60, '기력 +60~80', '주화 60 필요. 유리한 상태 발동, 해로운 상태는 드물게 해제.'),
)
REST_SOURCE = '278314 CLIENT_JOURNEY_REST_TEMPLET · 쉬움·보통·어려움 휴식 #1011'
IS_ARCHIVE = '보관 화면 · 실시간 아님'


def load_catalog(path=CATALOG):
    data = json.loads(path.read_bytes())
    if data.get('build') != BUILD or not all(isinstance(data.get(key), list) and data[key]
                                             for key in ('events', 'potentials', 'arcana', 'saviors')):
        raise ValueError('여정 보상·아르카나 데이터가 일치하지 않아요.')
    if not data.get('training'):
        raise ValueError('여정 훈련 일정이 없어요.')
    return data


def _event_routes(difficulty):
    routes = json.loads((HERE / 'journey-difficulty-routes.json').read_bytes())
    if routes.get('build') != BUILD or not (ids := routes['events'].get(difficulty)):
        raise ValueError(f'{difficulty} 여정의 이벤트 경로를 확인할 수 없어요.')
    return frozenset(ids), frozenset(i for route in routes['events'].values() for i in route)


# 11/29 Hard run, j25-thunder-reward1 and j32-fog-choice. The screens prove
# the menus occurred, not which of six same-title event IDs the game fired.
_HARD_MENUS = {
    '오늘의 날씨 - 낙뢰': ('고작 천둥번개를 겁낼 수는 없지!', '무리하지 말고 대피하자.'),
    '오늘의 날씨 - 안개': ('시야가 조금 좁아졌을 뿐이야!', '위험하니 숙소로 돌아가자.'),
}


# CLIENT_JOURNEY_PF_HARD_SELECT01_STANDBY: both UID 2 replies have no
# JumpAnchorId and continue at UID 4. Only the later UID 19 menu has rewards.
_DIRECTION_DIALOGUE = (
    # WinOCR readings of the short first reply in the witnessed opening menu.
    {'label': '뭐, 그럭저럭…?', 'label_aliases': ['위, 그리저력…?', '위, 그리저리…?']},
    {'label': '아직 어떤 식으로 지도할지 고민중이지만.'},
)


def _witnessed_menu(events, title, buttons):
    common = None
    sources = []
    for event in events:
        if title not in (event['title'], *event.get('aliases', ())):
            continue
        if (any(event.get(k) for k in ('unit', 'arcana', 'requirements', 'arcana_requirements'))
                or len(event['choices']) != len(buttons)):
            return None
        choices = []
        anchors = []
        for button in buttons:
            matches = [row for row in event['choices'] if button in _choice_labels(row)]
            if len(matches) != 1:
                return None
            row = {k: v for k, v in matches[0].items() if k not in ('label', 'label_aliases')}
            choices.append(dict(row, label=button))
            anchors.append(event['choices'].index(matches[0]))
        if common is not None and common != choices:
            return None
        common = choices
        sources.append((event['source'], tuple(anchors)))
    if common:
        return {'id': None, 'title': title, 'choices': common, 'witnessed': True,
                'witnessed_sources': tuple(sources)}


@dataclass(frozen=True, slots=True)
class Target:
    hwnd: int
    pid: int
    title: str


@dataclass(frozen=True, slots=True)
class Row:
    label: str
    reward: str
    detail: str = ''
    potentials: tuple[str, ...] = ()
    locked: bool = False
    uncertainty: str = field(default='', kw_only=True)
    click_skills: tuple[str, ...] = field(default=(), kw_only=True)


@dataclass(frozen=True, slots=True)
class PotentialLine:
    name: str
    level: int
    discount: int | None
    price: int | None


@dataclass(frozen=True, slots=True)
class Progress:
    date: str = ''
    training_left: int | None = None
    includes_current: bool = False
    potentials: tuple[PotentialLine, ...] = ()
    potentials_visible: bool = False
    fresh_date: bool = False
    turn: int | None = None


@dataclass(frozen=True, slots=True)
class Snapshot:
    screen: str
    status: str
    headline: str
    detail: str
    evidence: str = ''
    rows: tuple[Row, ...] = ()
    arcana: tuple[str, ...] = ()
    progress: Progress = Progress()
    savior: str = ''
    selection: str = ''
    deck: tuple[str, ...] = ()
    choice_centers: tuple[int, ...] = ()
    unit_id: int | None = None
    deck_ids: tuple[int | None, ...] = ()
    awards: tuple[ScreenEffect, ...] = ()
    recommended_cards: tuple[str, ...] = ()


def user32():
    return C.windll.user32


def pid_for(hwnd):
    pid = W.DWORD()
    user32().GetWindowThreadProcessId(W.HWND(hwnd), C.byref(pid))
    return pid.value


def game_process(pid):
    try:
        p = psutil.Process(pid)
        return p if p.name().casefold() == WINDOW else None
    except (psutil.Error, OSError):
        return None


def targets():
    u = user32()
    matches = []
    checked = {}
    callback = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)

    @callback
    def visit(hwnd, _):
        if not u.IsWindowVisible(W.HWND(hwnd)) or not u.GetWindowTextLengthW(W.HWND(hwnd)):
            return True
        pid = pid_for(hwnd)
        if not pid:
            return True
        if pid not in checked:
            checked[pid] = game_process(pid) is not None
        if checked[pid]:
            text = C.create_unicode_buffer(256)
            u.GetWindowTextW(W.HWND(hwnd), text, len(text))
            matches.append(Target(hwnd, pid, text.value))
        return True

    u.EnumWindows(visit, 0)
    return sorted(matches, key=lambda row: (row.title, row.pid, row.hwnd))


def grab(target):
    w = W.HWND(target.hwnd)
    u = user32()
    p = game_process(target.pid)
    if p is None or not u.IsWindow(w) or not u.IsWindowVisible(w) or u.IsIconic(w) or pid_for(target.hwnd) != target.pid:
        raise ValueError('선택한 게임 창을 읽을 수 없어요. 창을 복원하거나 다시 선택하세요.')
    # Keeps the same game-only PrintWindow route as the offline support tool.
    sys.path.insert(0, str(HERE.parents[1]))
    try:
        from wincap import capture
    finally:
        sys.path.pop(0)
    bgr = capture(w)
    if bgr is None or pid_for(target.hwnd) != target.pid or not p.is_running():
        raise ValueError('게임 창 캡처 실패 또는 창이 바뀌었어요.')
    return Image.fromarray(bgr[:, :, ::-1])


def norm(s):
    return re.sub(r'[^0-9a-z가-힣]', '', unicodedata.normalize('NFKC', s).casefold())


def point_crop(im, box):
    sx, sy = im.width / REF_SIZE[0], im.height / REF_SIZE[1]
    return im.crop(tuple(round(p * (sx if i % 2 == 0 else sy)) for i, p in enumerate(box)))


# Each dialogue button has either a four-point diamond or a padlock at its left.
# Other screen types do not use these at the same x and bottom-aligned y band.
DIAMOND = np.array([[c == '#' for c in s] for s in (
    '....#....', '....#....', '...###...', '..#####..', '..#####..',
    '...###...', '....#....', '....#....',
)])
# The padlock has a hollow shackle and a keyhole. '?' leaves gray antialiasing
# pixels unscored; the dark areas distinguish it from a filled bright decoration.
_PADLOCK = np.array([list(s) for s in (
    '..#..##..', '.?....#..', '.?....#..', '.##...#..', '.#######.',
    '.##?.###.', '.##?.###.', '.###?###.', '.#######.', '.#######.',
)])
_PADLOCK_LIGHT = _PADLOCK == '#'
_PADLOCK_DARK = _PADLOCK == '.'


def _anchor_positions(pixels, light, dark, min_hit, max_noise, top, locked):
    windows = np.lib.stride_tricks.sliding_window_view(pixels, light.shape)[:, 1:4]
    hit = (windows & light).sum(axis=(2, 3))
    noise = (windows & dark).sum(axis=(2, 3))
    return [(int(hit[y, x] - noise[y, x]), int(y) + top + light.shape[0] // 2, locked)
            for y, x in zip(*np.nonzero((hit >= min_hit) & (noise <= max_noise)))]


def anchors(im) -> tuple[tuple[int, bool], ...]:
    left, top, right, bottom = 542, 105, 555, 335
    sx, sy = im.width / REF_SIZE[0], im.height / REF_SIZE[1]
    # Sample the exact reference strip before rounding; a pixel shift in this
    # narrow strip can erase the shackle at supported non-reference resolutions.
    source = im.resize((right-left, bottom-top), Image.Resampling.BILINEAR,
                       box=(left*sx, top*sy, right*sx, bottom*sy))
    pixels = np.asarray(source).min(axis=2)
    positions = _anchor_positions(pixels >= 178, DIAMOND, ~DIAMOND, 15, 5, top, False)
    positions.extend(_anchor_positions(pixels >= 165, _PADLOCK_LIGHT, _PADLOCK_DARK, 31, 8, top, True))
    peaks = []
    for _, center, locked in sorted(positions, reverse=True):
        if all(abs(center - y) >= 19 for y, _ in peaks):
            peaks.append((center, locked))
    # The visible menu is bottom aligned. Walk consecutive rows upwards; don't
    # count bright background decorations far away from the menu.
    rows = [(y, locked) for y, locked in peaks if 314 <= y <= 330]
    if len(rows) != 1:
        return ()
    for y, locked in sorted(peaks, reverse=True):
        if y >= rows[0][0]:
            continue
        gap = rows[-1][0] - y
        if gap > 44:
            break
        if gap >= 25:
            rows.append((y, locked))
    return tuple(reversed(rows)) if len(rows) <= 8 else ()


async def ocr(im, box, variant=False):
    raw = point_crop(im, box)
    w, h = (box[2]-box[0])*4, (box[3]-box[1])*4
    image = raw.resize((w, h), Image.Resampling.LANCZOS)
    if variant:
        image = ImageOps.autocontrast(image.convert('L'), cutoff=3)
    result = await winocr.recognize_pil(image, 'ko-KR')
    return tuple(line.text.strip() for line in result.lines if line.text.strip())


async def read_reward_card(im, x) -> str:
    # A card is identified by its own title, never its body or its neighbours.
    strip = point_crop(im, (x-67, 175, x+67, 192))
    title = point_crop(im, (x-55, 175, x+55, 191)).resize((440, 64), Image.Resampling.LANCZOS)
    title = ImageOps.expand(title, border=12, fill=(223, 223, 223))
    result = await winocr.recognize_pil(title, 'ko-KR')
    labels = '\n'.join(line.text for line in result.lines)
    return resolve_reward_title(strip, labels)


async def read_coins(im):
    crop = point_crop(im, (485, 19, 505, 32))
    gray = ImageOps.autocontrast(crop.resize((120, 78), Image.Resampling.LANCZOS).convert('L'))
    digits = ImageOps.expand(gray.point(lambda n: 0 if n >= 160 else 255), border=30, fill=255)
    result = await winocr.recognize_pil(digits, 'ko-KR')
    return int(text) if re.fullmatch(r'[0-9]{1,4}', text := result.text.strip()) else None


def variants(value):
    return tuple(dict.fromkeys(norm(s) for s in value if norm(s)))


def _button_key(text):
    # Ellipses and questions can be complete replies, especially in one-button dialogue.
    return norm(text) or ''.join(c for c in unicodedata.normalize('NFKC', text) if not c.isspace())


def _literal_key(text):
    return ' '.join(unicodedata.normalize('NFKC', text).split())


def _button_variants(texts):
    return tuple(dict.fromkeys(key for text in texts if (key := _button_key(text))))


def ratio(a, b):
    return 1.0 if a == b else SequenceMatcher(None, a, b, autojunk=False).ratio()


@dataclass(frozen=True, slots=True)
class Reading:
    kind: str
    title: tuple[str, ...] = ()
    choices: tuple[tuple[str, ...], ...] = ()
    coin: int | None = None
    info: str = ''
    centers: tuple[int, ...] = ()
    locked: tuple[bool, ...] = ()
    event_card: int | None = None
    # Per-request advice inputs, never evidence of what was visible in setup.
    manual_unit_id: int | None = None
    manual_deck_ids: tuple[int, ...] = ()
    reward_titles: tuple[str, ...] = ()


async def arcana_effects(im):
    top = 183
    strip = point_crop(im, (570, top, 642, 333)).resize((18, 333-top), Image.Resampling.BILINEAR)
    light = np.asarray(strip).mean(axis=(1, 2)) > 246
    edges = np.flatnonzero(np.diff(np.pad(light, 1)))
    rows = [(top + a - 2, top + b + 1) for a, b in zip(edges[::2], edges[1::2]) if 15 <= b-a <= 33]
    if rows:
        lines = await asyncio.gather(*(ocr(im, (382, a, x, b)) for a, b in rows for x in (682, 550)))
        formatted = []
        for wide, narrow in zip(lines[::2], lines[1::2]):
            long, short = ' '.join(wide), ' '.join(narrow)
            # A second crop can recover small punctuation such as the decimal
            # point. Do not prefer it if the two readings disagree on digits.
            decimal = re.search(r'\d+\.\d+%', short)
            if decimal and decimal[0].replace('.', '') in long:
                long = short
            formatted.append(long or short)
        return '\n'.join(line for line in formatted if line)
    return '\n'.join(await ocr(im, (370, 190, 684, 331)))


async def _event_reading(im, marks, reader):
    text = await reader.read(im, marks)
    ys, locked = zip(*marks)
    return Reading('event', text.title, text.choices, centers=ys, locked=locked), text.dates


async def observe(im, *, marks=None):
    if not 1.70 <= im.width / im.height <= 1.86 or im.width < 720:
        return Reading('unsupported', info='16:9 게임 창, 너비 720px 이상이 필요해요.')
    if marks is None:
        marks = anchors(im)
    if marks:
        reading, _ = await _event_reading(im, marks, MenuOCR())
        return reading
    header = await ocr(im, (44, 10, 165, 36), True)
    if '보상선택' in norm(''.join(header)):
        centers = (228, 400, 573)
        if all(np.asarray(point_crop(im, (x-48, 170, x+48, 253))).mean() >= 150 for x in centers):
            titles = await asyncio.gather(*(read_reward_card(im, x) for x in centers))
            return Reading('reward_cards', reward_titles=tuple(titles))
        return Reading('reward_cards', info='카드 배치 미확인')
    if np.asarray(point_crop(im, (367, 104, 490, 120))).mean() > 185:
        nav = norm(''.join(await ocr(im, (260, 122, 361, 237), True)))
        if sum(label in nav for label in ('여정효과', '고유효과', '여정이벤트', '에피소드')) >= 2:
            title, visible = await asyncio.gather(ocr(im, (367, 119, 668, 164), True), arcana_effects(im))
            return Reading('arcana_detail', title, info=visible)
    right, command = await asyncio.gather(ocr(im, (642, 143, 750, 278)), ocr(im, (662, 396, 714, 414)))
    if '휴식' in ''.join(command) and sum(any(label in x for x in right) for label in ('노숙', '숙소', '명상')) >= 2:
        area, money = await asyncio.gather(
            ocr(im, (36, 393, 212, 427)), read_coins(im))
        coin = money
        place = norm(' '.join(area))
        ordinary = ('noa' in place and '숙박' in place) or any(k in place for k in ('캔들스퀘어', '아가논', '엔델'))
        return Reading('rest', coin=coin, info='표준 지역 화면' if ordinary else '지역 판독 미확인')
    if '훈련' in ''.join(command) and any('훈련' in x for x in right):
        panes = ' / '.join(await ocr(im, (635, 106, 759, 326)))
        return Reading('training', info=panes)
    setup, counter, event_label = await asyncio.gather(
        ocr(im, (604, 398, 768, 435)), ocr(im, (595, 48, 634, 73)), ocr(im, (91, 76, 168, 93)))
    if '아르카나이벤' in norm(''.join(event_label)):
        return Reading('arcana_event', await ocr(im, (91, 93, 284, 111)))
    if re.fullmatch(r'\d{1,3}/\d{1,3}', ''.join(counter)):
        footer = await ocr(im, (31, 421, 396, 443))
        if '아르카' in norm(''.join(footer)):
            return Reading('arcana_setup')
    if '여정시작' in norm(''.join(setup)):
        return Reading('arcana_setup')
    return Reading('waiting', info='여정에서 선택지가 나타나면 읽어요. 이전 화면 추천은 지웠어요.')


def _physical_events(events):
    """Index actual prompts separately from the one-based reward table, including many-to-one branches."""
    yield from events
    for event in events:
        anchors = event['choices']
        seen = set()
        for menu in event.get('menus', ()):
            buttons = menu['buttons']
            if not buttons:
                continue
            signature = tuple((b['label'], b['anchor'], bool(b.get('shared'))) for b in buttons)
            if signature in seen:
                continue
            seen.add(signature)
            positions = tuple(a for _, a, _ in signature)
            choices = []
            for label, a, shared in signature:
                if type(a) is int and 1 <= a <= len(anchors):
                    row = {k: v for k, v in anchors[a - 1].items() if k not in ('label_aliases', 'label_sources')}
                    if shared:
                        row['script_effect'] = 'shared'
                else:
                    row = {'script_effect': 'continue' if a == 0 else 'unknown'}
                row['label'] = label
                choices.append(row)
            yield {**event, 'choices': choices, 'script_menu': menu['source'], 'script_anchors': positions}


class Rewards:
    def __init__(self, data, allowed_ids=None, witnessed_menus=None, *, routed_ids=None):
        self.arcana = {r['id']: r for r in data['arcana']}
        self.arcana_by_name = {}
        for card in self.arcana.values():
            self.arcana_by_name.setdefault(norm(card['name']), []).append(card)
        self.potential_names = {row['id']: row['name'] for row in data.get('potentials', ())
                                if catalog_skill_name(row['name'])}
        # Group lookup selects the first bound source before playing its
        # script (NKCJourneyEventGroupTemplet, Star.Templets 18857–18880).
        self.bound_sources = {}
        for event in data['events']:
            if owner := event.get('unit'):
                self.bound_sources.setdefault((event['id'], owner), event.get('source', ''))
        self.events = tuple(_physical_events(data['events']))
        self.allowed_ids = allowed_ids
        self.scoped = allowed_ids is not None
        self.by_title = {}
        self.excluded_titles = set()
        self.excluded_indices = set()
        self.unrouted_by_title = {}
        self.unrouted_indices = set()
        self.menu_by_text = {}
        self.menu_labels = {}
        self.unread_menus = {}
        self.witnessed = {norm(t): menu for t, buttons in (witnessed_menus or {}).items()
                          if (menu := _witnessed_menu(data['events'], t, buttons)) is not None}
        for i, event in enumerate(self.events):
            if 'menus' in event and 'script_menu' not in event:
                # The raw row remains available for provenance and previews. Its
                # reward positions (or aliases from different cuts) are not a prompt.
                continue
            keys = variants((event.get('title', ''), *event.get('aliases', ())))
            if allowed_ids is None or event['id'] in allowed_ids:
                index = self.by_title
            elif routed_ids is not None and event['id'] not in routed_ids:
                self.unrouted_indices.add(i)
                index = self.unrouted_by_title
            else:
                self.excluded_titles.update(keys)
                self.excluded_indices.add(i)
                index = None
            if index is not None:
                for key in keys:
                    index.setdefault(key, set()).add(i)
            size = len(event['choices'])
            if not size or (size == 1 and not event.get('script_menu')):
                continue
            labels = tuple(frozenset(_button_variants(_choice_labels(row))) for row in event['choices'])
            if not all(labels):
                self.unread_menus.setdefault(size, set()).add(i)
                continue
            self.menu_labels[i] = labels
            for text in set().union(*labels):
                self.menu_by_text.setdefault((size, text), set()).add(i)

    def match_arcana(self, title):
        for text in reversed(title):
            key = norm(text)
            exact = self.arcana_by_name.get(key, ())
            if exact:
                return exact[0] if len(exact) == 1 else None
            if len(key) >= 6:
                ranked = sorted(((ratio(key, name), name) for name in self.arcana_by_name), reverse=True)
                score, name = ranked[0]
                candidates = self.arcana_by_name[name]
                if score >= .87 and score - ranked[1][0] >= .12 and len(candidates) == 1:
                    return candidates[0]
        return None

    @staticmethod
    def arcana_label(card):
        identity = ' / '.join(part for part in (card['owner'], card['name']) if part)
        return '  ·  '.join(part for part in (identity, card['grade'], f'{card["stat"]} 훈련' if card['stat'] else '') if part)

    def linked_arcana(self, titles, *, show_candidates=False):
        options = {tuple(self.events[i].get('arcana', ()))
                   for key in variants(titles) for i in self.by_title.get(key, ())}
        if len(options) == 1:
            return self.card_labels(next(iter(options)))
        if show_candidates and options and all(options):
            ids = sorted({aid for group in options for aid in group})
            return tuple(f'후보  {label}' for label in self.card_labels(ids))
        return ()

    def card_labels(self, ids):
        return tuple(self.arcana_label(self.arcana[aid]) for aid in ids)

    def _eligible_unit(self, event, unit):
        owner = event.get('unit')
        if unit is not None:
            bound = self.bound_sources.get((event['id'], unit))
            if bound is not None:
                return owner == unit and event.get('source', '') == bound
        return owner is None

    def match(self, reading, unit=None, deck=()):
        titles = variants(reading.title)
        direct = set().union(*(self.by_title.get(x, set()) for x in titles))
        deck_ids = {aid for aid in deck if aid not in (None, EMPTY_SLOT)}
        artwork = reading.event_card
        if not direct:
            for title in titles:
                if artwork is None and (menu := self.witnessed.get(title)):
                    mapping = match_choices(reading.choices, menu['choices'])
                    if (len(mapping) == len(menu['choices']) and None not in mapping
                            and _exact_choice_count(reading.choices, menu['choices'], mapping)):
                        return menu, mapping
            if not self.excluded_titles.isdisjoint(titles):
                return None, ()
            unrouted = set().union(*(self.unrouted_by_title.get(x, ()) for x in titles))
            if unrouted:
                return self._match_visible_menu(reading, unrouted, unit, set(), route_unverified='title',
                                                artwork=artwork) or (None, ())
            if artwork is None and self.unrouted_indices and len(reading.choices) >= 3:
                menu = self._unrouted_visible_menu(reading, unit)
                if menu is not None:
                    return menu
        if artwork is not None:
            candidates = direct or self._near_title_candidates(titles)
            return self._match_visible_menu(reading, candidates, unit, deck_ids, artwork=artwork) or (None, ())
        menu = self._match_visible_menu(reading, direct, unit, deck_ids)
        if menu is not None:
            return menu
        if len(reading.choices) == 1:
            # A solitary reply must itself occur as a complete physical prompt.
            return None, ()
        exact = bool(direct)
        if not direct:
            direct = self._near_title_candidates(titles)
        if self.scoped or unit is not None:
            direct = {i for i in direct if self._eligible_unit(self.events[i], unit)}
        if self.scoped:
            unpinned = {i for i in direct if (cards := self.events[i].get('arcana'))
                        and deck_ids.isdisjoint(cards)}
            direct = direct - unpinned
        if not direct:
            return None, ()
        if exact and len(direct) == 1:
            event = self.events[next(iter(direct))]
            if unit is None and event.get('unit') is not None:
                return None, ()
            mapping = match_choices(reading.choices, event['choices'])
            if any(i is not None for i in mapping) and not _exact_choice_count(reading.choices, event['choices'], mapping):
                return None, ()
            return event, mapping
        complete = []
        for i in direct:
            event = self.events[i]
            mapping = match_choices(reading.choices, event['choices'])
            matched = sum(x is not None for x in mapping)
            full = matched == len(mapping) == len(event['choices'])
            if not matched or (not exact and (not full or matched < 2)):
                continue
            exact_labels = _exact_choice_count(reading.choices, event['choices'], mapping)
            if not exact_labels:
                continue
            # A shared title or subset of buttons cannot establish a source variant by context alone.
            rank = (full, matched, exact_labels, full and not deck_ids.isdisjoint(event.get('arcana', ())))
            complete.append((rank, event, mapping))
        if not complete:
            return None, ()
        top = max(rank for rank, _, _ in complete)
        winners = sorted(((event, mapping) for rank, event, mapping in complete if rank == top),
                         key=lambda winner: winner[0]['id'])
        if unit is None and any(event.get('unit') is not None for event, _ in winners):
            return None, ()
        return self._combine_matches(winners, allow_alternatives=exact and top[0] and top[2] == len(winners[0][1]))

    def _near_title_candidates(self, titles):
        return {i for t in titles if len(t) >= 5 for key, ids in self.by_title.items()
                if ratio(t, key) >= .86 for i in ids}

    def _unrouted_visible_menu(self, reading, unit):
        # Compare across every route. OCR can append a separate HUD price to
        # a literal label; corroborate it with the cost on that exact anchor.
        prices = {}
        choices = []
        for slot, names in enumerate(reading.choices):
            cleaned = []
            for line in names:
                price = re.fullmatch(r'(.+?)\s+(\d{1,4})\s*', line)
                if price:
                    line = price[1]
                    prices.setdefault((slot, norm(line)), set()).add(int(price[2]))
                cleaned.append(line)
            choices.append(tuple(cleaned))
        matches = self._literal_menus(choices, (), all_routes=True)
        unrouted = matches.keys() & self.unrouted_indices
        if not unrouted:
            return None
        if len(matches) != 1:
            return None, ()
        if reading.title and self._near_title_candidates(variants(reading.title)):
            return None, ()
        observations = tuple(frozenset(_button_variants(row)) for row in choices)
        i, order = next(iter(matches.items()))
        title = norm(self.events[i]['title'])
        if not title:
            return None, ()
        for slot, (names, source) in enumerate(zip(observations, order)):
            keys = names & self.menu_labels[i][source]
            if not any(len(text) >= 6 for text in keys):
                return None, ()
            costs = self.events[i]['choices'][source].get('conditions', ())
            if any(f'오래된 주화 {price} 소모' not in costs
                   for text in keys for price in prices.get((slot, text), ())):
                return None, ()
        direct = self.unrouted_by_title[title]
        return self._match_visible_menu(replace(reading, choices=tuple(choices)), direct, unit, set(),
                                        route_unverified='menu') or (None, ())

    def _match_visible_menu(self, reading, direct, unit, deck_ids, *, route_unverified=False, artwork=None):
        recovered = False
        size = len(reading.choices)
        if not size:
            return None
        if size == 1:
            if not direct:
                return None
            matches = self._literal_menus(reading.choices, direct)
            if artwork is not None:
                matches = {i: order for i, order in matches.items() if artwork in self.events[i].get('arcana', ())}
        elif route_unverified == 'menu':
            matches = self._literal_menus(reading.choices, direct)
        elif artwork is not None and not direct:
            matches = {i: order for i, order in self._literal_menus(reading.choices, ()).items()
                       if artwork in self.events[i].get('arcana', ())}
            if not matches:
                matches = self._anchored_menus(reading.choices, artwork=artwork)
            recovered = True
        elif route_unverified or artwork is not None:
            matches = self._literal_menus(reading.choices, direct)
            if artwork is not None:
                matches = {i: order for i, order in matches.items() if artwork in self.events[i].get('arcana', ())}
            if not matches:
                matches = self._titled_menus(reading.choices, direct, artwork=artwork)
        else:
            matches = self._literal_menus(reading.choices, direct)
            if not matches and direct and self._literal_menus(reading.choices, ()):
                # A literal menu from a different eligible source cannot
                # override a positively recognized catalog title.
                return None, ()
            if not matches and direct:
                matches = self._titled_menus(reading.choices, direct)
            if not matches and not direct:
                if self._literal_menus(reading.choices, (), all_routes=True):
                    return None, ()
                matches = self._anchored_menus(reading.choices)
                recovered = True
        if not matches:
            return None
        if artwork is not None:
            literal = self._literal_menus(reading.choices, (), all_routes=True)
            if literal and not literal.keys() & matches.keys():
                return None, ()
            if len(matches) > 1 and any(
                    _exact_choice_count(reading.choices, self.events[i]['choices'], order) < size
                    for i, order in matches.items()):
                return None, ()

        # A known other owner is ineligible. An unknown owner can only veto:
        # an owned variant must not change the unbound source's outcomes.
        possible = {i for i in matches if self._eligible_unit(self.events[i], unit)}
        if not possible or (recovered and len(possible) != 1):
            return None, ()
        unknown_owners = matches.keys() - possible if unit is None else set()
        if unknown_owners:
            unbound = [self._owner_variant_outcome(i, matches[i]) for i in possible]
            if any(self._owner_variant_outcome(i, matches[i]) not in unbound for i in unknown_owners):
                return None, ()
        pinned = ({i for i in possible if not deck_ids.isdisjoint(self.events[i].get('arcana', ()))}
                  if artwork is None else set())
        deck_disambiguates = len(pinned) == 1
        winners = pinned if deck_disambiguates else possible

        # An unread source branch with a corroborating name cannot be
        # discarded just because it wasn't indexable by every button.
        related = direct or {j for i in winners
                             for key in variants((self.events[i]['title'], *self.events[i].get('aliases', ())))
                             for j in self.by_title.get(key, ())}
        related = related - unknown_owners
        supported_cards = {artwork} if artwork is not None else deck_ids if deck_disambiguates else set()
        for i in related & self.unread_menus.get(size, set()):
            event = self.events[i]
            if unit is not None and not self._eligible_unit(event, unit):
                continue
            if not event.get('arcana') or not supported_cards or not supported_cards.isdisjoint(event['arcana']):
                return None, ()
        if len(winners) == 1 and not route_unverified:
            i = next(iter(winners))
            event = self.events[i]
            if artwork is not None:
                return {**event, 'observed_event_card': artwork}, matches[i]
            if self.scoped and event.get('arcana') and i not in pinned:
                if len(event['arcana']) != 1:
                    return None, ()
                # For a known title, even a near-identical source menu may
                # be an ambiguous variant. Do not use a deck miss to hide it.
                observed = self._match_observed_card(reading, matches[i], i, related, unit)
                return observed if observed is not None else (None, ())
            return event, matches[i]
        ordered = sorted(winners, key=lambda i: self.events[i]['id'])
        event, order = self._combine_matches([(self.events[i], matches[i]) for i in ordered],
                                             allow_alternatives=True, route_unverified=route_unverified)
        if artwork is not None and event is not None:
            event['observed_event_card'] = artwork
        return event, order

    def _titled_menus(self, choices, direct, *, artwork=None):
        # A recognized title corroborates close text, but each button still
        # needs a unique anchor and at least one must match literally.
        size = len(choices)
        matches = {}
        for i in direct:
            event = self.events[i]
            if (i not in self.menu_labels or len(event['choices']) != size
                    or (artwork is not None and artwork not in event.get('arcana', ()))):
                continue
            order = match_choices(choices, event['choices'], artwork=artwork is not None)
            if None not in order and _exact_choice_count(choices, event['choices'], order):
                matches[i] = order
        return matches

    def _literal_menus(self, choices, direct, *, all_routes=False):
        # Intersect postings by visible text, then require an exact, unique
        # button-to-anchor mapping. No screen or catalog order is evidence.
        size = len(choices)
        if not size:
            return {}
        observations = tuple(frozenset(_button_variants(row)) for row in choices)
        candidates = direct or None
        for names in observations:
            hits = set().union(*(self.menu_by_text.get((size, text), ()) for text in names))
            candidates = hits if candidates is None else candidates & hits
            if not candidates:
                return {}
        if not direct and not all_routes:
            candidates = candidates - self.unrouted_indices - self.excluded_indices
        matches = {}
        for i in candidates:
            labels = self.menu_labels[i]
            found = [tuple(j for j, keys in enumerate(labels) if names & keys) for names in observations]
            if any(len(group) > 1 for group in found):
                # A few scripts distinguish replies using punctuation between repeated syllables.
                rows = self.events[i]['choices']
                for j, group in enumerate(found):
                    if len(group) > 1:
                        literal = {_literal_key(s) for s in choices[j]}
                        found[j] = tuple(k for k in group if any(_literal_key(s) in literal
                                                                 for s in _choice_labels(rows[k])))
            if all(len(indices) == 1 for indices in found):
                order = tuple(indices[0] for indices in found)
                if len(set(order)) == size:
                    matches[i] = order
        if len(matches) > 1:
            # OCR tolerates missing punctuation and spaces. An intact full
            # prompt distinguishes e.g. “에밀리?” from a later “에밀리…”.
            literal = tuple({_literal_key(s) for s in row} for row in choices)
            spelled = {i: order for i, order in matches.items()
                       if all(any(_literal_key(s) in names for s in _choice_labels(self.events[i]['choices'][j]))
                              for names, j in zip(literal, order))}
            if spelled:
                return spelled
        return matches

    def _anchored_menus(self, choices, *, artwork=None):
        # One long literal sibling can anchor OCR recovery, but every other
        # row must still independently match and the complete menu be unique.
        size = len(choices)
        # The current badge is independent evidence, so a shorter literal
        # row can anchor recovery without discarding other visible rows.
        anchor_length = 6 if artwork is not None else 10
        anchors = {(slot, text) for slot, observation in enumerate(choices)
                   for text in _button_variants(observation) if len(text) >= anchor_length}
        candidates = {}
        for slot, text in anchors:
            for i in self.menu_by_text.get((size, text), ()):
                if (i not in self.unrouted_indices and i not in self.excluded_indices
                        and (artwork is None or artwork in self.events[i].get('arcana', ()))):
                    candidates.setdefault(i, set()).add((slot, text))
        matches = {}
        for i, evidence in candidates.items():
            order = match_choices(choices, self.events[i]['choices'], artwork=artwork is not None)
            if None not in order and any(text in self.menu_labels[i][order[slot]] for slot, text in evidence):
                matches[i] = order
        return matches

    def _combine_matches(self, winners, *, allow_alternatives, route_unverified=False):
        event, mapping = winners[0]
        if len(winners) == 1 and not route_unverified:
            return event, mapping

        # Compare results in screen order, never in source-table order.
        signature = self._event_outcomes(event, mapping)
        alternatives = ()
        for other, order in winners[1:]:
            alternate = self._event_outcomes(other, order)
            if alternate != signature:
                # A general or owner gate can't be projected onto this run.
                # Distinct named cards can carry their own sourced prerequisites.
                if (not allow_alternatives or alternate[:2] != signature[:2]
                        or (alternate[2] != signature[2] and not self._qualified_cards(winners))):
                    return None, ()
                alternatives = winners
        titles = {other.get('title') for other, _ in winners}
        cards = set(event.get('arcana', ()))
        for other, _ in winners[1:]:
            cards.intersection_update(other.get('arcana', ()))
        return {
            'id': None,
            'consensus': tuple(other['id'] for other, _ in winners),
            'source_orders': tuple((other.get('source'), order) for other, order in winners),
            'title': event.get('title') if len(titles) == 1 else '이벤트 후보',
            'alternatives': tuple((
                tuple(self.arcana[aid]['name'] for aid in candidate.get('arcana', ())),
                tuple(dict.fromkeys(req for group in (candidate.get('arcana_requirements') or {}).values()
                                    for req in group)),
                tuple(candidate['choices'][i] for i in order),
            ) for candidate, order in alternatives),
            'choices': event['choices'],
            'arcana': tuple(sorted(cards)),
            'archived_labels': any('273625 정식' in other.get('source', '') for other, _ in winners),
            'route_unverified': route_unverified,
            'has_prerequisites': any(e.get('requirements') or e.get('arcana_requirements') for e, _ in winners),
        }, mapping

    @staticmethod
    def _qualified_cards(winners):
        cards = set()
        for event, _ in winners:
            associated = event.get('arcana', ())
            if len(associated) != 1 or any(str(aid) != str(associated[0])
                                           for aid in event.get('arcana_requirements') or {}):
                return False
            cards.add(associated[0])
        return len(cards) == len(winners)

    def _match_observed_card(self, reading, order, index, candidates, unit):
        # A complete menu can identify the current event, not the player's deck.
        event = self.events[index]
        menu = tuple(_choice_labels(event['choices'][j]) for j in order)
        for i in candidates - {index}:
            other = self.events[i]
            if (unit is not None and not self._eligible_unit(other, unit)) or len(other['choices']) != len(order):
                continue
            if i in self.unread_menus.get(len(order), ()):
                return None
            for observation in (reading.choices, menu):
                alternative = match_choices(observation, other['choices'])
                if None in alternative:
                    continue
                if (event.get('source') and other.get('source') == event['source']
                        and self._event_outcomes(event, order) == self._event_outcomes(other, alternative)):
                    continue
                return None
        return {**event, 'observed_without_deck': True}, order

    def _owner_variant_outcome(self, index, order):
        event = self.events[index]
        return (event['id'], norm(event['title']), tuple(event.get('arcana', ())),
                self._event_outcomes(event, order)[1:])

    def _event_outcomes(self, event, mapping):
        return (
            event.get('unit'), event.get('requirements', ()), event.get('arcana_requirements', ()),
            tuple(_reward_signature(event['choices'][i]) if i is not None else None for i in mapping),
        )


def _choice_labels(row):
    return (row.get('label', ''), *row.get('label_aliases', ()))


def _exact_choice_count(observations, source, mapping):
    return sum(not set(_button_variants(observations[slot])).isdisjoint(_button_variants(_choice_labels(source[i])))
               for slot, i in enumerate(mapping) if i is not None)


def _closest_label(names, labels):
    return max(((max((ratio(name, label) for name in names), default=0), label) for label in labels),
               key=lambda match: match[0], default=(0, ''))


def _screen_choice_label(observation, row):
    labels = _choice_labels(row)
    for text in observation:
        if text in labels and _button_key(text):
            return text
    _, key = _closest_label(_button_variants(observation), _button_variants(labels))
    return next(label for label in labels if _button_key(label) == key)


def match_choices(observations, source, *, artwork=False):
    labels = tuple(_button_variants(_choice_labels(row)) for row in source)
    mapping = []
    near = {}
    exact = False
    for obs in observations:
        names = _button_variants(obs)
        ranked = sorted(((_closest_label(names, keys), i) for i, keys in enumerate(labels) if keys),
                        key=lambda item: item[0][0], reverse=True)
        (score, label), best = ranked[0] if ranked else ((0, ''), None)
        runner = ranked[1][0][0] if len(ranked) > 1 else -1
        # Exact spelling survives close alternatives. Fuzzy text must be very
        # close and well separated from the second candidate; no ordinal guess.
        floor = .82 if len(label) >= 6 else 1
        exact |= score == 1 and runner < 1
        # Korean OCR can change one vowel in an otherwise intact syllable.
        # Only recover a long, well-separated near match beside an exact sibling;
        # never assign an unread button merely because one anchor remains.
        near_floor = .72 if artwork else .78
        if (len(observations) == len(source) and len(label) >= 8 and near_floor <= score < floor
                and score - runner >= .12 and any(
                    ratio(name, label) >= near_floor and
                    ratio(unicodedata.normalize('NFD', name), unicodedata.normalize('NFD', label)) >= .88
                    for name in names)):
            near[len(mapping)] = best
        if (score < 1 and (score < floor or score-runner < .12)) or score == runner:
            best = None
        mapping.append(best)
    if exact and len(near) == 1 and mapping.count(None) == 1:
        index, candidate = next(iter(near.items()))
        if candidate not in mapping:
            mapping[index] = candidate
    unique = {i for i in mapping if i is not None and mapping.count(i) == 1}
    return tuple(i if i in unique else None for i in mapping)


def effects(raw):
    if not isinstance(raw, dict):
        return None
    s = raw.get('stats', {})
    if not isinstance(s, dict) or any(k not in STATS for k in s) or any(k not in ('stamina', 'pp', 'coin', 'stats') for k in raw):
        return None
    result = tuple(raw.get(k, 0) for k in ('stamina', 'pp', 'coin')) + tuple(s.get(k, 0) for k in STATS)
    return result if all(type(x) is int for x in result) else None


def _choice_effects(row):
    if row.get('known') is not True or row.get('failure') or row.get('conditions'):
        return None, None
    confirmed = row.get('effects')
    if row.get('script_effect'):
        return None, None
    value = effects(confirmed if confirmed is not None else row.get('fixed_numbers'))
    safe = value if confirmed is not None and value is not None and all(n >= 0 for n in value) else None
    return safe, value


def _reward_signature(row):
    # Two groups/tags can look identical to a player. Keep raw evidence for consensus and binding.
    return (row.get('known') is True, row.get('script_effect'), _choice_effects(row),
            *(tuple(row.get(key, ())) for key in ('success', 'failure', 'conditions', 'potential_ids')))


def best_choice(source, goal):
    candidates = []
    for i, row in enumerate(source):
        safe, fixed = _choice_effects(row)
        value = safe if goal == '안전' else fixed
        if value is not None:
            candidates.append((i, value))
    if not candidates:
        return None, '비용·조건·변동이 없는 확정 보상 선택지를 확인하지 못했어요.'
    if goal == '안전':
        top = [(i, v) for i, v in candidates if not any(all(a >= b for a,b in zip(other, v)) and other != v for _, other in candidates)]
        top = [(i,v) for i,v in top if any(v)]
        note = '확정 보상에서 손실 없이 다른 선택지보다 이득이 커요.'
    else:
        index = GOAL_INDEX[goal]
        gain = max(v[index] for _, v in candidates)
        top = [(i,v) for i,v in candidates if v[index] == gain and gain > 0]
        note = f'{goal} 목표: 확인된 선택지에서 {goal} +{gain}.'
    if len(top) != 1:
        return None, f'{goal} 기준으로 동률이거나 확정 이득이 없어 한 가지를 고를 수 없어요.'
    if goal != '안전':
        tradeoffs = [f'{name} {top[0][1][i]:+d}' for name,i in GOAL_INDEX.items() if top[0][1][i] < 0]
        if tradeoffs:
            note += ' 함께 감소: ' + ', '.join(tradeoffs) + '.'
    return top[0][0], note


def recommend_choice(source):
    i, reason = best_choice(source, '잠재 포인트')
    return (i, reason) if i is not None else best_choice(source, '안전')


def choice_rows(source, order, potential_names):
    return tuple(_choice_row(source[i], source[i].get('label') or f'선택지 {i+1}', potential_names)
                 for i in order)


def _sourced_choice(label, reward, detail, sources, uncertainty, click_skills=()):
    from journey_journal import choice_with_sources

    row = choice_with_sources(label, reward, detail, sources)
    return replace(row, uncertainty=uncertainty, click_skills=click_skills) if uncertainty or click_skills else row


def _choice_row(row, label, potential_names, source_uncertainty=''):
    path = row.get('script_effect')
    if path == 'continue':
        return Row(label, '즉시 보상 없음', '다음 대사나 선택으로 이어져요.', uncertainty=source_uncertainty)
    if path == 'unknown':
        return Row(label, '보상 미확인', uncertainty='미확인')
    reward, detail, sources = project_choice(row, potential_names)
    # The generator emits these IDs only for direct, unconditional singleton
    # grants, never for reward pools, failure branches or payments.
    click_skills = ()
    if (not source_uncertainty and not path and not row.get('conditions') and not row.get('failure')
            and row.get('known') is True):
        click_skills = tuple(dict.fromkeys(name for pid in row.get('potential_ids', ())
                                           if (name := catalog_skill_name(potential_names.get(pid, '')))))
    if row.get('failure') or row.get('conditions'):
        uncertainty = '조건부'
    elif row.get('known') is True and ('effects' in row or 'fixed_numbers' in row or (
            click_skills and all(re.fullmatch(r'잠재력: .+ \+\d+', line) for line in row['success']))):
        uncertainty = ''
    else:
        uncertainty = '후보'
    if row.get('known') is not True:
        uncertainty = '미확인'
    elif source_uncertainty == '후보' or not uncertainty:
        uncertainty = source_uncertainty
    return _sourced_choice(label, reward, detail, sources, uncertainty, click_skills)


def rest_snapshot(reading):
    # Even free camping can trigger a rare state; the paid recoveries vary.
    uncertainty = '조건부' if reading.info == '표준 지역 화면' else '후보'
    rows = tuple(Row(label, reward, detail, uncertainty=uncertainty) for label, _, _, reward, detail in REST)
    basis = f'{REST_SOURCE} · 확인된 주화 {reading.coin if reading.coin is not None else "미확인"}'
    if reading.coin is not None and reading.coin >= 0 and reading.info == '표준 지역 화면':
        best = max((row for row in REST if row[1] <= reading.coin), key=lambda row: (row[2], -row[1]))
        return Snapshot('휴식', '추천', best[0], f'확인된 주화로 가능한 기력 최저 +{best[2]}를 우선해요. '
                        f'같은 최저 회복량이면 더 저렴한 선택지예요. {best[4]}', basis, rows)
    return Snapshot('휴식', '결과 확인', '휴식별 비용과 효과',
                    '지역이나 현재 주화를 읽지 못하면 유료 선택지를 추천하지 않아요.', basis, rows)


DISCOUNTS = (0, 10, 20, 30, 35, 40)


class JourneyProgress:
    def __init__(self, data):
        calendar = data['training']
        self.dates = {norm(label): (label, turn) for label, turn in calendar['dates'].items()}
        self.slots = tuple(calendar['slots'])
        self.skill_names = potential_name_index(data['potentials'])
        self.prices = {norm(name): (name, tuple(row['prices'])) for row in data['potentials']
                       if (name := potential_display_name(row['name']))}
        self.menu_ocr = MenuOCR()
        self.reset()

    def reset(self):
        self.last_progress = Progress()
        self.menu_ocr.clear()

    async def potentials_panel(self, im):
        if np.asarray(point_crop(im, (588, 86, 645, 111))).mean() < 205:
            return None
        header = await ocr(im, (88, 285, 193, 314))
        if '잠재력관리' not in norm(''.join(header)):
            return None
        strip = point_crop(im, (445, 115, 488, 315)).resize((16, 200), Image.Resampling.BILINEAR)
        mask = np.asarray(strip).mean(axis=(1, 2)) > 245
        edges = np.flatnonzero(np.diff(np.pad(mask, 1)))
        tops = [115 + a for a,b in zip(edges[::2], edges[1::2]) if 34 <= b-a <= 43 and a > 0]
        return tuple(row for row in await asyncio.gather(*(self.read_potential(im, y) for y in tops)) if row is not None)

    async def read_potential(self, im, y):
        narrow, wide, state, sale, observed = await asyncio.gather(
            ocr(im, (292, y+1, 565, y+36)), ocr(im, (291, y, 490, y+41)),
            ocr(im, (292, y+1, 438, y+17)), ocr(im, (645, y-1, 699, y+13)),
            self.read_price(im, y))
        tokens = variants((*narrow, *wide))
        label = corroborated_potential_name((narrow, wide), self.skill_names)
        if label is not None:
            _, prices = self.prices[norm(label)]
        else:
            # A different or incomplete series/number is not a fuzzy match.
            if len(set(tokens) & self.prices.keys()) > 1 or any(
                    '별빛의' in t or re.search(r'[a-z]{2}\d+호', t) for t in tokens):
                return None
            names = [t for t in tokens if len(t) >= 4 and not t.startswith(('lv', '미습', '미슈'))]
            if not names:
                return None
            ranked = sorted(((max(ratio(name, known) for name in names), known)
                             for known in self.prices if not known.startswith('별빛의궤적')), reverse=True)
            score, key = ranked[0]
            if score < .80 or score - ranked[1][0] < .15:
                corroborated = await ocr(im, (291, y+4, 464, y+37))
                matched = [line for line in (*wide, *narrow) if re.fullmatch(r'[가-힣]+(?: [가-힣]+)+', line)
                           and norm(line) in names and norm(line) in variants(corroborated)]
                if len({norm(line) for line in matched}) != 1:
                    return None
                label, prices = matched[0], ()
            else:
                label, prices = self.prices[key]
        states = set(variants((*state, *narrow, *wide)))
        levels = {int(t[-1]) for t in states if re.fullmatch(r'lv[1-9]', t)}
        if 'lvmax' in states and not levels:
            return PotentialLine(label, -1, None, None)
        if len(levels) == 1 and 'lvmax' not in states:
            level = next(iter(levels))
            if prices and level > len(prices):
                return None
        elif not levels and states.intersection(('미습득', '미습특', '미슈득', '미슈특')):
            level = 0
        else:
            return None
        badge = re.search(r'\b(10|20|30|35|40)\s*%', ' '.join(sale))
        discount = int(badge[1]) if badge else None
        if observed is not None and level < len(prices):
            base = prices[level]
            matches = [n for n in DISCOUNTS if base - (base * n + 99) // 100 == observed]
            if len(matches) == 1:
                discount = matches[0] if discount in (None, matches[0]) else None
        return PotentialLine(label, level, discount, observed)

    @staticmethod
    async def read_price(im, y):
        crop = point_crop(im, (659, y+11, 685, y+29)).convert('L').resize((130, 90), Image.Resampling.LANCZOS)
        digits = ImageOps.expand(crop.point(lambda n: 0 if n >= 175 else 255), border=28, fill=255)
        text = (await winocr.recognize_pil(digits, 'ko-KR')).text.strip().replace(',', '')
        return int(text) if re.fullmatch(r'\d{1,4}', text) else None

    def _hud_dates(self, lines):
        return {decoded for raw in lines for found in re.findall(r'(?<!\d)\d{1,2}\s*월\s*[초중하]\s*순', raw)
                if (decoded := self.dates.get(norm(found)))}

    async def hud(self, im):
        wide, tight = await asyncio.gather(ocr(im, (76, 32, 185, 56)),
                                          ocr(im, (79, 34, 179, 53), True))
        labels = self._hud_dates((*wide, *tight))
        if len(labels) != 1:
            return None
        date, turn = next(iter(labels))
        button = await ocr(im, (687, 168, 737, 205))
        current = '훈련' in norm(''.join(button)) and turn in self.slots
        count = sum(n > turn for n in self.slots) + current
        return Progress(date, count, current, fresh_date=True, turn=turn)

    async def menu(self, im, marks, *, live):
        reading, dates = await _event_reading(im, marks, self.menu_ocr)
        decoded = self._hud_dates(dates)
        if len(decoded) == 1:
            date, turn = decoded.pop()
            # An event overlay isn't a currently available training action.
            progress = Progress(date, sum(n > turn for n in self.slots), fresh_date=True, turn=turn)
            if live:
                self.last_progress = progress
        else:
            progress = replace(self.last_progress, fresh_date=False) if live else Progress()
        return reading, progress

    async def scan(self, im, *, live):
        if not 1.70 <= im.width / im.height <= 1.86 or im.width < 720:
            self.reset()
            return await observe(im), Progress()
        self.menu_ocr.clear()
        visible = await self.potentials_panel(im)
        if visible is not None:
            saved = self.last_progress if live else Progress()
            # Scrolled-off rows are not fresh evidence of a level or price.
            # The session journal merges these rows with later result receipts.
            return Reading('potentials'), replace(saved, potentials=visible, potentials_visible=True, fresh_date=False)
        reading, hud = await asyncio.gather(observe(im, marks=()), self.hud(im))
        if reading.kind == 'arcana_setup':
            self.reset()
        if hud:
            if live:
                self.last_progress = hud
            return reading, hud
        finish = await ocr(im, (650, 227, 728, 256))
        if '여정종료' in norm(''.join(finish)):
            final = Progress('여정 종료', 0, fresh_date=True)
            if live:
                self.last_progress = final
            return reading, final
        return reading, Progress()


class LiveEngine:
    def __init__(self, difficulty=None):
        data = load_catalog()
        self.difficulty = difficulty
        allowed_ids, routed_ids = _event_routes(difficulty) if difficulty is not None else (None, None)
        self.rewards = Rewards(data, allowed_ids, _HARD_MENUS if difficulty == '어려움' else None,
                               routed_ids=routed_ids)
        self.progress = JourneyProgress(data)
        self.saviors = SaviorReader(data['saviors'])
        self.deck_reader = DeckReader(data['arcana'])
        self.potentials = data['potentials']
        self.potential_names = self.rewards.potential_names
        self.units = {row['id']: row for row in data['saviors']}
        self.target = None
        self._reset_evidence()

    def _reset_evidence(self):
        self.previous = None
        self.savior = None
        self.deck = ()
        self._complete_ready_deck = ()
        self.awards = ()
        self.setup_stage = ''
        self.deck_locked = False
        self.progress.reset()

    def _candidate_choice_rows(self, labels, alternatives, source_uncertainty=''):
        projected = {requirements for _, requirements, _ in alternatives}
        common = tuple(map(condition_text, next(iter(projected)))) if len(projected) == 1 else ()
        separate = len(projected) > 1
        rows = []
        for slot, label in enumerate(labels):
            options = {}
            for cards, prerequisites, choices in alternatives:
                raw = choices[slot]
                key = cards, prerequisites if separate else (), _reward_signature(raw)
                if key not in options:
                    options[key] = _choice_row(raw, label, self.potential_names, source_uncertainty)
            first = next(iter(options.values()))
            same_result = len({key[2] for key in options}) == 1
            same_text = all(row.reward == first.reward for row in options.values())
            rewards, details, sources = [], [], []
            for i, ((cards, prerequisites, _), row) in enumerate(options.items(), 1):
                card = ' / '.join(name for text in cards if (name := player_name(text)))
                qualifier = card or f'경우 {i}'
                gates = tuple(map(condition_text, prerequisites))
                if not same_text:
                    rewards.append(f'{qualifier}:\n{row.reward}')
                details.append((qualifier, '\n'.join(filter(None, (row.detail, *gates)))))
                for name, source in getattr(row, 'potential_sources', ()):
                    origin = qualifier if len(options) > 1 else card
                    sources.append((name, ' · '.join(filter(None, (origin, *common, *gates, source)))))
            if all(info == details[0][1] for _, info in details):
                detail = details[0][1]
            else:
                detail = '\n\n'.join(f'{qualifier}:\n{info}' for qualifier, info in details if info)
            rows.append(_sourced_choice(label, first.reward if same_text else '\n\n'.join(rewards),
                                        '\n'.join(filter(None, (*common, detail))), sources,
                                        first.uncertainty if same_result else '후보',
                                        tuple(name for name in first.click_skills
                                              if all(name in row.click_skills for row in options.values()))))
        return tuple(rows), common

    def detail(self, reading, stable):
        unit_id = reading.manual_unit_id
        if unit_id is None and self.savior is not None:
            unit_id = self.savior.id
        if reading.kind == 'potentials':
            return None, Snapshot('잠재력 관리', '목록 확인', '잠재력 관리', '')
        if reading.kind == 'event':
            deck = reading.manual_deck_ids or self.deck
            e, mapping = self.rewards.match(reading, unit_id, deck)
            if e is None or len(mapping) != len(reading.choices) or None in mapping:
                positioned, order = position_match(self.rewards, reading, unit_id, deck)
                if positioned is not None:
                    known = {j for j, anchor in enumerate(mapping) if anchor is not None}
                    filled = {j for j, anchor in enumerate(order) if anchor is not None}
                    if known < filled and all(
                            _reward_signature(e['choices'][mapping[j]]) == _reward_signature(positioned['choices'][order[j]])
                            for j in known):
                        e, mapping = positioned, order
            visible = tuple(Row(f'화면 선택지 {i+1}', '보상 미확인', uncertainty='미확인')
                            for i in range(len(reading.choices)))
            if e is None:
                title = '이벤트 미식별'
                reason = (f'{self.difficulty}에서 가능한 사건과 현재 선택지를 대조하지 못했어요.'
                          if self.difficulty is not None else '현재 선택지에 맞는 사건을 확인하지 못했어요.')
                return None, Snapshot('여정 이벤트', '확인 필요', title, reason,
                                      f'추출본 {BUILD}', visible, self.rewards.linked_arcana(reading.title))
            if (self.difficulty == '어려움' and e['id'] == 20101
                    and len(reading.choices) == len(_DIRECTION_DIALOGUE)):
                opening = match_choices(reading.choices, _DIRECTION_DIALOGUE)
                if None not in opening and _exact_choice_count(reading.choices, _DIRECTION_DIALOGUE, opening):
                    followup = '리사의 설명을 들은 뒤 응원 4종 중 하나를 선택해요.'
                    rows = tuple(Row(_DIRECTION_DIALOGUE[i]['label'], '즉시 보상 없음', followup)
                                 for i in opening)
                    return ('event-dialogue', e['id'], opening, reading.locked), Snapshot(
                        '여정 이벤트', '결과 확인', e['title'], '두 답변 모두 같은 대화로 이어져요.',
                        '보관 대본 · 컷신 #100002107 · UID 2 → 4 → 19', rows)
            source = tuple(e['choices'][i] if i is not None else None for i in mapping)
            if e.get('position_match'):
                rows = tuple(_choice_row(row, row.get('label') or placeholder.label, self.potential_names)
                             if row is not None else placeholder for row, placeholder in zip(source, visible))
                return ('event-position', e['title'], rows, reading.locked), Snapshot(
                    '여정 이벤트', '부분 판독' if None in mapping else '결과 확인', e['title'], '', rows=rows)
            labels = tuple(_screen_choice_label(v, row) if row is not None else visible[j].label
                           for j, (v, row) in enumerate(zip(reading.choices, source)))
            consensus = e.get('consensus')
            key = ('event', consensus or e['id'], e['title'], e.get('source', ''), mapping,
                   tuple(map(_button_key, labels)), reading.locked)
            title = (e.get('title') or '').strip() or '이벤트 미식별'
            artwork = e.get('observed_event_card')
            cards = self.rewards.card_labels((artwork,) if artwork is not None else e.get('arcana', ()))
            source_uncertainty = ''
            if consensus:
                unverified = e['route_unverified']
                source_uncertainty = '후보' if unverified else '조건부' if e['has_prerequisites'] else ''
                unverified_basis = f'추출본 {BUILD} · 현재 난이도 경로 미확인'
                if unverified and len(set(consensus)) == 1:
                    unverified_basis += f' · 원표 후보 #{consensus[0]}'
                matched_text = '전체 버튼' if unverified == 'menu' else '제목과 전체 버튼'
                unverified_reason = f'{matched_text}은 일치하지만 이 난이도에서는 보상이 다를 수 있어요.'
                if alternatives := e['alternatives']:
                    rows, shared_requirements = self._candidate_choice_rows(labels, alternatives, source_uncertainty)
                    reason = unverified_reason if unverified else '같은 선택지의 보상이 사건에 따라 달라요.'
                    if shared_requirements:
                        reason += ' 공통 조건: ' + ' · '.join(shared_requirements)
                    basis = unverified_basis if unverified else f'추출본 {BUILD} · 일치하는 버튼별 후보'
                    if artwork is not None:
                        basis += ' · 화면 아르카나 카드 확인'
                    return key, Snapshot('여정 이벤트', '보상 후보', title, reason, basis, rows, cards)
                if unverified:
                    rows = tuple(_choice_row(row, label, self.potential_names, source_uncertainty)
                                 for row, label in zip(source, labels))
                    return key, Snapshot('여정 이벤트', '보상 후보', title, unverified_reason, unverified_basis,
                                         rows, cards)
                basis = f'추출본 {BUILD} · 동률 원표의 일치 결과'
                if artwork is not None:
                    basis += ' · 화면 아르카나 카드 확인'
                if e['archived_labels']:
                    basis += ' · 일부 선택 문구는 보관본 대조'
            elif e.get('witnessed'):
                basis = f'추출본 {BUILD} · 어려움 실측 선택지와 일치 · 원표 공통 결과'
            else:
                basis = f"추출본 {BUILD} · 이벤트 #{e['id']}"
                if artwork is not None:
                    basis += ' · 화면 아르카나 카드 확인'
                if e.get('observed_without_deck'):
                    if norm(title) in variants(reading.title):
                        basis += ' · 화면 제목과 전체 버튼 일치'
                    elif _exact_choice_count(reading.choices, e['choices'], mapping) == len(mapping):
                        basis += ' · 화면의 전체 버튼 일치'
                    else:
                        basis += ' · 화면의 전체 버튼 대조'
                    basis += ' · 편성에서 카드 미확인'
                if '273625 정식' in e.get('source', ''):
                    basis += ' · 선택 문구는 보관본 대조'
            if e.get('script_menu') == 'installed':
                basis += ' · 279579 설치 대본'
            matched = sum(row is not None for row in source)
            if not matched:
                if self.difficulty is not None:
                    return key, Snapshot('여정 이벤트', '확인 필요', title, '현재 선택지와 일치하는 보상이 없어요.',
                                         basis, visible, cards)
                raw_rows = choice_rows(e['choices'], range(len(e['choices'])), self.potential_names)
                raw = '\n'.join(f'{row.label} — {row.reward}' + (f' · {row.detail}' if row.detail else '') for row in raw_rows)
                return key, Snapshot('여정 이벤트', '확인 필요', title, '현재 버튼별 보상을 확인하지 못했어요.',
                                     basis + (f'\n원표 미대조 앵커:\n{raw}' if raw else ''), visible, cards)
            rows = tuple(_choice_row(row, label, self.potential_names, source_uncertainty)
                         if row is not None else placeholder for row, label, placeholder in zip(source, labels, visible))
            if matched != len(source) or matched != len(e['choices']):
                return key, Snapshot('여정 이벤트', '부분 판독', title, '연결된 선택지의 결과만 표시했어요.', basis, rows, cards)
            if any(reading.locked):
                available = [i for i, locked in enumerate(reading.locked) if not locked]
                best, reason = recommend_choice([source[i] for i in available])
                if best is not None:
                    best = available[best]
            else:
                best, reason = recommend_choice(source)
            if best is None:
                return key, Snapshot('여정 이벤트', '결과 확인', title, reason, basis, rows, cards)
            out = Snapshot('여정 이벤트', '추천', rows[best].label, f'{title} · {reason}', basis, rows, cards)
            return key, out if stable(key) else replace(out, status='판독 중', headline=title, detail='다른 프레임에서 현재 선택지를 한 번 더 확인할게요.')
        if reading.kind == 'rest':
            key = ('rest', reading.coin, reading.info)
            out = rest_snapshot(reading)
            return key, out if out.status != '추천' or stable(key) else replace(out, status='판독 중', headline='휴식 선택지', detail='다른 프레임에서 현재 화면과 주화를 한 번 더 확인할게요.')
        if reading.kind == 'arcana_event':
            cards = self.rewards.linked_arcana(reading.title, show_candidates=True)
            title = next(iter(reading.title), '아르카나 이벤트')
            return None, Snapshot('아르카나 이벤트', '선택지 대기', title, '현재 화면에 선택지가 없어요.',
                                  f'추출본 {BUILD}' if cards else '', arcana=cards)
        if reading.kind == 'arcana_detail':
            card = self.rewards.match_arcana(reading.title)
            cards = (self.rewards.arcana_label(card),) if card else ()
            heading = card['name'] if card else '카드 이름 미확인'
            rows = (Row('현재 열린 탭', reading.info),) if reading.info else ()
            return None, Snapshot('아르카나 상세', '카드 정보', heading,
                                  '' if card else '추출 데이터와 대조되지 않았어요.',
                                  f'카드 정보: 추출본 {BUILD} · 현재 열린 탭: 화면 OCR', rows, cards)
        if reading.kind == 'arcana_setup':
            return None, Snapshot('아르카나 편성', '카드 선택 대기', '카드 상세를 열어 주세요.',
                                  '초상화만으로는 카드를 확정하지 않아요.')
        if reading.kind == 'training':
            return None, Snapshot('훈련', '확인 필요', '현재 훈련 미리보기', '선택하지 않은 훈련의 성공 보상과 실패율은 보이지 않아요. 일부 정보로 다섯 후보를 순위 매기지 않아요.', '화면 OCR · 수치 검증 아님', (Row('화면에서 읽은 목록', reading.info or '미확인'),))
        if reading.kind == 'reward_cards':
            titles = reading.reward_titles
            cards = tuple(Row(title or '아이템 미확인', '') for title in titles)
            picks = recommended_charms(self.units.get(unit_id), titles)
            return None, Snapshot('보상 선택', '이름 확인' if titles and all(titles) else '확인 필요',
                                  '보상 선택', reading.info, rows=cards, recommended_cards=picks)
        return None, Snapshot('여정 화면', '대기' if reading.kind == 'waiting' else '확인 필요',
                              '게임 화면을 읽고 있어요' if reading.kind == 'waiting' else '화면 확인 필요', reading.info)

    async def _read_selection(self, im, locked_unit: int | None):
        stage = await self.saviors.read_stage(im, ocr, point_crop)
        # A pin is only for preview. Read the committed hero once when advancing
        # from choose, and keep the actual result even if it disagrees with the pin.
        read_name = bool(stage) and (
            locked_unit is None or (self.setup_stage == 'choose' and stage != 'choose'))
        observed = await self.saviors.read_savior(im, ocr) if read_name else None
        return stage, observed, read_name

    async def scan(self, im, *, live, locked_unit: int | None = None,
                   locked_deck: tuple[int | None, ...] | None = None, setup_only=False,
                   manual_unit: bool = False, manual_deck: bool = False):
        # A manual choice scopes advice, not setup OCR or the automatic pin handoff.
        unit_id = None
        deck_ids = ()
        if manual_unit:
            if type(locked_unit) is not int or locked_unit not in self.units:
                raise ValueError('직접 선택한 구원자를 목록에서 찾지 못했어요.')
            unit_id, locked_unit = locked_unit, None
        if manual_deck:
            if (locked_deck is None or len(locked_deck) != 5 or any(
                    type(aid) is not int or (aid != EMPTY_SLOT and aid not in self.rewards.arcana)
                    for aid in locked_deck)):
                raise ValueError('직접 입력한 다섯 칸에는 목록의 카드나 빈 슬롯만 지정할 수 있어요.')
            deck_ids, locked_deck = tuple(locked_deck), None
        if setup_only:
            stage, observed, read_name = await self._read_selection(im, locked_unit)
            reading, progress, awards = Reading('waiting'), Progress(), ()
        elif (im is not None and im.width >= 720 and 1.70 <= im.width / im.height <= 1.86
              and (marks := anchors(im))):
            # An event menu already has physical buttons. Its title, all
            # labels and date share one OCR request; don't also OCR setup.
            (reading, progress), awards = await asyncio.gather(
                self.progress.menu(im, marks, live=live), read_screen_effects(im, ocr, self.potentials))
            reading = replace(reading, event_card=self.deck_reader.event_card(im))
            stage, observed, read_name = '', None, False
        else:
            (reading, progress), (stage, observed, read_name), awards = await asyncio.gather(
                self.progress.scan(im, live=live), self._read_selection(im, locked_unit),
                read_screen_effects(im, ocr, self.potentials))
        if stage == 'ready' and locked_deck is None:
            self.deck = self.deck_reader.read(im)
            if None not in self.deck:
                self._complete_ready_deck = self.deck
            elif any(seen is not None and seen != last for seen, last in zip(self.deck, self._complete_ready_deck)):
                self._complete_ready_deck = ()
        elif (stage in ('choose', 'parents') or (stage == 'ready' and not self.setup_stage)
              or (self.deck_locked and locked_deck is None)):
            self.deck = ()
        elif locked_deck is not None and self.deck != locked_deck:
            # An in-flight glare frame may lose slots. Never invent an automatic
            # confirmation from an unread layout (including one seen in manual mode).
            compatible = (not self.deck_locked and self.setup_stage == 'ready'
                          and self._complete_ready_deck == locked_deck)
            self.deck = locked_deck if compatible else ()
        self.deck_locked = locked_deck is not None
        if stage:
            self.progress.reset()
            progress = Progress()
            if stage == 'choose' or read_name or not self.setup_stage:
                self.savior = observed if stage != 'choose' else None
            self.setup_stage = stage
            awards = ()
            reading = Reading('selection')
        elif (progress.fresh_date or awards
              or reading.kind in ('event', 'rest', 'training', 'reward_cards', 'potentials', 'arcana_event')):
            # A modal or an unrecognized frame can briefly hide setup, whereas
            # a recognized journey frame ends the setup transition.
            self.setup_stage = ''
        if self.setup_stage != 'ready' or self.deck_locked:
            self._complete_ready_deck = ()
        if live and not stage and (unit_id is not None or deck_ids):
            reading = replace(reading, manual_unit_id=unit_id, manual_deck_ids=deck_ids)
        self.awards = awards
        return reading, progress, observed if stage == 'choose' else self.savior, stage

    def render(self, reading, progress, savior, stage, stable):
        if reading.kind == 'selection':
            status = {'choose': '캐릭터 고르기', 'parents': '캐릭터 선택 완료', 'ready': '편성 준비'}[stage]
            result = Snapshot('여정 시작', status, status, '')
            key = None
        else:
            key, result = self.detail(reading, stable)
        if any(reading.locked) and len(reading.locked) == len(result.rows):
            result = replace(result, rows=tuple(
                replace(row, locked=True, label=f'잠김 · {row.label}') if locked else row
                for row, locked in zip(result.rows, reading.locked)))
        centers = reading.centers
        if len(centers) != len(result.rows):
            centers = ()
        deck = tuple('빈 슬롯' if aid == EMPTY_SLOT else '미확인' if aid is None else self.rewards.arcana[aid]['name']
                     for aid in self.deck)
        return key, replace(result, progress=progress, savior=savior.label if savior else '',
                            selection=stage, choice_centers=centers, deck=deck,
                            unit_id=savior.id if savior else None, deck_ids=self.deck, awards=self.awards)

    def inspect_image(self, path: Path):
        with Image.open(path) as im:
            frame = im.convert('RGB')
        self.target = None
        self._reset_evidence()
        reading, progress, savior, stage = asyncio.run(asyncio.wait_for(self.scan(frame, live=False), timeout=5))
        _, result = self.render(reading, progress, savior, stage, lambda _: True)
        return replace(result, evidence=f'{IS_ARCHIVE} · {result.evidence}'.rstrip(' ·'))

    def inspect(self, target: Target, *, locked_unit: int | None = None,
                locked_deck: tuple[int | None, ...] | None = None, setup_only=False,
                manual_unit: bool = False, manual_deck: bool = False):
        if target != self.target:
            self.target = target
            self._reset_evidence()
        try:
            frame = grab(target)
            reading, progress, savior, stage = asyncio.run(asyncio.wait_for(
                self.scan(frame, live=True, locked_unit=locked_unit, locked_deck=locked_deck,
                          setup_only=setup_only, manual_unit=manual_unit, manual_deck=manual_deck), timeout=5))
            current, result = self.render(reading, progress, savior, stage, lambda key: key == self.previous)
            self.previous = current
            return result
        except (OSError, ValueError, TimeoutError, RuntimeError) as err:
            self._reset_evidence()
            return Snapshot('게임 창', '확인 필요', '추천 없음', str(err) or '정해진 시간 안에 화면을 읽지 못했어요.')
