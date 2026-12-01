"""Webradio als Play/Pause-Button im Windows-Infobereich (Systray).

Bedienung
---------
* Linksklick auf das Icon  -> Wiedergabe starten / stoppen
* Rechtsklick              -> Live Sender, Playlists, Lautstaerke, Beenden

Da es sich um einen Livestream handelt, ist "Pause" ein echtes Stoppen:
beim naechsten Start laeuft der Sender wieder live weiter, nicht ab der
Pausenstelle.

Start:  pythonw radio_tray.py       (oder start-radio.bat)
"""

from __future__ import annotations

import sys
import threading
import time

import pystray
from pystray import Menu, MenuItem

import config
import discord_presence
import station_editor
import tray_icons
from player import PlayerError, create_player

POLL_SECONDS = 1.0        # Takt des Watchdogs - u. a. Erkennung von Songwechseln
RECONNECT_DELAY = 4.0     # Wartezeit nach Verbindungsabriss
TOOLTIP_LIMIT = 120       # Windows kappt den Tooltip bei 127 Zeichen

VOLUME_STEPS = (0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100)


class RadioTray:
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

        self.discord = discord_presence.DiscordPresence(
            settings.get("discord_client_id", ""),
            name=settings.get("discord_name", ""),
            large_image=settings.get("discord_large_image", ""),
        )
        self.discord_enabled = bool(settings.get("discord_rpc", True))

        self.playing = False          # gewuenschter Zustand (vom Nutzer gesetzt)
        self.status = "idle"          # tatsaechlicher Zustand fuers Icon
        self.track: str | None = None
        self._retry_at: float | None = None
        self._stop_event = threading.Event()

        self._play_started_at: float | None = None   # Wiedergabe insgesamt
        self._track_started_at: float | None = None  # aktueller Song/Sender

        self.icon = pystray.Icon(
            "taskbar-radio",
            icon=tray_icons.icon_for("idle"),
            title="Webradio",
            menu=self._build_menu(),
        )

    # ------------------------------------------------------------------ #
    # Hilfen
    # ------------------------------------------------------------------ #

    @property
    def station(self) -> dict:
        if not 0 <= self.index < len(self.stations):
            return {"name": "Kein Sender", "url": ""}
        return self.stations[self.index]

    def save_settings(self) -> None:
        config.save_settings({
            "station": self.station["name"],
            "volume": self.volume,
            "autoplay": self.autoplay,
        })

    # ------------------------------------------------------------------ #
    # Wiedergabe
    # ------------------------------------------------------------------ #

    def start(self) -> None:
        if not self.station["url"]:     # noch keine Sender eingerichtet
            return
        self.playing = True
        self.track = None
        self._retry_at = None
        # Gesamtzeit laeuft ueber Senderwechsel hinweg weiter - nur ein
        # echter Neustart aus dem gestoppten Zustand setzt sie zurueck.
        if self._play_started_at is None:
            self._play_started_at = time.time()
        self._track_started_at = time.time()
        try:
            self.player.play(self.station["url"])
            self.player.set_volume(self.volume)
            self.status = "buffering"
        except PlayerError as exc:
            print(exc, file=sys.stderr)
            self.status = "error"
            self._retry_at = time.monotonic() + RECONNECT_DELAY
        self.refresh()

    def stop(self) -> None:
        self.playing = False
        self.track = None
        self._retry_at = None
        self._play_started_at = None
        self._track_started_at = None
        self.player.stop()
        self.status = "idle"
        self.refresh()

    def toggle(self) -> None:
        self.stop() if self.playing else self.start()

    # ------------------------------------------------------------------ #
    # Menue
    # ------------------------------------------------------------------ #

    def _build_menu(self) -> Menu:
        return Menu(
            MenuItem(
                lambda item: "Pause" if self.playing else "Wiedergabe",
                self._on_toggle,
                default=True,           # Linksklick aufs Icon loest das aus
            ),
            MenuItem(
                "Nächster Titel",
                self._on_next,
                visible=lambda item: self.playing and self.player.can_skip,
            ),
            Menu.SEPARATOR,
            MenuItem("Live Sender", Menu(self._station_items(mixes=False))),
            MenuItem("Playlists", Menu(self._station_items(mixes=True))),
            MenuItem("Lautstärke", Menu(self._volume_items)),
            Menu.SEPARATOR,
            MenuItem(lambda item: self._status_line(), None, enabled=False),
            Menu.SEPARATOR,
            MenuItem(
                "Beim Start automatisch abspielen",
                self._on_toggle_autoplay,
                checked=lambda item: self.autoplay,
            ),
            MenuItem(
                "Discord-Status anzeigen",
                self._on_toggle_discord,
                checked=lambda item: self.discord_enabled,
                visible=lambda item: self.discord.available,
            ),
            MenuItem("Beenden", self._on_quit),
        )

    def _station_items(self, mixes: bool):
        """Eintraege von "Live Sender" (``mixes=False``) bzw. "Playlists"."""
        def items():
            group = [(i, s) for i, s in enumerate(self.stations) if config.is_mix(s) == mixes]
            for i, station in group:
                if not station.get("category"):
                    yield self._station_item(i, station)
            for category in config.category_order([s for _, s in group]):
                yield MenuItem(category, Menu(self._category_items(category, mixes)))
            if group:
                yield Menu.SEPARATOR
            if mixes:
                yield MenuItem("Playlist hinzufügen …", self._on_add_playlist)
                yield MenuItem("Playlists verwalten …", self._on_manage_playlists)
            else:
                yield MenuItem("Sender verwalten …", self._on_manage)
        return items

    def _station_item(self, index: int, station: dict) -> MenuItem:
        return MenuItem(
            station["name"],
            self._make_station_action(index),
            checked=self._make_station_check(index),
            radio=True,
        )

    def _category_items(self, category: str, mixes: bool):
        def items():
            for i, station in enumerate(self.stations):
                if station.get("category") == category and config.is_mix(station) == mixes:
                    yield self._station_item(i, station)
        return items

    def _make_station_action(self, index: int):
        def action(icon, item):
            if index == self.index:
                return
            self.index = index
            self.save_settings()
            if self.playing:
                self.start()        # direkt auf den neuen Sender umschalten
            else:
                self.refresh()
        return action

    def _make_station_check(self, index: int):
        return lambda item: index == self.index

    def _volume_items(self):
        for level in VOLUME_STEPS:
            yield MenuItem(
                f"{level} %",
                self._make_volume_action(level),
                checked=self._make_volume_check(level),
                radio=True,
            )

    def _make_volume_action(self, level: int):
        def action(icon, item):
            self.volume = level
            self.player.set_volume(level)
            self.save_settings()
            self.refresh()
        return action

    def _make_volume_check(self, level: int):
        return lambda item: level == self.volume

    def _status_line(self) -> str:
        if not self.playing:
            return "Gestoppt"
        if self.status == "error":
            return self.player.problem or "Keine Verbindung – neuer Versuch läuft …"
        if self.status == "buffering":
            return "Verbinde …"
        return self.track or "Läuft"

    # ------------------------------------------------------------------ #
    # Callbacks
    # ------------------------------------------------------------------ #

    def _on_toggle(self, icon, item) -> None:
        self.toggle()

    def _on_next(self, icon, item) -> None:
        self.player.skip()

    def _on_manage(self, icon, item) -> None:
        station_editor.edit_stations(
            0, self.stations, self._apply_stations, self._preselect(False), mixes=False
        )

    def _on_manage_playlists(self, icon, item) -> None:
        station_editor.edit_stations(
            0, self.stations, self._apply_stations, self._preselect(True), mixes=True
        )

    def _on_add_playlist(self, icon, item) -> None:
        station_editor.edit_stations(0, self.stations, self._apply_stations, mixes=True)

    def _preselect(self, mixes: bool) -> int | None:
        """Eintrag, den "Verwalten" vorwaehlt: der laufende, wenn er zur Art
        (Live Sender / Playlist) passt, sonst der erste dieser Art."""
        if config.is_mix(self.station) == mixes:
            return self.index
        return next(
            (i for i, s in enumerate(self.stations) if config.is_mix(s) == mixes), None
        )

    def _apply_stations(self, stations: list[dict]) -> None:
        """Callback des Verwalten-Dialogs - jede Aenderung gilt sofort."""
        previous = self.station
        self.stations = stations
        config.save_stations(stations)

        # Aktuellen Sender ueber die URL wiederfinden (ueberlebt Umbenennen).
        index = next(
            (i for i, s in enumerate(stations) if s["url"] == previous["url"]), None
        )
        if index is None:
            index = config.resolve_station_index(stations, previous["name"])
        self.index = index
        self.save_settings()

        if self.playing and self.station["url"] != previous["url"]:
            self.start()    # laufender Sender wurde geaendert oder entfernt
        else:
            self.refresh()

    def _on_toggle_autoplay(self, icon, item) -> None:
        self.autoplay = not self.autoplay
        self.save_settings()
        self.refresh()

    def _on_toggle_discord(self, icon, item) -> None:
        self.discord_enabled = not self.discord_enabled
        config.save_settings({"discord_rpc": self.discord_enabled})
        self.refresh()

    def _on_quit(self, icon, item) -> None:
        self._stop_event.set()
        self.player.release()
        self.discord.close()
        icon.stop()

    # ------------------------------------------------------------------ #
    # Darstellung + Watchdog
    # ------------------------------------------------------------------ #

    def refresh(self) -> None:
        self.icon.icon = tray_icons.icon_for(self.status)
        station, status = self.station["name"], self._status_line()
        # Manche Sender schicken als ICY-Titel den eigenen Namen - dann nicht doppeln.
        tooltip = station if status == station else f"{station}\n{status}"
        self.icon.title = tooltip[:TOOLTIP_LIMIT]
        try:
            self.icon.update_menu()
        except Exception:
            pass  # Menue existiert erst, wenn das Icon sichtbar ist
        self._update_discord()

    def _update_discord(self) -> None:
        if not (self.discord.available and self.discord_enabled):
            return
        if not self.playing:
            self.discord.clear()
            return
        station = self.station["name"]
        status = self._status_line()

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

    def _watchdog(self) -> None:
        """Haelt Lautstaerke, Titelanzeige und Reconnect am Laufen."""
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

            # Laeuft unabhaengig von "changed" mit, damit eine erst spaeter
            # gestartete Discord-App die Verbindung selbst nachholt.
            self._update_discord()

            if changed:
                self.refresh()

    def _on_ready(self, icon) -> None:
        icon.visible = True
        threading.Thread(target=self._watchdog, name="watchdog", daemon=True).start()
        if self.autoplay:
            self.start()
        else:
            self.refresh()

    def run(self) -> None:
        self.icon.run(setup=self._on_ready)


def main() -> int:
    try:
        RadioTray().run()
    except PlayerError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
