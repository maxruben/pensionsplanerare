"""Gemensamma GUI-hjälpare: dialogplacering och skärmar, tooltip,
färgprickar och scrollbars.
"""

import os
import re
import sys
import tkinter as tk
from tkinter import messagebox



def _make_dot_image(color, size=14):
    """Skapa en liten färgad cirkel som tkinter-bild."""
    from PIL import Image, ImageDraw, ImageTk
    img = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((1, 1, size - 2, size - 2), fill=color)
    return ImageTk.PhotoImage(img)


def _monitor_bounds_at(px: int, py: int):
    """Returnerar (left, top, right, bottom) för monitorn som innehåller (px, py).

    Faller tillbaka till primära skärmen om Windows-API:et inte är tillgängligt
    eller om punkten inte matchar någon monitor.
    """
    if sys.platform == 'win32':
        for rect in _get_windows_monitors().values():
            l, t, r, b = rect
            if l <= px < r and t <= py < b:
                return rect
    return None


def center_dialog_on_parent(dialog, parent):
    """Centrera en modal dialog över parent-fönstret och kläm mot rätt monitor.

    Robust mot multi-monitor: hittar monitorn som parent-fönstret ligger på
    och klämmer dialogen mot den, så dialogen aldrig hamnar off-screen och
    dyker alltid upp på samma skärm som huvudfönstret.
    """
    parent.update_idletasks()
    dialog.update_idletasks()
    dw = max(dialog.winfo_reqwidth(), dialog.winfo_width())
    dh = max(dialog.winfo_reqheight(), dialog.winfo_height())
    px = parent.winfo_rootx()
    py = parent.winfo_rooty()
    pw = parent.winfo_width()
    ph = parent.winfo_height()

    # Rå centrering på parent
    x = px + (pw - dw) // 2
    y = py + (ph - dh) // 2

    # Hitta monitorn parent ligger på (mitten av parent för att undvika kanter)
    center_x = px + pw // 2
    center_y = py + ph // 2
    bounds = _monitor_bounds_at(center_x, center_y)
    if bounds is None:
        # Fallback: primära skärmen
        left, top = 0, 0
        right = dialog.winfo_screenwidth()
        bottom = dialog.winfo_screenheight()
    else:
        left, top, right, bottom = bounds

    x = max(left, min(x, right - dw))
    y = max(top, min(y, bottom - dh))
    dialog.geometry(f'+{x}+{y}')


class _Tooltip:
    """Enkel hover-tooltip för en tk-widget. text_func() anropas vid hover."""

    def __init__(self, widget, text_func):
        self.widget = widget
        self.text_func = text_func
        self.tipwindow = None
        widget.bind('<Enter>', self._show, add='+')
        widget.bind('<Leave>', self._hide, add='+')
        widget.bind('<FocusOut>', self._hide, add='+')

    def _show(self, event=None):
        text = self.text_func()
        if not text or self.tipwindow:
            return
        x = self.widget.winfo_rootx() + self.widget.winfo_width() + 6
        y = self.widget.winfo_rooty()
        tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        tk.Label(
            tw, text=text,
            background='#ffffe0', relief='solid', borderwidth=1,
            font=('TkDefaultFont', 9), padx=6, pady=3,
        ).pack()
        self.tipwindow = tw

    def _hide(self, event=None):
        if self.tipwindow:
            self.tipwindow.destroy()
            self.tipwindow = None


def _make_insurance_strip_image(color_states, dot_size=10, gap=2):
    """Skapa en horisontell PhotoImage med en cirkel/halvcirkel per försäkring.

    color_states: lista av (color, full) där full=True ger hel cirkel, False halv.
    Returnerar None om listan är tom.
    """
    if not color_states:
        return None
    from PIL import Image, ImageDraw, ImageTk
    n = len(color_states)
    width = n * dot_size + (n - 1) * gap
    height = dot_size
    img = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    for i, (color, full) in enumerate(color_states):
        x = i * (dot_size + gap)
        bbox = (x + 1, 1, x + dot_size - 1, dot_size - 1)
        if full:
            draw.ellipse(bbox, fill=color)
        else:
            # Vänster halvcirkel (90°-270° i PIL:s koordinatsystem)
            draw.pieslice(bbox, start=90, end=270, fill=color)
    return ImageTk.PhotoImage(img)


def _auto_hide_scrollbar(scrollbar):
    """Returnera en xscrollcommand-callback som gömmer scrollbaren när allt får plats."""
    def cb(first, last):
        if float(first) <= 0.0 and float(last) >= 1.0:
            scrollbar.grid_remove()
        else:
            scrollbar.grid()
        scrollbar.set(first, last)
    return cb


def _open_with_default_app(path: str):
    """Öppna en fil med systemets standardprogram. Misslyckas tyst om det inte går."""
    try:
        if sys.platform == 'win32':
            os.startfile(path)  # noqa: PLW1514 (Windows-only)
        elif sys.platform == 'darwin':
            import subprocess
            subprocess.run(['open', path], check=False)
        else:
            import subprocess
            subprocess.run(['xdg-open', path], check=False)
    except Exception as e:
        messagebox.showwarning(
            "Kunde inte öppna fil",
            f"Filen sparades men kunde inte öppnas:\n{path}\n\n{e}",
        )


def _get_windows_monitors():
    """Return dict {display_num: (left, top, right, bottom)} from Windows, or {} on other OS."""
    if sys.platform != 'win32':
        return {}

    import ctypes
    from ctypes import wintypes

    class MONITORINFOEX(ctypes.Structure):
        _fields_ = [
            ('cbSize', wintypes.DWORD),
            ('rcMonitor', wintypes.RECT),
            ('rcWork', wintypes.RECT),
            ('dwFlags', wintypes.DWORD),
            ('szDevice', wintypes.WCHAR * 32),
        ]

    user32 = ctypes.windll.user32
    monitors = {}

    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        ctypes.c_int,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        ctypes.c_double,
    )

    def callback(hmonitor, hdc, lprect, lparam):
        info = MONITORINFOEX()
        info.cbSize = ctypes.sizeof(MONITORINFOEX)
        if user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            m = re.search(r'DISPLAY(\d+)', info.szDevice)
            if m:
                rect = info.rcMonitor
                monitors[int(m.group(1))] = (rect.left, rect.top, rect.right, rect.bottom)
        return 1

    user32.EnumDisplayMonitors(0, 0, MONITORENUMPROC(callback), 0)
    return monitors


def _geometry_on_some_monitor(geom: str) -> bool:
    """True om fönstrets titelrad (enligt 'WxH+X+Y', där X/Y får vara
    negativa) hamnar på någon ansluten skärm. Kan skärmarna inte räknas
    upp (annat OS) antas positionen vara giltig."""
    import re
    m = re.match(r'^(\d+)x(\d+)\+(-?\d+)\+(-?\d+)$', geom.strip())
    if not m:
        return False
    w, _h, x, y = (int(v) for v in m.groups())
    monitors = _get_windows_monitors()
    if not monitors:
        return True
    # Minst 100 px av titelraden ska synas på en skärm
    for left, top, right, bottom in monitors.values():
        if x + w - 100 >= left and x + 100 <= right and top - 10 <= y <= bottom - 40:
            return True
    return False


def _print_monitor_list():
    """Lista alla skärmar med deras nummer, position och storlek."""
    monitors = _get_windows_monitors()
    if not monitors:
        print("Kunde inte räkna upp skärmar (eller annat OS än Windows).")
        return
    print(f"Hittade {len(monitors)} skärmar:")
    # Sortera även efter position (vänster-till-höger, topp-till-botten)
    by_pos = sorted(
        monitors.items(),
        key=lambda kv: (kv[1][1], kv[1][0]),  # (top, left)
    )
    pos_idx = {disp_num: i + 1 for i, (disp_num, _) in enumerate(by_pos)}
    for disp_num in sorted(monitors):
        left, top, right, bottom = monitors[disp_num]
        w, h = right - left, bottom - top
        pos = pos_idx[disp_num]
        print(
            f"  --display {disp_num}  =  Windows DISPLAY{disp_num}  |  "
            f"position ({left},{top}), storlek {w}x{h}  |  "
            f"position-sorterad #{pos}"
        )
    print()
    print("Använd --display <nummer> för att starta på den skärmen.")


def _move_to_display(root, display_num):
    monitors = _get_windows_monitors()
    if not monitors:
        print("Kunde inte räkna upp skärmar (eller annat OS än Windows).", file=sys.stderr)
        return
    rect = monitors.get(display_num)
    if rect is None:
        print(
            f"Skärm {display_num} hittades inte. Tillgängliga: {sorted(monitors)}",
            file=sys.stderr,
        )
        print("Kör med --list-displays för att se alla skärmar.", file=sys.stderr)
        return
    left, top, right, bottom = rect
    w, h = right - left, bottom - top
    print(
        f"Flyttar till skärm {display_num}: position ({left},{top}), "
        f"storlek {w}x{h}",
        file=sys.stderr,
    )
    root.geometry(f'+{left + 50}+{top + 50}')
