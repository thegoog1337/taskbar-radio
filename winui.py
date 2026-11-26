"""Win32-Bausteine fuer einen Button, der in der Taskleiste sitzt.

Enthaelt:

* ``set_dpi_aware()``     - damit Pixelkoordinaten zur Taskleiste passen
* ``paint_layered()``     - ein PIL-Bild per UpdateLayeredWindow ins Fenster
                            blitten (echte Transparenz, kein Hintergrundraten)
* ``taskbar_geometry()``  - Position/Groesse des Buttons neben dem Infobereich
* ``WheelHook``           - globaler Mausrad-Hook, damit das Rad auch ohne
                            Fokus wirkt, solange der Zeiger ueber dem Button ist
* ``track_mouse_leave()`` - loest WM_MOUSELEAVE aus (fuer den Hover-Zustand)

Windows bietet keine offizielle Moeglichkeit, eigene Schaltflaechen in die
Taskleiste zu haengen. Der uebliche Weg - auch von Tools wie TrafficMonitor
genutzt - ist ein eigenes Fenster, das per ``SetParent`` zum Kind von
``Shell_TrayWnd`` gemacht wird. Dadurch scrollt es mit der Taskleiste mit,
verschwindet bei Auto-Hide und liegt nie ueber anderen Fenstern.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

import win32con
import win32gui
from PIL import Image, ImageChops

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
BI_RGB = 0
DIB_RGB_COLORS = 0

WH_MOUSE_LL = 14
WM_MOUSEWHEEL = 0x020A
TME_LEAVE = 0x00000002

# Abstand zum Infobereich und zum oberen/unteren Taskleistenrand.
_GAP = 6
GAP = _GAP      # Abstand zwischen Chips - fuer Nachbarfenster des Buttons
_PADDING = 6
_MIN_SIZE, _MAX_SIZE = 22, 48


# --------------------------------------------------------------------------- #
# Strukturen
# --------------------------------------------------------------------------- #

class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_byte),
        ("BlendFlags", ctypes.c_byte),
        ("SourceConstantAlpha", ctypes.c_byte),
        ("AlphaFormat", ctypes.c_byte),
    ]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("hwndTrack", wintypes.HWND),
        ("dwHoverTime", wintypes.DWORD),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
)

# Ohne explizite Prototypen kuerzt ctypes Handles auf 64 Bit auf 32 Bit.
user32.GetDC.restype = wintypes.HDC
user32.GetDC.argtypes = [wintypes.HWND]
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.UpdateLayeredWindow.restype = wintypes.BOOL
user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
    ctypes.POINTER(SIZE), wintypes.HDC, ctypes.POINTER(wintypes.POINT),
    wintypes.DWORD, ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD,
]
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.SetWindowsHookExW.argtypes = [
    ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD
]
user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.CallNextHookEx.argtypes = [
    wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
]
user32.PostMessageW.argtypes = [
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
]
user32.TrackMouseEvent.argtypes = [ctypes.POINTER(TRACKMOUSEEVENT)]
# pywin32 exportiert SetTimer/KillTimer nicht.
user32.SetTimer.restype = ctypes.c_size_t
user32.SetTimer.argtypes = [
    wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p
]
user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]

gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]


# --------------------------------------------------------------------------- #
# DPI
# --------------------------------------------------------------------------- #

def set_dpi_aware() -> None:
    """Ohne DPI-Awareness skaliert Windows unsere Koordinaten - der Button
    landet dann neben der Taskleiste statt darin."""
    try:  # Windows 10 1703+
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except (AttributeError, OSError):
        pass
    try:  # Windows 8.1+
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except (AttributeError, OSError):
        pass


# --------------------------------------------------------------------------- #
# Zeichnen
# --------------------------------------------------------------------------- #

def _premultiplied_bgra(image: Image.Image) -> bytes:
    """RGBA -> BGRA mit vormultipliziertem Alpha (das erwartet GDI)."""
    image = image.convert("RGBA")
    r, g, b, a = image.split()
    r = ImageChops.multiply(r, a)
    g = ImageChops.multiply(g, a)
    b = ImageChops.multiply(b, a)
    return Image.merge("RGBA", (b, g, r, a)).tobytes()


def paint_layered(hwnd: int, image: Image.Image) -> bool:
    """Zeichnet ``image`` pixelgenau mit Alpha in ein WS_EX_LAYERED-Fenster."""
    width, height = image.size
    pixels = _premultiplied_bgra(image)

    screen_dc = user32.GetDC(None)
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)

    info = BITMAPINFO()
    header = info.bmiHeader
    header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    header.biWidth = width
    header.biHeight = -height          # negativ = top-down, wie PIL liefert
    header.biPlanes = 1
    header.biBitCount = 32
    header.biCompression = BI_RGB

    bits = ctypes.c_void_p()
    bitmap = gdi32.CreateDIBSection(
        mem_dc, ctypes.byref(info), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
    )
    previous = gdi32.SelectObject(mem_dc, bitmap)
    ctypes.memmove(bits, pixels, len(pixels))

    size = SIZE(width, height)
    source = wintypes.POINT(0, 0)
    blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
    ok = user32.UpdateLayeredWindow(
        hwnd, screen_dc, None, ctypes.byref(size),
        mem_dc, ctypes.byref(source), 0, ctypes.byref(blend), ULW_ALPHA,
    )

    gdi32.SelectObject(mem_dc, previous)
    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(mem_dc)
    user32.ReleaseDC(None, screen_dc)
    return bool(ok)


# --------------------------------------------------------------------------- #
# Taskleiste
# --------------------------------------------------------------------------- #

_TASKBAR_CLASSES = ("Shell_TrayWnd", "Shell_SecondaryTrayWnd")

# Rechtestes Element, links daneben kommt der Button. Die Haupt-Taskleiste hat
# den Infobereich, die Taskleisten weiterer Monitore nur eine Uhr.
_ANCHOR_CLASSES = ("TrayNotifyWnd", "ClockButton")


def taskbar_windows() -> list[int]:
    """Alle sichtbaren Taskleisten - Hauptmonitor und Nebenmonitore."""
    bars: list[int] = []

    def collect(hwnd, _):
        try:
            if (win32gui.GetClassName(hwnd) in _TASKBAR_CLASSES
                    and win32gui.IsWindowVisible(hwnd)):
                bars.append(hwnd)
        except win32gui.error:
            pass
        return True

    win32gui.EnumWindows(collect, None)
    return bars


def _anchor_rect(taskbar: int) -> tuple[int, int, int, int] | None:
    for name in _ANCHOR_CLASSES:
        handle = win32gui.FindWindowEx(taskbar, 0, name, None)
        if handle:
            return win32gui.GetWindowRect(handle)
    return None


def taskbar_is_horizontal(taskbar: int) -> bool:
    try:
        left, top, right, bottom = win32gui.GetWindowRect(taskbar)
    except win32gui.error:
        return True
    return (right - left) >= (bottom - top)


def button_geometry(taskbar: int) -> tuple[int, int, int] | None:
    """``(x, y, size)`` in Client-Koordinaten der uebergebenen Taskleiste.

    Der Button sitzt direkt neben Infobereich bzw. Uhr - also rechts aussen,
    aber ausserhalb des Icon-Trays.
    """
    try:
        left, top, right, bottom = win32gui.GetWindowRect(taskbar)
    except win32gui.error:
        return None

    bar_width, bar_height = right - left, bottom - top
    if bar_width <= 0 or bar_height <= 0:
        return None

    horizontal = bar_width >= bar_height
    thickness = bar_height if horizontal else bar_width
    size = max(_MIN_SIZE, min(_MAX_SIZE, thickness - 2 * _PADDING))

    anchor = _anchor_rect(taskbar)
    if anchor is None:      # ohne Anker buendig an den rechten/unteren Rand
        anchor = (right, bottom, right, bottom)

    if horizontal:
        x = anchor[0] - size - _GAP
        y = top + (bar_height - size) // 2
    else:
        x = left + (bar_width - size) // 2
        y = anchor[1] - size - _GAP

    try:
        x, y = win32gui.ScreenToClient(taskbar, (x, y))
    except win32gui.error:
        return None
    return x, y, size


# --------------------------------------------------------------------------- #
# Maus
# --------------------------------------------------------------------------- #

def track_mouse_leave(hwnd: int) -> None:
    """Sorgt dafuer, dass genau einmal WM_MOUSELEAVE geschickt wird."""
    event = TRACKMOUSEEVENT(
        ctypes.sizeof(TRACKMOUSEEVENT), TME_LEAVE, wintypes.HWND(hwnd), 0
    )
    user32.TrackMouseEvent(ctypes.byref(event))


class WheelHook:
    """Globaler Low-Level-Hook fuers Mausrad.

    Windows schickt WM_MOUSEWHEEL an das *fokussierte* Fenster, nicht an das
    unter dem Zeiger ("Inaktive Fenster beim Daraufzeigen scrollen" ist nur
    eine optionale Systemeinstellung). Fuer verlaessliches Scrollen beim
    Hovern bleibt daher nur der Hook.

    ``callback(x, y, delta)`` muss sofort zurueckkehren - im Hook zu arbeiten
    blockiert die Mauseingabe systemweit. Gibt es ``True`` zurueck, wird das
    Ereignis geschluckt und erreicht die Taskleiste nicht mehr.
    """

    def __init__(self, callback) -> None:
        self._callback = callback
        # Referenz halten: sonst raeumt der GC den Trampolin-Code weg.
        self._proc = HOOKPROC(self._dispatch)
        self._hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._proc, None, 0)
        if not self._hook:
            raise OSError(
                f"Mausrad-Hook fehlgeschlagen (Fehler {ctypes.get_last_error()})"
            )

    def _dispatch(self, code: int, wparam: int, lparam: int) -> int:
        if code >= 0 and wparam == WM_MOUSEWHEEL:
            data = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            delta = ctypes.c_short(data.mouseData >> 16).value
            try:
                if self._callback(data.pt.x, data.pt.y, delta):
                    return 1
            except Exception:
                pass  # ein Fehler hier darf niemals die Maus lahmlegen
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def close(self) -> None:
        if self._hook:
            user32.UnhookWindowsHookEx(self._hook)
            self._hook = None


# --------------------------------------------------------------------------- #
# Tastenkuerzel
# --------------------------------------------------------------------------- #

_MODIFIERS = {
    "ctrl": (win32con.MOD_CONTROL, "Strg"), "strg": (win32con.MOD_CONTROL, "Strg"),
    "alt": (win32con.MOD_ALT, "Alt"), "shift": (win32con.MOD_SHIFT, "Umschalt"),
    "win": (win32con.MOD_WIN, "Win"),
}
_KEYS = {
    "right": (win32con.VK_RIGHT, "→"), "left": (win32con.VK_LEFT, "←"),
    "up": (win32con.VK_UP, "↑"), "down": (win32con.VK_DOWN, "↓"),
    "space": (win32con.VK_SPACE, "Leertaste"),
    "pageup": (win32con.VK_PRIOR, "Bild↑"), "pagedown": (win32con.VK_NEXT, "Bild↓"),
}
_MOD_NOREPEAT = 0x4000      # gedrueckt halten loest nicht staendig neu aus


def parse_hotkey(text: str) -> tuple[int, int, str] | None:
    """``"ctrl+right"`` -> (Modifier, virtueller Tastencode, Anzeigetext).

    Erlaubt sind ctrl/alt/shift/win plus genau eine Taste: Pfeile (left,
    right, up, down), space, pageup/pagedown, f1-f12, ein Buchstabe oder eine
    Ziffer. ``None`` bei leerem oder unverstaendlichem Text.
    """
    modifiers, labels, key = 0, [], None
    for part in (p.strip().lower() for p in str(text or "").split("+")):
        if part in _MODIFIERS:
            flag, label = _MODIFIERS[part]
            if not modifiers & flag:
                modifiers |= flag
                labels.append(label)
        elif key is not None or not part:
            return None
        elif part in _KEYS:
            key = _KEYS[part]
        elif len(part) == 1 and part.isalnum() and part.isascii():
            key = (ord(part.upper()), part.upper())
        elif part[0] == "f" and part[1:].isdigit() and 1 <= int(part[1:]) <= 12:
            key = (win32con.VK_F1 + int(part[1:]) - 1, part.upper())
        else:
            return None
    if key is None:
        return None
    return modifiers | _MOD_NOREPEAT, key[0], "+".join(labels + [key[1]])


def register_hotkey(hwnd: int, hotkey_id: int, modifiers: int, key: int) -> bool:
    """Systemweites Tastenkuerzel; False, wenn es schon jemand anders belegt."""
    return bool(user32.RegisterHotKey(hwnd, hotkey_id, modifiers, key))


def unregister_hotkey(hwnd: int, hotkey_id: int) -> None:
    user32.UnregisterHotKey(hwnd, hotkey_id)


def post(hwnd: int, message: int, wparam: int = 0, lparam: int = 0) -> None:
    user32.PostMessageW(hwnd, message, wparam, lparam)


def set_timer(hwnd: int, timer_id: int, interval_ms: int) -> None:
    user32.SetTimer(hwnd, timer_id, interval_ms, None)


def kill_timer(hwnd: int, timer_id: int) -> None:
    user32.KillTimer(hwnd, timer_id)
