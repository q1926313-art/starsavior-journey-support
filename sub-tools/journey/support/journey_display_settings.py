"""Display choices and their game-space preview. No screen capture or game access."""
from __future__ import annotations

from pathlib import Path
from queue import Empty, SimpleQueue
import shutil
import tempfile
from threading import Thread
import tkinter as tk
from tkinter import ttk

from journey_theme import ACCENT, BACKGROUND, GOLD, INK, MUTED, OUTLINE, PAPER, note_box
from journey_update import VERSION, check_update, download_package, launch_installer

SIDES = {'top': '위쪽', 'bottom': '아래쪽', 'left': '왼쪽', 'right': '오른쪽'}
MODES = {'hud': '게임 안 해설', 'edge': '가장자리 패널', 'window': '별도 창'}
# 278314 JOURNEY_SCENARIO_TEMPLET, MAIN_OPEN scenarios 1–3: stat cap and PP scale (%).
_DIFFICULTIES = {'쉬움': (500, 100), '보통': (750, 150), '어려움': (1250, 250)}
HINTS = {
    'hud': '버튼과 대사를 피해 배경에 해설만 띄워요. 해설 위를 클릭해도 입력은 게임으로 전달돼요.',
    'edge': ('좌우에 붙이면 게임 창과 높이를 맞춰요. 긴 선택지나 잠재스킬 목록은 '
             '각 칸에서 스크롤할 수 있어요. 자리가 없으면 게임 안에 해설만 표시해요.'),
    'window': '게임 위에 아무것도 띄우지 않습니다. 선택지와 결과는 별도 서포터 창에서 확인하세요.',
}


def add_scrollbar(text: tk.Text) -> ttk.Scrollbar:
    """Attach native scrolling to this pane only; hide the bar when its text fits."""
    bar = ttk.Scrollbar(text.master, orient='vertical', command=text.yview)

    def update(first, last):
        bar.set(first, last)
        if float(first) > 0 or float(last) < 1:
            if not bar.winfo_manager():
                bar.pack(before=text, side='right', fill='y')
        elif bar.winfo_manager():
            bar.pack_forget()

    text.configure(yscrollcommand=update)
    return bar


class DisplaySettings(ttk.Frame):
    def __init__(self, parent, begin, close):
        super().__init__(parent, style='Panel.TFrame')
        self._close_app = close
        self._package = None
        self.mode = tk.StringVar(self, 'hud')
        self.side = tk.StringVar(self, 'right')
        self.difficulty = tk.StringVar(self, '어려움')
        self.stat_cap = tk.StringVar(self)
        self.pp_rate = tk.StringVar(self)
        self.hint = tk.StringVar(self)
        self.speed = tk.BooleanVar(self, True)
        release = ttk.Frame(self, style='Panel.TFrame')
        release.pack(fill='x', pady=(0, 8))
        release.columnconfigure(0, weight=1)
        ttk.Label(release, name='version', text=f'설치 버전  v{VERSION}', style='Meta.Panel.TLabel').grid(
            row=0, column=0, sticky='w')
        # The note keeps two reserved lines and both buttons fill one fixed slot,
        # so checking or finding an update moves nothing.
        note, self.update_note = note_box(release, 2, text='누를 때만 GitHub에서 새 버전을 확인해요.')
        note.grid(row=1, column=0, sticky='ew', pady=(2, 0), padx=(0, 8))
        slot = ttk.Frame(release, style='Panel.TFrame')
        slot.grid(row=0, column=1, rowspan=2, sticky='e')
        self.update_button = ttk.Button(slot, text='업데이트 확인', style='Settings.TButton',
                                        command=self._check_update)
        self.install_button = ttk.Button(slot, text='업데이트 진행', style='Confirm.TButton',
                                         command=self._install_update)
        slot.configure(width=max(self.update_button.winfo_reqwidth(), self.install_button.winfo_reqwidth()),
                       height=max(self.update_button.winfo_reqheight(), self.install_button.winfo_reqheight()))
        self.update_button.place(relwidth=1, relheight=1)
        tk.Frame(self, height=1, background=OUTLINE).pack(fill='x', pady=(0, 10))
        ttk.Label(self, text='여정 난이도', style='Section.Panel.TLabel').pack(anchor='w', pady=(0, 6))
        difficulties = ttk.Frame(self, style='Panel.TFrame')
        difficulties.pack(fill='x')
        self.difficulty_buttons = self._radio_group(difficulties, self.difficulty,
                                                   {name: name for name in _DIFFICULTIES}, self._show_difficulty)
        stats = tk.Frame(self, background=PAPER, padx=10, pady=6)
        stats.pack(fill='x', pady=(5, 15))
        for col, (label, value) in enumerate((('능력치 상한', self.stat_cap), ('잠재력 포인트 배율', self.pp_rate))):
            stats.columnconfigure(col, weight=1, uniform='stat')
            tk.Label(stats, text=label, font='JourneyCaption', foreground=MUTED, background=PAPER).grid(
                row=0, column=col, sticky='w')
            tk.Label(stats, textvariable=value, font='JourneyStrong', foreground=INK, background=PAPER).grid(
                row=1, column=col, sticky='w')
        self._show_difficulty()
        ttk.Label(self, text='선택지 해설 표시 방식', style='Section.Panel.TLabel').pack(anchor='w', pady=(0, 7))
        modes = ttk.Frame(self, style='Panel.TFrame')
        modes.pack(fill='x')
        self.mode_buttons = self._radio_group(modes, self.mode, MODES, self._refresh)
        self.preview = tk.Canvas(self, background=PAPER, height=round(108*self.winfo_fpixels('1i')/96),
                                 borderwidth=0, highlightthickness=0, takefocus=False)
        self.preview.pack(fill='x', pady=(10, 0))
        self.preview.bind('<Configure>', lambda _: self._draw())
        self.edges = ttk.Frame(self, style='Panel.TFrame')
        self._radio_group(self.edges, self.side, SIDES, self._draw)
        self.description = ttk.Label(self, textvariable=self.hint, style='Meta.Panel.TLabel', justify='left', wraplength=340)
        self.description.pack(fill='x', pady=(10, 12))
        self.description.bind('<Configure>', lambda e: self.description.configure(wraplength=max(1,e.width)))
        # Pack the bottom rows first: a window shorter than the settings must never clip them.
        self.start_button = ttk.Button(self, text='여정 시작', command=begin, style='Confirm.TButton')
        self.start_button.pack(side='bottom', fill='x', pady=(7, 0), before=release)
        self.start_button.bind('<Return>', lambda _: (self.start_button.invoke(), 'break')[1])
        speed_row = ttk.Frame(self, style='Panel.TFrame')
        speed_row.pack(side='bottom', fill='x', pady=(0, 2), after=self.start_button)
        self.speed_button = self.make_speed_button(speed_row)
        self.speed_button.pack(side='left')
        ttk.Label(speed_row, text='화살표  Tab    /    SKIP  Esc', style='Meta.Panel.TLabel').pack(
            side='left', padx=(10, 0))
        self._refresh()

    def _check_update(self):
        if self.update_button.instate(['disabled']):
            return
        self.update_button.state(['disabled'])
        self.update_note.configure(text='GitHub에서 최신 버전을 확인하는 중…')
        reply = SimpleQueue()

        def fetch():
            try:
                result = check_update()
                reply.put((result.message, result.package))
            except Exception:
                # Never expose credentials, paths or subprocess output in the settings UI.
                reply.put(('업데이트를 확인하지 못했어요. 다시 시도해 주세요.', None))

        Thread(target=fetch, name='journey-update', daemon=True).start()
        self.after(100, self._receive_update, reply)

    def _receive_update(self, reply):
        try:
            message, package = reply.get_nowait()
        except Empty:
            self.after(100, self._receive_update, reply)
            return
        self.update_note.configure(text=message)
        self.update_button.state(['!disabled'])
        self._package = package
        if package is not None:
            # The same cell now installs what the check found.
            self.update_button.place_forget()
            self.install_button.place(relwidth=1, relheight=1)

    def _install_update(self):
        package = self._package
        if package is None or self.install_button.instate(['disabled']):
            return
        self.install_button.state(['disabled'])
        self.update_note.configure(text=f'v{package.version}을 내려받고 확인하는 중…')
        reply = SimpleQueue()

        def fetch():
            staging = Path(tempfile.mkdtemp(prefix='journey-update-'))
            try:
                reply.put((download_package(package, staging), None))
            except ValueError as error:
                shutil.rmtree(staging, ignore_errors=True)
                reply.put((None, str(error)))
            except Exception:
                shutil.rmtree(staging, ignore_errors=True)
                reply.put((None, '새 버전을 내려받지 못했어요. 연결을 확인하고 다시 시도해 주세요.'))

        Thread(target=fetch, name='journey-update-download', daemon=True).start()
        self.after(100, self._receive_package, reply)

    def _receive_package(self, reply):
        try:
            package_root, error = reply.get_nowait()
        except Empty:
            self.after(100, self._receive_package, reply)
            return
        if package_root is not None:
            try:
                launch_installer(package_root)
            except OSError:
                shutil.rmtree(package_root.parent, ignore_errors=True)
                error = '업데이트 설치를 시작하지 못했어요. 다시 시도해 주세요.'
            else:
                # The installer waits for this process to exit before replacing files.
                self.update_note.configure(text='업데이트를 적용하고 서포터를 다시 열어요…')
                self.after(300, self._close_app)
                return
        self.update_note.configure(text=error)
        self.install_button.state(['!disabled'])

    def make_speed_button(self, parent):
        button = ttk.Button(parent, style='Speed.Back.TButton',
                            command=lambda: self.speed.set(not self.speed.get()))
        def activate(_):
            button.invoke()
            return 'break'
        for key in ('<Return>', '<KP_Enter>'):
            button.bind(key, activate)
        return button

    def _show_difficulty(self):
        cap, pp = _DIFFICULTIES[self.difficulty.get()]
        self.stat_cap.set(f'{cap:,}')
        self.pp_rate.set(f'{pp}%')

    @staticmethod
    def _radio_group(frame, variable, values, changed):
        buttons = {}
        for col, (value, title) in enumerate(values.items()):
            option = ttk.Radiobutton(frame, text=title, value=value, variable=variable,
                                     command=changed, style='Position.TRadiobutton')
            option.grid(row=0, column=col, sticky='ew', padx=(0 if col == 0 else 3, 0))
            frame.columnconfigure(col, weight=1, uniform='opt')
            buttons[value] = option
        options = tuple(buttons.values())
        def choose(widget):
            widget.invoke()
            widget.focus_set()
            return 'break'
        for i, button in enumerate(options):
            for key, delta in (('Left', -1), ('Right', 1)):
                button.bind(f'<{key}>', lambda _, b=options[(i+delta)%len(options)]: choose(b))
        return buttons

    def _refresh(self):
        if self.mode.get() == 'edge':
            self.edges.pack(before=self.description, fill='x', pady=(6, 0))
        else:
            self.edges.pack_forget()
        self.hint.set(HINTS[self.mode.get()])
        self._draw()

    def _draw(self):
        c = self.preview; w, h = c.winfo_width(), c.winfo_height()
        if w < 10 or h < 10: return
        c.delete('all')
        sx, sy = w/360, h/108
        def path(points): return tuple(round(v*(sx if i%2==0 else sy)) for i,v in enumerate(points))
        def rect(x,y,r,b,fill,outline=''): c.create_rectangle(*path((x,y,r,b)), fill=fill, outline=outline)
        def line(*points, color=OUTLINE): c.create_line(*path(points), fill=color)
        def text(x, y, label, color=INK, anchor='w'):
            c.create_text(*path((x, y)), text=label, fill=color, anchor=anchor, font='JourneyCaptionBold')
        mode = self.mode.get()
        if mode == 'edge':
            game, panel = {
                'right': ((12, 9, 200, 99), (204, 9, 348, 99)),
                'left': ((160, 9, 348, 99), (12, 9, 156, 99)),
                'top': ((98, 54, 262, 101), (108, 7, 252, 50)),
                'bottom': ((98, 7, 262, 54), (108, 58, 252, 101)),
            }[self.side.get()]
            gx, gy, gr, gb = game
            rect(*game, '#20364A', OUTLINE)
            text((gx + gr) / 2, (gy + gb) / 2, '게임 창', anchor='center')

            # One companion window: the skills pane stays beside the choice explanation.
            left, top, right, bottom = panel
            header = top + 21
            divider = right - 58
            middle = (header + bottom) / 2
            rect(*panel, BACKGROUND, OUTLINE)
            text(left + 8, top + 10, '서포터 패널', GOLD)
            line(left, header, right, header)
            line(divider, header, divider, bottom)
            text((left + divider) / 2, middle, '선택지 해설', anchor='center')
            text((divider + right) / 2, middle, '잠재스킬', MUTED, anchor='center')
            return
        # A miniature game client, not a capture: menu above, actions to the right, dialogue below.
        rect(8,7,352,101,'#20364A',OUTLINE)
        # A quiet ridgeline distinguishes scenery from the three occupied interface bands.
        ridge=(9,79,54,61,73,67,111,40,143,59,186,27,218,48,253,38,297,63,351,45,351,100,9,100)
        c.create_polygon(*path(ridge), fill='#2C4559', outline='')
        line(11,83,349,83,color='#40576A');rect(11,84,349,98,'#1B2A3A');rect(130,90,220,92,'#597083')
        rect(17,14,48,17,MUTED);rect(51,14,66,17,OUTLINE)
        for x in (306,317,328): rect(x,14,x+5,17,'#8297A3')
        for y in (53,67):
            rect(246,y,341,y+10,'#142435','#587183');line(256,y+5,294,y+5,color='#8CA1AC')
        if mode == 'window':
            text(23,44,'게임 화면만 표시',INK);return
        rect(23,32,125,61,BACKGROUND);rect(23,32,26,61,ACCENT)
        text(33,46,'선택지 해설',ACCENT)
