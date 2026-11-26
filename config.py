"""Senderliste und persistente Einstellungen.

Gemeinsam genutzt von ``radio_taskbar.py`` (Taskleisten-Button) und
``radio_tray.py`` (Infobereich-Fallback), damit beide dieselbe
``settings.json`` sehen.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import youtube_mix


def _base_dir() -> Path:
    """Ordner fuer stations.json und settings.json.

    Als EXE liegt der Programmcode in einem temporaeren Entpackordner, der beim
    Beenden geloescht wird. Die Konfiguration gehoert daher neben die EXE.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _bundled_dir() -> Path | None:
    """Entpackordner der EXE (PyInstaller) - sonst ``None``."""
    meipass = getattr(sys, "_MEIPASS", None)
    return Path(meipass) if meipass else None


BASE_DIR = _base_dir()
STATIONS_FILE = BASE_DIR / "stations.json"
SETTINGS_FILE = BASE_DIR / "settings.json"
# Titellisten der YouTube-Playlists - darf jederzeit geloescht werden.
PLAYLIST_CACHE_FILE = BASE_DIR / "playlist_cache.json"
# Favoriten und aus Playlists entfernte Titel - von Hand editierbar.
PLAYLIST_EDITS_FILE = BASE_DIR / "playlist_edits.json"

# Ohne settings.json startet die App mit sunshine live Trance und spielt sofort.
DEFAULT_SETTINGS = {
    "station": "sunshine live - Trance",
    "volume": 80,
    "autoplay": True,
    "backend": "auto",
    # Tastenkuerzel fuer "Naechster Titel" - gilt systemweit, aber nur solange
    # eine Playlist laeuft. Aufbau: ctrl/alt/shift/win + Taste, z. B.
    # "ctrl+alt+right"; leer = aus.
    "hotkey_next_track": "ctrl+right",
    "hotkey_previous_track": "ctrl+left",    # zuletzt gespielter Titel
    "hotkey_favorite_track": "ctrl+up",      # laufenden Titel zu den Favoriten
    "hotkey_remove_track": "ctrl+down",      # laufenden Titel aus der Playlist entfernen
    "discord_client_id": "",
    "discord_rpc": True,
    # Optional: Anzeigename im Discord-Status ("Hoert <Name> zu"); leer =
    # Name der Discord-Anwendung. Bild: Asset-Schluessel aus dem Developer-
    # Portal (Rich Presence -> Art Assets) oder eine https-URL; leer = App-Icon.
    "discord_name": "",
    "discord_large_image": "",
    # Temperatur-Chip links neben dem Radio-Button (Daten: Open-Meteo).
    "weather_enabled": True,
    "weather_location": "Berlin",
    "weather_latitude": 52.5244,
    "weather_longitude": 13.4105,
    # "chip_order": Reihenfolge der Pills von links nach rechts, z. B.
    # ["stocks", "radio", "weather"] - wird ueber das Menue gesetzt. Fehlt der
    # Eintrag, gilt Aktien, Wetter, Radio.
    # Kurs-Chip: Yahoo-Finance-Ticker, die im Intervall (Sekunden) durchwechseln.
    # Voreingestellt: Apple, Microsoft, SAP (Xetra) - nur Beispiele.
    "stocks_enabled": True,
    "stocks_symbols": ["AAPL", "MSFT", "SAP.DE"],
    "stocks_interval": 8,
}

FALLBACK_STATIONS = [
    {
        "name": "sunshine live - Trance",
        "url": "https://stream.sunshine-live.de/trance/mp3-192/stream.sunshine-live.de/play.m3u",
    }
]


def _stations_path() -> Path:
    """Legt beim ersten EXE-Start eine editierbare Kopie neben der EXE an."""
    if STATIONS_FILE.is_file():
        return STATIONS_FILE

    bundled = _bundled_dir()
    if bundled is None:
        return STATIONS_FILE

    source = bundled / "stations.json"
    if not source.is_file():
        return STATIONS_FILE
    try:
        shutil.copyfile(source, STATIONS_FILE)
        return STATIONS_FILE
    except OSError:
        return source          # z. B. schreibgeschuetzter Ordner


def make_station(name: str, url: str | None = None, sources: list[str] | None = None,
                 category: str | None = None) -> dict:
    """Baut einen Senderlisten-Eintrag.

    Ein Sender hat eine ``url``; ein YouTube-Mix stattdessen eine Liste
    ``sources`` mit Playlist-Links. Damit der Rest der App beide gleich
    behandeln kann, bekommt ein Mix zusaetzlich eine abgeleitete ``url``
    (siehe ``youtube_mix``) - gespeichert werden nur die ``sources``.
    """
    station = {"name": name}
    if sources:
        station["sources"] = list(sources)
        station["url"] = youtube_mix.mix_url(sources)
    else:
        station["url"] = url
    if category:
        station["category"] = category
    return station


def is_mix(station: dict) -> bool:
    return "sources" in station


def load_stations() -> list[dict]:
    """Liest stations.json; faellt bei Fehlern auf Trance zurueck.

    Jeder Sender kann optional eine ``category`` tragen - die Menues gruppieren
    danach. Sender ohne Kategorie stehen direkt im Sender-Menue. Statt ``url``
    darf ein Eintrag ``sources`` tragen: eine Liste von YouTube-Playlist-Links,
    die zufaellig gemischt abgespielt werden.
    """
    try:
        data = json.loads(_stations_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [dict(s) for s in FALLBACK_STATIONS]
    except (OSError, json.JSONDecodeError) as exc:
        print(f"stations.json unlesbar ({exc}) - nutze Standardsender.", file=sys.stderr)
        return [dict(s) for s in FALLBACK_STATIONS]

    stations = []
    for entry in data.get("stations", []):
        if not (isinstance(entry, dict) and entry.get("name")):
            continue
        category = str(entry.get("category") or "").strip() or None
        raw_sources = entry.get("sources")
        if isinstance(raw_sources, list):
            sources = [str(s).strip() for s in raw_sources if str(s).strip()]
            if sources:
                stations.append(make_station(str(entry["name"]), sources=sources,
                                             category=category))
            continue
        if entry.get("url"):
            stations.append(make_station(str(entry["name"]), url=str(entry["url"]),
                                         category=category))
    return stations or [dict(s) for s in FALLBACK_STATIONS]


_STATIONS_HINT = (
    "Reihenfolge = Reihenfolge im Menue. 'category' ist optional und gruppiert "
    "den Sender in einem Untermenue. .m3u/.pls-Playlists sind erlaubt und "
    "werden bei jedem Start neu aufgeloest. Statt 'url' kann ein Eintrag "
    "'sources' tragen - eine Liste von YouTube-Playlist-Links, die in "
    "zufaelliger Reihenfolge abgespielt werden."
)


def save_stations(stations: list[dict]) -> None:
    """Schreibt die Senderliste dorthin zurueck, wo sie auch gelesen wird."""
    entries = []
    for station in stations:
        entry = {"name": station["name"]}
        if is_mix(station):
            entry["sources"] = station["sources"]
        else:
            entry["url"] = station["url"]
        if station.get("category"):
            entry["category"] = station["category"]
        entries.append(entry)
    data = {"_hinweis": _STATIONS_HINT, "stations": entries}
    try:
        _stations_path().write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    except OSError as exc:
        print(f"Senderliste nicht gespeichert: {exc}", file=sys.stderr)


def category_order(stations: list[dict]) -> list[str]:
    """Alle Kategorien in der Reihenfolge ihres ersten Auftretens."""
    order: list[str] = []
    for station in stations:
        category = station.get("category")
        if category and category not in order:
            order.append(category)
    return order


def load_settings() -> dict:
    settings = dict(DEFAULT_SETTINGS)
    try:
        stored = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return settings
    if isinstance(stored, dict):
        settings.update(stored)
    return settings


def save_settings(values: dict) -> None:
    """Schreibt die uebergebenen Werte ueber den bestehenden Stand."""
    settings = load_settings()
    settings.update(values)
    try:
        SETTINGS_FILE.write_text(
            json.dumps(settings, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    except OSError as exc:
        print(f"Einstellungen nicht gespeichert: {exc}", file=sys.stderr)


def resolve_station_index(stations: list[dict], stored) -> int:
    """Gespeicherter Sender kann Name (bevorzugt) oder Index sein."""
    if isinstance(stored, str):
        for index, station in enumerate(stations):
            if station["name"] == stored:
                return index
    elif isinstance(stored, int) and 0 <= stored < len(stations):
        return stored
    return 0


def clamp_volume(value, fallback: int = 80) -> int:
    try:
        return max(0, min(100, int(value)))
    except (TypeError, ValueError):
        return fallback
