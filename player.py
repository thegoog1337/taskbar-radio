"""Audio-Backends fuer den Webradio-Tray.

Zwei austauschbare Backends:

* ``VlcPlayer``   - nutzt libvlc (VLC-Installation + ``python-vlc``).
                    Kann Lautstaerke live setzen und liefert den ICY-Titel
                    ("Jetzt laeuft ...") des Streams.
* ``FfplayPlayer`` - startet ``ffplay`` als unsichtbaren Subprozess.
                    Keine Metadaten, Lautstaerke nur per Neustart.

``create_player()`` waehlt automatisch das beste verfuegbare Backend und
umhuellt es mit ``MixAwarePlayer``, der zusaetzlich YouTube-Mixe abspielt
(siehe ``youtube_mix``).
"""

from __future__ import annotations

import os
import shutil
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

import youtube_mix

# Verhindert, dass ffplay ein Konsolenfenster aufblitzen laesst.
_CREATE_NO_WINDOW = 0x08000000

# Uebliche VLC-Installationspfade unter Windows.
_VLC_DIRS = (
    r"C:\Program Files\VideoLAN\VLC",
    r"C:\Program Files (x86)\VideoLAN\VLC",
)


class PlayerError(RuntimeError):
    """Backend konnte nicht gestartet werden oder der Stream lief nicht an."""


def resolve_playlist(url: str, timeout: float = 15.0) -> str:
    """Loest .m3u/.pls-Playlists zur eigentlichen Stream-URL auf.

    Viele Sender (z. B. sunshine live) liefern pro Abruf eine frische URL mit
    zeitlich begrenztem Token - deshalb wird bei jedem Start neu aufgeloest und
    nichts zwischengespeichert. VLC kann Playlists selbst, ffplay nicht.
    """
    if not url.lower().split("?")[0].endswith((".m3u", ".m3u8", ".pls")):
        return url
    if url.lower().split("?")[0].endswith(".m3u8"):
        return url  # HLS - das ist bereits der Stream, keine Container-Playlist

    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
    except OSError as exc:
        raise PlayerError(f"Playlist nicht abrufbar: {url} ({exc})") from exc

    for raw in body.splitlines():
        line = raw.strip()
        if line.lower().startswith("file"):      # .pls: File1=http://...
            _, _, line = line.partition("=")
            line = line.strip()
        if line.startswith(("http://", "https://")):
            return line

    raise PlayerError(f"Playlist enthaelt keine Stream-URL: {url}")


class BasePlayer:
    """Gemeinsame Schnittstelle aller Backends."""

    name = "base"
    supports_metadata = False
    can_skip = False        # nur bei YouTube-Mixen: "Naechster Titel" moeglich
    problem: str | None = None  # Klartext-Grund, wenn die Wiedergabe scheitert

    def play(self, url: str) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def set_volume(self, volume: int) -> None:
        raise NotImplementedError

    def now_playing(self) -> str | None:
        """Aktueller Titel laut Stream-Metadaten, sonst ``None``."""
        return None

    def is_alive(self) -> bool:
        """True, solange der Stream laeuft oder gerade puffert."""
        return False

    def audio_devices(self) -> list[tuple[str, str]] | None:
        """Ausgabegeraete als ``(id, Name)`` - ``None``, wenn das Backend
        keine Auswahl kann. Die Windows-Standardausgabe ist nicht enthalten."""
        return None

    def set_audio_device(self, device: str) -> None:
        """Waehlt das Ausgabegeraet, ``""`` ist der Windows-Standard."""

    def release(self) -> None:
        self.stop()


# --------------------------------------------------------------------------- #
# VLC
# --------------------------------------------------------------------------- #

def _register_vlc_paths() -> bool:
    """Macht libvlc.dll fuer ``python-vlc`` auffindbar.

    ``python-vlc`` sucht die DLL ueber die Registry; wenn VLC portabel oder
    ohne Registry-Eintrag installiert ist, schlaegt das fehl. Wir setzen daher
    die von python-vlc ausgewerteten Umgebungsvariablen selbst.
    """
    if os.environ.get("PYTHON_VLC_LIB_PATH"):
        return True

    for folder in _VLC_DIRS:
        lib = os.path.join(folder, "libvlc.dll")
        if os.path.isfile(lib):
            os.environ["PYTHON_VLC_LIB_PATH"] = lib
            os.environ["PYTHON_VLC_MODULE_PATH"] = os.path.join(folder, "plugins")
            if hasattr(os, "add_dll_directory"):
                try:
                    os.add_dll_directory(folder)
                except OSError:
                    pass
            return True
    return False


ICY_POLL_SECONDS = 15.0     # so oft fragt der Titel-Notbehelf beim Sender nach
ICY_FALLBACK_AFTER = 4.0    # so lange bekommt VLC Zeit, den Titel selbst zu liefern

_STREAM_TITLE = re.compile(rb"StreamTitle='(.*?)';", re.S)


def read_icy_title(url: str, timeout: float = 10.0) -> str | None:
    """Liest einmal den ICY-Titel ("Jetzt laeuft") direkt aus dem Stream.

    Holt dafuer nur den ersten Audio-Block samt Metadaten (bei 192 kbit/s
    etwa 16 KB) und trennt die Verbindung wieder. ``None``, wenn der Sender
    keine ICY-Metadaten schickt oder der Titel leer ist.
    """
    request = urllib.request.Request(
        url, headers={"Icy-MetaData": "1", "User-Agent": "taskbar-radio"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        metaint = int(response.headers.get("icy-metaint") or 0)
        if metaint <= 0:
            return None
        remaining = metaint
        while remaining > 0:                # Audio vor dem Metadatenblock ueberspringen
            chunk = response.read(min(remaining, 65536))
            if not chunk:
                return None
            remaining -= len(chunk)
        length = response.read(1)
        if not length:
            return None
        block = response.read(length[0] * 16)
    match = _STREAM_TITLE.search(block)
    if not match:
        return None
    raw = match.group(1)
    try:
        title = raw.decode("utf-8")
    except UnicodeDecodeError:
        title = raw.decode("latin-1")
    return title.strip() or None


class _IcyTitlePoller:
    """Fragt den ICY-Titel eines Streams regelmaessig selbst ab.

    Notbehelf fuer Sender, bei denen VLC die Titel nicht auswertet (z. B. die
    ORF-Streams): kurze Verbindung alle ``ICY_POLL_SECONDS``, also nur ein
    Bruchteil der Datenmenge des eigentlichen Streams. Schickt der Sender gar
    keine Metadaten, hoert der Thread von selbst auf.
    """

    def __init__(self, url: str) -> None:
        self.url = url
        self.title: str | None = None
        self._stop = threading.Event()
        threading.Thread(target=self._run, daemon=True, name="icy-title").start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        failures = 0
        while not self._stop.is_set():
            try:
                title = read_icy_title(self.url)
                failures = 0
                if title is None and self.title is None:
                    return              # Sender liefert keine Titel - nicht weiter fragen
                self.title = title
            except (OSError, ValueError) as exc:
                failures += 1
                if failures == 3:
                    print(f"Titelabfrage fehlgeschlagen: {exc}", file=sys.stderr)
            self._stop.wait(ICY_POLL_SECONDS)


class VlcPlayer(BasePlayer):
    name = "VLC"
    supports_metadata = True

    def __init__(self, network_caching_ms: int = 1500) -> None:
        _register_vlc_paths()
        import vlc  # noqa: PLC0415 - bewusst lazy, damit der Import-Fehler abfangbar bleibt

        self._vlc = vlc
        self._instance = vlc.Instance(
            "--no-video",
            "--quiet",
            f"--network-caching={network_caching_ms}",
        )
        if self._instance is None:
            raise PlayerError(
                "libvlc liess sich nicht initialisieren. Passt die VLC-Architektur "
                "(64-Bit) zur Python-Installation?"
            )
        self._player = self._instance.media_player_new()
        self._lock = threading.Lock()
        self._volume = 80
        self._stream_url: str | None = None     # aufgeloeste URL des laufenden Streams
        self._started_at = 0.0
        self._icy: _IcyTitlePoller | None = None
        self._device = ""       # Ausgabegeraet (MMDevice-ID), "" = Windows-Standard
        self._device_tries = 0  # Nachsetzversuche fuer das Geraet seit dem letzten Start

    def _stop_icy(self) -> None:
        if self._icy is not None:
            self._icy.stop()
            self._icy = None

    def play(self, url: str) -> None:
        # VLCs MediaPlayer folgt .m3u/.pls nicht (das koennte nur ein
        # MediaListPlayer) - deshalb loesen wir Playlists selbst auf.
        stream_url = resolve_playlist(url)
        with self._lock:
            self._stop_icy()
            self._stream_url = stream_url if stream_url.startswith(("http://", "https://")) else None
            self._started_at = time.monotonic()
            media = self._instance.media_new(stream_url)
            self._player.set_media(media)
            if self._player.play() == -1:
                raise PlayerError(f"Stream konnte nicht gestartet werden: {url}")
            self._device_tries = 0      # das Geraet setzt _apply_device, sobald das Output steht
            # Direkt nach play() existiert das Audio-Output evtl. noch nicht;
            # der Watchdog setzt die Lautstaerke daher zyklisch nach.
            self._player.audio_set_volume(self._volume)

    def stop(self) -> None:
        with self._lock:
            self._stop_icy()
            self._stream_url = None
            self._player.stop()

    def set_volume(self, volume: int) -> None:
        volume = max(0, min(100, int(volume)))
        with self._lock:
            self._volume = volume
            self._player.audio_set_volume(volume)
            self._apply_device()

    def _apply_device(self) -> None:
        """Setzt das gewaehlte Geraet, sobald das Audio-Output laeuft.

        Vor dem Start oder direkt danach ignoriert VLC den Wunsch teils. Der
        Watchdog ruft ``set_volume`` jede Sekunde auf - darueber wird hier
        nachgesetzt, hoechstens ein paar Mal, falls das Geraet fehlt.
        """
        if not self._device or self._device_tries >= 3:
            return
        if self._player.get_state() != self._vlc.State.Playing:
            return
        if self._player.audio_output_device_get() == self._device:
            return
        self._device_tries += 1
        self._player.audio_output_device_set(None, self._device)

    def audio_devices(self) -> list[tuple[str, str]] | None:
        vlc = self._vlc
        devices: list[tuple[str, str]] = []
        with self._lock:
            head = vlc.libvlc_audio_output_device_list_get(self._instance, b"mmdevice")
            node = head
            while node:
                entry = node.contents
                device = (entry.device or b"").decode("utf-8", "replace")
                name = (entry.description or b"").decode("utf-8", "replace")
                if device:                  # "" ist der Standard - den bietet die App selbst an
                    devices.append((device, name or device))
                node = entry.next
            if head:
                vlc.libvlc_audio_output_device_list_release(head)
        return devices

    def set_audio_device(self, device: str) -> None:
        with self._lock:
            if device == self._device:
                return
            self._device = device
            self._device_tries = 0
            # Waehrend der Wiedergabe sofort umschalten, sonst sobald das Output steht.
            if self._player.get_state() == self._vlc.State.Playing:
                self._player.audio_output_device_set(None, device)

    def now_playing(self) -> str | None:
        with self._lock:
            media = self._player.get_media()
            if media is None:
                return None
            mrl = media.get_mrl() or ""
            plain_mrl = urllib.parse.unquote(mrl)   # VLC kodiert z. B. "#" und ";" in der MRL
            for key in (self._vlc.Meta.NowPlaying, self._vlc.Meta.Title):
                value = (media.get_meta(key) or "").strip()
                # Ohne ICY-Metadaten setzt VLC den Dateinamen als Titel -
                # "play.m3u" ist keine sinnvolle Anzeige.
                if value and value not in mrl and value not in plain_mrl:
                    self._stop_icy()    # VLC liefert selbst - Notbehelf nicht noetig
                    return value

            # Manche Sender (z. B. ORF) senden Titel, die VLC nicht auswertet.
            # Dann nach kurzer Wartezeit selbst nachfragen.
            if (self._icy is None and self._stream_url
                    and time.monotonic() - self._started_at > ICY_FALLBACK_AFTER):
                self._icy = _IcyTitlePoller(self._stream_url)
            return self._icy.title if self._icy is not None else None

    def is_alive(self) -> bool:
        states = self._vlc.State
        with self._lock:
            state = self._player.get_state()
        return state in (
            states.Opening,
            states.Buffering,
            states.Playing,
            states.Paused,
        )

    def release(self) -> None:
        self.stop()
        with self._lock:
            self._player.release()
            self._instance.release()


# --------------------------------------------------------------------------- #
# ffplay
# --------------------------------------------------------------------------- #

class FfplayPlayer(BasePlayer):
    name = "ffplay"
    supports_metadata = False

    def __init__(self, executable: str | None = None) -> None:
        exe = executable or shutil.which("ffplay")
        if not exe:
            raise PlayerError("ffplay wurde nicht im PATH gefunden.")
        self._exe = exe
        self._proc: subprocess.Popen | None = None
        self._url: str | None = None
        self._volume = 80
        self._lock = threading.Lock()

    def _spawn(self, url: str) -> None:
        self._proc = subprocess.Popen(
            [
                self._exe,
                "-nodisp",           # kein Videofenster
                "-autoexit",
                "-loglevel", "quiet",
                "-volume", str(self._volume),
                url,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW,
        )

    def play(self, url: str) -> None:
        self.stop()
        stream_url = resolve_playlist(url)   # ffplay versteht keine .m3u/.pls
        with self._lock:
            self._url = url
            try:
                self._spawn(stream_url)
            except OSError as exc:
                raise PlayerError(f"ffplay liess sich nicht starten: {exc}") from exc

    def stop(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()

    def set_volume(self, volume: int) -> None:
        volume = max(0, min(100, int(volume)))
        with self._lock:
            if volume == self._volume:
                return
            self._volume = volume
            url, running = self._url, self._proc is not None and self._proc.poll() is None
        # ffplay kann die Lautstaerke nicht zur Laufzeit aendern -> Neustart.
        if running and url:
            self.play(url)

    def is_alive(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None


# --------------------------------------------------------------------------- #
# YouTube-Mixe
# --------------------------------------------------------------------------- #

class MixAwarePlayer(BasePlayer):
    """Spielt normale Sender ueber das Backend und YouTube-Mixe ueber die
    ``MixEngine`` - mit derselben Schnittstelle, sodass die App den Unterschied
    nicht kennen muss. Mixe erkennt er an der abgeleiteten ``yt-mix:``-URL."""

    supports_metadata = True    # Mixe liefern Titel auch ueber ffplay

    def __init__(self, backend: BasePlayer, playlist_cache=None, playlist_edits=None) -> None:
        self._backend = backend
        self._engine = youtube_mix.MixEngine(
            backend, cache=youtube_mix.PlaylistCache(playlist_cache),
            edits=youtube_mix.PlaylistEdits(playlist_edits),
        )
        self._mix = False

    @property
    def name(self) -> str:
        return self._backend.name

    @property
    def can_skip(self) -> bool:
        return self._mix and self._engine.can_skip

    @property
    def problem(self) -> str | None:
        return self._engine.problem if self._mix else None

    def play(self, url: str) -> None:
        sources = youtube_mix.mix_sources(url)
        if sources is None:
            self._engine.stop()
            self._mix = False
            self._backend.play(url)
        else:
            self._mix = True
            self._engine.start(sources)     # kehrt sofort zurueck, Laden laeuft im Hintergrund

    def retry_now(self) -> None:
        self._engine.retry_now()

    def skip(self) -> None:
        self._engine.skip()

    @property
    def can_go_back(self) -> bool:
        return self._mix and self._engine.can_go_back

    def previous(self) -> bool:
        return self._mix and self._engine.previous()

    # -- Favoriten / Entfernen (nur bei Playlists) ------------------------- #

    def current_track(self):
        return self._engine.current() if self._mix else None

    def is_favorite(self, url: str) -> bool:
        return self._engine.edits.is_favorite(url)

    def favorite_count(self) -> int:
        return len(self._engine.edits.favorites())

    def favorite_urls(self) -> list[str]:
        return [track.url for track in self._engine.edits.favorites()]

    def favorite_current(self):
        return self._engine.favorite_current() if self._mix else None

    def remove_current(self):
        return self._engine.remove_current() if self._mix else None

    def stop(self) -> None:
        self._engine.stop()
        self._mix = False
        self._backend.stop()

    def set_volume(self, volume: int) -> None:
        self._backend.set_volume(volume)

    def audio_devices(self) -> list[tuple[str, str]] | None:
        return self._backend.audio_devices()

    def set_audio_device(self, device: str) -> None:
        self._backend.set_audio_device(device)

    def now_playing(self) -> str | None:
        return self._engine.now_playing() if self._mix else self._backend.now_playing()

    def is_alive(self) -> bool:
        return self._engine.is_alive() if self._mix else self._backend.is_alive()

    def release(self) -> None:
        self._engine.stop()
        self._backend.release()


# --------------------------------------------------------------------------- #
# Auswahl
# --------------------------------------------------------------------------- #

def create_player(preferred: str = "auto", playlist_cache=None,
                  playlist_edits=None) -> BasePlayer:
    """Erzeugt das beste verfuegbare Backend (samt Mix-Unterstuetzung).

    ``preferred`` ist ``"auto"``, ``"vlc"`` oder ``"ffplay"``. ``playlist_cache``
    ist der Pfad der Datei, in der die Titellisten der YouTube-Playlists
    zwischen den Starts aufgehoben werden (``None``: nur im Speicher),
    ``playlist_edits`` die Datei mit Favoriten und entfernten Titeln.
    """
    preferred = (preferred or "auto").lower()
    if preferred == "vlc":
        order = ("vlc",)
    elif preferred == "ffplay":
        order = ("ffplay",)
    else:
        order = ("vlc", "ffplay")

    factories = {"vlc": VlcPlayer, "ffplay": FfplayPlayer}
    problems: list[str] = []

    for key in order:
        try:
            return MixAwarePlayer(factories[key](), playlist_cache, playlist_edits)
        except Exception as exc:  # ImportError, OSError, PlayerError ...
            problems.append(f"{key}: {exc}")

    raise PlayerError(
        "Kein Audio-Backend verfuegbar.\n"
        + "\n".join(problems)
        + "\n\nAbhilfe: 'pip install python-vlc' (mit installiertem VLC) "
        "oder ffmpeg/ffplay in den PATH legen."
    )
