"""Aktuelle Temperatur fuer einen festen Ort - Datenquelle Open-Meteo.

Open-Meteo (https://open-meteo.com) ist kostenlos und braucht keinen
API-Schluessel; die Daten kommen alle 15 Minuten neu. Wir fragen alle zehn
Minuten in einem eigenen Thread ab, damit die Oberflaeche nie auf das Netz
wartet. Ohne Verbindung bleibt der letzte Wert stehen und der Chip zeigt
einen Strich, sobald der Wert zu alt ist.

Ort und Koordinaten stehen in ``settings.json`` (``weather_location``,
``weather_latitude``, ``weather_longitude``); voreingestellt ist Berlin.
"""

from __future__ import annotations

import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

REFRESH_SECONDS = 600.0     # Abfragetakt
RETRY_SECONDS = 60.0        # nach einem Fehler frueher nachfragen
STALE_SECONDS = 3600.0      # aelter als eine Stunde -> lieber Strich als falsche Zahl
TIMEOUT_SECONDS = 10.0

API = "https://api.open-meteo.com/v1/forecast"
GEOCODING_API = "https://geocoding-api.open-meteo.com/v1/search"

# WMO-Wettercodes, wie Open-Meteo sie liefert.
_WMO = {
    0: "Klar", 1: "Überwiegend klar", 2: "Teils bewölkt", 3: "Bedeckt",
    45: "Nebel", 48: "Reifnebel",
    51: "Leichter Sprühregen", 53: "Sprühregen", 55: "Starker Sprühregen",
    56: "Gefrierender Sprühregen", 57: "Starker gefrierender Sprühregen",
    61: "Leichter Regen", 63: "Regen", 65: "Starker Regen",
    66: "Gefrierender Regen", 67: "Starker gefrierender Regen",
    71: "Leichter Schneefall", 73: "Schneefall", 75: "Starker Schneefall",
    77: "Schneegriesel",
    80: "Leichte Regenschauer", 81: "Regenschauer", 82: "Heftige Regenschauer",
    85: "Leichte Schneeschauer", 86: "Starke Schneeschauer",
    95: "Gewitter", 96: "Gewitter mit Hagel", 99: "Gewitter mit starkem Hagel",
}


def describe(code: int | None) -> str:
    return _WMO.get(code, "") if code is not None else ""


def icon_for(code: int | None, is_day: bool = True) -> str | None:
    """Symbolname fuer den Chip: sun, moon, partly, cloud, fog, rain, snow, storm."""
    if code is None:
        return None
    if code in (0, 1):          # klar / ueberwiegend klar -> Sonne bzw. Mond
        return "sun" if is_day else "moon"
    if code == 2:               # teils bewoelkt
        return "partly" if is_day else "cloud"
    if code == 3:
        return "cloud"
    if code in (45, 48):
        return "fog"
    if 51 <= code <= 67 or 80 <= code <= 82:
        return "rain"
    if 71 <= code <= 77 or code in (85, 86):
        return "snow"
    if code >= 95:
        return "storm"
    return "cloud"


def search_locations(query: str, count: int = 10) -> list[dict]:
    """Ortssuche ueber Open-Meteo; jeder Treffer hat name, label, latitude,
    longitude. ``name`` ist die kurze Bezeichnung fuer die Anzeige im Chip,
    ``label`` die ausfuehrliche fuer die Trefferliste. Wirft bei Netzfehlern."""
    params = urllib.parse.urlencode({
        "name": query.strip(), "count": count, "language": "de", "format": "json",
    })
    request = urllib.request.Request(
        f"{GEOCODING_API}?{params}", headers={"User-Agent": "taskbar-radio"},
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        data = json.loads(response.read().decode("utf-8"))

    places = []
    for entry in data.get("results", []) or []:
        try:
            name = str(entry["name"])
            latitude, longitude = float(entry["latitude"]), float(entry["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        region = str(entry.get("admin1") or "")
        country = str(entry.get("country") or "")
        parts = [name] + [x for x in (region, country) if x and x not in name]
        label = ", ".join(parts) + f"   ({latitude:.2f}, {longitude:.2f})"
        short = name if not region or region in name else f"{name} ({region})"
        places.append({"name": short, "label": label,
                       "latitude": latitude, "longitude": longitude})
    return places


class Weather:
    def __init__(self, latitude: float, longitude: float, location: str,
                 on_update=None) -> None:
        self.latitude = float(latitude)
        self.longitude = float(longitude)
        self.location = location or "Wetter"
        self._on_update = on_update

        self._lock = threading.Lock()
        self._temperature: float | None = None
        self._code: int | None = None
        self._is_day = True
        self._observed: str | None = None      # Beobachtungszeit laut API ("10:15")
        self._fetched_at: float | None = None  # time.monotonic() des letzten Erfolgs
        self._error: str | None = None

        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ #
    # Steuerung
    # ------------------------------------------------------------------ #

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._worker, name="weather", daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def refresh(self) -> None:
        """Sofort neu abfragen (z. B. nach einem Klick auf den Chip)."""
        self._wake.set()

    def set_location(self, latitude: float, longitude: float, location: str) -> None:
        """Wechselt den Ort; alte Werte gelten sofort als ungueltig."""
        with self._lock:
            self.latitude = float(latitude)
            self.longitude = float(longitude)
            self.location = location or "Wetter"
            self._fetched_at = None
            self._error = None
        self.refresh()

    # ------------------------------------------------------------------ #
    # Anzeige
    # ------------------------------------------------------------------ #

    @property
    def temperature(self) -> float | None:
        """Aktuelle Temperatur in Grad Celsius - ``None`` ohne frische Daten."""
        with self._lock:
            if self._fetched_at is None:
                return None
            if time.monotonic() - self._fetched_at > STALE_SECONDS:
                return None
            return self._temperature

    def icon(self) -> str | None:
        """Symbolname fuer den Chip - ``None`` ohne frische Daten."""
        if self.temperature is None:
            return None
        with self._lock:
            return icon_for(self._code, self._is_day)

    def label(self) -> str:
        """Kurztext fuer den Chip: "18°", "-3°" oder "–"."""
        temperature = self.temperature
        if temperature is None:
            return "–"
        value = int(round(temperature))
        return f"{value}°"

    def lines(self) -> tuple[str, str]:
        """(Titel, Untertitel) fuer die Sprechblase."""
        with self._lock:
            temperature, code = self._temperature, self._code
            observed, error, fetched = self._observed, self._error, self._fetched_at
        if fetched is None:
            detail = "Keine Wetterdaten" + (f" – {error}" if error else " – lade …")
            return self.location, detail
        parts = [f"{temperature:.1f} °C".replace(".", ",")]
        if describe(code):
            parts.append(describe(code))
        if observed:
            parts.append(f"Stand {observed}")
        if error:
            parts.append("offline")
        return self.location, " · ".join(parts)

    # ------------------------------------------------------------------ #
    # Intern
    # ------------------------------------------------------------------ #

    def _worker(self) -> None:
        while not self._stop.is_set():
            wait = REFRESH_SECONDS if self._fetch() else RETRY_SECONDS
            if self._on_update is not None:
                try:
                    self._on_update()
                except Exception:
                    pass
            self._wake.wait(wait)
            self._wake.clear()

    def _fetch(self) -> bool:
        query = urllib.parse.urlencode({
            "latitude": f"{self.latitude:.4f}",
            "longitude": f"{self.longitude:.4f}",
            "current": "temperature_2m,weather_code,is_day",
            "timezone": "auto",
        })
        request = urllib.request.Request(
            f"{API}?{query}", headers={"User-Agent": "taskbar-radio"},
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                data = json.loads(response.read().decode("utf-8"))
            current = data["current"]
            temperature = float(current["temperature_2m"])
            code = current.get("weather_code")
            is_day = current.get("is_day", 1) != 0
            observed = str(current.get("time", ""))[-5:] or None
        except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as exc:
            message = getattr(exc, "reason", None) or exc
            print(f"Wetter nicht abgerufen: {message}", file=sys.stderr)
            with self._lock:
                self._error = str(message)
            return False

        with self._lock:
            self._temperature = temperature
            self._code = int(code) if code is not None else None
            self._is_day = is_day
            self._observed = observed
            self._fetched_at = time.monotonic()
            self._error = None
        return True


if __name__ == "__main__":
    weather = Weather(52.5244, 13.4105, "Berlin")
    print("ok" if weather._fetch() else "fehler", weather.label(), weather.icon(), weather.lines())
