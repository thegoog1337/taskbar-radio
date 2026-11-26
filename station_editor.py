"""Modaler Dialog zum Verwalten der Live Sender *oder* der Playlists.

Der Dialog zeigt immer nur eine der beiden Arten (``mixes``): entweder die
Radiosender oder die YouTube-Playlists - so wie das Menue sie trennt. Die
jeweils andere Art bleibt unangetastet und wird beim Speichern wieder
dazugelegt (erst alle Sender, dann alle Playlists).

Reines Win32 (``DialogBoxIndirect``), damit keine neue Abhaengigkeit
dazukommt. Der Dialog arbeitet auf einer Kopie der Senderliste und meldet
jede erfolgreiche Aenderung sofort ueber den Callback ``on_apply`` - die App
ist also nach Hinzufuegen, Aendern oder Entfernen direkt auf dem neuen
Stand, ohne dass der Dialog erst geschlossen werden muss.

Kategorien sind nichts Eigenstaendiges: Ein Sender traegt optional einen
Kategorienamen, die Menues gruppieren danach. Eine neue Kategorie entsteht,
indem ihr Name einfach in das Kategorienfeld getippt wird; verliert eine
Kategorie ihren letzten Sender, verschwindet sie von selbst.

Die Reihenfolge (= Reihenfolge im Menue) laesst sich per Maus umsortieren:
``MakeDragList`` aus comctl32 macht aus der Listbox eine Drag-Liste, die beim
Ziehen eine Einfuegemarke zeichnet und dem Dialog DL_*-Nachrichten schickt.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

import win32api
import win32con
import win32gui

import config

_comctl32 = ctypes.WinDLL("comctl32", use_last_error=True)
_comctl32.MakeDragList.restype = wintypes.BOOL
_comctl32.MakeDragList.argtypes = [wintypes.HWND]
_comctl32.LBItemFromPt.restype = ctypes.c_int
_comctl32.LBItemFromPt.argtypes = [wintypes.HWND, wintypes.POINT, wintypes.BOOL]
_comctl32.DrawInsert.restype = None
_comctl32.DrawInsert.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int]


class _DRAGLISTINFO(ctypes.Structure):
    _fields_ = [
        ("uNotification", wintypes.UINT),
        ("hWnd", wintypes.HWND),
        ("ptCursor", wintypes.POINT),
    ]


# Drag-Listen melden sich ueber eine registrierte Fensternachricht beim Dialog.
_DRAG_MSG = win32gui.RegisterWindowMessage("commctrl_DragListMsg")

_WM_USER = 0x0400
_DL_BEGINDRAG = _WM_USER + 133
_DL_DRAGGING = _WM_USER + 134
_DL_DROPPED = _WM_USER + 135
_DL_CANCELDRAG = _WM_USER + 136
_DL_STOPCURSOR = 1
_DL_MOVECURSOR = 3

_IDC_LIST = 1001
_IDC_NAME = 1002
_IDC_URL = 1003
_IDC_CATEGORY = 1004
_IDC_ADD = 1005
_IDC_UPDATE = 1006
_IDC_DELETE = 1007

TITLE_STATIONS = "Sender verwalten"
TITLE_PLAYLISTS = "Playlists verwalten"

_LABEL_URL = "Stream-URL (auch .m3u / .pls):"
_LABEL_SOURCES = "YouTube-Playlist-Links (einer pro Zeile):"

_active = None      # laufender Editor - verhindert einen zweiten Dialog


def edit_stations(owner: int, stations: list[dict], on_apply,
                  select: int | None = None,
                  near: tuple[int, int] | None = None,
                  mixes: bool = False) -> None:
    """Oeffnet den Dialog modal - fuer Live Sender oder (``mixes``) Playlists.

    ``stations`` ist die komplette Liste beider Arten. ``select`` ist ein
    Index in dieser Liste und waehlt den Eintrag vor, sofern er zur Art des
    Dialogs gehoert; sonst (und bei ``None``) startet der Dialog mit leeren
    Feldern fuer einen neuen Eintrag. ``on_apply(stations)`` wird nach jeder
    Aenderung mit der kompletten neuen Liste aufgerufen. ``near`` ist ein
    Bildschirmpunkt (z. B. die Mausposition beim Oeffnen des Menues) - der
    Dialog erscheint dann mittig auf *dem* Monitor statt auf dem Hauptmonitor.
    """
    global _active
    if _active is not None:
        if _active.dlg and win32gui.IsWindow(_active.dlg):
            win32gui.SetForegroundWindow(_active.dlg)
        return
    _active = _Editor(stations, on_apply, select, near, mixes)
    try:
        _active.run(owner)
    finally:
        _active = None


class _Editor:
    def __init__(self, stations: list[dict], on_apply, select: int | None,
                 near: tuple[int, int] | None = None, mixes: bool = False) -> None:
        self.mixes = mixes
        self.title = TITLE_PLAYLISTS if mixes else TITLE_STATIONS
        # Nur die eigene Art ist sichtbar; die andere wird unveraendert mitgefuehrt.
        self.stations = [dict(s) for s in stations if config.is_mix(s) == mixes]
        self.others = [dict(s) for s in stations if config.is_mix(s) != mixes]
        self.on_apply = on_apply
        self.select = None
        if select is not None and 0 <= select < len(stations) \
                and config.is_mix(stations[select]) == mixes:
            self.select = sum(1 for s in stations[:select] if config.is_mix(s) == mixes)
        self.near = near
        self.dlg = 0
        self._drag_from: int | None = None

    def run(self, owner: int) -> None:
        win32gui.DialogBoxIndirect(
            win32api.GetModuleHandle(None), self._template(), owner, self._dlgproc
        )

    # ------------------------------------------------------------------ #
    # Aufbau
    # ------------------------------------------------------------------ #

    def _template(self) -> list:
        # Masse in Dialogeinheiten - die skalieren mit Schrift und DPI.
        style = (
            win32con.DS_MODALFRAME | win32con.DS_SETFONT | win32con.DS_CENTER
            | win32con.WS_POPUP | win32con.WS_CAPTION | win32con.WS_SYSMENU
        )
        child = win32con.WS_CHILD | win32con.WS_VISIBLE
        tab = child | win32con.WS_TABSTOP
        edit = tab | win32con.WS_BORDER | win32con.ES_AUTOHSCROLL
        # Mehrzeilig und umbrechend: nimmt bei Playlists die Links (eine Zeile
        # je Link) auf, zeigt bei einem Sender aber auch lange URLs
        # vollstaendig. Die Eingabetaste macht hier einen Zeilenumbruch.
        multiline = (edit & ~win32con.ES_AUTOHSCROLL | win32con.WS_VSCROLL
                     | win32con.ES_MULTILINE | win32con.ES_AUTOVSCROLL
                     | win32con.ES_WANTRETURN)
        listbox = (tab | win32con.WS_BORDER | win32con.WS_VSCROLL
                   | win32con.LBS_NOTIFY | win32con.LBS_NOINTEGRALHEIGHT)
        combo = (tab | win32con.WS_VSCROLL
                 | win32con.CBS_DROPDOWN | win32con.CBS_AUTOHSCROLL)

        # Die Listbox beginnt erst bei x=20, damit links Platz fuer die
        # Einfuegemarke der Drag-Liste bleibt (DrawInsert zeichnet in den Dialog).
        return [
            [self.title, (0, 0, 342, 192), style, None, (8, "MS Shell Dlg")],
            ["LISTBOX", None, _IDC_LIST, (20, 8, 150, 160), listbox],
            # Zwei Zeilen hoch, sonst schneidet das Steuerelement den Hinweis ab.
            ["STATIC", "Reihenfolge ändern: Einträge mit der Maus ziehen.", -1,
             (20, 172, 150, 16), child],
            ["STATIC", "Name:", -1, (178, 8, 156, 8), child],
            ["EDIT", None, _IDC_NAME, (178, 18, 156, 12), edit],
            ["STATIC", _LABEL_SOURCES if self.mixes else _LABEL_URL, -1,
             (178, 36, 156, 8), child],
            ["EDIT", None, _IDC_URL, (178, 46, 156, 52), multiline],
            ["STATIC", "Kategorie (leer = ohne Kategorie):", -1, (178, 104, 156, 8), child],
            ["COMBOBOX", None, _IDC_CATEGORY, (178, 114, 156, 70), combo],
            ["STATIC", "Neue Kategorie: Namen einfach eintippen.", -1,
             (178, 130, 156, 8), child],
            ["BUTTON", "Hinzufügen", _IDC_ADD, (178, 148, 75, 14), tab],
            ["BUTTON", "Übernehmen", _IDC_UPDATE, (259, 148, 75, 14), tab],
            ["BUTTON", "Entfernen", _IDC_DELETE, (178, 166, 75, 14), tab],
            ["BUTTON", "Schließen", win32con.IDCANCEL, (259, 166, 75, 14), tab],
        ]

    def _place_near(self, point: tuple[int, int] | None) -> None:
        """Zentriert den Dialog im Arbeitsbereich des Monitors unter ``point``.

        DS_CENTER zentriert sonst auf dem Hauptmonitor - bei mehreren
        Monitoren erscheint der Dialog dann weit weg vom Menue.
        """
        if point is None:
            return
        try:
            monitor = win32api.MonitorFromPoint(point, win32con.MONITOR_DEFAULTTONEAREST)
            left, top, right, bottom = win32api.GetMonitorInfo(monitor)["Work"]
            x0, y0, x1, y1 = win32gui.GetWindowRect(self.dlg)
        except win32gui.error:
            return
        width, height = x1 - x0, y1 - y0
        x = left + (right - left - width) // 2
        y = top + (bottom - top - height) // 2
        win32gui.SetWindowPos(
            self.dlg, 0, x, y, 0, 0,
            win32con.SWP_NOSIZE | win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE,
        )

    def _dlgproc(self, dlg: int, msg: int, wparam: int, lparam: int):
        if msg == win32con.WM_INITDIALOG:
            self.dlg = dlg
            self._place_near(self.near)
            _comctl32.MakeDragList(self._control(_IDC_LIST))
            self._fill_categories("")
            self._fill_list(self.select)
            if self.select is None:     # neuer Eintrag: direkt ins Namensfeld
                win32gui.SetFocus(self._control(_IDC_NAME))
                return 0
            return 1
        if msg == win32con.WM_COMMAND:
            self._on_command(win32api.LOWORD(wparam), win32api.HIWORD(wparam))
            return 1
        if msg == _DRAG_MSG:
            return self._on_drag(lparam)
        if msg == win32con.WM_CLOSE:
            win32gui.EndDialog(dlg, 0)
            return 1
        return 0

    # ------------------------------------------------------------------ #
    # Steuerelemente
    # ------------------------------------------------------------------ #

    def _control(self, control_id: int) -> int:
        return win32gui.GetDlgItem(self.dlg, control_id)

    def _get_text(self, control_id: int) -> str:
        return win32gui.GetWindowText(self._control(control_id)).strip()

    def _set_text(self, control_id: int, text: str) -> None:
        win32gui.SetWindowText(self._control(control_id), text)

    def _selection(self) -> int | None:
        index = win32gui.SendMessage(
            self._control(_IDC_LIST), win32con.LB_GETCURSEL, 0, 0
        )
        if 0 <= index < len(self.stations):
            return index
        return None     # LB_ERR oder leere Liste

    @staticmethod
    def _label(station: dict) -> str:
        category = station.get("category")
        return f"{station['name']}  [{category}]" if category else station["name"]

    def _fill_list(self, select: int | None) -> None:
        box = self._control(_IDC_LIST)
        win32gui.SendMessage(box, win32con.LB_RESETCONTENT, 0, 0)
        for station in self.stations:
            win32gui.SendMessage(box, win32con.LB_ADDSTRING, 0, self._label(station))
        if select is not None and 0 <= select < len(self.stations):
            win32gui.SendMessage(box, win32con.LB_SETCURSEL, select, 0)
            self._load(select)

    def _fill_categories(self, keep: str) -> None:
        combo = self._control(_IDC_CATEGORY)
        win32gui.SendMessage(combo, win32con.CB_RESETCONTENT, 0, 0)
        for category in config.category_order(self.stations):
            win32gui.SendMessage(combo, win32con.CB_ADDSTRING, 0, category)
        win32gui.SetWindowText(combo, keep)

    def _load(self, index: int) -> None:
        station = self.stations[index]
        self._set_text(_IDC_NAME, station["name"])
        # Das Edit-Feld erwartet Windows-Zeilenumbrueche.
        self._set_text(
            _IDC_URL, "\r\n".join(station["sources"]) if self.mixes else station["url"]
        )
        self._set_text(_IDC_CATEGORY, station.get("category", ""))

    def _message(self, text: str, flags: int = win32con.MB_OK | win32con.MB_ICONINFORMATION) -> int:
        return win32gui.MessageBox(self.dlg, text, self.title, flags)

    # ------------------------------------------------------------------ #
    # Umsortieren per Maus
    # ------------------------------------------------------------------ #

    def _insert_pos(self, x: int, y: int, *, autoscroll: bool) -> int | None:
        """Einfuegeposition (0..Anzahl) unter dem Bildschirmpunkt.

        Die Marke bedeutet "vor diesem Eintrag"; unterhalb des letzten
        Eintrags heisst ans Ende. ``None`` = neben der Liste.
        """
        box = self._control(_IDC_LIST)
        item = _comctl32.LBItemFromPt(box, wintypes.POINT(x, y), autoscroll)
        if item >= 0:
            return item
        left, top, right, bottom = win32gui.GetWindowRect(box)
        if left <= x < right and top <= y < bottom:
            return len(self.stations)
        return None

    def _on_drag(self, lparam: int) -> int:
        info = ctypes.cast(lparam, ctypes.POINTER(_DRAGLISTINFO)).contents
        x, y = info.ptCursor.x, info.ptCursor.y
        box = self._control(_IDC_LIST)

        if info.uNotification == _DL_BEGINDRAG:
            item = _comctl32.LBItemFromPt(box, wintypes.POINT(x, y), False)
            self._drag_from = item if 0 <= item < len(self.stations) else None
            if self._drag_from is not None:
                # Die Drag-Liste setzt die Auswahl selbst, schickt dabei aber
                # kein LBN_SELCHANGE - Felder daher hier nachziehen.
                win32gui.SendMessage(box, win32con.LB_SETCURSEL, self._drag_from, 0)
                self._load(self._drag_from)
            win32gui.SetWindowLong(
                self.dlg, win32con.DWL_MSGRESULT,
                0 if self._drag_from is None else 1,
            )
            return 1

        if info.uNotification == _DL_DRAGGING:
            target = self._insert_pos(x, y, autoscroll=True)
            _comctl32.DrawInsert(self.dlg, box, -1 if target is None else target)
            win32gui.SetWindowLong(
                self.dlg, win32con.DWL_MSGRESULT,
                _DL_STOPCURSOR if target is None else _DL_MOVECURSOR,
            )
            return 1

        if info.uNotification == _DL_DROPPED:
            _comctl32.DrawInsert(self.dlg, box, -1)     # Marke entfernen
            source, self._drag_from = self._drag_from, None
            target = self._insert_pos(x, y, autoscroll=False)
            if source is None or target is None or target in (source, source + 1):
                return 1    # daneben abgelegt oder Position unveraendert
            station = self.stations.pop(source)
            if target > source:
                target -= 1
            self.stations.insert(target, station)
            self._apply()
            self._fill_categories(self._get_text(_IDC_CATEGORY))
            self._fill_list(target)
            return 1

        if info.uNotification == _DL_CANCELDRAG:
            _comctl32.DrawInsert(self.dlg, box, -1)
            self._drag_from = None
            return 1
        return 0

    # ------------------------------------------------------------------ #
    # Aktionen
    # ------------------------------------------------------------------ #

    def _on_command(self, control_id: int, notify: int) -> None:
        if control_id == _IDC_LIST and notify == win32con.LBN_SELCHANGE:
            index = self._selection()
            if index is not None:
                self._load(index)
        elif control_id == _IDC_ADD:
            self._save(as_new=True)
        elif control_id == _IDC_UPDATE:
            self._save(as_new=False)
        elif control_id == win32con.IDOK:       # Eingabetaste
            self._save(as_new=self._selection() is None)
        elif control_id == _IDC_DELETE:
            self._delete()
        elif control_id == win32con.IDCANCEL:   # Schliessen, Esc und Titelleisten-X
            win32gui.EndDialog(self.dlg, 0)

    def _save(self, as_new: bool) -> None:
        name = self._get_text(_IDC_NAME)
        raw = self._get_text(_IDC_URL)
        category = self._get_text(_IDC_CATEGORY)
        mix = self.mixes

        # Playlist: jede nichtleere Zeile ist ein Playlist-Link. Sender: eine URL -
        # Umbrueche aus dem mehrzeiligen Feld gehoeren nicht dazu.
        sources = [line.strip() for line in raw.splitlines() if line.strip()] if mix else []
        url = "".join(raw.split())

        if not name:
            self._message("Bitte einen Namen angeben.")
            return
        if mix:
            if not sources:
                self._message("Bitte mindestens einen Playlist-Link angeben.")
                return
            bad = [s for s in sources if "://" not in s]
            if bad:
                self._message(
                    f'"{bad[0]}" sieht nicht nach einem Link aus - er sollte mit '
                    "https:// beginnen."
                )
                return
        else:
            if not url:
                self._message("Bitte Name und Stream-URL angeben.")
                return
            if "://" not in url:
                self._message(
                    "Die URL sieht unvollständig aus - sie sollte z. B. mit "
                    "http:// oder https:// beginnen."
                )
                return

        index = None if as_new else self._selection()
        if not as_new and index is None:
            self._message("Bitte zuerst links einen Eintrag auswählen.")
            return
        # Eindeutig ueber Sender *und* Playlists - der Name ist der Schluessel,
        # unter dem die zuletzt gewaehlte Quelle gespeichert wird.
        taken = [s["name"] for i, s in enumerate(self.stations) if i != index]
        if name in taken or name in [s["name"] for s in self.others]:
            self._message(f'"{name}" gibt es schon - Namen müssen eindeutig sein.')
            return

        station = config.make_station(
            name, sources=sources if mix else None, url=url, category=category or None
        )
        if index is None:
            self.stations.append(station)
            index = len(self.stations) - 1
        else:
            self.stations[index] = station

        self._apply()
        self._fill_categories(category)
        self._fill_list(index)

    def _delete(self) -> None:
        index = self._selection()
        if index is None:
            self._message("Bitte zuerst links einen Eintrag auswählen.")
            return
        if len(self.stations) + len(self.others) == 1:
            self._message("Der letzte Eintrag kann nicht entfernt werden.")
            return
        name = self.stations[index]["name"]
        answer = self._message(
            f'"{name}" wirklich entfernen?',
            win32con.MB_YESNO | win32con.MB_ICONQUESTION | win32con.MB_DEFBUTTON2,
        )
        if answer != win32con.IDYES:
            return

        del self.stations[index]
        self._apply()
        self._fill_categories(self._get_text(_IDC_CATEGORY))
        self._fill_list(min(index, len(self.stations) - 1))

    def _apply(self) -> None:
        live, playlists = (self.others, self.stations) if self.mixes else (self.stations, self.others)
        self.on_apply([dict(s) for s in live + playlists])
