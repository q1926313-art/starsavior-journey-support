"""Scroll the current menu's uncertain outcomes and the journey's skill record."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from journey_display_settings import add_scrollbar
from journey_theme import ACCENT, BACKGROUND, GOLD, INK, MUTED, OUTLINE, PAPER
from journey_journal import SkillRow


class SkillShelf(ttk.Frame):
    def __init__(self, parent: tk.Misc, *, skills: bool = True) -> None:
        scale = max(1.0, parent.winfo_fpixels("1i") / 96)
        inset = round(7 * scale)
        super().__init__(parent, name="skill_shelf", style="Panel.TFrame",
                         width=round(144 * scale), height=1)
        self.pack_propagate(False)
        self._show_skills = skills
        self.title = ttk.Label(self, name="title", style="Status.Panel.TLabel")
        self.title.pack(anchor="w", padx=(inset + 1, 0), pady=(0, round(3 * scale)))
        self.text = text = tk.Text(
            self, name="rows", wrap="word", width=1, height=1, font="TkTextFont",
            padx=inset, pady=round(3 * scale), background=PAPER, foreground=INK,
            inactiveselectbackground=OUTLINE, selectbackground=ACCENT, selectforeground=BACKGROUND,
            highlightbackground=PAPER, highlightcolor=ACCENT, highlightthickness=1,
            relief="flat", borderwidth=0, exportselection=False, takefocus=True, state="disabled",
        )
        text.pack(side="left", fill="both", expand=True)
        self.scrollbar = add_scrollbar(text)
        text.tag_configure("heading", foreground=GOLD, font="JourneyStrong", spacing1=inset)
        text.tag_configure("skill_name", foreground=INK, font="JourneyStrong", spacing1=inset, spacing3=2)
        text.tag_configure("discount", foreground=GOLD, font="JourneyCaptionBold")
        fact_inset = round(5 * scale)
        text.tag_configure("skill_detail", foreground=MUTED, lmargin1=fact_inset, lmargin2=fact_inset, spacing2=2)
        text.tag_configure("branch", foreground=ACCENT, font="JourneyCaptionBold", spacing1=fact_inset)
        text.tag_configure("expense", foreground=GOLD, spacing1=fact_inset)
        text.tag_configure("gain", foreground=INK, lmargin1=fact_inset, lmargin2=fact_inset, spacing2=2)
        text.tag_configure("empty", foreground=MUTED)
        text.bind("<Tab>", lambda _: self._tab(True))
        text.bind("<Shift-Tab>", lambda _: self._tab(False))
        self._rows: tuple[SkillRow, ...] = ()
        self._outcomes: tuple[tuple[str, str], ...] = ()
        self._render(reset=True)

    def show_rows(self, rows: tuple[SkillRow, ...]) -> None:
        if rows == self._rows:
            return
        reset = not self._outcomes and not self._rows
        self._rows = rows
        self._render(reset=reset)

    def show_outcomes(self, rows: tuple[tuple[str, str], ...]) -> None:
        if rows != self._outcomes:
            self._outcomes = rows
            self._render(reset=True)

    def _render(self, *, reset: bool) -> None:
        text = self.text
        position = 0.0 if reset else text.yview()[0]
        self.title.configure(text="미확정 결과" if self._outcomes else "잠재스킬 기록")
        text.configure(state="normal")
        text.delete("1.0", "end")
        for name, detail in self._outcomes:
            text.insert("end", name + "\n", "skill_name")
            for line in detail.splitlines():
                if line in ("성공", "실패", "가능한 보상:"):
                    tag = "branch"
                elif line.endswith((" 소모", " 필요")):
                    tag = "expense"
                else:
                    tag = "gain"
                text.insert("end", line + "\n", tag)
        if self._show_skills:
            if self._outcomes:
                text.insert("end", "\n잠재스킬 기록\n", "heading")
            for i, row in enumerate(self._rows):
                if i:
                    text.insert("end", "\n")
                text.insert("end", row.name, "skill_name")
                if row.discount:
                    text.insert("end", "\u00a0\u00a0" + row.discount, "discount")
                if row.detail:
                    text.insert("end", "\n", (), row.detail.replace(" · ", "\n"), "skill_detail")
            if not self._rows:
                text.insert("end", "아직 기록이 없어요.", "empty")
        text.configure(state="disabled")
        text.yview_moveto(position)

    def _tab(self, forward: bool) -> str:
        neighbor = self.text.tk_focusNext() if forward else self.text.tk_focusPrev()
        neighbor.focus_set()
        return "break"
