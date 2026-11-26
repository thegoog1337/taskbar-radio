"""Modaler Dialog "Wetter-Ort" - Ortssuche ueber die Open-Meteo-Geocoding-API.

Reines Win32 (``DialogBoxIndirect``) wie der Sender-Dialog. Die Suche laeuft
in einem Hilfsthread, damit der Dialog waehrend der Netzabfrage bedienbar
bleibt; das Ergebnis kommt per Fensternachricht zurueck in den Dialog-Thread.
"""

from __future__ import annotations

import threading

import win32api
import win32con
import win32gui

import weather

_IDC_QUERY = 1101
_IDC_SEARCH = 1102
_IDC_RESULTS = 1103
_IDC_STATUS = 1104
_IDC_APPLY = 1105

_WM_RESULTS = win32con.WM_APP + 41    # Suchthread -> Dialog: Ergebnisse liegen vor
_LBN_DBLCLK = 2

_TITLE = "Wetter-Ort"

_active = None


def choose_location(owner: int, current: str, on_apply,
                    near: tuple[int, int] | None = None) -> None:
    """Oeffnet den Dialog modal.

    ``on_apply(name, latitude, longitude)`` wird beim Uebernehmen aufgerufen.
    ``near`` ist ein Bildschirmpunkt, auf dessen Monitor der Dialog erscheint.
    """
    global _active
    if _active is not None:
        if _active.dlg and win32gui.IsWindow(_active.dlg):
            win32gui.SetForegroundWindow(_active.dlg)
        return
    _active = _Dialog(current, on_apply, near)
    try:
        _active.run(owner)
    finally:
        _active = None


class _Dialog:
    def __init__(self, current: str, on_apply, near: tuple[int, int] | None) -> None:
        self.current = current
        self.on_apply = on_apply
        self.near = near
        self.dlg = 0
        self.results: list[dict] = []
        self._pending: list[dict] | str | None = None   # Liste oder Fehlertext
        self._searched_for = ""

    def run(self, owner: int) -> None:
        win32gui.DialogBoxIndirect(
            win32api.GetModuleHandle(None), self._template(), owner, self._dlgproc
        )

    @staticmethod
    def _template() -> list:
        style = (
            win32con.DS_MODALFRAME | win32con.DS_SETFONT | win32con.DS_CENTER
            | win32con.WS_POPUP | win32con.WS_CAPTION | win32con.WS_SYSMENU
        )
        child = win32con.WS_CHILD | win32con.WS_VISIBLE
        tab = child | win32con.WS_TABSTOP
        edit = tab | win32con.WS_BORDER | win32con.ES_AUTOHSCROLL
        listbox = (tab | win32con.WS_BORDER | win32con.WS_VSCROLL
                   | win32con.LBS_NOTIFY | win32con.LBS_NOINTEGRALHEIGHT)
        return [
            [_TITLE, (0, 0, 300, 152), style, None, (8, "MS Shell Dlg")],
            ["STATIC", "Ort:", -1, (8, 10, 28, 8), child],
            ["EDIT", "", _IDC_QUERY, (38, 8, 184, 12), edit],
            ["BUTTON", "Suchen", _IDC_SEARCH, (228, 7, 64, 14), tab],
            ["LISTBOX", None, _IDC_RESULTS, (8, 26, 284, 92), listbox],
            ["STATIC", "", _IDC_STATUS, (8, 122, 284, 8), child],
            ["BUTTON", "Übernehmen", _IDC_APPLY, (152, 132, 68, 14),
             tab | win32con.BS_DEFPUSHBUTTON],
            ["BUTTON", "Abbrechen", win32con.IDCANCEL, (224, 132, 68, 14), tab],
        ]

    # ------------------------------------------------------------------ #
    # Nachrichten
    # ------------------------------------------------------------------ #

    def _dlgproc(self, dlg: int, msg: int, wparam: int, lparam: int):
        if msg == win32con.WM_INITDIALOG:
            self.dlg = dlg
            self._place_near(self.near)
            # Vorbelegung ohne Regionszusatz ("Frankfurt (Hessen)" -> "Frankfurt"),
            # damit Enter direkt eine sinnvolle Suche startet.
            self._set_text(_IDC_QUERY, self.current.split(" (")[0])
            self._set_text(_IDC_STATUS, f"Aktuell: {self.current}. Ort eingeben und Enter drücken.")
            query = self._control(_IDC_QUERY)
            win32gui.SendMessage(query, win32con.EM_SETSEL, 0, -1)
            win32gui.SetFocus(query)
            return 0
        if msg == win32con.WM_COMMAND:
            self._on_command(win32api.LOWORD(wparam), win32api.HIWORD(wparam))
            return 1
        if msg == _WM_RESULTS:
            self._show_results()
            return 1
        return 0

    def _on_command(self, control_id: int, notify: int) -> None:
        if control_id == _IDC_SEARCH:
            self._search()
        elif control_id == _IDC_APPLY or control_id == win32con.IDOK:
            # Enter im Suchfeld sucht; Enter mit Auswahl in der Liste uebernimmt.
            query = self._get_text(_IDC_QUERY)
            if self._selection() is not None and query == self._searched_for:
                self._apply()
            else:
                self._search()
        elif control_id == _IDC_RESULTS and notify == _LBN_DBLCLK:
            self._apply()
        elif control_id == win32con.IDCANCEL:
            win32gui.EndDialog(self.dlg, 0)

    # ------------------------------------------------------------------ #
    # Suche
    # ------------------------------------------------------------------ #

    def _search(self) -> None:
        query = self._get_text(_IDC_QUERY)
        if len(query) < 2:
            self._set_text(_IDC_STATUS, "Bitte mindestens zwei Zeichen eingeben.")
            return
        self._searched_for = query
        self._set_text(_IDC_STATUS, f"Suche „{query}“ …")
        dlg = self.dlg

        def worker() -> None:
            try:
                self._pending = weather.search_locations(query)
            except Exception as exc:
                self._pending = f"Suche fehlgeschlagen: {exc}"
            if win32gui.IsWindow(dlg):
                win32gui.PostMessage(dlg, _WM_RESULTS, 0, 0)

        threading.Thread(target=worker, name="geocode", daemon=True).start()

    def _show_results(self) -> None:
        pending, self._pending = self._pending, None
        box = self._control(_IDC_RESULTS)
        win32gui.SendMessage(box, win32con.LB_RESETCONTENT, 0, 0)
        if isinstance(pending, str):
            self.results = []
            self._set_text(_IDC_STATUS, pending)
            return
        self.results = pending or []
        if not self.results:
            self._set_text(_IDC_STATUS, "Nichts gefunden – anders schreiben oder Land ergänzen.")
            return
        for place in self.results:
            win32gui.SendMessage(box, win32con.LB_ADDSTRING, 0, place["label"])
        win32gui.SendMessage(box, win32con.LB_SETCURSEL, 0, 0)
        self._set_text(
            _IDC_STATUS,
            f"{len(self.results)} Treffer – Ort wählen und „Übernehmen“ (oder Doppelklick).",
        )
        win32gui.SetFocus(box)

    def _apply(self) -> None:
        index = self._selection()
        if index is None:
            self._set_text(_IDC_STATUS, "Bitte zuerst einen Ort aus der Liste wählen.")
            return
        place = self.results[index]
        self.on_apply(place["name"], place["latitude"], place["longitude"])
        win32gui.EndDialog(self.dlg, 1)

    # ------------------------------------------------------------------ #
    # Hilfen
    # ------------------------------------------------------------------ #

    def _control(self, control_id: int) -> int:
        return win32gui.GetDlgItem(self.dlg, control_id)

    def _get_text(self, control_id: int) -> str:
        return win32gui.GetWindowText(self._control(control_id)).strip()

    def _set_text(self, control_id: int, text: str) -> None:
        win32gui.SetWindowText(self._control(control_id), text)

    def _selection(self) -> int | None:
        index = win32gui.SendMessage(self._control(_IDC_RESULTS), win32con.LB_GETCURSEL, 0, 0)
        if 0 <= index < len(self.results):
            return index
        return None

    def _place_near(self, point: tuple[int, int] | None) -> None:
        """Zentriert den Dialog auf dem Monitor unter ``point`` (s. station_editor)."""
        if point is None:
            return
        try:
            monitor = win32api.MonitorFromPoint(point, win32con.MONITOR_DEFAULTTONEAREST)
            left, top, right, bottom = win32api.GetMonitorInfo(monitor)["Work"]
            x0, y0, x1, y1 = win32gui.GetWindowRect(self.dlg)
        except win32gui.error:
            return
        width, height = x1 - x0, y1 - y0
        win32gui.SetWindowPos(
            self.dlg, 0,
            left + (right - left - width) // 2, top + (bottom - top - height) // 2, 0, 0,
            win32con.SWP_NOSIZE | win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE,
        )
