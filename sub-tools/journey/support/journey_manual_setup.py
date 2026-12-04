"""Session-only picture picker for the Savior and the five physical Arcana slots."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
import unicodedata
from zipfile import ZipFile

from PIL import Image, ImageTk

from journey_deck import EMPTY_SLOT
from journey_theme import ACCENT, BACKGROUND, GOLD, INK, MUTED, OUTLINE, PAPER

ART = Path(__file__).with_name('journey-selection-art.zip')
_EMPTY_LABEL = '빈 슬롯'
# Display sizes at 96 dpi; the art is stored at twice these.
_FACE = 54
_CARD = (60, 112)
_SLOT = (56, 105)
_GAP = 8


def _key(text: str) -> str:
    # Accept pasted, canonically equivalent Korean without discarding punctuation.
    return ' '.join(unicodedata.normalize('NFC', text).casefold().split())


def _font(widget, name, fallback='TkDefaultFont'):
    try:
        return tkfont.nametofont(name, root=widget)
    except tk.TclError:
        return tkfont.nametofont(fallback, root=widget)


def _clip(font, text, width):
    if font.measure(text) <= width:
        return text
    while text and font.measure(text + '…') > width:
        text = text[:-1]
    return text + '…'


class _Item:
    __slots__ = ('id', 'name', 'detail', 'search')

    def __init__(self, item, name, detail):
        self.id, self.name, self.detail = item, name, detail
        self.search = _key(f'{name} {detail}')


class ManualSetup(ttk.Frame):
    """Pick a Savior by face, or the five ordered Arcana slots by card art."""

    def __init__(self, parent, catalog, stage, initial, on_change):
        if stage not in ('hero', 'arcana') or len(initial) != (1 if stage == 'hero' else 5):
            raise ValueError('Manual setup needs one Savior or five ordered Arcana slots.')
        super().__init__(parent, class_='ManualSetup', style='Panel.TFrame')
        self._hero = stage == 'hero'
        rows = catalog['saviors' if self._hero else 'arcana']
        if self._hero:
            items = [_Item(r['id'], r['name'], r['title'] or '칭호 없음') for r in rows]
        else:
            items = [_Item(r['id'], r['name'], f"{r['owner'] or '소유자 미상'} · {r['grade']}") for r in rows]
        self._items = {item.id: item for item in items}
        self._order = sorted(items, key=lambda item: _key(item.name + ' ' + item.detail))
        known = self._items.keys() | ({EMPTY_SLOT} if not self._hero else set())
        self._ids = [item if item in known else None for item in initial]
        self._active = 0
        self._on_change = on_change
        self._scale = max(1.0, self.winfo_fpixels('1i') / 96)
        self._caption = _font(self, 'JourneyCaption')
        self._caption_bold = _font(self, 'JourneyCaptionBold')
        self._images: dict[tuple[int, str], ImageTk.PhotoImage] = {}
        self._art = ZipFile(ART) if ART.is_file() else None
        self._visible = self._order
        self.columnconfigure(0, weight=1)

        row = 0
        if not self._hero:
            self.slots = tk.Canvas(self, name='slots', background=BACKGROUND, highlightthickness=0, borderwidth=0,
                                   height=self._px(_SLOT[1] + 24), takefocus=False)
            self.slots.grid(row=row, column=0, columnspan=2, sticky='ew', pady=(0, 4))
            self.slots.bind('<Configure>', lambda _: self._draw_slots())
            row += 1
        style = ttk.Style(self)
        style.configure('Manual.TEntry', fieldbackground=PAPER, foreground=INK, insertcolor=INK,
                        selectbackground=ACCENT, selectforeground=BACKGROUND, bordercolor=OUTLINE,
                        lightcolor=PAPER, darkcolor=PAPER, padding=(5, 2))
        style.map('Manual.TEntry', bordercolor=[('focus', ACCENT)])
        search = ttk.Frame(self, style='Panel.TFrame')
        search.grid(row=row, column=0, columnspan=2, sticky='ew', pady=(0, 4))
        search.columnconfigure(1, weight=1)
        ttk.Label(search, text='검색', style='Meta.Panel.TLabel').grid(row=0, column=0, padx=(0, 6))
        self._query = tk.StringVar(self)
        self.search = ttk.Entry(search, name='search', textvariable=self._query, font='TkDefaultFont',
                                style='Manual.TEntry')
        self.search.grid(row=0, column=1, sticky='ew')
        self.search.bind('<Return>', self._choose_first)
        if not self._hero:
            ttk.Button(search, name='empty', text=_EMPTY_LABEL, style='Settings.TButton',
                       command=lambda: self.select(EMPTY_SLOT)).grid(row=0, column=2, padx=(6, 0))
        row += 1
        height = (_FACE + 42) * 3.3 if self._hero else (_CARD[1] + 26) * 2.05
        self.grid_view = tk.Canvas(self, name='grid', background=PAPER, highlightthickness=0, borderwidth=0,
                                   height=self._px(height), takefocus=False)
        self.grid_view.grid(row=row, column=0, sticky='nsew')
        bar = ttk.Scrollbar(self, orient='vertical', command=self.grid_view.yview)
        bar.grid(row=row, column=1, sticky='ns')
        self.grid_view.configure(yscrollcommand=bar.set)
        self.grid_view.bind('<Configure>', lambda _: self._draw_grid())
        self.grid_view.bind('<MouseWheel>', self._wheel)
        row += 1
        self._hint = ttk.Label(self, style='Meta.Panel.TLabel', justify='left', width=1, wraplength=320)
        self._hint.grid(row=row, column=0, columnspan=2, sticky='ew', pady=(3, 0))
        self._hint.bind('<Configure>', lambda e: self._hint.configure(wraplength=max(1, e.width)))
        self._trace = self._query.trace_add('write', self._filter)
        self._advance()
        self._refresh()

    # ----- public API used by the panel -----

    def ids(self) -> tuple[int | None, ...]:
        """Return physical slot order; an unset slot stays None."""
        return tuple(self._ids)

    def focus_field(self):
        self.search.focus_set()

    def activate(self, slot: int) -> None:
        """Make a 0-based Arcana slot the one the next card fills."""
        if not self._hero and 0 <= slot < 5:
            self._active = slot
            self._refresh()

    def select(self, item: int) -> None:
        """Put this Savior, Arcana card or the empty slot into the active slot."""
        if item != EMPTY_SLOT and item not in self._items or self._hero and item == EMPTY_SLOT:
            return
        slot = self._active
        if item != EMPTY_SLOT and item in self._ids:
            # A card occupies one physical slot: moving it frees its old slot.
            self._ids[self._ids.index(item)] = None
        changed = self._ids[slot] != item
        self._ids[slot] = item
        self._advance(after=slot)
        self._refresh()
        if changed:
            self._on_change()

    def destroy(self):
        self._query.trace_remove('write', self._trace)
        if self._art is not None:
            self._art.close()
        super().destroy()

    # ----- drawing -----

    def _px(self, value: float) -> int:
        return round(value * self._scale)

    def _image(self, item: int, size: tuple[int, int]) -> ImageTk.PhotoImage | None:
        key = (item, f'{size[0]}x{size[1]}')
        if key not in self._images:
            name = f"{'savior' if self._hero else 'arcana'}/{item}.webp"
            if self._art is None or name not in self._art.NameToInfo:
                return None
            with Image.open(BytesIO(self._art.read(name))) as image:
                self._images[key] = ImageTk.PhotoImage(
                    image.convert('RGBA').resize(size, Image.Resampling.LANCZOS), master=self)
        return self._images[key]

    def _advance(self, after: int = -1) -> None:
        if self._hero:
            return
        for offset in range(1, 6):
            slot = (after + offset) % 5
            if self._ids[slot] is None:
                self._active = slot
                return
        if after >= 0:
            self._active = after

    def _refresh(self):
        self._draw_grid()
        if not self._hero:
            self._draw_slots()
        self._refresh_hint()

    def _draw_slots(self):
        canvas = self.slots
        canvas.delete('all')
        width, height = self._px(_SLOT[0]), self._px(_SLOT[1])
        gap = max(self._px(_GAP), (canvas.winfo_width() - 5 * width) // 6)
        for slot, item in enumerate(self._ids):
            x, y = gap + slot * (width + gap), self._px(2)
            tag = f'slot{slot}'
            active = slot == self._active
            image = self._image(item, (width, height)) if item not in (None, EMPTY_SLOT) else None
            if image is not None:
                canvas.create_image(x, y, image=image, anchor='nw', tags=tag)
            else:
                canvas.create_rectangle(x, y, x + width, y + height, fill=PAPER, outline=OUTLINE,
                                        dash=(3, 3) if item is None else (), tags=tag)
                canvas.create_text(x + width / 2, y + height / 2, text=_EMPTY_LABEL if item == EMPTY_SLOT else '?',
                                   fill=MUTED, font=self._caption, tags=tag)
            canvas.create_rectangle(x - 2, y - 2, x + width + 2, y + height + 2, width=self._px(2),
                                    outline=ACCENT if active else '', tags=tag)
            label = f'{slot + 1}번' + ('' if item in (None, EMPTY_SLOT) else ' ' + self._items[item].name)
            canvas.create_text(x + width / 2, y + height + self._px(4), anchor='n', tags=tag,
                               text=_clip(self._caption, label, width + gap - 4),
                               fill=ACCENT if active else INK, font=self._caption_bold if active else self._caption)
            canvas.tag_bind(tag, '<Button-1>', lambda _, s=slot: self.activate(s))

    def _draw_grid(self):
        canvas = self.grid_view
        canvas.delete('all')
        if self._hero:
            cell_w, art = self._px(_FACE + 18), (self._px(_FACE), self._px(_FACE))
            cell_h = art[1] + self._px(36)
        else:
            art = (self._px(_CARD[0]), self._px(_CARD[1]))
            cell_w, cell_h = art[0] + self._px(_GAP), art[1] + self._px(24)
        columns = max(1, (canvas.winfo_width() - self._px(4)) // cell_w)
        margin = (canvas.winfo_width() - columns * cell_w) // 2
        chosen = {item: slot for slot, item in enumerate(self._ids) if item is not None}
        for index, item in enumerate(self._visible):
            col, line = index % columns, index // columns
            x0, y0 = max(0, margin) + col * cell_w, self._px(6) + line * cell_h
            cx = x0 + cell_w / 2
            tag = f'item{item.id}'
            picked = item.id in chosen
            image = self._image(item.id, art)
            left = cx - art[0] / 2
            if image is not None:
                canvas.create_image(left, y0, image=image, anchor='nw', tags=tag)
            elif self._hero:
                canvas.create_oval(left, y0, left + art[0], y0 + art[1], fill=OUTLINE, outline='', tags=tag)
            else:
                canvas.create_rectangle(left, y0, left + art[0], y0 + art[1], fill=OUTLINE, outline='', tags=tag)
            ring = self._px(3)
            if self._hero:
                canvas.create_oval(left - ring, y0 - ring, left + art[0] + ring, y0 + art[1] + ring,
                                   width=ring, outline=ACCENT if picked else '', tags=tag)
            else:
                canvas.create_rectangle(left - 2, y0 - 2, left + art[0] + 2, y0 + art[1] + 2, width=ring,
                                        outline=ACCENT if picked else '', tags=tag)
                if picked:
                    canvas.create_text(left + art[0] - self._px(3), y0 + self._px(3), anchor='ne', tags=tag,
                                       text=f'{chosen[item.id] + 1}번', fill=GOLD, font=self._caption_bold)
            text_y = y0 + art[1] + self._px(4)
            canvas.create_text(cx, text_y, anchor='n', text=_clip(self._caption_bold, item.name, cell_w - 4),
                               fill=ACCENT if picked else INK, font=self._caption_bold, tags=tag)
            if self._hero:
                canvas.create_text(cx, text_y + self._px(15), anchor='n', fill=MUTED, font=self._caption, tags=tag,
                                   text=_clip(self._caption, item.detail, cell_w - 4))
            canvas.tag_bind(tag, '<Button-1>', lambda _, i=item.id: self.select(i))
            canvas.tag_bind(tag, '<Enter>', lambda _, i=item: self._hint.configure(text=f'{i.name} / {i.detail}'))
            canvas.tag_bind(tag, '<Leave>', lambda _: self._refresh_hint())
        rows = (len(self._visible) + columns - 1) // columns
        canvas.configure(scrollregion=(0, 0, canvas.winfo_width(), self._px(8) + rows * cell_h))

    def _refresh_hint(self):
        # Restore the guidance after a hover without redrawing every card.
        if self._hero:
            item = self._items.get(self._ids[0])
            text = (f'선택: {item.name} / {item.detail}' if item else
                    '얼굴을 눌러 구원자를 고르세요. 이름·칭호로 검색할 수 있어요.')
        else:
            text = (f'{self._active + 1}번 칸: 카드를 누르면 채워져요. 위의 칸을 눌러 바꿀 칸을 고르고, '
                    f'카드가 없는 칸은 ‘{_EMPTY_LABEL}’을 누르세요.')
        self._hint.configure(text=text)

    # ----- input -----

    def _filter(self, *_):
        query = _key(self._query.get())
        self._visible = [item for item in self._order if query in item.search] if query else self._order
        self.grid_view.yview_moveto(0.0)
        self._draw_grid()

    def _choose_first(self, _=None):
        if self._visible:
            self.select(self._visible[0].id)
        return 'break'

    def _wheel(self, event):
        self.grid_view.yview_scroll(-1 if event.delta > 0 else 1, 'units')
        return 'break'
