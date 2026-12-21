"""Webradio als Play/Pause-Button direkt in der Windows-Taskleiste.

Der Button erscheint auf *jeder* Taskleiste - Haupt- und Nebenmonitore - jeweils
direkt neben Infobereich bzw. Uhr, also rechts aussen, aber ausserhalb des
Icon-Trays.

Bedienung
---------
* Linksklick          -> Wiedergabe starten / stoppen
* Mausrad beim Hovern -> Lautstaerke in 5er-Schritten
* Rechtsklick         -> Live Sender und Playlists (jeweils mit Kategorien,
                         Hinzufuegen und Verwalten), Einstellungen, Beenden

Daneben sitzen zwei Info-Chips: Temperatur (Klick: neu abfragen) und
Aktienkurse (wechseln im Intervall, Klick: TradingView-Chart).

Aufbau
------
Ein unsichtbares *Host*-Fenster nimmt Timer, Menue und die Nachrichten aus
Watchdog und Mausrad-Hook entgegen. Dazu kommt pro Taskleiste ein *Button* als
deren Kindfenster. Die Trennung ist noetig, weil die Buttons mitsterben, wenn
der Explorer neu startet - der Host ueberlebt das und legt sie neu an. Ein
Timer haelt ausserdem Anzahl und Position aktuell, wenn ein Monitor dazukommt
oder verschwindet.

Da es ein Livestream ist, ist "Pause" ein echtes Stoppen: beim naechsten Start
laeuft der Sender wieder live, nicht ab der Pausenstelle.

Start:  pythonw radio_taskbar.py     (oder start-radio.bat)
"""

from __future__ import annotations

import ctypes
import faulthandler
import itertools
import os
import sys
import threading
import time
import urllib.parse

import win32api
from PIL import Image
import win32clipboard
import win32con
import win32event
import win32gui
import winerror

import button_render
import config
import discord_presence
import location_dialog
import station_editor
import stocks
import stocks_dialog
import weather
import winui
try:                        # private Erweiterung, nicht im Repository
    import youtube_likes
except ImportError:
    youtube_likes = None
import youtube_mix
from player import PlayerError, create_player

SINGLE_INSTANCE_MUTEX = "Local\\taskbar-radio-single-instance"

WM_APP_REFRESH = win32con.WM_APP + 1   # Watchdog: bitte neu zeichnen
WM_APP_WHEEL = win32con.WM_APP + 2     # Hook: wparam 1 = lauter, 0 = leiser
WM_APP_FLASH = win32con.WM_APP + 3     # Hintergrund-Thread: Sprechblase zeigen

TIMER_ID = 1
TIMER_MS = 250
FADE_TIMER_ID = 2           # laeuft nur waehrend einer Ueberblendung des Kurs-Chips
FADE_TIMER_MS = 25
FADE_SECONDS = 0.45
# Tastenkuerzel fuer Playlists: Kennung -> (Einstellung, Vorgabe)
HOTKEY_NEXT = 1
HOTKEY_FAVORITE = 2
HOTKEY_REMOVE = 3
HOTKEY_PREVIOUS = 4
HOTKEYS = {
    HOTKEY_NEXT: ("hotkey_next_track", "ctrl+right"),
    HOTKEY_PREVIOUS: ("hotkey_previous_track", "ctrl+left"),
    HOTKEY_FAVORITE: ("hotkey_favorite_track", "ctrl+up"),
    HOTKEY_REMOVE: ("hotkey_remove_track", "ctrl+down"),
}
FLASH_SECONDS = 2.5         # so lange steht die Bestaetigung ueber dem Button
SYNC_EVERY = 4              # Taskleisten nur jede Sekunde abgleichen

POLL_SECONDS = 1.0          # Takt des Watchdogs - u. a. Erkennung von Songwechseln
RECONNECT_DELAY = 4.0       # Wartezeit nach Verbindungsabriss
VOLUME_STEP = 5             # pro Rasterung des Mausrads
VOLUME_OVERLAY_SECONDS = 1.4
TOOLTIP_DELAY = 0.45

ID_TOGGLE = 1
ID_AUTOPLAY = 2
ID_QUIT = 3
ID_ADD_STATION = 4
ID_MANAGE_STATIONS = 5
ID_DISCORD_RPC = 6
ID_TITLE = 7            # Menuepunkt mit dem laufenden Titel
ID_WEATHER = 8
ID_WEATHER_LOCATION = 10
ID_NEXT_TRACK = 11      # nur bei Playlists
ID_ADD_PLAYLIST = 12
ID_MANAGE_PLAYLISTS = 13
ID_STOCKS = 14
ID_STOCKS_TICKERS = 15
ID_MIXED = 16
ID_FAVORITES = 17
ID_FAVORITE_TRACK = 18
ID_REMOVE_TRACK = 19
ID_PREVIOUS_TRACK = 20
ID_GET_YTDLP = 21
ID_YT_CONNECT = 22
ID_YT_DISCONNECT = 23

# "Mixed" und "Favoriten" sind keine gespeicherten Eintraege: Mixed spielt
# zufaellig aus allen Playlists, Favoriten aus der lokalen Favoritenliste.
# Als Index dienen diese Sonderwerte.
MIXED = -1
MIXED_NAME = "Mixed"
FAVORITES = -2
FAVORITES_NAME = "Favoriten"
# Noch kein Sender eingerichtet (frische Installation) - Platzhalter-Index.
NO_STATION = -3
NO_STATION_HINT = "Rechtsklick → Live Sender → Sender hinzufügen …"
ID_ORDER_BASE = 300     # + Index in CHIP_ORDERS
ID_DEVICE_BASE = 400    # + 0 = Windows-Standard, + 1.. = Ausgabegeraete laut Menue
ID_DEVICE_MAX = 64
ID_STATION_BASE = 1000

# Die Pills von links nach rechts - alle sechs Anordnungen stehen im Menue.
CHIP_NAMES = {"stocks": "Aktien", "radio": "Radio", "weather": "Wetter"}
CHIP_ORDERS = [list(order) for order in itertools.permutations(CHIP_NAMES)]


def _chip_order(settings: dict) -> list[str]:
    """Reihenfolge der Pills von links nach rechts aus den Einstellungen."""
    order = settings.get("chip_order")
    if isinstance(order, list) and sorted(order) == sorted(CHIP_NAMES):
        return list(order)
    # Aeltere Einstellungen kannten nur "Temperatur neben der Uhr".
    if settings.get("weather_next_to_clock"):
        return ["stocks", "radio", "weather"]
    return ["stocks", "weather", "radio"]


def _clamp_interval(value) -> int:
    """Wechselintervall des Kurs-Chips in Sekunden."""
    try:
        return max(stocks_dialog.MIN_INTERVAL, min(stocks_dialog.MAX_INTERVAL, int(value)))
    except (TypeError, ValueError):
        return 8


class _Button:
    """Ein Chip-Fenster in einer bestimmten Taskleiste.

    ``kind`` ist "radio" (Play/Pause-Button), "weather" (Temperatur) oder
    "stocks" (Aktienkurse).
    """

    __slots__ = ("hwnd", "taskbar", "kind", "x", "y", "width", "size")

    def __init__(self, hwnd: int, taskbar: int, kind: str,
                 placement: tuple[int, int, int, int]) -> None:
        self.hwnd = hwnd
        self.taskbar = taskbar
        self.kind = kind
        self.x, self.y, self.width, self.size = placement

    @property
    def placement(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.width, self.size


class _NoLikes:
    """Platzhalter, wenn die private Erweiterung ``youtube_likes`` fehlt."""

    needs_initial_sync = False

    def like(self, url: str) -> None: ...
    def unlike(self, url: str) -> None: ...
    def sync_all(self, urls) -> None: ...
    def start(self) -> None: ...
    def stop(self) -> None: ...


class RadioTaskbar:
    def __init__(self) -> None:
        self.stations = config.load_stations()
        settings = config.load_settings()

        self.index = config.resolve_station_index(self.stations, settings.get("station"))
        self.volume = config.clamp_volume(settings.get("volume"))
        self.autoplay = bool(settings.get("autoplay", True))
        self.player = create_player(
            settings.get("backend", "auto"), config.PLAYLIST_CACHE_FILE,
            config.PLAYLIST_EDITS_FILE,
        )
        # Ausgabegeraet: gespeichert wird die Windows-ID, der Name nur fuers
        # Menue, falls das Geraet gerade nicht angeschlossen ist.
        self.audio_device = str(settings.get("audio_device") or "")
        self.audio_device_name = str(settings.get("audio_device_name") or "")
        self._device_menu: list[tuple[str, str]] = []
        self.player.set_audio_device(self.audio_device)
        saved = settings.get("station")
        if all(s["name"] != saved for s in self.stations):
            if saved == MIXED_NAME and self._playlists():
                self.index = MIXED
            elif saved == FAVORITES_NAME and self.player.favorite_count():
                self.index = FAVORITES
        if self.index >= len(self.stations):
            self.index = NO_STATION

        self.discord = discord_presence.DiscordPresence(
            settings.get("discord_client_id", ""),
            name=settings.get("discord_name", ""),
            large_image=settings.get("discord_large_image", ""),
        )
        self.discord_enabled = bool(settings.get("discord_rpc", True))

        self.weather_enabled = bool(settings.get("weather_enabled", True))
        self.chip_order = _chip_order(settings)     # von links nach rechts
        self.weather = weather.Weather(
            settings.get("weather_latitude", 52.5244),
            settings.get("weather_longitude", 13.4105),
            str(settings.get("weather_location", "Berlin")),
            on_update=lambda: self.host and winui.post(self.host, WM_APP_REFRESH),
        )

        self.stocks_enabled = bool(settings.get("stocks_enabled", True))
        self.stocks_interval = _clamp_interval(settings.get("stocks_interval"))
        self.stocks = stocks.Stocks(
            settings.get("stocks_symbols") or [],
            on_update=lambda: self.host and winui.post(self.host, WM_APP_REFRESH),
        )
        self._stock_offset = 0                  # Linksklick blaettert weiter
        self._stock_shown: str | None = None    # zuletzt gezeichneter Ticker
        self._stock_last: dict[int, Image.Image] = {}   # Chip-Fenster -> zuletzt gezeigtes Bild
        self._fade_from: dict[int, Image.Image] = {}    # ... -> Bild, aus dem ueberblendet wird
        self._fade_start = 0.0

        # Tastenkuerzel fuer Playlists - nur belegt, solange eine Playlist laeuft.
        self._hotkeys = {
            hotkey_id: winui.parse_hotkey(settings.get(key, default))
            for hotkey_id, (key, default) in HOTKEYS.items()
        }
        self._hotkeys_on: set[int] = set()
        self._hotkeys_failed: set[int] = set()   # schon von einem anderen Programm belegt
        self._flash_until = 0.0                  # Bestaetigung (Favorit/Entfernt) sichtbar bis
        self._flash_queue: list[tuple[str, str]] = []   # aus Hintergrund-Threads

        # Optional: Favoriten als "Mag ich" auf YouTube (braucht client_secret.json)
        self.likes = (youtube_likes.YouTubeLikes(config.BASE_DIR, on_event=self._post_flash)
                      if youtube_likes is not None else _NoLikes())

        self.playing = False           # vom Nutzer gewuenschter Zustand
        self.status = "idle"           # tatsaechlicher Zustand fuers Symbol
        self.track: str | None = None
        self._retry_at: float | None = None
        self._stop_event = threading.Event()

        self._play_started_at: float | None = None   # Wiedergabe insgesamt
        self._track_started_at: float | None = None  # aktueller Song/Sender

        self.buttons: dict[tuple[int, str], _Button] = {}   # (Taskleiste, Art) -> Chip
        self._by_hwnd: dict[int, _Button] = {}   # Button-Fenster -> Button
        self._hover: int = 0                     # Fenster unter dem Zeiger
        self._menu_anchor: int = 0
        self._menu_point: tuple[int, int] = (0, 0)   # Mausposition beim Oeffnen des Menues
        self._menu_handled = False    # Rechtsklick im Menue schon verarbeitet

        self._volume_until = 0.0       # bis wann die Lautstaerke eingeblendet ist
        self._hover_since = 0.0
        self._tooltip_visible = False

        self.host = 0
        self.tooltip = 0
        self._ticks = 0
        self._quitting = False
        self._hook: winui.WheelHook | None = None

        self._taskbar_created = win32gui.RegisterWindowMessage("TaskbarCreated")
        self._register_classes()

    # ------------------------------------------------------------------ #
    # Fensterklassen
    # ------------------------------------------------------------------ #

    def _register_classes(self) -> None:
        instance = win32api.GetModuleHandle(None)

        host = win32gui.WNDCLASS()
        host.hInstance = instance
        host.lpszClassName = "TaskbarRadioHost"
        host.lpfnWndProc = {
            win32con.WM_TIMER: self._on_timer,
            win32con.WM_DESTROY: self._on_destroy,
            win32con.WM_MENURBUTTONUP: self._on_menu_right_click,
            win32con.WM_HOTKEY: self._on_hotkey,
            WM_APP_REFRESH: self._on_refresh_message,
            WM_APP_WHEEL: self._on_wheel_message,
            WM_APP_FLASH: self._on_flash_message,
            self._taskbar_created: self._on_taskbar_created,
        }
        self._host_class = win32gui.RegisterClass(host)

        button = win32gui.WNDCLASS()
        button.hInstance = instance
        button.lpszClassName = "TaskbarRadioButton"
        button.style = win32con.CS_HREDRAW | win32con.CS_VREDRAW
        button.lpfnWndProc = {
            win32con.WM_LBUTTONUP: self._on_left_click,
            win32con.WM_RBUTTONUP: self._on_right_click,
            win32con.WM_MOUSEMOVE: self._on_mouse_move,
            win32con.WM_MOUSELEAVE: self._on_mouse_leave,
            win32con.WM_ERASEBKGND: lambda *_: 1,   # layered: nichts zu loeschen
        }
        self._button_class = win32gui.RegisterClass(button)

        tooltip = win32gui.WNDCLASS()
        tooltip.hInstance = instance
        tooltip.lpszClassName = "TaskbarRadioTip"
        tooltip.lpfnWndProc = {win32con.WM_ERASEBKGND: lambda *_: 1}
        self._tooltip_class = win32gui.RegisterClass(tooltip)

        self._instance = instance

    # ------------------------------------------------------------------ #
    # Fenster anlegen und aktuell halten
    # ------------------------------------------------------------------ #

    def _create_host(self) -> None:
        self.host = win32gui.CreateWindowEx(
            win32con.WS_EX_TOOLWINDOW,
            self._host_class, "taskbar-radio",
            win32con.WS_POPUP,
            0, 0, 0, 0, 0, 0, self._instance, None,
        )

    def _create_tooltip(self) -> None:
        self.tooltip = win32gui.CreateWindowEx(
            win32con.WS_EX_LAYERED | win32con.WS_EX_TOOLWINDOW
            | win32con.WS_EX_NOACTIVATE | win32con.WS_EX_TOPMOST
            | win32con.WS_EX_TRANSPARENT,   # schluckt keine Mausereignisse
            self._tooltip_class, None,
            win32con.WS_POPUP,
            0, 0, 10, 10, 0, 0, self._instance, None,
        )

    def _create_button(self, taskbar: int, kind: str,
                       placement: tuple[int, int, int, int]) -> _Button | None:
        x, y, width, size = placement
        hwnd = win32gui.CreateWindowEx(
            win32con.WS_EX_LAYERED | win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE,
            self._button_class, {"radio": "Radio", "weather": "Wetter"}.get(kind, "Aktien"),
            win32con.WS_POPUP,
            0, 0, width, size, 0, 0, self._instance, None,
        )
        if not hwnd:
            return None

        # Kind der Taskleiste: bewegt sich mit, verschwindet bei Auto-Hide und
        # legt sich nie ueber andere Fenster.
        win32gui.SetParent(hwnd, taskbar)
        win32gui.SetWindowLong(
            hwnd, win32con.GWL_STYLE,
            win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_CLIPSIBLINGS,
        )
        win32gui.SetWindowPos(
            hwnd, win32con.HWND_TOP, x, y, width, size,
            win32con.SWP_SHOWWINDOW | win32con.SWP_NOACTIVATE,
        )

        button = _Button(hwnd, taskbar, kind, placement)
        self.buttons[(taskbar, kind)] = button
        self._by_hwnd[hwnd] = button
        self._paint(button)
        return button

    def _destroy_button(self, button: _Button) -> None:
        if win32gui.IsWindow(button.hwnd):
            win32gui.DestroyWindow(button.hwnd)
        self.buttons.pop((button.taskbar, button.kind), None)
        self._by_hwnd.pop(button.hwnd, None)
        self._stock_last.pop(button.hwnd, None)
        self._fade_from.pop(button.hwnd, None)
        if self._hover == button.hwnd:
            self._hover = 0
            self._hide_tooltip()

    def _wanted_placements(self, taskbar: int) -> dict[str, tuple[int, int, int, int]]:
        """Art -> (x, y, Breite, Hoehe) fuer diese Taskleiste.

        ``winui.button_geometry`` liefert den Platz direkt neben Infobereich
        bzw. Uhr. Von dort reihen sich die Chips nach links (senkrechte
        Leiste: nach oben) auf - in der Reihenfolge ``chip_order``, deren
        letzter Eintrag direkt neben der Uhr sitzt. Abgeschaltete Chips
        fallen einfach heraus.
        """
        slot = winui.button_geometry(taskbar)
        if slot is None:
            return {}
        x, y, size = slot
        horizontal = winui.taskbar_is_horizontal(taskbar)

        widths = {"radio": size}
        if self.weather_enabled:
            widths["weather"] = button_render.weather_width(size) if horizontal else size
        # Der Kurs-Chip ist breit - in einer senkrechten Leiste ist dafuer kein Platz.
        if self.stocks_enabled and horizontal and self.stocks.symbols:
            widths["stocks"] = self._stocks_width(size)
        # von der Uhr weg, also von rechts nach links
        chips = [(kind, widths[kind]) for kind in reversed(self.chip_order) if kind in widths]

        placements = {}
        if horizontal:
            right = x + size
            for kind, width in chips:
                placements[kind] = (right - width, y, width, size)
                right -= width + winui.GAP
        else:
            for kind, _ in chips:
                placements[kind] = (x, y, size, size)
                y -= size + winui.GAP
        return placements

    def _stocks_width(self, size: int) -> int:
        """Breite des Kurs-Chips: so viel, wie der breiteste der eingestellten
        Ticker braucht. Damit sitzt er knapp und aendert beim Durchwechseln
        seine Breite nicht."""
        widths = []
        for symbol in self.stocks.symbols:
            quote = self.stocks.quote(symbol)
            widths.append(button_render.stocks_natural_width(
                symbol,
                # Platzhalter, solange noch kein Kurs da ist - sonst waechst
                # der Chip beim Eintreffen der ersten Kurse sichtbar.
                stocks.format_price(quote.price_eur) if quote else "000,00 €",
                stocks.format_change(quote.change_percent) if quote else "−0,00 %",
                self.stocks.icon(symbol) is not None, size,
            ))
        return max(widths, default=size)

    def _sync_buttons(self) -> None:
        """Legt fehlende Chips an, entfernt verwaiste, korrigiert Positionen.

        Faengt damit auch Monitore ab, die waehrend des Betriebs dazukommen
        oder verschwinden, und den Temperatur-Chip beim Ein-/Ausschalten.
        """
        taskbars = set(winui.taskbar_windows())
        wanted = {taskbar: self._wanted_placements(taskbar) for taskbar in taskbars}

        for button in list(self.buttons.values()):
            if (button.taskbar in taskbars and win32gui.IsWindow(button.hwnd)
                    and button.kind in wanted[button.taskbar]):
                continue
            self._destroy_button(button)

        for taskbar, placements in wanted.items():
            for kind, placement in placements.items():
                button = self.buttons.get((taskbar, kind))
                if button is None:
                    self._create_button(taskbar, kind, placement)
                    continue
                if placement == button.placement:
                    continue
                button.x, button.y, button.width, button.size = placement
                win32gui.SetWindowPos(
                    button.hwnd, win32con.HWND_TOP,
                    button.x, button.y, button.width, button.size,
                    win32con.SWP_SHOWWINDOW | win32con.SWP_NOACTIVATE,
                )
                self._paint(button)

    # ------------------------------------------------------------------ #
    # Darstellung
    # ------------------------------------------------------------------ #

    def _paint(self, button: _Button) -> None:
        hover = button.hwnd == self._hover
        if button.kind == "weather":
            image = button_render.render_weather(
                self.weather.label(), self.weather.icon(), hover, button.width, button.size
            )
        elif button.kind == "stocks":
            symbol = self._stock_symbol() or ""
            quote = self.stocks.quote(symbol)
            image = button_render.render_stocks(
                symbol,
                stocks.format_price(quote.price_eur) if quote else "",
                stocks.format_change(quote.change_percent) if quote else "",
                hover, button.width, button.size, self.stocks.icon(symbol),
            )
            self._stock_last[button.hwnd] = image
            image = self._faded(button.hwnd, image)
        else:
            overlay = self.volume if time.monotonic() < self._volume_until else None
            image = button_render.render(
                self.status, hover, overlay, button.size, self._current_is_favorite(),
            )
        winui.paint_layered(button.hwnd, image)

    def _faded(self, hwnd: int, target: Image.Image) -> Image.Image:
        """Waehrend einer Ueberblendung: Mischbild aus altem und neuem Chip."""
        source = self._fade_from.get(hwnd)
        if source is None or source.size != target.size:
            return target
        progress = (time.monotonic() - self._fade_start) / FADE_SECONDS
        if progress >= 1.0:
            return target
        progress = max(0.0, progress)
        eased = progress * progress * (3.0 - 2.0 * progress)    # weich an- und auslaufen
        return Image.blend(source, target, eased)

    def _start_fade(self) -> None:
        """Merkt sich die aktuell gezeigten Chip-Bilder und blendet von dort
        auf den neuen Ticker ueber."""
        self._fade_from = dict(self._stock_last)
        self._fade_start = time.monotonic()
        if self._fade_from and self.host:
            winui.set_timer(self.host, FADE_TIMER_ID, FADE_TIMER_MS)

    def _fade_step(self) -> None:
        done = time.monotonic() - self._fade_start >= FADE_SECONDS
        if done:
            self._fade_from = {}
            winui.kill_timer(self.host, FADE_TIMER_ID)
        for button in list(self.buttons.values()):
            if button.kind == "stocks" and win32gui.IsWindow(button.hwnd):
                self._paint(button)

    def redraw(self) -> None:
        for button in list(self.buttons.values()):
            if win32gui.IsWindow(button.hwnd):
                self._paint(button)

    def _stock_symbol(self) -> str | None:
        """Der Ticker, der gerade an der Reihe ist - wechselt im Intervall."""
        symbols = self.stocks.symbols
        if not symbols:
            return None
        step = int(time.monotonic() // self.stocks_interval) + self._stock_offset
        return symbols[step % len(symbols)]

    def _status_text(self) -> str:
        if not self.station["url"]:
            return NO_STATION_HINT
        if not self.playing:
            return "Gestoppt"
        if self.status == "error":
            # Playlists nennen den Grund (z. B. eine Sperre durch YouTube).
            return self.player.problem or "Keine Verbindung – neuer Versuch läuft …"
        if self.status == "buffering":
            return "Verbinde …"
        return self.track or "Läuft"

    def _current_title(self) -> str | None:
        """Der laufende Songtitel - nur wenn wirklich einer bekannt ist."""
        if self.playing and self.status == "playing" and self.track:
            return self.track
        return None

    def _copy_title(self) -> None:
        title = self._current_title()
        if not title:
            return
        try:
            win32clipboard.OpenClipboard(self.host)
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardText(title, win32con.CF_UNICODETEXT)
            finally:
                win32clipboard.CloseClipboard()
        except Exception as exc:   # Zwischenablage ist gerade von jemand anderem belegt
            print(f"Titel nicht kopiert: {exc}", file=sys.stderr)

    def _search_title_on_youtube(self) -> None:
        """Oeffnet die YouTube-Suche nach dem laufenden Titel im Standardbrowser."""
        title = self._current_title()
        if not title:
            return
        url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(title)
        try:
            os.startfile(url)
        except OSError as exc:
            print(f"Browser nicht geoeffnet: {exc}", file=sys.stderr)

    def _open_chart(self) -> None:
        """Oeffnet den TradingView-Chart des gerade gezeigten Tickers im Browser."""
        symbol = self._stock_symbol()
        if not symbol:
            return
        try:
            os.startfile(stocks.tradingview_url(symbol))
        except OSError as exc:
            print(f"Browser nicht geoeffnet: {exc}", file=sys.stderr)

    def _on_menu_right_click(self, hwnd, msg, wparam, lparam):
        """Rechtsklick auf einen Menuepunkt (WM_MENURBUTTONUP): auf dem Titel
        wird kopiert und das Menue geschlossen, sonst normal weiter."""
        try:
            item_id = win32gui.GetMenuItemID(lparam, wparam)
        except win32gui.error:
            return 0
        if item_id == ID_TITLE:
            self._menu_handled = True
            self._copy_title()
            ctypes.windll.user32.EndMenu()   # pywin32 kennt EndMenu nicht
        return 0

    def _current_is_favorite(self) -> bool:
        """Laeuft gerade ein Titel, der in den Favoriten steht?"""
        if not self.playing:
            return False
        track = self.player.current_track()
        return track is not None and self.player.is_favorite(track.url)

    def _radio_button_near_cursor(self) -> _Button | None:
        """Der Radio-Button auf dem Monitor, auf dem gerade die Maus steht."""
        radios = [b for b in self.buttons.values()
                  if b.kind == "radio" and win32gui.IsWindow(b.hwnd)]
        if not radios:
            return None
        try:
            here = int(win32api.MonitorFromPoint(
                win32gui.GetCursorPos(), win32con.MONITOR_DEFAULTTONEAREST))
            for button in radios:
                there = win32api.MonitorFromWindow(button.hwnd, win32con.MONITOR_DEFAULTTONEAREST)
                if int(there) == here:
                    return button
        except win32gui.error:
            pass
        return radios[0]

    def _flash(self, title: str, subtitle: str) -> None:
        """Kurze Bestaetigung als Sprechblase - auch ohne Hover, z. B. nach
        einem Tastenkuerzel, waehrend ein anderes Fenster vorn ist."""
        button = self._radio_button_near_cursor()
        if button is None or not self.tooltip:
            return
        image = button_render.render_tooltip(title, subtitle, button.size / 32)
        self._place_tooltip(button, image)
        self._flash_until = time.monotonic() + FLASH_SECONDS

    def _show_tooltip(self) -> None:
        button = self._by_hwnd.get(self._hover)
        if button is None or not self.tooltip:
            return

        if button.kind == "weather":
            title, subtitle = self.weather.lines()
        elif button.kind == "stocks":
            title, subtitle = self.stocks.lines(self._stock_symbol() or "")
        else:
            title = self.station["name"]
            status = self._status_text()
            subtitle = "" if status == title else status
        image = button_render.render_tooltip(title, subtitle, button.size / 32)
        self._flash_until = 0.0         # Hover verdraengt eine Bestaetigung
        self._place_tooltip(button, image)

    def _place_tooltip(self, button: _Button, image: Image.Image) -> None:
        winui.paint_layered(self.tooltip, image)

        left, top, right, _ = win32gui.GetWindowRect(button.hwnd)
        width, height = image.size
        x = (left + right) // 2 - width // 2
        y = top - height - 8

        # Am Bildschirm des Buttons ausrichten - bei mehreren Monitoren koennen
        # die Koordinaten negativ sein.
        monitor = win32api.MonitorFromWindow(
            button.hwnd, win32con.MONITOR_DEFAULTTONEAREST
        )
        area = win32api.GetMonitorInfo(monitor)["Monitor"]
        x = max(area[0] + 4, min(x, area[2] - width - 4))

        win32gui.SetWindowPos(
            self.tooltip, win32con.HWND_TOPMOST, x, y, width, height,
            win32con.SWP_SHOWWINDOW | win32con.SWP_NOACTIVATE,
        )
        self._tooltip_visible = True

    def _hide_tooltip(self) -> None:
        if self._tooltip_visible and self.tooltip:
            win32gui.ShowWindow(self.tooltip, win32con.SW_HIDE)
        self._tooltip_visible = False

    # ------------------------------------------------------------------ #
    # Wiedergabe
    # ------------------------------------------------------------------ #

    def _playlists(self) -> list[dict]:
        return [s for s in self.stations if config.is_mix(s)]

    @property
    def station(self) -> dict:
        if self.index == MIXED:
            # Alle Links aller Playlists in einen Topf - die Engine mischt dann
            # ueber saemtliche Titel.
            sources: list[str] = []
            for playlist in self._playlists():
                sources += [link for link in playlist["sources"] if link not in sources]
            return config.make_station(MIXED_NAME, sources=sources)
        if self.index == FAVORITES:
            return config.make_station(FAVORITES_NAME, sources=[youtube_mix.FAVORITES_SOURCE])
        if not 0 <= self.index < len(self.stations):
            return {"name": "Kein Sender", "url": ""}
        return self.stations[self.index]

    def start(self) -> None:
        if not self.station["url"]:             # noch keine Sender eingerichtet
            if self.playing:
                self.stop()
            self._flash("Noch keine Sender", NO_STATION_HINT)
            self._after_state_change()
            return
        self.playing = True
        self.track = None
        self._retry_at = None
        # Gesamtzeit laeuft ueber Senderwechsel hinweg weiter - nur ein
        # echter Neustart aus dem gestoppten Zustand setzt sie zurueck.
        if self._play_started_at is None:
            self._play_started_at = time.time()
        self._track_started_at = time.time()
        retry_now = getattr(self.player, "retry_now", None)
        if retry_now is not None:
            retry_now()     # ein Klick auf Play versucht es sofort neu, auch nach einer Sperre
        try:
            self.player.play(self.station["url"])
            self.player.set_volume(self.volume)
            self.status = "buffering"
        except PlayerError as exc:
            print(exc, file=sys.stderr)
            self.status = "error"
            self._retry_at = time.monotonic() + RECONNECT_DELAY
        self._after_state_change()

    def stop(self) -> None:
        self.playing = False
        self.track = None
        self._retry_at = None
        self._play_started_at = None
        self._track_started_at = None
        self.player.stop()
        self.status = "idle"
        self._after_state_change()

    def toggle(self) -> None:
        self.stop() if self.playing else self.start()

    def _after_state_change(self) -> None:
        self.redraw()
        if self._tooltip_visible:
            self._show_tooltip()
        self._update_discord()

    def _update_discord(self) -> None:
        if not (self.discord.available and self.discord_enabled):
            return
        if not self.playing:
            self.discord.clear()
            return
        station = self.station["name"]
        status = self._status_text()

        # Song-Laufzeit: Discords eigene, live tickende Anzeige (start-Zeit-
        # stempel) - tickt clientseitig, ohne dass wir dafuer senden muessten.
        # Gesamtlaufzeit: minutengenauer Text an den Sendernamen angehaengt -
        # aendert sich ohnehin nur einmal pro Minute, das Dedup in
        # DiscordPresence.update() verhindert daher von selbst haeufigeres
        # Senden, ohne dass wir extra drosseln muessten.
        total = None
        if self._play_started_at is not None:
            total = discord_presence.format_duration(time.time() - self._play_started_at)

        # Manche Sender schicken als ICY-Titel den eigenen Namen - dann nicht doppeln.
        self.discord.update(
            station, None if status == station else status,
            total, self._track_started_at,
        )

    def set_volume(self, volume: int, *, show: bool = True) -> None:
        volume = config.clamp_volume(volume, self.volume)
        if volume != self.volume:
            self.volume = volume
            self.player.set_volume(volume)
            config.save_settings({"volume": volume})
        if show:
            self._volume_until = time.monotonic() + VOLUME_OVERLAY_SECONDS
        self.redraw()

    def select_station(self, index: int) -> None:
        valid = (0 <= index < len(self.stations)
                 or (index == MIXED and self._playlists())
                 or (index == FAVORITES and self.player.favorite_count()))
        if not valid or index == self.index:
            return
        self.index = index
        config.save_settings({"station": self.station["name"]})
        if self.playing:
            self.start()          # direkt auf den neuen Sender umschalten
        else:
            self._after_state_change()

    # ------------------------------------------------------------------ #
    # Fenster-Nachrichten
    # ------------------------------------------------------------------ #

    def _on_left_click(self, hwnd, msg, wparam, lparam):
        button = self._by_hwnd.get(hwnd)
        if button is not None and button.kind == "weather":
            self.weather.refresh()      # sofort neu abfragen
        elif button is not None and button.kind == "stocks":
            self._open_chart()
        else:
            self.toggle()
        return 0

    def _on_right_click(self, hwnd, msg, wparam, lparam):
        self._menu_anchor = hwnd
        self._hide_tooltip()
        self._show_menu()
        return 0

    def _on_mouse_move(self, hwnd, msg, wparam, lparam):
        if self._hover != hwnd:
            self._hover = hwnd
            self._hover_since = time.monotonic()
            winui.track_mouse_leave(hwnd)
            self.redraw()
        return 0

    def _on_mouse_leave(self, hwnd, msg, wparam, lparam):
        if self._hover == hwnd:
            self._hover = 0
            self._hide_tooltip()
            self.redraw()
        return 0

    def _on_hotkey(self, hwnd, msg, wparam, lparam):
        if not (self.playing and self.player.can_skip):
            return 0
        if wparam == HOTKEY_NEXT:
            self.player.skip()
        elif wparam == HOTKEY_PREVIOUS:
            self.player.previous()
        elif wparam == HOTKEY_FAVORITE:
            self._favorite_current()
        elif wparam == HOTKEY_REMOVE:
            self._remove_current()
        return 0

    def _sync_hotkey(self) -> None:
        """Belegt die Kuerzel nur, solange eine Playlist laeuft - sonst blieben
        die Tastenkombinationen (z. B. Strg+Pfeil = wortweise springen) in allen
        anderen Programmen dauerhaft wirkungslos."""
        if not self.host:
            return
        playlist = self.playing and config.is_mix(self.station) and not self._quitting
        for hotkey_id, hotkey in self._hotkeys.items():
            if not (playlist and hotkey is not None):
                self._hotkeys_failed.discard(hotkey_id)   # beim naechsten Start neu versuchen
                if hotkey_id in self._hotkeys_on:
                    winui.unregister_hotkey(self.host, hotkey_id)
                    self._hotkeys_on.discard(hotkey_id)
            elif hotkey_id not in self._hotkeys_on and hotkey_id not in self._hotkeys_failed:
                modifiers, key, label = hotkey
                if winui.register_hotkey(self.host, hotkey_id, modifiers, key):
                    self._hotkeys_on.add(hotkey_id)
                else:
                    self._hotkeys_failed.add(hotkey_id)   # nicht alle 250 ms erneut versuchen
                    print(f"Tastenkuerzel {label} ist schon belegt.", file=sys.stderr)

    def _hotkey_hint(self, hotkey_id: int) -> str:
        """Kuerzel rechtsbuendig im Menue - nur wenn es gerade belegt ist."""
        if hotkey_id in self._hotkeys_on:
            return "\t" + self._hotkeys[hotkey_id][2]
        return ""

    def _favorite_current(self) -> None:
        result = self.player.favorite_current()
        if result is None:
            return
        track, added = result
        if added:
            self.likes.like(track.url)
        self._flash("Zu Favoriten hinzugefügt" if added else "Schon in den Favoriten", track.title)
        self.redraw()       # Stern am Button sofort zeigen

    def _remove_current(self) -> None:
        result = self.player.remove_current()
        if result is None:
            return
        track, in_favorites, was_favorite = result
        if was_favorite:
            self.likes.unlike(track.url)
        if in_favorites:
            message = "Aus den Favoriten entfernt"
        elif was_favorite:
            message = "Aus Playlist und Favoriten entfernt"
        else:
            message = "Aus der Playlist entfernt"
        self._flash(message, track.title)
        self.track = None
        self._after_state_change()

    def _on_refresh_message(self, hwnd, msg, wparam, lparam):
        if self.stocks_enabled:
            self._sync_buttons()    # neuer Kurs oder Logo kann die Chip-Breite aendern
        self.redraw()
        if self._tooltip_visible:
            self._show_tooltip()
        return 0

    def _post_flash(self, title: str, text: str) -> None:
        """Von Hintergrund-Threads aufrufbar - gezeigt wird im Fenster-Thread."""
        self._flash_queue.append((title, text))
        if self.host:
            winui.post(self.host, WM_APP_FLASH)

    def _on_flash_message(self, hwnd, msg, wparam, lparam):
        while self._flash_queue:
            title, text = self._flash_queue.pop(0)
            self._flash(title, text)
        self._sync_likes_once()
        return 0

    def _sync_likes_once(self) -> None:
        """Nach der ersten Anmeldung alle bisherigen Favoriten liken."""
        if self.likes.needs_initial_sync:
            self.likes.sync_all(self.player.favorite_urls())

    def _on_wheel_message(self, hwnd, msg, wparam, lparam):
        self.set_volume(self.volume + (VOLUME_STEP if wparam else -VOLUME_STEP))
        return 0

    def _on_taskbar_created(self, hwnd, msg, wparam, lparam):
        # Explorer wurde neu gestartet - alle Buttons sind mit ihm gestorben.
        self.buttons.clear()
        self._by_hwnd.clear()
        self._hover = 0
        self._sync_buttons()
        return 0

    def _on_timer(self, hwnd, msg, wparam, lparam):
        if wparam == FADE_TIMER_ID:
            self._fade_step()
            return 0
        self._ticks += 1
        self._sync_hotkey()
        if self._ticks % SYNC_EVERY == 0:
            self._sync_buttons()

        symbol = self._stock_symbol() if self.stocks_enabled else None
        if symbol != self._stock_shown:     # Intervall abgelaufen: naechster Ticker
            first = self._stock_shown is None
            self._stock_shown = symbol
            if not first:
                self._start_fade()
            self._on_refresh_message(0, 0, 0, 0)

        if self._volume_until and time.monotonic() >= self._volume_until:
            self._volume_until = 0.0
            self.redraw()

        if self._flash_until and time.monotonic() >= self._flash_until:
            self._flash_until = 0.0
            if not self._hover:
                self._hide_tooltip()

        if (self._hover and not self._tooltip_visible
                and time.monotonic() - self._hover_since >= TOOLTIP_DELAY):
            self._show_tooltip()
        return 0

    def _on_destroy(self, hwnd, msg, wparam, lparam):
        win32gui.PostQuitMessage(0)
        return 0

    # ------------------------------------------------------------------ #
    # Kontextmenue
    # ------------------------------------------------------------------ #

    def _show_menu(self) -> None:
        menu = win32gui.CreatePopupMenu()
        win32gui.AppendMenu(
            menu, win32con.MF_STRING, ID_TOGGLE,
            "Pause" if self.playing else "Wiedergabe",
        )
        if self.playing and self.player.can_skip:
            win32gui.AppendMenu(
                menu, win32con.MF_STRING | (0 if self.player.can_go_back else win32con.MF_GRAYED),
                ID_PREVIOUS_TRACK, "Vorheriger Titel" + self._hotkey_hint(HOTKEY_PREVIOUS),
            )
            win32gui.AppendMenu(
                menu, win32con.MF_STRING, ID_NEXT_TRACK,
                "Nächster Titel" + self._hotkey_hint(HOTKEY_NEXT),
            )
            current = self.player.current_track()
            if current is not None:
                if self.player.is_favorite(current.url):
                    win32gui.AppendMenu(
                        menu, win32con.MF_STRING | win32con.MF_GRAYED | win32con.MF_CHECKED,
                        ID_FAVORITE_TRACK, "In den Favoriten",
                    )
                else:
                    win32gui.AppendMenu(
                        menu, win32con.MF_STRING, ID_FAVORITE_TRACK,
                        "Zu Favoriten hinzufügen" + self._hotkey_hint(HOTKEY_FAVORITE),
                    )
                if self.index == FAVORITES:
                    label = "Aus Favoriten entfernen"
                elif self.player.is_favorite(current.url):
                    label = "Aus Playlist und Favoriten entfernen"
                else:
                    label = "Aus Playlist entfernen"
                win32gui.AppendMenu(
                    menu, win32con.MF_STRING, ID_REMOVE_TRACK,
                    label + self._hotkey_hint(HOTKEY_REMOVE),
                )
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")

        for label, mixes in (("Live Sender", False), ("Playlists", True)):
            win32gui.AppendMenu(
                menu, win32con.MF_STRING | win32con.MF_POPUP,
                self._station_menu(mixes=mixes), label,
            )
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")

        # Laufender Titel: Linksklick sucht ihn auf YouTube, Rechtsklick kopiert
        # ihn (s. _on_menu_right_click). Reine Statusmeldungen (Verbinde,
        # Gestoppt ...) stehen nur im Tooltip, nicht im Menue.
        if self._current_title():
            win32gui.AppendMenu(menu, win32con.MF_STRING, ID_TITLE, self._status_text())
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(
            menu, win32con.MF_STRING | win32con.MF_POPUP, self._settings_menu(),
            "Einstellungen",
        )
        win32gui.AppendMenu(menu, win32con.MF_STRING, ID_QUIT, "Beenden")

        x, y = win32gui.GetCursorPos()
        self._menu_point = (x, y)
        anchor = self._by_hwnd.get(self._menu_anchor)
        if anchor is not None and win32gui.IsWindow(anchor.hwnd):
            y = win32gui.GetWindowRect(anchor.hwnd)[1]

        # Ohne Vordergrundfenster bleibt das Menue nach dem Klick daneben offen.
        win32gui.SetForegroundWindow(self.host)
        self._menu_handled = False
        try:
            command = win32gui.TrackPopupMenu(
                menu,
                # TPM_LEFTBUTTON: nur Linksklick waehlt aus - so kommt ein
                # Rechtsklick als WM_MENURBUTTONUP an (Titel kopieren).
                win32con.TPM_RETURNCMD | win32con.TPM_LEFTBUTTON
                | win32con.TPM_BOTTOMALIGN | win32con.TPM_LEFTALIGN,
                x, y, 0, self.host, None,
            )
        finally:
            win32gui.PostMessage(self.host, win32con.WM_NULL, 0, 0)
            win32gui.DestroyMenu(menu)

        if not self._menu_handled:
            self._handle_command(command)

    def _likes_menu(self, menu: int) -> None:
        """Eintraege fuer "Favoriten als YouTube-Likes"."""
        grayed = win32con.MF_STRING | win32con.MF_GRAYED
        if not self.likes.configured:
            win32gui.AppendMenu(menu, grayed, 0, "YouTube-Likes: client_secret*.json fehlt (README)")
        elif self.likes.logging_in:
            win32gui.AppendMenu(menu, grayed, 0, "YouTube-Anmeldung läuft im Browser …")
        elif not self.likes.connected:
            win32gui.AppendMenu(menu, win32con.MF_STRING, ID_YT_CONNECT, "Mit YouTube verbinden …")
        else:
            label = "Favoriten als YouTube-Likes"
            if self.likes.pending_count:
                label += f" ({self.likes.pending_count} ausstehend)"
            win32gui.AppendMenu(menu, grayed | win32con.MF_CHECKED, 0, label)
            win32gui.AppendMenu(menu, win32con.MF_STRING, ID_YT_DISCONNECT,
                                "YouTube-Verbindung trennen")

    def _devices_menu(self) -> int | None:
        """Untermenue mit den Ausgabegeraeten - ``None``, wenn das Backend
        (ffplay) keine Auswahl kann. Die Liste wird bei jedem Oeffnen neu
        gelesen, damit frisch angesteckte Geraete gleich auftauchen."""
        try:
            devices = self.player.audio_devices()
        except Exception as exc:    # noqa: BLE001 - ein Menue darf daran nicht scheitern
            print(f"Ausgabegeraete nicht lesbar: {exc}", file=sys.stderr)
            return None
        if devices is None:
            return None
        devices = sorted(devices, key=lambda d: d[1].lower())[:ID_DEVICE_MAX - 1]
        if self.audio_device and all(d != self.audio_device for d, _ in devices):
            name = self.audio_device_name or "Gewähltes Gerät"
            devices.append((self.audio_device, f"{name} (nicht verbunden)"))
        self._device_menu = [("", "Windows-Standard")] + devices
        menu = win32gui.CreatePopupMenu()
        for index, (device, name) in enumerate(self._device_menu):
            flags = win32con.MF_STRING
            if device == self.audio_device:
                flags |= win32con.MF_CHECKED
            win32gui.AppendMenu(menu, flags, ID_DEVICE_BASE + index, name.replace("&", "&&"))
            if index == 0 and len(self._device_menu) > 1:
                win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        return menu

    def _select_device(self, index: int) -> None:
        if not 0 <= index < len(self._device_menu):
            return
        device, name = self._device_menu[index]
        if name.endswith(" (nicht verbunden)"):
            name = self.audio_device_name
        self.audio_device = device
        self.audio_device_name = name if device else ""
        self.player.set_audio_device(device)
        config.save_settings({"audio_device": device,
                              "audio_device_name": self.audio_device_name})

    def _settings_menu(self) -> int:
        """Untermenue mit allen Ein/Aus-Optionen."""
        menu = win32gui.CreatePopupMenu()

        def option(command: int, label: str, checked: bool, enabled: bool = True) -> None:
            flags = win32con.MF_STRING
            if checked:
                flags |= win32con.MF_CHECKED
            if not enabled:
                flags |= win32con.MF_GRAYED
            win32gui.AppendMenu(menu, flags, command, label)

        devices = self._devices_menu()
        if devices:
            win32gui.AppendMenu(menu, win32con.MF_STRING | win32con.MF_POPUP, devices,
                                "Ausgabegerät")
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        option(ID_AUTOPLAY, "Beim Start automatisch abspielen", self.autoplay)
        if self.discord.available:
            option(ID_DISCORD_RPC, "Discord-Status anzeigen", self.discord_enabled)
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        option(ID_WEATHER, f"Temperatur anzeigen ({self.weather.location})",
               self.weather_enabled)
        win32gui.AppendMenu(menu, win32con.MF_STRING, ID_WEATHER_LOCATION, "Wetter-Ort ändern …")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        option(ID_STOCKS, "Aktienkurse anzeigen", self.stocks_enabled)
        win32gui.AppendMenu(menu, win32con.MF_STRING, ID_STOCKS_TICKERS, "Aktien-Ticker ändern …")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        if youtube_likes is not None:
            self._likes_menu(menu)
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")

        orders = win32gui.CreatePopupMenu()
        for index, order in enumerate(CHIP_ORDERS):
            flags = win32con.MF_STRING | (win32con.MF_CHECKED if order == self.chip_order else 0)
            label = "  ·  ".join(CHIP_NAMES[kind] for kind in order)
            win32gui.AppendMenu(orders, flags, ID_ORDER_BASE + index, label)
        win32gui.AppendMenu(
            menu, win32con.MF_STRING | win32con.MF_POPUP, orders,
            "Reihenfolge der Pills (von links nach rechts)",
        )
        return menu

    def _station_menu(self, mixes: bool) -> int:
        """Untermenue "Live Sender" (``mixes=False``) bzw. "Playlists": erst die
        Eintraege ohne Kategorie, dann ein Untermenue pro Kategorie, darunter
        Hinzufuegen und Verwalten."""
        menu = win32gui.CreatePopupMenu()
        # Ohne yt-dlp lassen sich Playlists nicht abspielen: Eintraege
        # ausgrauen und oben sagen, was fehlt.
        disabled = win32con.MF_GRAYED if mixes and not youtube_mix.ytdlp_available() else 0
        if disabled:
            win32gui.AppendMenu(menu, win32con.MF_STRING | win32con.MF_GRAYED, 0,
                                "yt-dlp.exe fehlt – Playlists sind aus")
            win32gui.AppendMenu(menu, win32con.MF_STRING, ID_GET_YTDLP,
                                "yt-dlp herunterladen …")
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")

        def append(target: int, index: int, station: dict) -> None:
            flags = win32con.MF_STRING | disabled
            if index == self.index:
                flags |= win32con.MF_CHECKED
            win32gui.AppendMenu(target, flags, ID_STATION_BASE + index, station["name"])

        items = [(i, s) for i, s in enumerate(self.stations) if config.is_mix(s) == mixes]
        if mixes:
            count = self.player.favorite_count()
            flags = (win32con.MF_STRING | disabled
                     | (win32con.MF_CHECKED if self.index == FAVORITES else 0))
            if count:
                label = f"{FAVORITES_NAME} ({count})"
            else:
                flags |= win32con.MF_GRAYED
                hotkey = self._hotkeys.get(HOTKEY_FAVORITE)
                hint = f" – {hotkey[2]} beim Hören" if hotkey else ""
                label = f"{FAVORITES_NAME} (leer{hint})"
            win32gui.AppendMenu(menu, flags, ID_FAVORITES, label)
            if len(items) > 1:
                flags = (win32con.MF_STRING | disabled
                         | (win32con.MF_CHECKED if self.index == MIXED else 0))
                win32gui.AppendMenu(menu, flags, ID_MIXED, "Mixed (alle Playlists)")
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        plain = [(i, s) for i, s in items if not s.get("category")]
        for index, station in plain:
            append(menu, index, station)

        categories = config.category_order([s for _, s in items])
        if plain and categories:
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        # Haekchen am Untermenue - nur in dem Menue, in dem der laufende Eintrag steht.
        current_category = (
            self.station.get("category") if config.is_mix(self.station) == mixes else None
        )
        for category in categories:
            sub = win32gui.CreatePopupMenu()
            for index, station in items:
                if station.get("category") == category:
                    append(sub, index, station)
            flags = win32con.MF_STRING | win32con.MF_POPUP
            if category == current_category:
                flags |= win32con.MF_CHECKED
            win32gui.AppendMenu(menu, flags, sub, category)

        if items:
            win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        if mixes:
            win32gui.AppendMenu(menu, win32con.MF_STRING, ID_ADD_PLAYLIST, "Playlist hinzufügen …")
            win32gui.AppendMenu(menu, win32con.MF_STRING, ID_MANAGE_PLAYLISTS, "Playlists verwalten …")
        else:
            win32gui.AppendMenu(menu, win32con.MF_STRING, ID_ADD_STATION, "Sender hinzufügen …")
            win32gui.AppendMenu(menu, win32con.MF_STRING, ID_MANAGE_STATIONS, "Sender verwalten …")
        return menu

    def _handle_command(self, command: int) -> None:
        if command == ID_TOGGLE:
            self.toggle()
        elif command == ID_NEXT_TRACK:
            self.player.skip()
        elif command == ID_PREVIOUS_TRACK:
            self.player.previous()
        elif command == ID_MIXED:
            self.select_station(MIXED)
        elif command == ID_FAVORITES:
            self.select_station(FAVORITES)
        elif command == ID_YT_CONNECT:
            self.likes.login()
            self._flash("YouTube-Anmeldung", "Browser geöffnet – bei Google anmelden und erlauben")
        elif command == ID_YT_DISCONNECT:
            self.likes.disconnect()
            self._flash("YouTube-Verbindung getrennt", "Favoriten werden nicht mehr geliked")
        elif command == ID_GET_YTDLP:
            try:
                os.startfile(youtube_mix.YTDLP_DOWNLOAD)   # offizielle Release-Seite
            except OSError as exc:
                print(f"Browser nicht geoeffnet: {exc}", file=sys.stderr)
        elif command == ID_FAVORITE_TRACK:
            self._favorite_current()
        elif command == ID_REMOVE_TRACK:
            self._remove_current()
        elif command == ID_QUIT:
            self.quit()
        elif command == ID_AUTOPLAY:
            self.autoplay = not self.autoplay
            config.save_settings({"autoplay": self.autoplay})
        elif command == ID_DISCORD_RPC:
            self.discord_enabled = not self.discord_enabled
            config.save_settings({"discord_rpc": self.discord_enabled})
            self._update_discord()
        elif command == ID_TITLE:
            self._search_title_on_youtube()
        elif command == ID_WEATHER:
            self.weather_enabled = not self.weather_enabled
            config.save_settings({"weather_enabled": self.weather_enabled})
            if self.weather_enabled:
                self.weather.start()
                self.weather.refresh()
            self._sync_buttons()
        elif ID_DEVICE_BASE <= command < ID_DEVICE_BASE + ID_DEVICE_MAX:
            self._select_device(command - ID_DEVICE_BASE)
        elif ID_ORDER_BASE <= command < ID_ORDER_BASE + len(CHIP_ORDERS):
            self.chip_order = list(CHIP_ORDERS[command - ID_ORDER_BASE])
            config.save_settings({"chip_order": self.chip_order})
            self._sync_buttons()
        elif command == ID_WEATHER_LOCATION:
            location_dialog.choose_location(
                0, self.weather.location, self._apply_location, near=self._menu_point,
            )
        elif command == ID_STOCKS:
            self.stocks_enabled = not self.stocks_enabled
            config.save_settings({"stocks_enabled": self.stocks_enabled})
            if self.stocks_enabled:
                self.stocks.start()
                self.stocks.refresh()
            self._sync_buttons()
        elif command == ID_STOCKS_TICKERS:
            stocks_dialog.edit_tickers(
                0, self.stocks.symbols, self.stocks_interval, self._apply_tickers,
                near=self._menu_point,
            )
        elif command in (ID_ADD_STATION, ID_ADD_PLAYLIST):
            station_editor.edit_stations(
                0, self.stations, self._apply_stations,
                mixes=command == ID_ADD_PLAYLIST, near=self._menu_point,
            )
        elif command in (ID_MANAGE_STATIONS, ID_MANAGE_PLAYLISTS):
            mixes = command == ID_MANAGE_PLAYLISTS
            station_editor.edit_stations(
                0, self.stations, self._apply_stations, mixes=mixes,
                select=self._preselect(mixes), near=self._menu_point,
            )
        elif ID_STATION_BASE <= command < ID_STATION_BASE + len(self.stations):
            self.select_station(command - ID_STATION_BASE)

    def _preselect(self, mixes: bool) -> int | None:
        """Eintrag, den "Verwalten" vorwaehlt: der laufende, wenn er zur Art
        (Live Sender / Playlist) passt, sonst der erste dieser Art."""
        if self.index >= 0 and config.is_mix(self.station) == mixes:
            return self.index
        return next(
            (i for i, s in enumerate(self.stations) if config.is_mix(s) == mixes), None
        )

    def _apply_tickers(self, symbols: list[str], interval: int) -> None:
        """Callback des Ticker-Dialogs."""
        self.stocks_interval = _clamp_interval(interval)
        self.stocks_enabled = True
        config.save_settings({
            "stocks_symbols": symbols,
            "stocks_interval": self.stocks_interval,
            "stocks_enabled": True,
        })
        self._stock_offset = 0
        self.stocks.set_symbols(symbols)
        self.stocks.start()
        self._sync_buttons()
        self.redraw()

    def _apply_location(self, name: str, latitude: float, longitude: float) -> None:
        """Callback des Wetter-Ort-Dialogs."""
        config.save_settings({
            "weather_location": name,
            "weather_latitude": latitude,
            "weather_longitude": longitude,
        })
        self.weather.set_location(latitude, longitude, name)
        if not self.weather_enabled:
            self.weather_enabled = True
            config.save_settings({"weather_enabled": True})
            self._sync_buttons()
        self.weather.start()
        self.redraw()

    def _apply_stations(self, stations: list[dict]) -> None:
        """Callback des Verwalten-Dialogs - jede Aenderung gilt sofort.

        Der aktuelle Sender wird zuerst ueber die URL wiedergefunden, damit
        eine Umbenennung die Auswahl nicht verwirft; gibt es auch den Namen
        nicht mehr, rueckt der erste Sender nach.
        """
        previous = self.station
        was_mixed = self.index == MIXED
        self.stations = stations
        config.save_stations(stations)

        if self.index == FAVORITES:
            index = FAVORITES   # Favoriten haengen nicht an der Senderliste
        elif was_mixed and self._playlists():
            index = MIXED       # bleibt "Mixed"; geaenderte Links starten unten neu
        else:
            index = next(
                (i for i, s in enumerate(stations) if s["url"] == previous["url"]), None
            )
            if index is None:
                index = config.resolve_station_index(stations, previous["name"])
            if index >= len(stations):
                index = NO_STATION      # letzter Sender wurde entfernt
        self.index = index
        config.save_settings({"station": self.station["name"]})

        if self.playing and self.station["url"] != previous["url"]:
            self.start()    # laufender Sender wurde geaendert oder entfernt
        else:
            self._after_state_change()

    # ------------------------------------------------------------------ #
    # Mausrad
    # ------------------------------------------------------------------ #

    def _on_wheel(self, x: int, y: int, delta: int) -> bool:
        """Callback des Hooks - laeuft im Eingabepfad, muss sofort zurueck."""
        for button in list(self._by_hwnd.values()):
            if button.kind != "radio" or not win32gui.IsWindow(button.hwnd):
                continue
            left, top, right, bottom = win32gui.GetWindowRect(button.hwnd)
            if left <= x < right and top <= y < bottom:
                winui.post(self.host, WM_APP_WHEEL, 1 if delta > 0 else 0, 0)
                return True   # schlucken, damit die Taskleiste nichts mitbekommt
        return False

    # ------------------------------------------------------------------ #
    # Watchdog
    # ------------------------------------------------------------------ #

    def _watchdog(self) -> None:
        while not self._stop_event.wait(POLL_SECONDS):
            if not self.playing:
                continue

            changed = False
            # VLC uebernimmt die Lautstaerke erst, wenn das Audio-Output steht.
            self.player.set_volume(self.volume)

            if self.player.is_alive():
                self._retry_at = None
                if self.status != "playing":
                    self.status = "playing"
                    changed = True
                if self.player.supports_metadata:
                    track = self.player.now_playing()
                    if track != self.track:
                        self.track = track
                        self._track_started_at = time.time()
                        changed = True
            else:
                if self.status != "error":
                    self.status = "error"
                    self.track = None
                    changed = True
                now = time.monotonic()
                if self._retry_at is None:
                    self._retry_at = now + RECONNECT_DELAY
                elif now >= self._retry_at:
                    try:
                        self.player.play(self.station["url"])
                        self.player.set_volume(self.volume)
                        self.status = "buffering"
                        self._retry_at = None
                    except PlayerError:
                        self._retry_at = now + RECONNECT_DELAY
                    changed = True

            # Laeuft unabhaengig von "changed" mit: Titel- und Minutenwechsel
            # sollen ankommen, den Rest (Dedup, Reconnect) regelt der
            # Discord-Worker selbst.
            self._update_discord()

            if changed and self.host:
                winui.post(self.host, WM_APP_REFRESH)

    # ------------------------------------------------------------------ #
    # Start / Ende
    # ------------------------------------------------------------------ #

    def quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self._stop_event.set()
        if self.host:
            winui.kill_timer(self.host, TIMER_ID)
            winui.kill_timer(self.host, FADE_TIMER_ID)
            self._sync_hotkey()     # gibt das Tastenkuerzel frei
        if self._hook:
            self._hook.close()
        self.player.release()
        self.discord.close()
        self.weather.stop()
        self.stocks.stop()
        self.likes.stop()

        windows = [b.hwnd for b in self.buttons.values()] + [self.tooltip, self.host]
        self.buttons.clear()
        self._by_hwnd.clear()
        for hwnd in windows:
            if hwnd and win32gui.IsWindow(hwnd):
                win32gui.DestroyWindow(hwnd)
        win32gui.PostQuitMessage(0)

    def run(self) -> int:
        winui.set_dpi_aware()
        self._create_host()
        self._create_tooltip()
        self._sync_buttons()

        if not self.buttons:
            print(
                "Keine Taskleiste gefunden - die Buttons entstehen, sobald eine da ist.",
                file=sys.stderr,
            )

        try:
            self._hook = winui.WheelHook(self._on_wheel)
        except OSError as exc:
            print(f"{exc} - Lautstaerke per Mausrad ist deaktiviert.", file=sys.stderr)

        winui.set_timer(self.host, TIMER_ID, TIMER_MS)
        threading.Thread(target=self._watchdog, name="watchdog", daemon=True).start()
        if self.weather_enabled:
            self.weather.start()
        if self.stocks_enabled:
            self.stocks.start()
        self.likes.start()          # holt offene Likes nach - tut nichts ohne client_secret.json
        self._sync_likes_once()

        if self.autoplay:
            self.start()

        win32gui.PumpMessages()
        return 0


def _fatal(message: str) -> int:
    """Als EXE gibt es keine Konsole - dann muss ein Dialog her."""
    print(message, file=sys.stderr)
    if getattr(sys, "frozen", False):
        win32api.MessageBox(
            0, message, "taskbar-radio",
            win32con.MB_OK | win32con.MB_ICONERROR,
        )
    return 1


def _claim_single_instance() -> bool:
    """False, wenn schon eine Instanz laeuft.

    Ohne das erzeugt ein zweiter Start weitere Buttons auf jeder Taskleiste.
    Das Handle wird bewusst nicht geschlossen - es soll bis Prozessende leben.
    """
    global _instance_mutex
    _instance_mutex = win32event.CreateMutex(None, False, SINGLE_INSTANCE_MUTEX)
    return win32api.GetLastError() != winerror.ERROR_ALREADY_EXISTS


_instance_mutex = None


def _setup_logging() -> None:
    """Als EXE gibt es keine Konsole - Fehler landen sonst im Nichts.

    Schreibt stderr in TaskbarRadio.log neben der EXE (bei jedem Start neu)
    und laesst faulthandler bei einem Absturz auf C-Ebene den Python-Stack
    dorthin schreiben.
    """
    if not getattr(sys, "frozen", False):
        return
    try:
        log = open(config.BASE_DIR / "TaskbarRadio.log", "w", encoding="utf-8", buffering=1)
    except OSError:
        return
    sys.stderr = log
    if sys.stdout is None:
        sys.stdout = log
    faulthandler.enable(file=log, all_threads=True)
    print(time.strftime("%Y-%m-%d %H:%M:%S"), "TaskbarRadio gestartet", file=log)


def main() -> int:
    _setup_logging()
    if not _claim_single_instance():
        return 0        # laeuft bereits - der Button ist schon da
    try:
        app = RadioTaskbar()
    except PlayerError as exc:
        return _fatal(str(exc))
    return app.run()


if __name__ == "__main__":
    raise SystemExit(main())
