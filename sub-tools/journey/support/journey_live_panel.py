"""Read-only Tk panel for live or archived Star Savior journey recommendations."""

from __future__ import annotations

import argparse
import multiprocessing as mp
import tkinter as tk
from ctypes import wintypes as W
from dataclasses import dataclass
from multiprocessing.connection import Connection
from pathlib import Path
from time import monotonic, sleep
from tkinter import font, ttk
from zipfile import BadZipFile, ZipFile

from PIL import Image, ImageTk

from journey_click import GameClickReader
from journey_choice_hud import ChoiceHUD
from journey_display_settings import DisplaySettings, add_scrollbar
from journey_theme import ACCENT, BACKGROUND, GOLD, INK, MUTED, OUTLINE, PAPER, install_theme, note_box
from journey_deck import EMPTY_SLOT
from journey_dock import WindowDock, fit_setup_window
from journey_journal import SessionJournal, event_title
from journey_manual_setup import ManualSetup
from journey_skill_shelf import SkillShelf
from journey_speed import SpeedKeys
from journey_live_engine import LiveEngine, Progress, Snapshot, Target, load_catalog, targets, user32
from journey_preview import selected_skills

@dataclass(frozen=True, slots=True)
class ObservedPick:
    label: str
    prediction: str
    observed_at: float
    alternatives: tuple[str, ...]
    uncertainty: str = ""


RESULT_TTL = 2.4
SETUP_TTL = 3.0
SAMPLE_INTERVAL = 0.5
# Active result sequences can advance several times between ordinary samples.
RECEIPT_INTERVAL = 0.12
DECK_GLARE_INTERVAL = 0.08
DECK_GLARE_BUDGET = 1.0
SAMPLE_TIMEOUT = 10.0
POLL_MS = 80
CLICK_POLL_MS = 24
CHOICE_FRAME_TTL = 1.1
PICK_TTL = 7.0
DOCK_POLL_MS = 120
DISCOVERY_MS = 1000
# Live window size at 96 dpi until it is fitted beside the game or docked.
PANEL_SIZE = (408, 720)
MANUAL = "직접 입력"

STAGE_TITLES = {
    "settings": "시작 설정",
    "hero": "1 / 2  구원자 선택",
    "arcana": "2 / 2  아르카나 편성",
    "support": "실시간 여정 서포트",
}

def _sample(pipe: Connection, target: Target | None, image: Path | None, difficulty: str | None) -> None:
    # Only this process calls the capture/OCR engine. It owns the engine for the session.
    engine = None
    with pipe:
        try:
            while True:
                stage, locked_unit, locked_deck, manual_unit, manual_deck = pipe.recv()
                try:
                    if engine is None:
                        engine = LiveEngine(difficulty)
                    if image is not None:
                        result = engine.inspect_image(image)
                    else:
                        assert target is not None
                        deadline = monotonic() + DECK_GLARE_BUDGET
                        while True:
                            started = monotonic()
                            result = engine.inspect(target, locked_unit=locked_unit, locked_deck=locked_deck,
                                                    manual_unit=manual_unit, manual_deck=manual_deck,
                                                    setup_only=stage in ("hero", "arcana"))
                            # Foil can wash out several cards in succession. Return one
                            # fresh frame, never a deck assembled across preset changes.
                            again = max(monotonic(), started + DECK_GLARE_INTERVAL)
                            if (stage != "arcana" or result.selection != "ready" or None not in result.deck_ids
                                    or again >= deadline):
                                break
                            delay = again - monotonic()
                            if delay > 0:
                                sleep(delay)
                except Exception as error:
                    pipe.send(("error", str(error) or type(error).__name__))
                else:
                    pipe.send(("snapshot", result))
        except (EOFError, OSError):
            return


def _target_key(target: Target | None) -> tuple[int, int] | None:
    return (target.hwnd, target.pid) if target is not None else None


_BRANCHES = ("성공", "실패", "가능한 보상:")


def _reward_blocks(reward: str) -> list[tuple[str, str]]:
    # Success/failure/candidate headings stay visible under their choice.
    blocks: list[tuple[str, str]] = []
    for line in filter(str.strip, reward.splitlines()):
        if line.strip() in _BRANCHES:
            blocks.append(("branch", line.strip()))
        elif blocks and blocks[-1][0] == "result":
            blocks[-1] = ("result", blocks[-1][1] + "\n" + line)
        else:
            blocks.append(("result", line))
    return blocks


class JourneyPanel:
    def __init__(self, root: tk.Tk, image: Path | None) -> None:
        self.root = root
        self.image = image
        self.stage = "archive" if image is not None else "settings"
        self.selected: Target | None = None
        self.discovery_timer: str | None = None
        self.process: mp.Process | None = None
        self.pipe: Connection | None = None
        self.timer: str | None = None
        self.pending: float | None = None
        self.next_sample = 0.0
        self.report_key: object = None
        self.result_until = 0.0
        self.report_blocks: tuple[tuple[str, str], ...] = ()
        self.dock: WindowDock | None = None
        self.hud: ChoiceHUD | None = None
        self.dock_timer: str | None = None
        self.click: GameClickReader | None = None
        self.choice_frame: tuple[Snapshot, float] | None = None
        self.pick: ObservedPick | None = None
        self.receipt_until = 0.0
        self.latest: Snapshot | None = None
        self.journal = SessionJournal()
        self.journal_open = False
        self.journal_view_revision = None
        self.latest_at = 0.0
        self.confirm_ready = False
        self.hero_changed = False
        self.hero_pin: Snapshot | None = None
        self.manual_form: ManualSetup | None = None
        self.editing_selection = False
        self.last_training = ""
        self.setup_target: tuple[int, int] | None = None
        self.sized_for: tuple[int, int] | None = None
        self.journey_seen = False
        self.deck_pin: Snapshot | None = None
        self.pin_revision = self.pending_revision = 0
        self.hero_skills = self.deck_skills = ()
        self.overlaps: dict[int, tuple[int, ...]] = {}
        self.icons: dict[int, ImageTk.PhotoImage] = {}
        self.catalog = None
        self.preview_key: tuple[int | None, tuple[int | None, ...]] | None = None

        self.dock_note = tk.StringVar(root)
        self.status = tk.StringVar(root)
        self._layout()
        root.protocol("WM_DELETE_WINDOW", self._close)
        if image is not None:
            self._message("보관 화면", "이미지 읽는 중", "현재 게임 창은 읽지 않아요.")
            self.timer = root.after_idle(self._initialize_archive)
        else:
            self._show_settings()

    def _layout(self) -> None:
        root = self.root
        root.title("스타세이비어 여정 · 읽기 전용")
        root.configure(background=BACKGROUND)
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96)
        root.minsize(round(392 * self.scale), round(154 * self.scale))
        self._theme_resources = install_theme(root, self.scale)

        panel = ttk.Frame(root, style="Panel.TFrame", padding=(12, 12))
        panel.pack(fill="both", expand=True)
        self.readout = ttk.Label(panel, textvariable=self.status, style="Status.Panel.TLabel", anchor="w")
        self.readout.pack(fill="x", pady=(0, 6))
        self.readout.bind("<Configure>", lambda e: self.readout.configure(wraplength=e.width))
        self.training_count = tk.StringVar(root, value="일정 미확인")
        self.training_band = tk.Frame(panel, name="training", background=PAPER, padx=8, pady=4)
        tk.Label(self.training_band, text="남은 훈련", font="JourneyStrong", background=PAPER,
                 foreground=ACCENT).pack(side="left", padx=(0, 8))
        count = tk.Label(self.training_band, name="count", textvariable=self.training_count,
                         background=PAPER, foreground=INK, anchor="w", justify="left")
        count.pack(side="left", fill="x", expand=True)
        count.bind("<Configure>", lambda e: count.configure(wraplength=max(1, e.width)))
        if self.image is not None:
            self.training_band.pack(fill="x", pady=(0, 7))

        self.panel = panel
        if self.image is not None:
            filename = ttk.Label(panel, text=f"보관 화면  {self.image.name}", style="Meta.Panel.TLabel")
            filename.pack(side="bottom", fill="x", pady=(5, 0))
            filename.bind("<Configure>", lambda e: filename.configure(wraplength=e.width))

        self.body = ttk.Frame(panel, style="Panel.TFrame")
        self.body.columnconfigure(0, weight=1)
        self.body.rowconfigure(0, weight=1)
        report_area = ttk.Frame(self.body, style="Panel.TFrame")
        self.skill_shelf = SkillShelf(self.body)
        report_area.grid(row=0, column=0, sticky="nsew")
        if self.image is not None:
            self.body.pack(fill="both", expand=True)
        self.report = tk.Text(report_area, wrap="word", width=44, height=4, padx=9, pady=6,
                              font="TkTextFont", foreground=INK, background=PAPER, inactiveselectbackground=OUTLINE,
                              selectbackground=ACCENT, selectforeground=BACKGROUND,
                              highlightbackground=PAPER, highlightcolor=ACCENT, highlightthickness=1,
                              relief="flat", borderwidth=0, exportselection=False, takefocus=True,
                              state="disabled")
        self.report.pack(side="left", fill="both", expand=True)
        self.scrollbar = add_scrollbar(self.report)
        self.report.tag_configure("section", font="JourneySection", foreground=INK, spacing1=9, spacing3=5)
        self.report.tag_configure("hero", font="JourneyTitle", foreground=INK, spacing3=2)
        self.report.tag_configure("edition", foreground=GOLD, spacing3=6)
        self.report.tag_configure("skill", font="JourneyStrong", foreground=INK, spacing1=2, spacing3=2)
        self.report.tag_configure("overlap", font="JourneyCaptionBold", foreground=GOLD, background=OUTLINE)
        self.report.tag_configure("arcana", font="JourneySection", foreground=INK, spacing3=7)
        self.report.tag_configure("choice", font="JourneyStrong", foreground=INK, spacing1=9, spacing3=4)
        self.report.tag_configure("recommended", font="JourneyStrong", foreground=ACCENT, spacing1=9, spacing3=4)
        self.report.tag_configure("result", foreground=INK, lmargin1=6, lmargin2=6, spacing2=3, spacing3=3)
        self.report.tag_configure("branch", font="JourneyCaptionBold", foreground=ACCENT, lmargin1=6, spacing1=4)
        self.report.tag_configure("condition", foreground=GOLD, lmargin1=6, lmargin2=6, spacing3=5)
        self.report.tag_configure("note", foreground=MUTED, spacing2=2, spacing3=7)
        self.report.bind("<Tab>", lambda _: self._report_tab(True))
        self.report.bind("<Shift-Tab>", lambda _: self._report_tab(False))
        if self.image is None:
            self._layout_live()

    def _layout_live(self) -> None:
        def button(parent, text, style, command):
            widget = ttk.Button(parent, text=text, style=style, command=command)

            def invoke(_):
                widget.invoke()
                return "break"

            widget.bind("<Return>", invoke)
            widget.bind("<KP_Enter>", invoke)
            return widget

        self.settings = DisplaySettings(self.panel, self._begin_live, self._close)
        self.speed_keys = SpeedKeys(self.root)

        self.actions = ttk.Frame(self.panel, style="Panel.TFrame")
        self.hero_button = button(self.actions, "구원자 확인", "Confirm.TButton", self._confirm_hero)
        self.deck_button = button(self.actions, "아르카나 확인", "Confirm.TButton", self._confirm_deck)
        self.manual_button = button(self.actions, MANUAL, "Back.TButton", self._toggle_manual)
        self.back_button = button(self.actions, "이전 · 구원자", "Back.TButton", self._reselect_hero)
        self.change_hero = button(self.actions, "구원자 변경", "Back.TButton", lambda: self._change_selection("hero"))
        self.change_arcana = button(self.actions, "아르카나 변경", "Back.TButton", lambda: self._change_selection("arcana"))
        self.cancel_edit = button(self.actions, "변경 취소", "Back.TButton", self._resume_support)
        self.settings_button = button(self.actions, "처음으로 · 설정", "Settings.TButton", self._show_settings)
        self.speed_button = self.settings.make_speed_button(self.actions)
        self.journal_button = button(self.actions, "이번 여정 기록", "Back.TButton", self._toggle_journal)
        self.speed_note = tk.StringVar(self.root)
        # A fixed box beside the settings button: status text never resizes a row or column.
        self.speed_box, self.speed_label = note_box(self.actions, 2, textvariable=self.speed_note, anchor="w")
        self.settings.speed.trace_add("write", self._speed_changed)
        # Equal halves, every button filling its cell: labels can change without moving a button.
        self.actions.columnconfigure(0, weight=1, uniform="action")
        self.actions.columnconfigure(1, weight=1, uniform="action")
        # Shown under the status line, so a docking note shortens the report, not the button rows.
        self.dock_label = ttk.Label(self.panel, textvariable=self.dock_note, style="Meta.Panel.TLabel",
                                    justify="left")
        self.dock_label.bind("<Configure>", lambda e: self.dock_label.configure(wraplength=e.width))

    def _speed_changed(self, *_args) -> None:
        enabled = self.settings.speed.get()
        for button in (self.settings.speed_button, self.speed_button):
            button.configure(text="고속 모드 · 켜짐" if enabled else "고속 모드 · 꺼짐")
            button.state(["selected" if enabled else "!selected"])
        active = enabled and self.stage == "support"
        if not active:
            self.speed_keys.stop()
        self.speed_note.set("새 화면 대기" if active else "")
        mode = "고속 모드 (Tab / Esc)" if active else "읽기 전용" if self.stage == "support" else "설정"
        self.root.title("스타세이비어 여정 · " + mode)

    def _toggle_journal(self) -> None:
        self.journal_open = not self.journal_open
        self.journal_button.configure(text="선택지 효과로" if self.journal_open else "이번 여정 기록")
        self.journal_view_revision = None
        self._expire_support_result(monotonic())
        self._paint_snapshot()

    def _report_tab(self, forward: bool) -> str:
        neighbor = self.report.tk_focusNext() if forward else self.report.tk_focusPrev()
        neighbor.focus_set()
        return "break"

    def _initialize_archive(self) -> None:
        self.timer = None
        self._start()

    def _set_stage(self, stage: str, *, keep_run: bool = False) -> None:
        self._close_manual()
        self.editing_selection = keep_run and stage in ("hero", "arcana")
        self.training_band.pack_forget()
        if "support" in (stage, self.stage):
            if not keep_run:
                self.journal.clear()
                self.journey_seen = False
                self.last_training = ""
                self.training_count.set("일정 미확인")
            self.skill_shelf.show_rows(self.journal.skill_rows())
            self.pick = None
            self.receipt_until = 0.0
            self._disarm_choice()
        if self.stage == "support" and stage != "support":
            self._stop_dock_timer()
            self.click = None
            self.journal_open = False
            self.journal_button.configure(text="이번 여정 기록")
            self.journal_view_revision = None
        self.stage = stage
        self._speed_changed()
        self.readout.configure(style="Title.Panel.TLabel" if stage == "settings" else "Status.Panel.TLabel")
        self.stage_since = monotonic()
        self.pin_revision += 1
        self.next_sample = 0.0
        self.latest = None
        self.latest_at = 0.0
        self.result_until = 0.0
        self.confirm_ready = False
        for button in (self.hero_button, self.deck_button, self.back_button, self.settings_button, self.speed_box,
                       self.manual_button, self.journal_button, self.speed_button,
                       self.change_hero, self.change_arcana, self.cancel_edit):
            button.grid_remove()
        if stage == "support":
            # Share the existing footprint. A wider root would no longer fit
            # beside a 1600px game on the user's monitor.
            self.report.configure(width=22)
            self.body.columnconfigure(0, weight=1, uniform="reader")
            self.body.columnconfigure(1, weight=1, uniform="reader")
            self.skill_shelf.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        else:
            self.skill_shelf.grid_remove()
            self.body.columnconfigure(0, weight=1, uniform="")
            self.body.columnconfigure(1, weight=0, uniform="")
            self.report.configure(width=44)
        self._sync_confirmation()
        self.root.minsize(round(392 * self.scale), round((224 if stage == "settings" else 154) * self.scale))
        if stage == "settings":
            self.body.pack_forget()
            self.actions.pack_forget()
            self.settings.pack(fill="both", expand=True)
            self._lock_size()
            return
        self.settings.pack_forget()
        self.actions.pack(side="bottom", fill="x", pady=(7, 0))
        self.body.pack(fill="both", expand=True)
        # The settings button keeps the bottom-right cell in every stage.
        left, right, gap = {"padx": (0, 3)}, {"padx": (3, 0)}, (6, 0)
        if stage in ("hero", "arcana"):
            # The confirm face is taller: let its neighbour fill the same row.
            self.manual_button.grid(row=0, column=0, sticky="nsew", **left)
            confirm = self.hero_button if stage == "hero" else self.deck_button
            confirm.grid(row=0, column=1, sticky="nsew", **right)
            if self.editing_selection:
                self.cancel_edit.grid(row=1, column=0, sticky="ew", pady=gap, **left)
            elif stage == "arcana":
                self.back_button.grid(row=1, column=0, sticky="ew", pady=gap, **left)
            self.settings_button.grid(row=1, column=1, sticky="ew", pady=gap, **right)
        else:
            self.training_band.pack(before=self.body, fill="x", pady=(0, 7))
            self.speed_button.grid(row=0, column=0, sticky="ew", **left)
            self.journal_button.grid(row=0, column=1, sticky="ew", **right)
            self.change_hero.grid(row=1, column=0, sticky="ew", pady=gap, **left)
            self.change_arcana.grid(row=1, column=1, sticky="ew", pady=gap, **right)
            self.speed_box.grid(row=2, column=0, sticky="nsew", pady=gap, **left)
            self.settings_button.grid(row=2, column=1, sticky="sew", pady=gap, **right)
        self._lock_size()

    def _lock_size(self) -> None:
        # Content never resizes the window; only this default, a fit beside the game or the dock does.
        if self.sized_for is None and self.dock is None:
            width, height = (round(side * self.scale) for side in PANEL_SIZE)
            height = min(height, self.root.winfo_screenheight() - round(96 * self.scale))
            self.root.geometry(f"{width}x{height}")

    def _show_settings(self) -> None:
        if self.discovery_timer is not None:
            self.root.after_cancel(self.discovery_timer)
            self.discovery_timer = None
        self._retire_worker()
        self.selected = self.hero_pin = self.deck_pin = None
        self.setup_target = None
        self.hero_changed = False
        returning = self.stage != "settings"
        self._set_stage("settings")
        self._write_report("여정 설정", ())
        self.sized_for = None
        self.discovery_timer = self.root.after_idle(self._fit_from_settings)
        if returning:
            self.settings.difficulty_buttons[self.settings.difficulty.get()].focus_set()

    def _fit_from_settings(self) -> None:
        self.discovery_timer = None
        if self.stage != "settings":
            return
        try:
            target, _ = self._find_target()
            if target is not None and self._fit_setup(target):
                return
        except (ValueError, OSError, RuntimeError):
            pass  # A closing game must not disable setup or manual entry.
        self.discovery_timer = self.root.after(DISCOVERY_MS, self._fit_from_settings)

    def _fit_setup(self, target: Target) -> bool:
        self.root.update_idletasks()
        size = fit_setup_window(self.root.winfo_id(), target)
        if size is None:
            return False
        self.root.geometry(f"{size[0]}x{size[1]}")
        self.sized_for = _target_key(target)
        return True

    def _begin_live(self) -> None:
        if self.stage != "settings":
            return
        if self.discovery_timer is not None:
            self.root.after_cancel(self.discovery_timer)
            self.discovery_timer = None
        self._set_stage("hero")
        self._message("연결 대기", "스타세이비어 연결 대기", "게임에서 여정 준비 화면을 열어 주세요.")
        self.report.focus_set()
        self._discover()

    def _find_target(self) -> tuple[Target | None, bool]:
        native = user32()
        native.GetForegroundWindow.restype = W.HWND
        available = [w for w in targets() if not native.IsIconic(W.HWND(w.hwnd))]
        if len(available) == 1:
            return available[0], True
        foreground = native.GetForegroundWindow()
        target = next((w for w in available if w.hwnd == foreground), None)
        if target is None:
            previous = _target_key(self.selected)
            target = next((w for w in available if _target_key(w) == previous), None)
        return target, bool(available)

    def _bind_target(self, target: Target | None, available: bool) -> bool:
        key = _target_key(target)
        changed = key != _target_key(self.selected)
        if changed:
            self._retire_worker()
            self.selected = target
            # An offline manual draft belongs to the first connected target, not to
            # every later game window. Never transplant a setup to a different game.
            different = key is not None and self.setup_target not in (None, key)
            manual = self.manual_form is not None or (self.hero_pin and self.hero_pin.screen == MANUAL)
            if different or (key is None and not manual):
                self.hero_pin = self.deck_pin = None
                self.hero_changed = False
                self._set_stage("hero")
                self._message("연결 변경", "게임 창 확인 중", "새 게임 창에서 구원자부터 확인해 주세요.")
            elif self.stage == "support":
                if target is None:
                    self._stop_dock_timer()
                    self.click = None
                    self._clear_support_frame()
                    self.pick = None
                    self._paint_snapshot()
                else:
                    self._activate_support()
            if key is not None:
                self.setup_target = key
        if target is None and self.manual_form is None:
            if self.stage == "support":
                self._message("연결 대기", "편성 입력 완료", "게임이 연결되면 이 편성으로 해설을 시작해요.")
            else:
                hint = ("읽을 스타세이비어 창을 앞으로 가져와 주세요." if available else
                        "게임을 연결하거나 직접 입력으로 편성을 준비하세요.")
                self._message("연결 대기", "스타세이비어 연결 대기", hint)
        return changed

    def _discover(self) -> None:
        self.discovery_timer = None
        if self.stage not in ("hero", "arcana", "support"):
            return
        self.discovery_timer = self.root.after(DISCOVERY_MS, self._discover)
        try:
            target, available = self._find_target()
        except (ValueError, OSError, RuntimeError) as error:
            self._failed("게임 감지 실패", str(error) or type(error).__name__)
            return
        self._bind_target(target, available)
        if target is not None and self.stage in ("hero", "arcana") and _target_key(target) != self.sized_for:
            self._fit_setup(target)
        if target is not None and self.process is None and self.manual_form is None:
            self._start()

    def _track_dock(self) -> None:
        self.dock_timer = None
        if self.stage != "support" or self.selected is None:
            return
        if self.dock is None and self.hud is None:
            return
        if self.dock is not None:
            note = self.dock.follow(self.root.winfo_id(), self.selected, self.settings.side.get())
            if note != self.dock_note.get():
                self.dock_note.set(note)
                if note:
                    self.dock_label.pack(after=self.readout, fill="x", pady=(0, 5))
                else:
                    self.dock_label.pack_forget()
        self._update_hud()
        self.dock_timer = self.root.after(DOCK_POLL_MS, self._track_dock)

    def _update_hud(self) -> None:
        if self.hud is None:
            return
        if (self.latest is None or not self.latest.rows or monotonic() - self.latest_at >= RESULT_TTL or
                (self.pick is not None and self.latest_at <= self.pick.observed_at) or
                (self.dock is not None and not (self.dock.parked_for_space and self.root.state() == "iconic"))):
            self.hud.hide()
        else:
            self.hud.update(self.selected, self.latest)

    def _stop_dock_timer(self) -> None:
        if self.dock_timer is not None:
            self.root.after_cancel(self.dock_timer)
            self.dock_timer = None
        if self.hud is not None:
            self.hud.close()
            self.hud = None
        if self.dock is not None:
            self.dock = None
            self.sized_for = None
            self.dock_note.set("")
            self.dock_label.pack_forget()

    def _start(self) -> None:
        if self.process is not None or (self.image is None and self.selected is None):
            return
        context = mp.get_context("spawn")
        pipe, child_pipe = context.Pipe()
        # Immutable for this worker; returning to settings retires it before reselection.
        difficulty = self.settings.difficulty.get() if self.image is None else None
        process = context.Process(target=_sample, args=(child_pipe, self.selected, self.image, difficulty), daemon=True)
        try:
            process.start()
        except (OSError, RuntimeError) as error:
            pipe.close()
            process.close()
            self._failed("판독을 시작하지 못했습니다.", str(error) or type(error).__name__)
            return
        finally:
            child_pipe.close()
        self.process = process
        self.pipe = pipe
        if self.image is not None:
            self._message("보관 이미지 판독 중", "현재 화면을 읽고 있어요", "")
        self._submit(monotonic())
        self._schedule_tick()

    def _submit(self, now: float) -> None:
        assert self.pipe is not None and self.pending is None
        try:
            self.pending_revision = self.pin_revision
            # OCR pins and manual overrides have different evidence requirements.
            locked = self.stage == "support"
            self.pipe.send((self.stage, self.hero_pin.unit_id if locked and self.hero_pin else None,
                            self.deck_pin.deck_ids if locked and self.deck_pin else None,
                            bool(locked and self.hero_pin and self.hero_pin.screen == MANUAL),
                            bool(locked and self.deck_pin and self.deck_pin.screen == MANUAL)))
        except (OSError, EOFError):
            self._failed("판독 연결 끊김", "게임을 자동으로 다시 찾을게요.")
            return
        self.pending = now
        watching_results = self.stage == "support" and (now < self.receipt_until or self.settings.speed.get()
                                                       or self.latest is not None and self.latest.awards)
        self.next_sample = now + (RECEIPT_INTERVAL if watching_results else SAMPLE_INTERVAL)

    def _schedule_tick(self) -> None:
        if self.process is not None and self.timer is None:
            interval = CLICK_POLL_MS if self.choice_frame is not None else POLL_MS
            self.timer = self.root.after(interval, self._tick)

    def _tick(self) -> None:
        self.timer = None
        if self.pipe is None:
            self._reap_worker()
            self._schedule_tick()
            return
        now = monotonic()
        if self.pending is not None:
            if now - self.pending >= SAMPLE_TIMEOUT:
                self._failed("판독 시간 초과", "이전 결과를 숨겼어요. 게임 창을 다시 확인해요.")
                return
            try:
                ready = self.pipe.poll()
                if ready:
                    kind, result = self.pipe.recv()
            except (EOFError, OSError):
                self._failed("판독 연결 끊김", "게임을 자동으로 다시 찾을게요.")
                return
            if ready:
                sampled_at = self.pending
                self.pending = None
                if self.pending_revision != self.pin_revision:
                    self.next_sample = 0.0
                elif kind == "snapshot":
                    self._show_snapshot(result, sampled_at)
                else:
                    if self.stage == "support":
                        self._clear_support_frame()
                        self.pick = None
                        self._paint_snapshot()
                    else:
                        self._message("판독 오류 · 이전 결과를 지웠습니다.", "추천을 표시할 수 없습니다.", result)
                if self.image is not None:
                    self._retire_worker()
                    return
        # Read a ready response before expiring the former one, so a fresh
        # replacement does not flash a blank report between frames.
        now = monotonic()
        if self.stage == "support":
            if self._expire_support_result(now):
                self._paint_snapshot()
            self._poll_click(now)
        elif self.result_until and now >= self.result_until:
            self._message("화면 갱신 중", "현재 화면을 다시 읽고 있어요", "이전 화면 결과는 숨겼어요.")
        if self.pending is None and now >= self.next_sample and self.manual_form is None:
            self._submit(monotonic())
        # Sample the live icons independently of event OCR or a detected choice.
        if (self.stage == "support" and self.selected is not None and self.hero_pin and self.deck_pin
                and self.settings.speed.get()):
            self.speed_keys.pulse(self.selected)
            if self.speed_note.get() != self.speed_keys.status:
                self.speed_note.set(self.speed_keys.status)
        self._schedule_tick()

    def _disarm_choice(self) -> None:
        if self.choice_frame is not None:
            self.choice_frame = None
            if self.click is not None:
                self.click.reset()

    def _clear_support_frame(self) -> None:
        self.latest = None
        self._show_training(Progress())
        self._disarm_choice()
        if self.hud is not None:
            self.hud.hide()

    def _expire_support_result(self, now: float) -> bool:
        stale_frame = self.latest is not None and now - self.latest_at >= RESULT_TTL
        stale_pick = self.pick is not None and now - self.pick.observed_at >= PICK_TTL
        if stale_frame:
            self._clear_support_frame()
        if stale_pick:
            self.pick = None
        return stale_frame or stale_pick

    def _poll_click(self, now: float) -> None:
        if self.choice_frame is None or self.click is None or self.selected is None:
            return
        snapshot, deadline = self.choice_frame
        if now >= deadline:
            self._disarm_choice()
            return
        index = self.click.poll(self.selected.hwnd, self.selected.pid, snapshot.choice_centers)
        if index is None or snapshot.rows[index].locked or snapshot.rows[index].reward == "보상 미확인":
            return
        row = snapshot.rows[index]
        unpicked = tuple(dict.fromkeys(name for other in snapshot.rows if other is not row and not other.locked
                                      for name in other.potentials if name not in row.potentials))
        if self.hud is not None:
            self.hud.hide()
        self._disarm_choice()
        prediction = "\n".join(text for text in (row.reward, row.detail) if text)
        self.pick = ObservedPick(row.label, prediction, now, unpicked, row.uncertainty)
        self.receipt_until = now + PICK_TTL
        self.journal.record_choice(snapshot, index, now)
        self.skill_shelf.show_rows(self.journal.skill_rows())
        self.next_sample = 0.0
        self._paint_snapshot()

    def _failed(self, status: str, reason: str) -> None:
        self._retire_worker()
        if self.stage == "support":
            self._clear_support_frame()
            self.pick = None
            self._paint_snapshot()
            return
        self._message(status, "추천을 표시할 수 없습니다.", reason)

    def _retire_worker(self) -> None:
        if self.pipe is not None:
            self.pipe.close()
            self.pipe = None
            self.pending = None
            assert self.process is not None
            if self.process.is_alive():
                self.process.terminate()
        self._reap_worker()
        self._schedule_tick()

    def _reap_worker(self) -> None:
        if self.process is not None and not self.process.is_alive():
            self.process.join()
            self.process.close()
            self.process = None

    def _message(self, status: str, heading: str, text: str) -> None:
        if self.manual_form is not None:
            return
        if self.hud is not None:
            self.hud.hide()
        self.result_until = 0.0
        self.choice_frame = None
        self.pick = None
        self.latest = None
        self.latest_at = 0.0
        self.confirm_ready = False
        if self.image is None:
            status = f"{STAGE_TITLES[self.stage]}  ·  {status}"
            self._sync_confirmation()
        if self.click is not None:
            self.click.reset()
        blocks = [("section", heading), ("note", text)] if text else [("section", heading)]
        self._write_report(status, tuple(blocks))

    def _show_training(self, progress: Progress) -> None:
        if progress.date == "여정 종료":
            count = "0회  ·  여정 종료"
        elif progress.training_left is not None:
            scope = "이번 차례 포함" if progress.includes_current else "다음 차례부터"
            count = f"{progress.training_left}회  ·  {progress.date}  ({scope})"
        else:
            count = ""
        if count:
            self.last_training = count
        value = self.last_training or "일정 미확인"
        if self.last_training and not progress.fresh_date:
            value += " · 마지막 확인"
        if self.training_count.get() != value:
            self.training_count.set(value)

    def _potential_blocks(self, progress: Progress) -> list[tuple[str, str]]:
        blocks = [("section", "잠재력 관리")]
        for row in sorted(progress.potentials, key=lambda r: (r.level == 0, r.name)):
            discount = f"  {row.discount}%" if row.discount is not None else ""
            level = "Lv.MAX" if row.level == -1 else f"Lv.{row.level}" if row.level else ""
            blocks.append(("result", row.name + discount + (f"  ·  {level}" if level else "")))
        if not progress.potentials:
            blocks.append(("note", "현재 화면에서 읽은 잠재가 없어요. 상세 팝업을 닫거나 목록을 스크롤해 주세요."))
        return blocks

    def _show_snapshot(self, snapshot: Snapshot, sampled_at: float) -> None:
        if self.stage == "archive":
            self.latest = snapshot
            self._show_training(snapshot.progress)
            self._paint_snapshot()
            return
        if self.stage == "settings" or self.selected is None or sampled_at < max(self.stage_since, self.latest_at):
            return
        now = monotonic()
        ttl = RESULT_TTL if self.stage == "support" else SETUP_TTL
        if now - sampled_at >= ttl:
            if self.stage != "support":
                self._message("화면 갱신 중", "현재 화면을 다시 읽고 있어요", "시간이 지난 결과는 표시하지 않아요.")
            return

        committed = snapshot.selection in ("parents", "ready")
        manual_hero = self.hero_pin is not None and self.hero_pin.screen == MANUAL
        manual_deck = self.deck_pin is not None and self.deck_pin.screen == MANUAL
        changed_hero = (committed and not manual_hero and self.hero_pin is not None and snapshot.unit_id is not None
                        and snapshot.unit_id != self.hero_pin.unit_id)
        new_setup = (self.journey_seen and bool(snapshot.selection) if manual_hero or manual_deck
                     else snapshot.selection in ("choose", "parents"))
        if (changed_hero and not self.editing_selection) or (self.stage == "support" and new_setup):
            self.hero_pin = self.deck_pin = None
            self.hero_changed = changed_hero
            self._set_stage("hero")
            self._message("다시 확인", "구원자 재선택",
                          "게임의 구원자나 준비 화면이 바뀌었어요. 현재 구원자부터 다시 확인해 주세요.")
            return
        if self.stage == "support" and snapshot.selection == "ready" and self.deck_pin is not None and not manual_deck:
            if snapshot.deck_ids != self.deck_pin.deck_ids:
                self.deck_pin = None
                self._set_stage("arcana")
                self._message("다시 확인", "아르카나 재확인",
                              "게임의 아르카나 편성을 다시 확인해 주세요. 구원자 선택은 그대로예요.")
                return
        # An in-flight sample can predate the click. The next sample taken
        # after it owns the report, even if it is idle or has the same labels.
        if self.pick is not None and (sampled_at > self.pick.observed_at or now >= self.receipt_until):
            self.pick = None
        self.latest = snapshot
        self.latest_at = sampled_at
        if self.stage in ("hero", "arcana"):
            self._paint_setup(snapshot)
            return
        self._show_training(snapshot.progress)
        after_click = self.pick is None or sampled_at > self.pick.observed_at
        deadline = sampled_at + CHOICE_FRAME_TTL
        if (self.click is not None and snapshot.choice_centers and after_click and now < deadline
                and any(row.reward != "보상 미확인" and not row.locked for row in snapshot.rows)):
            if self.choice_frame is not None:
                previous, previous_deadline = self.choice_frame
                if (now >= previous_deadline or previous.screen != snapshot.screen
                        or previous.choice_centers != snapshot.choice_centers or previous.rows != snapshot.rows
                        or event_title(previous) != event_title(snapshot)):
                    self._disarm_choice()
            self.choice_frame = (snapshot, deadline)
        else:
            self._disarm_choice()
        if snapshot.selection:
            self.pick = None
        self.journal.observe(snapshot, sampled_at)
        self.skill_shelf.show_rows(self.journal.skill_rows())
        self._update_hud()
        if (not snapshot.selection and (snapshot.progress.fresh_date or snapshot.awards or
                snapshot.screen in ("여정 이벤트", "보상 선택", "훈련", "휴식", "잠재력 관리"))):
            self.journey_seen = True
        self._paint_snapshot()

    def _sync_confirmation(self) -> None:
        self.hero_button.state(["!disabled" if self.stage == "hero" and self.confirm_ready else "disabled"])
        self.deck_button.state(["!disabled" if self.stage == "arcana" and self.confirm_ready else "disabled"])

    def _confirmation_snapshot(self, stage: str) -> Snapshot | None:
        if self.stage != stage or not self.confirm_ready:
            return None
        if self.manual_form is not None:
            return self._manual_snapshot()
        if self.latest is None or self.selected is None:
            return None
        if monotonic() - self.latest_at >= SETUP_TTL:
            self._message("화면 갱신 중", "현재 화면을 다시 읽고 있어요", "시간이 지난 결과는 확인할 수 없어요.")
            return None
        try:
            target, available = self._find_target()
        except (ValueError, OSError, RuntimeError) as error:
            self._failed("게임 감지 실패", str(error) or type(error).__name__)
            return None
        if self._bind_target(target, available):
            return None
        # Recheck the evidence age after native enumeration.
        if monotonic() - self.latest_at >= SETUP_TTL:
            self._message("화면 갱신 중", "현재 화면을 다시 읽고 있어요", "시간이 지난 결과는 확인할 수 없어요.")
            return None
        return self.latest

    def _confirm_hero(self) -> None:
        snapshot = self._confirmation_snapshot("hero")
        if snapshot is None:
            return
        self.hero_pin = snapshot
        self.hero_changed = False
        if self.editing_selection:
            self._resume_support()
            return
        self._set_stage("arcana")
        if snapshot.screen == MANUAL:
            self._open_manual((None,) * 5)
            return
        self._message("편성 읽는 중", snapshot.savior,
                      "게임에서 이 구원자를 선택하고, 아르카나 다섯 칸이 보이는 여정 준비 화면을 열어 주세요.")
        self.report.focus_set()

    def _confirm_deck(self) -> None:
        snapshot = self._confirmation_snapshot("arcana")
        if snapshot is None:
            return
        self.deck_pin = snapshot
        self._resume_support()

    def _resume_support(self) -> None:
        self._set_stage("support", keep_run=self.editing_selection)
        self._paint_snapshot()
        if self.selected is None:
            self._message("연결 대기", "편성 입력 완료", "게임이 연결되면 이 편성으로 해설을 시작해요.")
        else:
            self._activate_support()

    def _change_selection(self, stage: str) -> None:
        if self.stage != "support" or self.hero_pin is None or self.deck_pin is None:
            return
        initial = (self.hero_pin.unit_id,) if stage == "hero" else self.deck_pin.deck_ids
        self._set_stage(stage, keep_run=True)
        self._open_manual(initial)

    def _activate_support(self) -> None:
        self.click = GameClickReader()
        if self.pipe is not None and self.pending is None:
            self._submit(monotonic())
        mode = self.settings.mode.get()
        if mode == "hud":
            self.hud = ChoiceHUD()
            # Keep the complete reader accessible from the taskbar, not over the game's controls.
            self.root.iconify()
        else:
            if mode == "edge":
                self.dock = WindowDock()
                # Give Win32 a stable baseline for top/bottom fallback. In
                # particular, do not let a later Text request resize the root.
                self.report.configure(height=5)
                self.root.update_idletasks()
                self.root.geometry(f"{self.root.winfo_width()}x{self.root.winfo_reqheight()}")
                self.root.update_idletasks()
                self.hud = ChoiceHUD()
            self.report.focus_set()
        self._track_dock()

    def _reselect_hero(self) -> None:
        if self.stage != "arcana":
            return
        previous = self.hero_pin
        self.hero_pin = self.deck_pin = None
        self.hero_changed = False
        self._set_stage("hero")
        if previous is not None and previous.screen == MANUAL:
            self._open_manual((previous.unit_id,))
            return
        self._message("다시 확인", "구원자 재선택", "게임에서 확인할 구원자의 이름과 판본을 표시해 주세요.")
        self.report.focus_set()

    def _close_manual(self) -> None:
        if self.manual_form is not None:
            self.manual_form.destroy()
            self.manual_form = None
            self.manual_button.configure(text=MANUAL)

    def _toggle_manual(self) -> None:
        if self.stage not in ("hero", "arcana"):
            return
        if self.manual_form is not None:
            self._close_manual()
            self.pin_revision += 1
            self.next_sample = 0.0
            self._message("자동 인식", "준비 화면을 읽고 있어요", "")
            self.report.focus_set()
            return
        fresh = self.latest if monotonic() - self.latest_at < SETUP_TTL else None
        if self.stage == "hero":
            initial = (fresh.unit_id if fresh and fresh.selection else None,)
        else:
            initial = fresh.deck_ids if fresh and fresh.selection == "ready" and len(fresh.deck_ids) == 5 else (None,) * 5
        self._open_manual(initial)

    def _open_manual(self, initial: tuple[int | None, ...]) -> None:
        try:
            if self.catalog is None:
                self.catalog = load_catalog()
            self.manual_form = ManualSetup(self.panel, self.catalog, self.stage, initial, self._manual_changed)
        except (OSError, ValueError, KeyError) as error:
            self._message("직접 입력 불가", "편성 목록을 열지 못했어요.", str(error))
            return
        self.pin_revision += 1  # discard pre-edit OCR, including an in-flight setup response
        self.result_until = 0.0
        self.manual_button.configure(text="자동 인식으로")
        # The window keeps its size: the picker and the report share the height between status and buttons.
        self.manual_form.pack(before=self.body, fill="both", expand=True, pady=(0, 5))
        self._manual_changed()
        self.manual_form.focus_field()

    def _manual_snapshot(self) -> Snapshot:
        assert self.manual_form is not None and self.catalog is not None
        ids = self.manual_form.ids()
        if self.stage == "hero":
            unit = next((row for row in self.catalog["saviors"] if row["id"] == ids[0]), None)
            name = "  /  ".join(filter(None, (unit["name"], unit["title"]))) if unit else ""
            return Snapshot(MANUAL, "", "", "", savior=name, unit_id=ids[0])
        return Snapshot(MANUAL, "", "", "", deck_ids=ids)

    def _manual_changed(self) -> None:
        self._paint_setup(self._manual_snapshot())

    def _paint_setup(self, snapshot: Snapshot) -> None:
        stage = self.stage
        manual = snapshot.screen == MANUAL
        self.confirm_ready = False
        busy = "확인 대기"
        blocks: list[tuple[str, str]] = []
        if snapshot.screen == "게임 창" and snapshot.detail:
            blocks.append(("note", snapshot.detail))
        if stage == "hero":
            if self.hero_changed:
                blocks.append(("note", "게임에서 확인한 구원자가 달라 다시 확인해야 해요."))
            if (snapshot.selection or manual) and snapshot.unit_id is not None and snapshot.savior:
                name, _, edition = snapshot.savior.partition("  /  ")
                if not manual:
                    blocks.append(("hero", name))
                    if edition:
                        blocks.append(("edition", edition))
                blocks.append(("section", "공명 잠재스킬"))
                try:
                    self._prepare_preview(snapshot.unit_id, ())
                except (OSError, KeyError, ValueError, BadZipFile):
                    blocks.append(("note", "잠재스킬 자료를 열지 못했어요. 설정으로 돌아가 다시 시작해 주세요."))
                else:
                    blocks.extend(self._skill_blocks(self.hero_skills))
                    self.confirm_ready = True
                    busy = "구원자 확인 가능"
            elif manual:
                busy = "구원자와 판본 입력"
            elif snapshot.selection:
                blocks.append(("note", "구원자를 한 명으로 읽지 못했어요. 게임에서 이름과 판본이 보이는 화면을 열어 주세요."))
            else:
                blocks.append(("note", "게임에서 여정 준비 화면을 열고, 구원자 이름과 판본이 보이게 해 주세요."))
        else:
            assert self.hero_pin is not None
            source = "입력한" if self.hero_pin.screen == MANUAL else "확인한"
            blocks.append(("edition", f"{source} 구원자  {self.hero_pin.savior}"))
            if not manual and snapshot.selection != "ready":
                blocks.append(("note", "게임에서 이 구원자를 선택한 뒤 아르카나 다섯 칸이 함께 보이는 여정 준비 화면을 열어 주세요."))
            else:
                ids = snapshot.deck_ids if len(snapshot.deck_ids) == 5 else (None,) * 5
                labels = snapshot.deck if len(snapshot.deck) == 5 else ("",) * 5
                known = None not in ids
                if not manual:
                    blocks.append(("section", "현재 아르카나 · 5개 슬롯"))
                    for slot, (card, label) in enumerate(zip(ids, labels), 1):
                        if card == EMPTY_SLOT:
                            label = "빈 슬롯"
                        elif card is None or not label:
                            label = "미확인"
                            known = False
                        blocks.append(("result", f"{slot:02d}   {label}"))
                    if not known:
                        blocks.append(("note", "미확인 슬롯은 직접 입력할 수 있어요."))
                hero_ok = manual or self.hero_pin.screen == MANUAL or snapshot.unit_id == self.hero_pin.unit_id
                if not hero_ok:
                    blocks.append(("note", "편성 화면에서 구원자의 이름과 판본을 확인해 주세요."))
                if known and hero_ok:
                    blocks.append(("section", "아르카나 · 획득 가능 잠재스킬"))
                    try:
                        self._prepare_preview(self.hero_pin.unit_id, ids)
                    except (OSError, KeyError, ValueError, BadZipFile):
                        blocks.append(("note", "잠재스킬 자료를 열지 못했어요. 설정으로 돌아가 다시 시작해 주세요."))
                    else:
                        blocks.extend(self._skill_blocks(self.deck_skills))
                        self.confirm_ready = True
                        busy = "아르카나 확인 가능"
        self._sync_confirmation()
        self.result_until = 0.0 if manual else self.latest_at + SETUP_TTL
        self._write_report(f"{STAGE_TITLES[stage]}  ·  {busy}", tuple(blocks), stage)

    def _prepare_preview(self, unit_id: int | None, deck: tuple[int | None, ...]) -> None:
        key = (unit_id, deck)
        if self.preview_key == key:
            return
        if unit_id is None and not deck:
            self.hero_skills = self.deck_skills = ()
            self.overlaps = {}
        else:
            if self.catalog is None:
                self.catalog = load_catalog()
            hero, arcana, overlaps = selected_skills(self.catalog, unit_id, deck)
            self._load_icons(hero, arcana)
            self.hero_skills, self.deck_skills, self.overlaps = hero, arcana, overlaps
        self.preview_key = key

    def _load_icons(self, *groups) -> None:
        missing = {pid for group in groups for pid, _ in group if pid not in self.icons}
        if not missing:
            return
        size = round(self.root.winfo_fpixels("0.32i"))
        with ZipFile(Path(__file__).with_name("journey-skill-icons.zip")) as atlas:
            for pid in missing:
                with atlas.open(f"{pid}.png") as file, Image.open(file) as image:
                    self.icons[pid] = ImageTk.PhotoImage(
                        image.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS), master=self.root)

    def _skill_blocks(self, skills):
        rows = []
        for pid, name in skills:
            sources = self.overlaps.get(pid, ())
            if sources:
                labels = "·".join("구원자" if slot == 0 else f"{slot}번" for slot in sources)
                name += f"\t중복 {len(sources)}  |  {labels}"
            rows.append((f"skill:{pid}", name))
        return rows or [("note", "확인된 잠재스킬 없음")]

    def _paint_snapshot(self) -> None:
        archive = self.image is not None
        snapshot = self.latest
        blocks: list[tuple[str, str]] = []
        status = STAGE_TITLES["support"]
        if archive:
            if snapshot is None:
                return
        elif self.pick is not None and self.latest_at <= self.pick.observed_at:
            # The frame on which a click was seen is no longer a current menu.
            snapshot = None
        if archive:
            self.skill_shelf.grid_remove()
        if archive and snapshot.selection:
            name, _, edition = snapshot.savior.partition("  /  ")
            blocks.append(("hero", name or "구원자 미확인"))
            if edition:
                blocks.append(("edition", edition))
            if snapshot.deck:
                blocks.append(("section", "아르카나 편성"))
                blocks.extend(("result", f"{i:02d}   {card}") for i, card in enumerate(snapshot.deck, 1))
            try:
                self._prepare_preview(snapshot.unit_id, snapshot.deck_ids)
            except (OSError, KeyError, ValueError, BadZipFile):
                blocks.append(("note", "잠재스킬 자료를 열지 못했어요."))
            else:
                for heading, skills in (("공명 잠재스킬", self.hero_skills),
                                        ("아르카나 · 획득 가능 잠재스킬", self.deck_skills)):
                    if skills:
                        blocks.append(("section", heading))
                        blocks.extend(self._skill_blocks(skills))
            self._write_report(snapshot.status, tuple(blocks), (snapshot.selection, name, self.pin_revision))
            return
        if snapshot is not None and snapshot.awards:
            blocks.append(("section", "화면에서 확인한 결과"))
            blocks.extend(("result", f"{row.name}  ·  {row.kind}  {row.detail}".strip()) for row in snapshot.awards)
        if self.pick is not None:
            label = self.pick.label + (f" · {self.pick.uncertainty}" if self.pick.uncertainty else "")
            blocks.extend((("section", "직전 클릭 · 예상 효과"), ("choice", label)))
            blocks.extend(_reward_blocks(self.pick.prediction))
            if self.pick.alternatives:
                blocks.append(("note", "고르지 않은 갈래의 잠재 후보: " + " / ".join(self.pick.alternatives)))
        if snapshot is None:
            self._write_report(status, tuple(blocks), "observed" if blocks else None)
            return
        if snapshot.progress.potentials_visible:
            if snapshot.progress.potentials:
                learned = sum(row.level != 0 for row in snapshot.progress.potentials)
                rates = sum(bool(row.discount) for row in snapshot.progress.potentials)
                blocks.append(("note", f"현재 화면: 습득 {learned}개, 할인 {rates}개"))
            if archive:
                blocks.extend(self._potential_blocks(snapshot.progress))
            else:
                blocks.append(("section", "잠재력 관리"))
                blocks.append(("note", "오른쪽에 이번 여정에서 확인한 잠재스킬을 모아요. "
                               "게임의 잠재력 목록을 내리면 다른 스킬도 읽을 수 있어요."))
            self._write_report("잠재력 관리" if archive else status, tuple(blocks), (snapshot.screen,))
            return
        rows, arcana = snapshot.rows, snapshot.arcana
        unmatched_event = not archive and snapshot.screen == "여정 이벤트" and snapshot.status == "확인 필요"
        if not archive:
            if unmatched_event and all(row.reward == "보상 미확인" for row in rows):
                # An uncorroborated OCR spelling isn't useful live evidence.
                # Never redraw the same unidentified buttons with varying text.
                rows = ()
            if snapshot.screen == "훈련":
                rows = tuple(row for row in rows if row.reward not in ("", "미확인"))
            if unmatched_event or (not rows and snapshot.screen != "아르카나 상세"):
                arcana = ()
            finished = snapshot.progress.fresh_date and snapshot.progress.date == "여정 종료"
            if not (rows or arcana or finished):
                self._write_report(status, tuple(blocks), "observed" if blocks else None)
                return
        advised = snapshot.status == "추천"
        enumerated = snapshot.screen not in ("아르카나 상세", "훈련")
        detail = snapshot.detail if archive or (rows or arcana) and not (
            unmatched_event or snapshot.status == "판독 중") else ""
        if rows and snapshot.screen == "여정 이벤트":
            # Conditions and alternatives belong beside the particular choice,
            # not in a general explanation of the comparison algorithm.
            detail = ""
        if rows:
            heading = "선택지별 결과" if enumerated else "화면에 표시된 효과"
            if snapshot.screen == "보상 선택":
                heading = "보상 선택"
            elif not unmatched_event and (title := event_title(snapshot)):
                heading = title
                detail = detail.removeprefix(title + " · ")
            blocks.append(("section", heading))
        for index, row in enumerate(rows, 1):
            role_pick = row.label in snapshot.recommended_cards
            recommended = role_pick or (advised and row.label == snapshot.headline)
            prefix = f"{index:02d}   " if enumerated else ""
            suffix = "  [직업 추천]" if role_pick else "  [추천]" if recommended else ""
            caveat = f" · {row.uncertainty}" if row.uncertainty and row.reward != "보상 미확인" else ""
            blocks.append(("recommended" if recommended else "choice", prefix + row.label + caveat + suffix))
            if row.reward:
                blocks.extend(_reward_blocks(row.reward))
            elif row.click_skills:
                blocks.append(("result", "잠재스킬: " + ", ".join(row.click_skills)))
            if row.detail:
                blocks.append(("condition", row.detail))
        if archive and not rows:
            blocks.append(("choice", snapshot.headline))
        if detail:
            blocks.append(("note", detail))
        if arcana:
            blocks.append(("section", "아르카나"))
            for card in arcana:
                name, _, meta = card.partition("  ·  ")
                blocks.append(("arcana", name))
                if meta:
                    blocks.append(("note", meta))
        if archive and snapshot.savior:
            blocks.append(("note", f"선택한 구원자  {snapshot.savior}"))
        if archive:
            status = " · ".join(part for part in (snapshot.screen, snapshot.status) if part)
        key = (snapshot.screen, event_title(snapshot), snapshot.progress.date, arcana, rows)
        self._write_report(status or "화면 판독 결과", tuple(blocks), key)

    def _write_report(self, status: str, blocks: tuple[tuple[str, str], ...], key: object = None) -> None:
        if self.journal_open:
            if self.journal_view_revision == self.journal.revision:
                return
            self.journal_view_revision = self.journal.revision
            status, key = "이번 여정 · 임시 기록", "journal"
            blocks = (("note", self.journal.text() or "아직 관측한 선택이나 잠재 변화가 없어요."),)
        if self.image is None and self.stage != "settings":
            status = f"{status}  ·  난이도 {self.settings.difficulty.get()}"
        if self.status.get() != status:
            self.status.set(status)
        same_page = key is not None and key == self.report_key
        key_changed = key != self.report_key
        self.report_key = key
        if blocks == self.report_blocks:
            if key_changed:
                self.report.yview_moveto(0.0)
            return
        position = self.report.yview()[0] if same_page else 0.0
        self.report_blocks = blocks
        self.report.configure(state="normal")
        self.report.delete("1.0", "end")
        for index, (tag, text) in enumerate(blocks):
            if tag.startswith("skill:"):
                self.report.image_create("end", image=self.icons[int(tag[6:])], align="center", padx=3, pady=2)
                name, _, overlap = text.partition("\t")
                self.report.insert("end", "  " + name, "skill")
                if overlap:
                    self.report.insert("end", "   ", "skill")
                    self.report.insert("end", " " + overlap + " ", "overlap")
                tag, text = "skill", ""
            self.report.insert("end", text + ("\n" if index + 1 < len(blocks) else ""), tag)
        self.report.configure(state="disabled")
        if self.image is None:
            # The live window keeps its size; only the reading position follows the page.
            self.report.yview_moveto(position)
            return
        # An archive view has no controls: fit the short report, scroll a long one.
        pixels = self.report.tk.call(self.report._w, "count", "-update", "-ypixels", "1.0", "end")
        line = font.nametofont("TkDefaultFont", root=self.root).metrics("linespace")
        self.report.configure(height=max(3, min(25, (int(pixels) + line - 1) // line)))
        self.report.yview_moveto(position)

    def _close(self) -> None:
        if self.image is None:
            self.speed_keys.stop()
        self._stop_dock_timer()
        if self.discovery_timer is not None:
            self.root.after_cancel(self.discovery_timer)
        if self.timer is not None:
            self.root.after_cancel(self.timer)
            self.timer = None
        if self.pipe is not None:
            self.pipe.close()
        process = self.process
        self.root.destroy()
        if process is not None:
            if process.is_alive():
                process.terminate()
            process.join()
            process.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="스타세이비어 여정 선택지 효과와 임시 기록")
    parser.add_argument("--image", type=Path, help="현재 화면 대신 보관 이미지를 분석합니다.")
    args = parser.parse_args()
    root = tk.Tk()
    JourneyPanel(root, args.image)
    root.mainloop()


if __name__ == "__main__":
    mp.freeze_support()
    main()
