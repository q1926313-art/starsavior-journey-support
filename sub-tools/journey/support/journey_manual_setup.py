"""Session-only name entry for the Savior and the five physical Arcana slots."""
from __future__ import annotations

from collections import Counter, defaultdict
import tkinter as tk
from tkinter import ttk
import unicodedata

from journey_deck import EMPTY_SLOT
from journey_theme import ACCENT, BACKGROUND, GOLD, INK, OUTLINE, PAPER


_EMPTY_LABEL = '빈 슬롯'


def _key(text: str) -> str:
    # Accept pasted, canonically equivalent Korean without discarding punctuation.
    return ' '.join(unicodedata.normalize('NFC', text).casefold().split())


class _Names:
    def __init__(self, catalog, stage):
        hero = stage == 'hero'
        rows = catalog['saviors' if hero else 'arcana']
        detail = 'title' if hero else 'owner'
        missing = '칭호 없음' if hero else '소유자 미상'
        self.by_id = {r['id']: f"{r['name']} / {r[detail] or missing}" for r in rows}
        label_counts = Counter(map(_key, self.by_id.values()))
        aliases = defaultdict(set)
        for row in rows:
            item = row['id']
            label = self.by_id[item]
            if label_counts[_key(label)] > 1:
                label = self.by_id[item] = f'{label} (#{item})'
            for alias in (row['name'], label):
                if key := _key(alias):
                    aliases[key].add(item)
        self.all = tuple(sorted(self.by_id.values(), key=_key))
        if not hero:
            self.by_id[EMPTY_SLOT] = _EMPTY_LABEL
            aliases[_key(_EMPTY_LABEL)] = {EMPTY_SLOT}
            self.all = (_EMPTY_LABEL, *self.all)
        self.exact = {key: next(iter(ids)) if len(ids) == 1 else None for key, ids in aliases.items()}
        self._search = tuple((_key(label), label) for label in self.all)

    def options(self, text):
        query = _key(text)
        item = self.exact.get(query)
        if not query or (item is not None and query == _key(self.by_id[item])):
            return self.all  # A prefilled or already chosen label must be easy to replace.
        return tuple(label for key, label in self._search if query in key) or self.all


class ManualSetup(ttk.Frame):
    def __init__(self, parent, catalog, stage, initial, on_change):
        if stage not in ('hero', 'arcana') or len(initial) != (1 if stage == 'hero' else 5):
            raise ValueError('Manual setup needs one Savior or five ordered Arcana slots.')
        super().__init__(parent, class_='ManualSetup', style='Panel.TFrame')
        self._hero = stage == 'hero'
        self._names = _Names(catalog, stage)
        self._on_change = on_change
        self._fields = []
        self._texts = []
        self.columnconfigure(1, weight=1)
        style = ttk.Style(self)
        style.configure('Manual.TCombobox', background=PAPER, fieldbackground=PAPER, foreground=INK,
                        insertcolor=INK, selectbackground=ACCENT, selectforeground=BACKGROUND,
                        bordercolor=OUTLINE, lightcolor=PAPER, darkcolor=PAPER, arrowcolor=ACCENT,
                        padding=(5, 2))
        style.map('Manual.TCombobox', bordercolor=[('focus', ACCENT), ('invalid', GOLD)],
                  background=[('active', OUTLINE), ('pressed', OUTLINE)])
        # The native combobox dropdown contains a classic Tk listbox, not a ttk widget.
        for name, value in (('background', PAPER), ('foreground', INK), ('selectBackground', ACCENT),
                            ('selectForeground', BACKGROUND), ('font', 'TkDefaultFont')):
            self.option_add(f'*ManualSetup*TCombobox*Listbox.{name}', value, 'widgetDefault')

        for slot, observed in enumerate(initial, 1):
            text = tk.StringVar(self, value=self._names.by_id.get(observed, ''))
            label = '구원자' if self._hero else f'{slot}번 슬롯'
            ttk.Label(self, text=label, style='Panel.TLabel').grid(row=slot, column=0, sticky='w', padx=(0, 7))
            field = ttk.Combobox(self, name=f'field{slot}', textvariable=text, style='Manual.TCombobox',
                                 font='TkDefaultFont', width=20, height=9, takefocus=True, values=self._names.all)
            # Filter only when the user opens the list. Never rewrite the entry or interrupt the IME.
            field.configure(postcommand=lambda f=field: f.configure(values=self._names.options(f.get())))
            field.grid(row=slot, column=1, sticky='ew', pady=2)
            self._fields.append(field)
            self._texts.append(text)

        self._hint = ttk.Label(self, style='Meta.Panel.TLabel', justify='left', width=1, wraplength=320)
        self._hint.grid(row=len(initial) + 1, column=0, columnspan=2, sticky='ew', pady=(3, 0))
        self._hint.bind('<Configure>', lambda e: self._hint.configure(wraplength=max(1, e.width)))
        self._refresh()
        self._traces = [text.trace_add('write', self._edited) for text in self._texts]

    def _refresh(self):
        keys = tuple(_key(text.get()) for text in self._texts)
        raw = tuple(self._names.exact.get(key) for key in keys)
        counts = Counter(item for item in raw if item not in (None, EMPTY_SLOT))
        self._ids = tuple(None if counts[item] > 1 else item for item in raw)
        duplicates = [str(i) for i, item in enumerate(raw, 1) if counts[item] > 1]
        for field, key, item in zip(self._fields, keys, self._ids):
            field.state(['invalid' if key and item is None else '!invalid'])
        if duplicates:
            hint = f"{'·'.join(duplicates)}번 슬롯 중복: 같은 카드는 한 칸에만 넣어 주세요."
        else:
            hint = ('이름이나 칭호로 검색하세요. ↓ 키로 목록을 열 수 있어요.' if self._hero else
                    '카드명·소유자로 검색(↓ 목록). 카드가 없는 칸은 ‘빈 슬롯’을 고르세요.')
            for i, (key, item) in enumerate(zip(keys, raw), 1):
                if key and item is None:
                    if key in self._names.exact:
                        hint = ('같은 이름의 구원자가 있어요. ↓로 목록을 열어 칭호를 고르세요.' if self._hero else
                                f'{i}번: 같은 이름의 카드가 있어요. ↓ 목록에서 소유자를 확인하세요.')
                    else:
                        prefix = '' if self._hero else f'{i}번: '
                        hint = f'{prefix}정확한 이름을 입력하거나 ↓로 목록을 열어 골라 주세요.'
                    break
        self._hint.configure(text=hint)

    def _edited(self, *_):
        self._refresh()
        self._on_change()

    def ids(self) -> tuple[int | None, ...]:
        """Return physical slot order; blank, ambiguous and duplicate picks stay unresolved."""
        return self._ids

    def focus_field(self):
        index = self._ids.index(None) if None in self._ids else 0
        field = self._fields[index]
        field.focus_set()
        field.selection_range(0, 'end')

    def destroy(self):
        for text, trace in zip(self._texts, self._traces):
            text.trace_remove('write', trace)
        super().destroy()
