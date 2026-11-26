"""Modaler Dialog "Aktien-Ticker" - Ticker-Liste und Wechselintervall.

Reines Win32 (``DialogBoxIndirect``) wie die anderen Dialoge. Beim Uebernehmen
werden die Ticker in einem Hilfsthread bei Yahoo Finance geprueft, damit ein
Tippfehler sofort auffaellt; das Ergebnis kommt per Fensternachricht zurueck
in den Dialog-Thread.
"""

from __future__ import annotations

import threading

import win32api
import win32con
import win32gui

import stocks

_IDC_SYMBOLS = 1201
_IDC_INTERVAL = 1202
_IDC_STATUS = 1203
_IDC_APPLY = 1204

_WM_CHECKED = win32con.WM_APP + 42    # Pruefthread -> Dialog: Ergebnis liegt vor

_TITLE = "Aktien-Ticker"

MIN_INTERVAL, MAX_INTERVAL = 2, 600

_active = None


def edit_tickers(owner: int, symbols: list[str], interval: int, on_apply,
                 near: tuple[int, int] | None = None) -> None:
    """Oeffnet den Dialog modal.

    ``on_apply(symbols, interval)`` wird beim Uebernehmen aufgerufen.
    ``near`` ist ein Bildschirmpunkt, auf dessen Monitor der Dialog erscheint.
    """
    global _active
    if _active is not None:
        if _active.dlg and win32gui.IsWindow(_active.dlg):
            win32gui.SetForegroundWindow(_active.dlg)
        return
    _active = _Dialog(symbols, interval, on_apply, near)
    try:
        _active.run(owner)
    finally:
        _active = None


class _Dialog:
    def __init__(self, symbols: list[str], interval: int, on_apply,
                 near: tuple[int, int] | None) -> None:
        self.symbols = symbols
        self.interval = interval
        self.on_apply = on_apply
        self.near = near
        self.dlg = 0
        self._pending: tuple[list[str], int, list[str], str | None] | None = None
        self._checking = False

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
        multiline = (tab | win32con.WS_BORDER | win32con.WS_VSCROLL | win32con.ES_MULTILINE
                     | win32con.ES_AUTOVSCROLL | win32con.ES_WANTRETURN | win32con.ES_UPPERCASE)
        return [
            [_TITLE, (0, 0, 240, 178), style, None, (8, "MS Shell Dlg")],
            ["STATIC", "Ticker (einer pro Zeile, in dieser Reihenfolge):", -1,
             (8, 8, 224, 8), child],
            ["EDIT", None, _IDC_SYMBOLS, (8, 19, 110, 96), multiline],
            ["STATIC", "Symbole wie bei Yahoo Finance, z. B.\n\nAAPL  (Apple, USA)\n"
                       "SAP.DE  (SAP, Xetra)\nVOW3.DE  (VW, Xetra)\nBTC-EUR  (Bitcoin)\n\n"
                       "Kurse werden in Euro umgerechnet.", -1,
             (126, 19, 108, 96), child],
            ["STATIC", "Wechsel alle", -1, (8, 123, 44, 8), child],
            ["EDIT", None, _IDC_INTERVAL, (54, 121, 26, 12), edit | win32con.ES_NUMBER],
            ["STATIC", "Sekunden", -1, (84, 123, 60, 8), child],
            ["STATIC", "", _IDC_STATUS, (8, 139, 224, 16), child],
            ["BUTTON", "Übernehmen", _IDC_APPLY, (92, 158, 68, 14),
             tab | win32con.BS_DEFPUSHBUTTON],
            ["BUTTON", "Abbrechen", win32con.IDCANCEL, (164, 158, 68, 14), tab],
        ]

    # ------------------------------------------------------------------ #
    # Nachrichten
    # ------------------------------------------------------------------ #

    def _dlgproc(self, dlg: int, msg: int, wparam: int, lparam: int):
        if msg == win32con.WM_INITDIALOG:
            self.dlg = dlg
            self._place_near(self.near)
            self._set_text(_IDC_SYMBOLS, "\r\n".join(self.symbols))
            self._set_text(_IDC_INTERVAL, str(self.interval))
            win32gui.SetFocus(self._control(_IDC_SYMBOLS))
            return 0
        if msg == win32con.WM_COMMAND:
            control_id = win32api.LOWORD(wparam)
            if control_id == _IDC_APPLY:
                self._check()
            elif control_id == win32con.IDCANCEL:
                win32gui.EndDialog(self.dlg, 0)
            return 1
        if msg == _WM_CHECKED:
            self._finish()
            return 1
        return 0

    # ------------------------------------------------------------------ #
    # Pruefen und uebernehmen
    # ------------------------------------------------------------------ #

    def _check(self) -> None:
        if self._checking:
            return
        symbols = stocks.normalize(self._get_text(_IDC_SYMBOLS).split())
        try:
            interval = int(self._get_text(_IDC_INTERVAL))
        except ValueError:
            interval = 0
        if not MIN_INTERVAL <= interval <= MAX_INTERVAL:
            self._set_text(
                _IDC_STATUS, f"Intervall bitte zwischen {MIN_INTERVAL} und {MAX_INTERVAL} Sekunden."
            )
            return
        if not symbols:     # leere Liste ist erlaubt - der Chip zeigt dann nichts
            self.on_apply([], interval)
            win32gui.EndDialog(self.dlg, 1)
            return

        self._checking = True
        self._set_text(_IDC_STATUS, "Prüfe Ticker …")
        dlg = self.dlg

        def worker() -> None:
            unknown: list[str] = []
            problem: str | None = None
            for symbol in symbols:
                try:
                    stocks.fetch_quote(symbol)
                except LookupError:
                    unknown.append(symbol)
                except Exception as exc:    # Netzfehler: nicht dem Ticker anlasten
                    problem = str(getattr(exc, "reason", None) or exc)
                    break
            self._pending = (symbols, interval, unknown, problem)
            if win32gui.IsWindow(dlg):
                win32gui.PostMessage(dlg, _WM_CHECKED, 0, 0)

        threading.Thread(target=worker, name="ticker-check", daemon=True).start()

    def _finish(self) -> None:
        self._checking = False
        if self._pending is None:
            return
        (symbols, interval, unknown, problem), self._pending = self._pending, None
        if unknown:
            self._set_text(
                _IDC_STATUS,
                "Unbekannt: " + ", ".join(unknown) + " – bitte Schreibweise bei Yahoo Finance prüfen.",
            )
            return
        if problem:
            # Ohne Netz laesst sich nichts pruefen - trotzdem uebernehmen,
            # sonst waere der Dialog offline unbenutzbar.
            print(f"Ticker ungeprueft uebernommen: {problem}")
        self.on_apply(symbols, interval)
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
