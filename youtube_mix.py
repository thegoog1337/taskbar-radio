"""YouTube-Playlist-Mixe: mehrere Playlist-Links, zufaellige Reihenfolge.

Ein Mix ist ein Eintrag der Senderliste, der statt einer ``url`` eine Liste
``sources`` mit Playlist-Links traegt. Beim Abspielen loest ``yt-dlp`` alle
Links zu Einzeltiteln auf, die Titel werden gemischt und nacheinander ueber
das normale Audio-Backend (VLC / ffplay) abgespielt; ist die Liste durch, wird
neu gemischt. Der naechste Titel wird schon waehrend des laufenden
aufgeloest, damit zwischen den Titeln keine Pause entsteht.

Das Einlesen der Playlists ist der langsamste Schritt (mehrere Sekunden,
abhaengig von YouTube). Die Titellisten liegen deshalb in einem Cache auf der
Platte (``PlaylistCache``): Ab dem zweiten Start einer Playlist geht es sofort
mit dem Aufloesen des ersten Titels los, aeltere Eintraege werden dabei im
Hintergrund aufgefrischt.

YouTube-Playlists selbst kann die App nicht aendern. Was der Nutzer am
laufenden Titel aendert, merkt sich ``PlaylistEdits`` lokal: Favoriten (eine
eigene Playlist mit der Pseudo-Quelle ``FAVORITES_SOURCE``) und Titel, die aus
einer Playlist entfernt wurden und dort nicht mehr gespielt werden.

Intern bekommt jeder Mix eine abgeleitete URL (``yt-mix:<Link>\\n<Link>``).
Sie dient nur als Identitaet und Abspielziel, damit der Rest der App Mixe wie
jeden anderen Sender behandeln kann - gespeichert werden nur die ``sources``.

yt-dlp gehoert nicht zur App. Gestartet aus dem Quellcode nutzt sie das
Python-Paket ``yt_dlp``, falls installiert; sonst - und immer in der EXE -
ruft sie ein vorhandenes ``yt-dlp.exe`` auf (neben der EXE oder im PATH).
Fehlt beides, sind Playlists abgeschaltet, alles andere laeuft normal.
"""

from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Callable

MIX_PREFIX = "yt-mix:"
FAVORITES_SOURCE = "yt-favorites:"     # Pseudo-Quelle: die lokale Favoritenliste

MAX_FAILURES = 8            # defekte Titel in Folge, bevor der Mix als gescheitert gilt
START_GRACE = 12.0          # so lange darf ein Titel zum Anlaufen brauchen
FAILURE_COOLDOWN = 20.0     # nach einem Scheitern wird ein neuer Start so lange ignoriert
BLOCK_COOLDOWN = 900.0      # ... und nach einer YouTube-Sperre deutlich laenger
BLOCK_TOLERANCE = 3         # so viele Bot-Pruefungen in Folge, bevor es als Sperre gilt
BLOCK_RETRY_DELAY = 2.0     # kurze Pause vor dem naechsten Titel nach einer Bot-Pruefung

PROBLEM_BLOCKED = "YouTube blockiert gerade Abrufe – später erneut versuchen"
PROBLEM_EMPTY = "Playlist leer oder nicht lesbar"
PROBLEM_UNPLAYABLE = "Kein Titel der Playlist abspielbar"
PROBLEM_NO_YTDLP = "yt-dlp.exe fehlt – neben die EXE legen (siehe README)"

YTDLP_EXE = "yt-dlp.exe"
YTDLP_DOWNLOAD = "https://github.com/yt-dlp/yt-dlp/releases/latest"
_CREATE_NO_WINDOW = 0x08000000      # kein Konsolenfenster fuer yt-dlp.exe


class _Empty(RuntimeError):
    """Die Titelliste ist leer geworden (z. B. letzter Favorit entfernt)."""


class Blocked(RuntimeError):
    """YouTube verlangt eine Bot-Pruefung ("Sign in to confirm you're not a
    bot"). Das trifft die ganze IP-Adresse fuer eine Weile; jeder weitere
    Versuch verlaengert die Sperre nur - also sofort aufhoeren."""


def _is_block(exc: Exception) -> bool:
    return "not a bot" in str(exc)
RESOLVE_MAX_AGE = 2 * 3600  # aufgeloeste Stream-URLs laufen bei YouTube nach ~6 h ab
CACHE_REFRESH_AGE = 3600        # aeltere Titellisten werden im Hintergrund aufgefrischt
CACHE_DROP_AGE = 30 * 86400     # so lange nicht mehr aufgefrischt -> Eintrag faellt weg
POLL_SECONDS = 0.5          # Takt, in dem das Titelende erkannt wird
HISTORY_SIZE = 50           # so weit reicht "Vorheriger Titel" zurueck


def mix_url(sources: list[str]) -> str:
    return MIX_PREFIX + "\n".join(sources)


def mix_sources(url: str) -> list[str] | None:
    """Die Playlist-Links eines Mixes - ``None``, wenn ``url`` kein Mix ist."""
    if not url.startswith(MIX_PREFIX):
        return None
    return [line for line in url[len(MIX_PREFIX):].split("\n") if line]


@dataclass(frozen=True)
class Track:
    url: str                        # Seite des Titels (watch?v=...)
    title: str = ""


@dataclass(frozen=True)
class Resolved:
    stream_url: str                 # direkte Audio-URL fuers Backend
    title: str                      # Anzeigename
    at: float = field(default_factory=time.monotonic)


class _Job:
    """Fuehrt ``func`` in einem Daemon-Thread aus (ein Pool wuerde beim Beenden
    der App auf haengende Netzwerkzugriffe warten)."""

    def __init__(self, func: Callable, *args) -> None:
        self.done = threading.Event()
        self.result = None
        self.error: Exception | None = None
        threading.Thread(
            target=self._run, args=(func, *args), daemon=True, name="youtube-job"
        ).start()

    def _run(self, func: Callable, *args) -> None:
        try:
            self.result = func(*args)
        except Exception as exc:
            self.error = exc
        finally:
            self.done.set()


# --------------------------------------------------------------------------- #
# yt-dlp
# --------------------------------------------------------------------------- #

class _SilentLogger:
    """Als windowed-EXE gibt es keine Konsole - yt-dlp soll nirgends hinschreiben."""

    def debug(self, msg) -> None: ...
    def info(self, msg) -> None: ...
    def warning(self, msg) -> None: ...
    def error(self, msg) -> None: ...


def _app_dir() -> str:
    """Ordner der EXE bzw. des Quellcodes - dort darf yt-dlp.exe liegen."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


@lru_cache(maxsize=1)
def _module():
    """Das Python-Paket ``yt_dlp`` - nur beim Start aus dem Quellcode."""
    if getattr(sys, "frozen", False):
        return None
    try:
        import yt_dlp   # noqa: PLC0415 - optional, s. Modul-Docstring
    except ImportError:
        return None
    return yt_dlp


def ytdlp_executable() -> str | None:
    """``yt-dlp.exe`` neben der App, sonst aus dem PATH - oder ``None``."""
    local = os.path.join(_app_dir(), YTDLP_EXE)
    if os.path.isfile(local):
        return local
    return shutil.which("yt-dlp")


def ytdlp_available() -> bool:
    return _module() is not None or ytdlp_executable() is not None


def _extract(url: str, flat: bool) -> dict | None:
    """Metadaten von yt-dlp - ueber das Paket oder ``yt-dlp.exe -J``.

    ``flat``: Playlist nur auflisten statt jedes Video zu oeffnen. Sonst wird
    das beste Audioformat gewaehlt; dessen direkte URL steht dann in ``url``.
    """
    module = _module()
    if module is not None:
        if flat:
            options = _ydl_options(extract_flat="in_playlist", ignoreerrors=True)
        else:
            options = _ydl_options(format="bestaudio/best", noplaylist=True)
        with module.YoutubeDL(options) as ydl:
            return ydl.extract_info(url, download=False)

    exe = ytdlp_executable()
    if exe is None:
        raise RuntimeError(PROBLEM_NO_YTDLP)
    args = [exe, "-J", "--no-warnings", "--socket-timeout", "15", "--encoding", "utf-8"]
    if flat:
        args += ["--flat-playlist", "--ignore-errors"]
    else:
        args += ["-f", "bestaudio/best", "--no-playlist"]
    args += ["--", url]
    try:
        done = subprocess.run(
            args, capture_output=True, timeout=180 if flat else 60,
            creationflags=_CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("yt-dlp antwortet nicht") from exc
    output = done.stdout.decode("utf-8", "replace").strip()
    info = json.loads(output.splitlines()[-1]) if output else None
    # Bei Fehlern schreibt yt-dlp "null" (oder nichts) und die Meldung nach
    # stderr. Bei Playlists ist ein Rueckgabecode != 0 mit Ergebnis normal
    # (einzelne Titel defekt, --ignore-errors) - dann zaehlt das Ergebnis.
    if not info or (done.returncode != 0 and not flat):
        errors = [line for line in done.stderr.decode("utf-8", "replace").splitlines()
                  if line.strip()]
        # Die Meldung muss vollstaendig durch - u. a. erkennt _is_block daran
        # die Bot-Pruefung von YouTube.
        raise RuntimeError(errors[-1] if errors else f"yt-dlp beendet mit Code {done.returncode}")
    return info


def _ydl_options(**extra) -> dict:
    return {
        "quiet": True, "no_warnings": True, "noprogress": True,
        "skip_download": True, "socket_timeout": 15,
        "logger": _SilentLogger(), **extra,
    }


def _track_from_entry(entry) -> Track | None:
    if not entry or entry.get("ie_key") == "YoutubeTab":    # verschachtelte Playlist/Kanal
        return None
    title = (entry.get("title") or "").strip()
    if title in ("[Private video]", "[Deleted video]"):
        return None
    url = entry.get("url") or entry.get("webpage_url")
    if not url and entry.get("id"):
        url = f"https://www.youtube.com/watch?v={entry['id']}"
    if not url or not url.startswith("http"):
        return None
    return Track(url, title)


def _expand_one(source: str) -> list[Track]:
    try:
        info = _extract(source, flat=True)
    except Exception as exc:
        print(f"YouTube-Mix: {source} nicht lesbar ({exc})", file=sys.stderr)
        return []
    if not info:
        print(f"YouTube-Mix: {source} liefert nichts", file=sys.stderr)
        return []
    if "entries" in info:
        found = (_track_from_entry(entry) for entry in info["entries"] or [])
        return [track for track in found if track]
    # einzelnes Video statt Playlist
    return [Track(info.get("webpage_url") or source, info.get("title") or "")]


def expand_each(sources: list[str], stop: threading.Event,
                expand_one: Callable = _expand_one) -> dict[str, list[Track]]:
    """Loest Playlist-Links zu Einzeltiteln auf: Link -> Titel.

    Die Links werden parallel gelesen - jede Playlist braucht ein bis drei
    Sekunden, bei mehreren Links wuerde das sonst spuerbar warten lassen.
    Bricht ``stop`` den Lauf ab, fehlen die noch nicht fertigen Links.
    """
    jobs = [(source, _Job(expand_one, source)) for source in sources]
    found: dict[str, list[Track]] = {}
    for source, job in jobs:
        while not job.done.wait(0.2):
            if stop.is_set():
                return found
        found[source] = job.result or []
    return found


def merge_tracks(lists) -> list[Track]:
    """Mehrere Titellisten zu einer - doppelte Titel nur einmal."""
    tracks: list[Track] = []
    seen: set[str] = set()
    for entries in lists:
        for track in entries:
            if track.url not in seen:
                seen.add(track.url)
                tracks.append(track)
    return tracks


def expand_sources(sources: list[str], stop: threading.Event) -> list[Track]:
    """Loest Playlist-Links zu Einzeltiteln auf (doppelte Titel nur einmal)."""
    found = expand_each(sources, stop)
    return merge_tracks(found.get(source, []) for source in sources)


class PlaylistCache:
    """Titellisten der Playlist-Links, im Speicher und (optional) als Datei.

    Ohne ``path`` lebt der Cache nur bis zum Programmende - auch das spart
    schon das erneute Einlesen bei Stopp/Play. Leere Ergebnisse werden nie
    gespeichert: Ein voruebergehender Fehler bei YouTube soll eine bekannte
    Liste nicht ueberschreiben.
    """

    def __init__(self, path=None) -> None:
        self._path = str(path) if path else None
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[float, list[Track]]] = {}    # Link -> (Zeit, Titel)
        self._load()

    def _load(self) -> None:
        if not self._path:
            return
        try:
            with open(self._path, encoding="utf-8") as handle:
                data = json.load(handle)
            now = time.time()
            for source, entry in data.get("playlists", {}).items():
                at = float(entry["at"])
                tracks = [Track(str(url), str(title)) for url, title in entry["tracks"]]
                if tracks and now - at < CACHE_DROP_AGE:
                    self._entries[source] = (at, tracks)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"YouTube-Mix: Playlist-Cache unlesbar ({exc}) - wird neu aufgebaut",
                  file=sys.stderr)
            self._entries = {}

    def get(self, source: str) -> list[Track] | None:
        with self._lock:
            entry = self._entries.get(source)
            return list(entry[1]) if entry else None

    def is_stale(self, source: str) -> bool:
        with self._lock:
            entry = self._entries.get(source)
            return entry is None or time.time() - entry[0] > CACHE_REFRESH_AGE

    def store(self, found: dict[str, list[Track]]) -> None:
        """Uebernimmt frisch gelesene Listen (leere werden ignoriert)."""
        fresh = {source: tracks for source, tracks in found.items() if tracks}
        if not fresh:
            return
        now = time.time()
        with self._lock:
            for source, tracks in fresh.items():
                self._entries[source] = (now, list(tracks))
            self._entries = {
                source: entry for source, entry in self._entries.items()
                if now - entry[0] < CACHE_DROP_AGE
            }
            self._save()

    def _save(self) -> None:
        if not self._path:
            return
        data = {"playlists": {
            source: {"at": at, "tracks": [[t.url, t.title] for t in tracks]}
            for source, (at, tracks) in self._entries.items()
        }}
        temp = self._path + ".tmp"
        try:
            with open(temp, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False)
            os.replace(temp, self._path)    # nie eine halb geschriebene Datei hinterlassen
        except OSError as exc:
            print(f"YouTube-Mix: Playlist-Cache nicht gespeichert ({exc})", file=sys.stderr)


class PlaylistEdits:
    """Favoriten und aus Playlists entfernte Titel, optional als Datei.

    Entfernt wird pro Playlist-Link: Ein Titel, der aus "GTA San Andreas"
    entfernt wurde, fehlt dort und in "Mixed", nicht aber in einer anderen
    Playlist, die zufaellig dasselbe Video enthaelt.
    """

    def __init__(self, path=None) -> None:
        self._path = str(path) if path else None
        self._lock = threading.Lock()
        self._favorites: list[Track] = []
        self._removed: dict[str, dict[str, str]] = {}     # Link -> {Video-URL: Titel}
        self._load()

    def _load(self) -> None:
        if not self._path:
            return
        try:
            with open(self._path, encoding="utf-8") as handle:
                data = json.load(handle)
            self._favorites = [Track(str(url), str(title))
                               for url, title in data.get("favorites", [])]
            self._removed = {
                str(source): {str(url): str(title) for url, title in entries}
                for source, entries in data.get("removed", {}).items()
            }
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"YouTube-Mix: {self._path} unlesbar ({exc})", file=sys.stderr)

    def _save(self) -> None:
        if not self._path:
            return
        data = {
            "favorites": [[t.url, t.title] for t in self._favorites],
            "removed": {source: [[url, title] for url, title in entries.items()]
                        for source, entries in self._removed.items() if entries},
        }
        temp = self._path + ".tmp"
        try:
            with open(temp, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
            os.replace(temp, self._path)
        except OSError as exc:
            print(f"YouTube-Mix: {self._path} nicht gespeichert ({exc})", file=sys.stderr)

    # -- Favoriten -------------------------------------------------------- #

    def favorites(self) -> list[Track]:
        with self._lock:
            return list(self._favorites)

    def is_favorite(self, url: str) -> bool:
        with self._lock:
            return any(t.url == url for t in self._favorites)

    def add_favorite(self, track: Track) -> bool:
        """False, wenn der Titel schon Favorit ist."""
        with self._lock:
            if any(t.url == track.url for t in self._favorites):
                return False
            self._favorites.append(track)
            self._save()
            return True

    def remove_favorite(self, url: str) -> bool:
        with self._lock:
            kept = [t for t in self._favorites if t.url != url]
            if len(kept) == len(self._favorites):
                return False
            self._favorites = kept
            self._save()
            return True

    # -- Entfernte Titel -------------------------------------------------- #

    def hide(self, source: str, track: Track) -> None:
        with self._lock:
            self._removed.setdefault(source, {})[track.url] = track.title
            self._save()

    def visible(self, source: str, tracks: list[Track]) -> list[Track]:
        """``tracks`` ohne die aus ``source`` entfernten Titel."""
        with self._lock:
            hidden = self._removed.get(source)
            if not hidden:
                return list(tracks)
            return [t for t in tracks if t.url not in hidden]


def _display_title(info: dict) -> str:
    artist, track = info.get("artist"), info.get("track")
    if artist and track:            # YouTube-Music-Titel tragen saubere Metadaten
        return f"{artist} - {track}"    # wie die ICY-Titel der Radiosender
    return (info.get("title") or "").strip()


def resolve_track(track: Track) -> Resolved:
    """Holt die direkte Audio-URL eines Titels."""
    info = _extract(track.url, flat=False)
    stream = info.get("url") if info else None
    if not stream:
        raise RuntimeError("keine Audio-URL erhalten")
    return Resolved(stream, _display_title(info) or track.title or "Unbekannter Titel")


# --------------------------------------------------------------------------- #
# Engine
# --------------------------------------------------------------------------- #

class _Session:
    """Ein Abspiellauf; ein neuer Start legt eine neue Session an, damit eine
    noch laufende alte nichts mehr durcheinanderbringen kann."""

    def __init__(self, sources: list[str]) -> None:
        self.sources = sources
        self.stop = threading.Event()
        self.skip = threading.Event()
        self.state = "loading"              # loading | playing | failed
        self.title: str | None = None
        self.track: Track | None = None     # laufender Titel (fuer Favorit/Entfernen)
        self.tracks: list[Track] = []       # Titelliste der Session, wird live angepasst
        # Gespielte Titel samt aufgeloester URL, der letzte ist der laufende.
        self.history: list[tuple[Track, Resolved]] = []
        self.back = False                   # naechster Wechsel geht zurueck statt vor
        self.status = "Playlist wird geladen …"
        self.problem: str | None = None     # Grund des Scheiterns, fuer die Anzeige
        self.blocked = False
        self.retry_after = 0.0

    def fail(self, problem: str, blocked: bool = False) -> None:
        self.state = "failed"
        self.title = None
        self.track = None
        self.problem = problem
        self.blocked = blocked
        self.retry_after = time.monotonic() + (BLOCK_COOLDOWN if blocked else FAILURE_COOLDOWN)


class MixEngine:
    """Spielt Mixe ueber ``backend`` (Duck-Typing: play, stop, is_alive)."""

    def __init__(self, backend, expand_one: Callable = _expand_one,
                 resolve: Callable = resolve_track, rng: random.Random | None = None,
                 poll: float = POLL_SECONDS, start_grace: float = START_GRACE,
                 cache: PlaylistCache | None = None,
                 edits: PlaylistEdits | None = None,
                 available: Callable[[], bool] = ytdlp_available) -> None:
        self._backend = backend
        self._available = available
        self._expand_one = expand_one
        self._cache = cache or PlaylistCache()
        self.edits = edits or PlaylistEdits()
        self._resolve = resolve
        self._rng = rng or random.Random()
        self._poll = poll
        self._start_grace = start_grace
        self._lock = threading.Lock()       # schuetzt Backend-Zugriffe gegen stop()
        self._session: _Session | None = None

    # -- Steuerung -------------------------------------------------------- #

    def start(self, sources: list[str]) -> None:
        with self._lock:
            old = self._session
            if (old is not None and old.state == "failed"
                    and time.monotonic() < old.retry_after
                    and (old.blocked or old.sources == list(sources))):
                return      # der Watchdog versucht es alle paar Sekunden - nicht haemmern
            if old is not None:
                old.stop.set()
            session = self._session = _Session(list(sources))
            self._backend.stop()
        threading.Thread(
            target=self._run, args=(session,), daemon=True, name="youtube-mix"
        ).start()

    def retry_now(self) -> None:
        """Hebt die Wartezeit nach einem Scheitern auf - fuer einen Klick auf
        Play. Automatische Neustarts des Watchdogs warten weiter."""
        with self._lock:
            if self._session is not None and self._session.state == "failed":
                self._session.retry_after = 0.0

    def stop(self) -> None:
        with self._lock:
            if self._session is not None:
                self._session.stop.set()
                self._session = None

    def skip(self) -> None:
        session = self._session
        if session is not None and session.state == "playing":
            # Sofort vergessen - sonst zeigt die App bis zum Wechsel noch den
            # alten Titel, und ein zweites Strg+Unten traefe ihn erneut.
            session.track = None
            session.title = None
            session.status = "Lade Titel …"
            session.skip.set()

    def previous(self) -> bool:
        """Springt zum zuletzt gespielten Titel; False, wenn es keinen gibt."""
        session = self._session
        if self.current() is None or self._previous_entry(session, peek=True) is None:
            return False
        session.back = True
        self.skip()
        return True

    @property
    def can_go_back(self) -> bool:
        return self.current() is not None and self._previous_entry(self._session, peek=True) is not None

    @staticmethod
    def _previous_entry(session: _Session, peek: bool = False):
        """Letzter Titel vor dem laufenden, der noch in der Liste ist.

        Ohne ``peek`` werden der laufende und alle uebersprungenen Eintraege
        aus dem Verlauf genommen - der gefundene kommt beim Abspielen wieder
        hinein.
        """
        valid = {t.url for t in session.tracks}
        history = session.history if not peek else list(session.history)
        if history:
            history.pop()                   # der laufende
        while history:
            entry = history.pop()
            if entry[0].url in valid:
                return entry
        return None

    def current(self) -> Track | None:
        """Der gerade laufende Titel mit Anzeigenamen - sonst ``None``."""
        session = self._session
        if session is None or session.state != "playing" or session.track is None:
            return None
        return Track(session.track.url, session.title or session.track.title)

    def favorite_current(self) -> tuple[Track, bool] | None:
        """Nimmt den laufenden Titel in die Favoriten auf.

        ``(Titel, neu)`` - ``neu`` ist False, wenn er schon Favorit war.
        """
        track = self.current()
        if track is None:
            return None
        return track, self.edits.add_favorite(track)

    def remove_current(self) -> tuple[Track, bool, bool] | None:
        """Entfernt den laufenden Titel und springt zum naechsten.

        ``(Titel, lief die Favoriten-Playlist, war Favorit)``. Er wird in jedem
        Playlist-Link der Session ausgeblendet, der ihn enthaelt; ist er ein
        Favorit, fliegt er ausserdem aus den Favoriten - wer einen Titel nicht
        mehr hoeren will, will ihn auch nicht als Favoriten behalten.
        """
        session = self._session
        track = self.current()
        if session is None or track is None:
            return None
        favorites = FAVORITES_SOURCE in session.sources
        links = [s for s in session.sources if s != FAVORITES_SOURCE]
        was_favorite = self.edits.remove_favorite(track.url)
        owners = [s for s in links if any(t.url == track.url for t in self._cache.get(s) or [])]
        for source in owners or ([] if favorites else links):
            self.edits.hide(source, track)
        session.tracks[:] = self._merged(session)
        self.skip()
        return track, favorites, was_favorite

    # -- Zustand ---------------------------------------------------------- #

    def is_alive(self) -> bool:
        session = self._session
        return session is not None and session.state in ("loading", "playing")

    @property
    def can_skip(self) -> bool:
        session = self._session
        return session is not None and session.state == "playing"

    def now_playing(self) -> str | None:
        session = self._session
        if session is None or session.state == "failed":
            return None
        return session.title or session.status

    @property
    def problem(self) -> str | None:
        """Warum der Mix nicht laeuft - ``None``, solange alles in Ordnung ist."""
        session = self._session
        return session.problem if session is not None and session.state == "failed" else None

    # -- Ablauf ----------------------------------------------------------- #

    def _run(self, session: _Session) -> None:
        try:
            self._play_loop(session)
        except Exception as exc:    # der Thread darf nicht lautlos sterben
            print(f"YouTube-Mix abgebrochen: {exc}", file=sys.stderr)
            session.fail(PROBLEM_UNPLAYABLE)

    def _tracks_of(self, source: str, known: list[Track] | None = None) -> list[Track]:
        """Titel eines Links ohne die entfernten - bzw. die Favoriten."""
        if source == FAVORITES_SOURCE:
            return self.edits.favorites()
        if known is None:
            known = self._cache.get(source) or []
        return self.edits.visible(source, known)

    def _merged(self, session: _Session, known: dict | None = None) -> list[Track]:
        known = known or {}
        return merge_tracks(self._tracks_of(s, known.get(s)) for s in session.sources)

    def _pick(self, tracks: list[Track], order: list[Track], last: Track | None) -> Track:
        # Entfernte Titel koennen noch in der gemischten Reihenfolge stehen.
        current = {t.url for t in tracks}
        order[:] = [t for t in order if t.url in current]
        if not order:
            if not tracks:
                raise _Empty("keine Titel mehr")
            order.extend(tracks)
            self._rng.shuffle(order)
            if len(order) > 1 and order[-1] == last:    # kein Wiederholer an der Naht
                order[0], order[-1] = order[-1], order[0]
        return order.pop()

    @staticmethod
    def _wait(session: _Session, job: _Job) -> bool:
        """Wartet auf ``job``; False, wenn die Session inzwischen beendet wurde."""
        while not job.done.wait(0.2):
            if session.stop.is_set():
                return False
        return not session.stop.is_set()

    def _start_track(self, session: _Session, resolved: Resolved) -> bool:
        with self._lock:
            if session.stop.is_set():
                return False
            try:
                self._backend.play(resolved.stream_url)
            except Exception as exc:
                print(f"YouTube-Mix: Backend nimmt Titel nicht an ({exc})", file=sys.stderr)
                return False
        return True

    def _wait_for_end(self, session: _Session) -> str:
        """``ended`` | ``skipped`` | ``stopped`` | ``never_started``."""
        began = time.monotonic()
        seen_alive = False
        while not session.stop.is_set():
            if session.skip.wait(self._poll):       # reagiert sofort auf "Naechster Titel"
                return "skipped"
            if self._backend.is_alive():
                seen_alive = True
            elif seen_alive:
                return "ended"
            elif time.monotonic() - began > self._start_grace:
                return "never_started"
        return "stopped"

    def _resolve_next(self, session: _Session, tracks: list[Track],
                      order: list[Track], last: Track | None) -> tuple[Track, Resolved]:
        """Naechster abspielbarer Titel.

        Alte Playlists enthalten tote Eintraege (privat, entfernt, gesperrt),
        die man erst beim Aufloesen erkennt. Sie werden hier uebersprungen -
        im Hintergrund, solange der aktuelle Titel noch laeuft, damit der
        Wechsel spaeter ohne Pause klappt. Laeuft immer nur ein solcher Job,
        daher darf er ``order`` ohne Sperre veraendern.
        """
        error: Exception | None = None
        blocks = 0
        for _ in range(MAX_FAILURES):
            if session.stop.is_set():
                raise RuntimeError("beendet")
            track = self._pick(tracks, order, last)
            try:
                return track, self._resolve(track)
            except Exception as exc:
                print(f"YouTube-Mix: {track.url} nicht abspielbar ({exc})", file=sys.stderr)
                if _is_block(exc):
                    # Einzelne Bot-Pruefungen sind oft Zufall - erst mehrere
                    # in Folge gelten als Sperre.
                    blocks += 1
                    if blocks >= BLOCK_TOLERANCE:
                        raise Blocked(str(exc)) from exc
                    if session.stop.wait(BLOCK_RETRY_DELAY):
                        raise RuntimeError("beendet")
                else:
                    blocks = 0
                error = exc
        raise RuntimeError(f"{MAX_FAILURES} Titel in Folge nicht abspielbar") from error

    def _replay(self, entry: tuple[Track, Resolved]) -> tuple[Track, Resolved]:
        """Titel aus dem Verlauf - mit der alten URL, solange sie noch gilt."""
        track, resolved = entry
        if time.monotonic() - resolved.at > RESOLVE_MAX_AGE:
            resolved = self._resolve(track)
        return track, resolved

    def _load_tracks(self, session: _Session) -> tuple[list[Track], bool]:
        """Titel aller Links der Session - (Titel, kam alles aus dem Cache).

        Nur Links, die der Cache nicht kennt, werden jetzt gelesen (darauf
        muss der Start warten). Bekannte, aber aeltere Listen frischt ein
        Hintergrund-Thread auf, waehrend schon Musik laeuft.
        """
        sources = [s for s in session.sources if s != FAVORITES_SOURCE]
        known = {source: self._cache.get(source) for source in sources}
        missing = [source for source in sources if known[source] is None]
        if missing:
            found = expand_each(missing, session.stop, self._expand_one)
            self._cache.store(found)
            known.update(found)
        else:
            session.status = "Lade Titel …"
        tracks = self._merged(session, known)

        stale = [s for s in sources if s not in missing and self._cache.is_stale(s)]
        if stale and not session.stop.is_set():
            threading.Thread(
                target=self._refresh, args=(session, stale, tracks),
                daemon=True, name="youtube-refresh",
            ).start()
        return tracks, not missing

    def _refresh(self, session: _Session, stale: list[str], tracks: list[Track]) -> None:
        """Liest aeltere Playlists neu ein und aktualisiert Cache und Titelliste.

        Die laufende Session bekommt die neue Liste beim naechsten Mischen;
        ``tracks[:] = ...`` ersetzt den Inhalt in einem Schritt, der
        Aufloese-Job liest die Liste nur.
        """
        try:
            self._cache.store(expand_each(stale, session.stop, self._expand_one))
            merged = self._merged(session)
            if merged:
                tracks[:] = merged
        except Exception as exc:
            print(f"YouTube-Mix: Auffrischen fehlgeschlagen ({exc})", file=sys.stderr)

    def _play_loop(self, session: _Session) -> None:
        if not self._available():
            print("YouTube-Mix: yt-dlp nicht gefunden - Playlists sind abgeschaltet",
                  file=sys.stderr)
            session.fail(PROBLEM_NO_YTDLP)
            return
        began = time.monotonic()
        tracks, from_cache = self._load_tracks(session)
        session.tracks = tracks
        if session.stop.is_set():
            return
        if not tracks:
            print("YouTube-Mix: keine abspielbaren Titel gefunden", file=sys.stderr)
            session.fail(PROBLEM_EMPTY)
            return

        order: list[Track] = []
        last: Track | None = None
        failures = 0            # Titel in Folge, die das Backend nicht abspielen konnte
        pending: _Job | None = None     # naechster zufaelliger Titel, schon vorgeladen
        replay: _Job | None = None      # Titel aus dem Verlauf (Vorheriger Titel)

        while not session.stop.is_set():
            from_history = replay is not None
            if from_history:
                job, replay = replay, None      # der vorgeladene naechste bleibt fuer danach
            else:
                if pending is None:
                    pending = _Job(self._resolve_next, session, tracks, order, last)
                job, pending = pending, None

            if not self._wait(session, job):
                return
            if job.error is not None and from_history:
                print(f"YouTube-Mix: vorheriger Titel nicht abspielbar ({job.error})",
                      file=sys.stderr)
                continue
            if job.error is not None:
                print(f"YouTube-Mix: {job.error}", file=sys.stderr)
                if isinstance(job.error, Blocked):
                    session.fail(PROBLEM_BLOCKED, blocked=True)
                elif isinstance(job.error, _Empty):
                    session.fail(PROBLEM_EMPTY)
                else:
                    session.fail(PROBLEM_UNPLAYABLE)
                return
            track, resolved = job.result
            if time.monotonic() - resolved.at > RESOLVE_MAX_AGE:    # nach sehr langem Titel
                continue        # URL womoeglich abgelaufen - lieber einen frischen Titel
            if all(t.url != track.url for t in session.tracks):
                continue        # wurde entfernt, waehrend er schon vorgeladen war

            started = self._start_track(session, resolved)
            if session.stop.is_set():
                return
            if not started:
                failures += 1
                if failures >= MAX_FAILURES:
                    session.fail(PROBLEM_UNPLAYABLE)
                    return
                continue

            if last is None:    # Startdauer ins Log - hilft, wenn es mal wieder lange dauert
                origin = "aus dem Cache" if from_cache else "neu eingelesen"
                print(f"YouTube-Mix: erster Titel nach {time.monotonic() - began:.1f} s "
                      f"({len(tracks)} Titel, Playlists {origin})", file=sys.stderr)
            last = track
            session.skip.clear()
            session.back = False
            session.history.append((track, resolved))
            del session.history[:-HISTORY_SIZE]
            session.track = track
            session.title = resolved.title
            session.state = "playing"
            if pending is None:
                pending = _Job(self._resolve_next, session, tracks, order, last)    # schon mal vorbereiten

            outcome = self._wait_for_end(session)
            if outcome == "stopped":
                return
            if outcome == "never_started":
                failures += 1
                if failures >= MAX_FAILURES:
                    session.fail(PROBLEM_UNPLAYABLE)
                    return
                continue
            failures = 0
            if outcome == "skipped":
                if session.back:
                    session.back = False
                    entry = self._previous_entry(session)
                    if entry is not None:
                        replay = _Job(self._replay, entry)
                session.title = None
                session.track = None
                session.status = "Lade Titel …"
                with self._lock:
                    if session.stop.is_set():
                        return
                    self._backend.stop()
