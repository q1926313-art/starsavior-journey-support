"""Star Savior's Journey control palette and scalable Tk button faces."""
import tkinter as tk
from tkinter import font, ttk

from PIL import Image, ImageDraw, ImageTk

from journey_typeface import tk_family

BACKGROUND = '#14171C'
PAPER = '#1B2028'
INK = '#F6F7F9'
MUTED = '#C3CAD3'
ACCENT = '#99CEFF'
GOLD = '#F4D598'
OUTLINE = '#4D5765'


def note_box(parent, lines, **options):
    """A caption in a box of fixed height: its text changes without moving its neighbours."""
    try:
        line = font.nametofont('JourneyCaption', root=parent).metrics('linespace')
    except tk.TclError:  # The theme isn't installed, as in an isolated widget.
        line = font.nametofont('TkDefaultFont', root=parent).metrics('linespace')
    box = tk.Frame(parent, background=BACKGROUND, height=lines * line + 2)
    box.pack_propagate(False)
    label = ttk.Label(box, style='Meta.Panel.TLabel', justify='left', **{'anchor': 'nw', **options})
    label.pack(fill='both', expand=True)
    label.bind('<Configure>', lambda e: label.configure(wraplength=max(1, e.width)))
    return box, label


def install_theme(root, scale):
    family = tk_family(root)
    for name in ('TkDefaultFont', 'TkTextFont'):
        font.nametofont(name, root=root).configure(family=family, size=11)
    fonts = [font.Font(root=root, name=name, family=family, size=size, weight=weight)
             for name, size, weight in (('JourneyTitle', 16, 'bold'), ('JourneySection', 13, 'bold'),
                                        ('JourneyStrong', 11, 'bold'), ('JourneyCaption', 10, 'normal'),
                                        ('JourneyCaptionBold', 10, 'bold'))]
    style = ttk.Style(root)
    style.theme_use('clam')
    style.configure('Panel.TFrame', background=BACKGROUND)
    style.configure('Panel.TLabel', background=BACKGROUND, foreground=INK, font='TkDefaultFont')
    style.configure('Meta.Panel.TLabel', foreground=MUTED, font='JourneyCaption')
    style.configure('Status.Panel.TLabel', foreground=ACCENT, font='JourneyStrong')
    style.configure('Title.Panel.TLabel', foreground=INK, font='JourneyTitle')
    style.configure('Vertical.TScrollbar', background=OUTLINE, troughcolor=BACKGROUND, arrowcolor=MUTED,
                    bordercolor=BACKGROUND, lightcolor=OUTLINE, darkcolor=PAPER, arrowsize=round(10 * scale))
    style.configure('Section.Panel.TLabel', foreground=INK, font='JourneySection')

    # The game's start button rounds only its upper left and lower right corners.
    # Slice a small face at its insets: corners keep their shape at any label width.
    radius = max(6, round(8 * scale))
    inset = radius + 1
    size = 2 * inset + 1
    aa = 3
    photos = []

    def tile(fill, outline, selected=False):
        edge = aa * size
        image = Image.new('RGB', (edge, edge), BACKGROUND)
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((0, 0, edge - 1, edge - 1), radius=aa * radius,
                               fill=fill, outline=outline, width=aa, corners=(True, False, True, False))
        if selected:
            # The short white tab is a second selected-state cue, independent of color.
            draw.line((aa * 3, edge - aa * 3, aa * inset, edge - aa * 3), fill=INK, width=aa * 2)
        photo = ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.LANCZOS), master=root)
        photos.append(photo)
        return photo

    primary = tile('#2172BE', '#3283CA')
    blue_hover = tile('#1D65AB', '#83B8EC')
    blue_down = tile('#194F87', '#77ADDF')
    white = tile('#F3F4F5', '#F3F4F5')
    white_hover = tile('#E0ECF8', '#C7DDF3')
    white_down = tile('#B9CFE3', '#93B6D6')
    quiet = tile('#252B33', '#56606D')
    quiet_hover = tile('#343E4A', '#7C8998')
    quiet_down = tile('#1B2028', '#99CEFF')
    selected = tile('#2172BE', '#99CEFF', True)
    selected_hot = tile('#1D65AB', '#C5E3FF', True)
    disabled = tile('#30343A', '#454950')
    for name, normal, hover, down, fg, toggle in (
            ('Confirm.TButton', primary, blue_hover, blue_down, INK, False),
            ('Back.TButton', white, white_hover, white_down, '#15191F', False),
            ('Settings.TButton', quiet, quiet_hover, quiet_down, INK, False),
            ('Speed.Back.TButton', quiet, quiet_hover, quiet_down, INK, True),
            ('Position.TRadiobutton', quiet, quiet_hover, quiet_down, INK, True)):
        element = 'Journey.' + name
        states = [('disabled', disabled), ('pressed', down)]
        if toggle:
            states.extend((('selected', 'active', selected_hot), ('selected', selected)))
        style.element_create(element, 'image', normal, *states, ('active', hover), border=inset,
                             padding=0, sticky='nsew')
        # Keep native button/radio behavior and the keyboard focus element, not a canvas hit target.
        kind = 'Radiobutton' if name.endswith('TRadiobutton') else 'Button'
        label = (kind + '.label', {'sticky': 'nsew'})
        padding = ('Button.padding', {'sticky': 'nsew', 'children': [label]})
        focus = ('Button.focus', {'sticky': 'nsew', 'children': [padding]})
        style.layout(name, [(element, {'sticky': 'nsew', 'children': [focus]})])
        pad = (7, 5) if kind == 'Radiobutton' else (11, 7 if name == 'Confirm.TButton' else 5)
        style.configure(name, font='JourneyStrong', anchor='center', padding=tuple(round(n * scale) for n in pad),
                        foreground=fg, focuscolor=fg, focusthickness=max(1, round(scale)))
        style.map(name, foreground=[('disabled', '#ABB2BA')])
    # Tk elements refer to Tcl names; retain their Python owners until the window closes.
    return fonts, photos
