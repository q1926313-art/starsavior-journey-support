"""Local Korean faces for the Tk panel and the Pillow HUD; no bundled game fonts."""
from __future__ import annotations

from functools import lru_cache
from os import environ
from pathlib import Path
from typing import TYPE_CHECKING

from PIL import ImageFont

if TYPE_CHECKING:
    from tkinter import Misc

# The Korean catalog names CONTENT_FONT_M/EXB, not their foundry. Noto Sans
# is named for other locales and its KR face matches the compact sans controls.
# Tk family names (including localized names), regular/variable file, static bold.
_FACES = (
    (('Noto Sans KR',), 'NotoSansKR-VF.ttf', None),
    (('Malgun Gothic', '맑은 고딕'), 'malgun.ttf', 'malgunbd.ttf'),
    (('Noto Serif KR',), 'NotoSerifKR-VF.ttf', None),
)


def tk_family(root: Misc) -> str:
    """Resolve a real family on the caller's Tk display; never create a root."""
    tk = root.tk
    installed = tk.splitlist(tk.call('font', 'families', '-displayof', root))
    families = {family.casefold(): family for family in installed}
    for names, _, _ in _FACES:
        for name in names:
            if family := families.get(name.casefold()):
                return family
    return str(tk.call('font', 'actual', 'TkDefaultFont', '-displayof', root, '-family', '--', '한'))


@lru_cache(maxsize=24)
def pil_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    """Cache real Korean faces by size and weight. Never draw a Latin-only fallback."""
    directory = Path(environ.get('WINDIR', r'C:\Windows')) / 'Fonts'
    for _, regular, heavy in _FACES:
        path = directory / (heavy if bold and heavy else regular)
        if not path.is_file():
            continue
        try:
            font = ImageFont.truetype(str(path), size, layout_engine=ImageFont.Layout.BASIC)
            if heavy is None:
                # The installed Noto Sans KR variable face defaults to Thin (100).
                font.set_variation_by_axes([800 if bold else 500])
        except OSError:
            continue
        return font
    raise OSError(f'No supported Korean HUD font in {directory}')
