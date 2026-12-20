"""Discord Rich Presence: zeigt Sender und laufenden Titel im Discord-Profil.

Spricht ueber ``pypresence`` mit der lokalen IPC-Pipe des Discord-Clients.
Ohne Client-ID, ohne installiertes ``pypresence`` oder ohne laufenden
Discord-Client bleibt die Klasse einfach inaktiv - Radio-Betrieb darf davon
nie abhaengen, deshalb schlucken alle Methoden hier ihre Fehler selbst.

Saemtlicher Pipe-Verkehr laeuft in einem eigenen Worker-Thread. Die App setzt
nur den gewuenschten Zustand (``update``/``clear``) - das ist billig, blockiert
nie und darf aus jedem Thread kommen. Frueher teilten sich Haupt- und
Watchdog-Thread eine Verbindung; trafen zwei Updates zusammen, schlug eines
fehl, die halb offene Pipe blieb bei Discord mit dem alten Text ("Verbinde …")
stehen und jede weitere Verbindung wurde dahinter ignoriert.

Eine Client-ID gehoert zu einer eigenen Discord-Anwendung (kostenlos, unter
https://discord.com/developers/applications anzulegen) und kommt in
``settings.json`` unter ``discord_client_id``.
"""

from __future__ import annotations

import sys
import threading
import time

RECONNECT_SECONDS = 15.0    # Mindestabstand zwischen Verbindungsversuchen
CONNECT_TIMEOUT = 5.0       # Handshake mit Discord
RESPONSE_TIMEOUT = 5.0      # Antwort auf ein Update
TEXT_LIMIT = 128            # Discord erlaubt 2..128 Zeichen pro Textfeld


def format_duration(seconds: float) -> str:
    """z. B. "37 min", "1 h 23 min" - fuer den Gesamtzeit-Text.

    Minutengenau, damit sich der Text ohnehin nur einmal pro Minute aendert -
    haeufigere Discord-Updates wuerden dadurch keinen sichtbaren Unterschied
    machen, aber unnoetig oft senden.
    """
    hours, minutes = divmod(max(0, int(seconds)) // 60, 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


def _text(value: str | None) -> str | None:
    """Kuerzt auf Discords Limit; zu kurze/leere Texte fallen weg."""
    value = (value or "").strip()
    if len(value) < 2:
        return None
    return value[:TEXT_LIMIT]


class DiscordPresence:
    def __init__(self, client_id: str, *, name: str = "",
                 large_image: str = "") -> None:
        self._client_id = (client_id or "").strip()
        self._name = (name or "").strip()
        self._large_image = (large_image or "").strip()
        self._importable = True

        self._lock = threading.Lock()
        self._wanted: dict | None = None      # gewuenschter Zustand, None = leer
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        # Nur der Worker-Thread fasst diese an:
        self._rpc = None
        self._sent: dict | None = None        # zuletzt erfolgreich gesendet
        self._last_attempt = 0.0
        self._offline_logged = False          # "nicht verbunden" nur einmal ins Log

    @property
    def available(self) -> bool:
        return bool(self._client_id) and self._importable

    # ------------------------------------------------------------------ #
    # Oeffentliche Schnittstelle - threadsicher, blockiert nie
    # ------------------------------------------------------------------ #

    def update(self, station: str, title: str | None = None,
               total: str | None = None, start: int | float | None = None) -> None:
        """Zeigt ``station`` und optional den laufenden ``title``.

        ``total`` ist der Gesamtzeit-Text (s. ``format_duration``), ``start``
        die Startzeit des Songs (Unix-Sekunden) fuer Discords eigene, live
        tickende Laufzeitanzeige.
        """
        if not self.available:
            return
        payload = self._build(station, title, total, start)
        with self._lock:
            if payload == self._wanted:
                return
            self._wanted = payload
        self._kick()

    def clear(self) -> None:
        if not self.available:
            return
        with self._lock:
            if self._wanted is None:
                return
            self._wanted = None
        self._kick()

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            # Der Worker haengt hoechstens in einem Timeout - laenger als ein
            # paar Sekunden soll das Beenden der App deshalb nie dauern.
            thread.join(timeout=RESPONSE_TIMEOUT + 1.0)

    # ------------------------------------------------------------------ #
    # Intern
    # ------------------------------------------------------------------ #

    def _build(self, station: str, title: str | None, total: str | None,
               start: int | float | None) -> dict:
        station = _text(station) or "Radio"
        title = _text(title)
        # Musik-Layout ("Hoert ... zu"): oben der Titel, darunter der Sender
        # mit Gesamtzeit. Ohne Titel rutscht der Sender nach oben.
        if title:
            details = title
            state = f"{station} · {total}" if total else station
        else:
            details = station
            state = f"seit {total}" if total else None
        payload: dict = {
            "details": details,
            "state": _text(state),
            "large_text": station,
        }
        if start:
            payload["start"] = int(start)
        if self._name:
            payload["name"] = self._name[:TEXT_LIMIT]
        if self._large_image:
            payload["large_image"] = self._large_image
        return payload

    def _kick(self) -> None:
        self._wake.set()
        if self._thread is None and not self._stop.is_set():
            self._thread = threading.Thread(
                target=self._worker, name="discord-presence", daemon=True,
            )
            self._thread.start()

    def _worker(self) -> None:
        while not self._stop.is_set():
            # Aufwachen bei neuem Zustand - oder spaetestens nach einer
            # Sekunde, um einen Verbindungsversuch nachzuholen.
            self._wake.wait(1.0)
            self._wake.clear()
            if self._stop.is_set():
                break
            with self._lock:
                wanted = self._wanted
            try:
                self._sync(wanted)
            except Exception as exc:   # pragma: no cover - reine Vorsicht
                print(f"Discord RPC: {exc}", file=sys.stderr)
                self._drop()
        self._drop(graceful=True)

    def _sync(self, wanted: dict | None) -> None:
        if wanted is None:
            # Nichts anzuzeigen: bestehende Anzeige loeschen, aber dafuer
            # keine Verbindung neu aufbauen.
            if self._rpc is not None and self._sent is not None:
                try:
                    self._rpc.clear()
                    self._sent = None
                except Exception as exc:
                    print(f"Discord RPC Clear fehlgeschlagen: {exc}", file=sys.stderr)
                    self._drop()
            return

        if self._rpc is None and not self._connect():
            return
        if wanted == self._sent:
            return
        try:
            self._rpc.update(**self._kwargs(wanted))
            self._sent = wanted
        except Exception as exc:
            print(f"Discord RPC Update fehlgeschlagen: {exc}", file=sys.stderr)
            self._drop()

    def _kwargs(self, payload: dict) -> dict:
        from pypresence.types import ActivityType   # noqa: PLC0415 - lazy, s. _connect

        kwargs = {key: value for key, value in payload.items() if value is not None}
        kwargs["activity_type"] = ActivityType.LISTENING
        return kwargs

    def _connect(self) -> bool:
        now = time.monotonic()
        if now - self._last_attempt < RECONNECT_SECONDS:
            return False
        self._last_attempt = now
        try:
            from pypresence import Presence   # noqa: PLC0415 - bewusst lazy
        except ImportError:
            self._importable = False
            self._stop.set()
            return False
        rpc = None
        try:
            rpc = Presence(
                self._client_id,
                connection_timeout=CONNECT_TIMEOUT,
                response_timeout=RESPONSE_TIMEOUT,
            )
            rpc.connect()
        except Exception as exc:
            # Laeuft Discord nicht, scheitert jeder Versuch (alle 15 s) - ins Log
            # nur der erste, bis wieder eine Verbindung zustande kommt.
            if not self._offline_logged:
                print(f"Discord RPC nicht verbunden: {exc} - weitere Versuche "
                      "laufen still im Hintergrund", file=sys.stderr)
                self._offline_logged = True
            _shutdown(rpc)
            return False
        self._rpc = rpc
        self._sent = None          # frische Verbindung kennt noch nichts
        if self._offline_logged:
            print("Discord RPC verbunden", file=sys.stderr)
            self._offline_logged = False
        return True

    def _drop(self, graceful: bool = False) -> None:
        """Verbindung sauber schliessen, damit Discord die Anzeige aufraeumt.

        Eine nur fallen gelassene Pipe bleibt bei Discord offen und zeigt dort
        den letzten Text weiter - genau das Bild, das wir vermeiden wollen.
        """
        rpc, self._rpc = self._rpc, None
        self._sent = None
        if rpc is None:
            return
        if graceful:
            try:
                rpc.clear()
            except Exception:
                pass
        _shutdown(rpc)


def _shutdown(rpc) -> None:
    """Schliesst Pipe und Event-Loop eines pypresence-Clients, egal in welchem
    Zustand er haengen geblieben ist."""
    if rpc is None:
        return
    try:
        rpc.close()          # sendet CLOSE, schliesst Loop und Transport
        return
    except Exception:
        pass
    # Unter Windows ist sock_writer direkt der Pipe-Transport, sonst ein
    # StreamWriter mit .transport - beides kennt abort().
    writer = getattr(rpc, "sock_writer", None)
    if writer is not None:
        try:
            getattr(writer, "transport", writer).abort()
        except Exception:
            pass
    loop = getattr(rpc, "loop", None)
    if loop is not None:
        try:
            if not loop.is_closed():
                loop.close()
        except Exception:
            pass
