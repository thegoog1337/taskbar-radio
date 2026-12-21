<p align="center">
  <img src="assets/banner.png" alt="Taskbar Radio – Webradio, Playlists, Wetter und Aktien als Chips in der Windows-Taskleiste" width="100%">
</p>

# taskbar-radio

Webradio als Play/Pause-Button direkt in der Windows-Taskleiste – auf **jedem**
Monitor, jeweils rechts außen neben Infobereich bzw. Uhr, aber außerhalb des
Icon-Trays.

* **Linksklick** → Wiedergabe starten / stoppen
* **Mausrad beim Drüberfahren** → Lautstärke in 5er-Schritten
* **Rechtsklick** → **Live Sender** und **Playlists** (jeweils mit Kategorien,
  Hinzufügen und Verwalten), laufender Titel (Linksklick sucht ihn auf YouTube,
  Rechtsklick kopiert ihn in die Zwischenablage; nur sichtbar, solange ein Titel
  bekannt ist),
  Einstellungen (Ausgabegerät, Autostart, Discord, Temperatur, Wetter-Ort,
  Aktienkurse, Ticker, Reihenfolge der Pills), Beenden
* **Ausgabegerät**: Rechtsklick → Einstellungen → „Ausgabegerät" listet alle
  Lautsprecher, Kopfhörer und DACs. Die Wahl gilt sofort, auch mitten im Titel,
  und bleibt gespeichert. „Windows-Standard" folgt dem Gerät, das in Windows
  eingestellt ist. Ist das gewählte Gerät abgesteckt, spielt die App über den
  Standard weiter. Geht nur mit VLC, nicht mit ffplay.
* **Hovern** → Sprechblase mit Sender und laufendem Titel (ICY-Metadaten)
* **Temperatur-Chip** daneben: aktuelle Temperatur in °C (siehe unten)
* **Kurs-Chip** daneben: Aktienkurse in Euro, wechseln im Intervall (siehe unten)
* Die **Reihenfolge der drei Pills** ist frei wählbar: Rechtsklick →
  Einstellungen → „Reihenfolge der Pills" bietet alle sechs Anordnungen
  (von links nach rechts gelesen; die letzte sitzt neben der Uhr)

Das Symbol zeigt immer, was ein Linksklick bewirkt:

| Symbol | Bedeutung |
|--------|-----------|
| graues ▶ | gestoppt – Klick startet |
| oranges ▶ | verbindet / puffert |
| grünes ▮▮ | läuft – Klick stoppt |
| rotes ▶ | keine Verbindung, versucht automatisch erneut |

Beim Scrollen wird für gut eine Sekunde die Lautstärke als Zahl mit Balken
eingeblendet.

## Benutzen

```bash
dist\TaskbarRadio.exe
```

Die App bringt **keine Sender mit** – die Senderliste ist beim ersten Start
leer. Sender und Playlists fügst du über das Rechtsklick-Menü hinzu (siehe
„Sender anpassen" und „Playlists"); sie landen in einer `stations.json` neben
der EXE. Ebenso entsteht dort eine `settings.json` mit zuletzt gewähltem
Sender, Lautstärke und Autostart-Einstellung.

Voraussetzung ist **VLC** (64-Bit, passend zur EXE). Ohne VLC greift die App auf
`ffplay` aus FFmpeg im `PATH` zurück – dann allerdings ohne Titelanzeige, und
eine Lautstärkeänderung startet den Stream kurz neu. Ist keins von beiden da,
erscheint ein Fehlerdialog.

Ein zweiter Start beendet sich sofort wieder – es gibt immer nur eine Instanz,
sonst hingen mehrere Buttons nebeneinander in der Taskleiste.

## Autostart mit Windows

`Win`+`R` → `shell:startup` → eine Verknüpfung auf `TaskbarRadio.exe` in den
geöffneten Ordner legen.

*„Beim Start automatisch abspielen"* ist voreingestellt: Der zuletzt gewählte
Sender läuft direkt los. Abschalten lässt sich das im Rechtsklick-Menü.

## Sender anpassen

Am einfachsten direkt in der App: **Rechtsklick → Live Sender → „Sender
hinzufügen …"** bzw. **„Sender verwalten …"**. Der Dialog kann Sender anlegen,
ändern und entfernen und jedem Sender eine **Kategorie** zuordnen – das Menü
gruppiert die Sender dann in Untermenüs pro Kategorie. Eine neue Kategorie
entsteht, indem ihr Name einfach ins Kategorienfeld getippt wird; verliert
eine Kategorie ihren letzten Sender, verschwindet sie von selbst. Einträge ohne
Kategorie stehen direkt im Untermenü. Die **Reihenfolge** lässt sich direkt
in der Liste ändern: Einträge einfach mit der Maus an die gewünschte Stelle
ziehen. Alle Änderungen gelten sofort und landen in `stations.json`. Live
Sender und Playlists haben je einen eigenen Dialog („Sender verwalten" und
„Playlists verwalten"), der nur die eigene Art zeigt.

Alternativ lässt sich `stations.json` neben der EXE weiterhin von Hand
bearbeiten – die Reihenfolge entspricht dem Menü, `category` ist optional:

```json
{
  "stations": [
    { "name": "sunshine live - Trance", "url": "https://…/play.m3u", "category": "Electro" }
  ]
}
```

`.m3u`- und `.pls`-Playlists sind erlaubt. Sie werden bei **jedem** Start neu
aufgelöst – nötig, weil Sender wie sunshine live pro Abruf eine URL mit
zeitlich begrenztem Token (`skey`) ausliefern. Eine einmal aufgelöste URL fest
einzutragen würde nach kurzer Zeit nicht mehr funktionieren.

## Playlists (YouTube)

Eine **Playlist** bündelt **mehrere YouTube-Playlists** unter einem Namen, die
dann in **zufälliger Reihenfolge** laufen:

1. **Rechtsklick → Playlists → „Playlist hinzufügen …"**
2. Namen eingeben
3. Die Playlist-Links ins große Feld einfügen – **einer pro Zeile**
4. **Hinzufügen** (Kategorie ist wie bei jedem Sender optional)

Die Playlist steht danach im Untermenü **Playlists** – getrennt von den
**Live Sendern**. Beim Start werden
alle Playlists gelesen, die Titel **aller** Links zusammen gemischt und
nacheinander abgespielt; ist die Liste durch, wird neu gemischt (ohne
Wiederholer an der Naht). Der nächste Titel wird schon während des laufenden
vorbereitet, es gibt also keine Pause dazwischen – auch nicht, wenn die
Playlist tote Einträge (privat, entfernt, gesperrt) enthält, die automatisch
übersprungen werden. Solange eine Playlist läuft, erscheint im Rechtsklick-Menü
**„Nächster Titel"** – dasselbe macht das Tastenkürzel **Strg+→**, egal welches
Fenster gerade vorn ist. Das Kürzel ist nur belegt, solange eine Playlist läuft;
in dieser Zeit kommt Strg+→ in anderen Programmen nicht an (dort heißt es meist
„ein Wort weiter"). Ändern lässt es sich in `settings.json` über
`"hotkey_next_track"`, z. B. `"ctrl+alt+right"`; leer schaltet es ab.
Der Titelname kommt von YouTube und wird wie bei
Radiosendern im Tooltip und im Discord-Status angezeigt.

Das Einlesen der Playlists dauert je nach YouTube einige Sekunden. Die
Titellisten werden deshalb in `playlist_cache.json` neben der EXE aufgehoben:
Nur beim allerersten Abspielen einer Playlist wird gewartet, danach startet
der erste Titel nach rund zwei Sekunden. Ist eine Liste älter als eine Stunde,
wird sie beim Abspielen im Hintergrund aufgefrischt – neue Titel einer
YouTube-Playlist sind also spätestens beim übernächsten Start dabei. Die Datei
darf jederzeit gelöscht werden. Wie lange der Start gedauert hat, steht in
`TaskbarRadio.log`.

**Favoriten und Titel entfernen.** Solange eine Playlist läuft, gelten
zusätzlich diese Tastenkürzel (systemweit, auch wenn ein anderes Fenster vorn
ist):

| Kürzel | Wirkung |
|--------|---------|
| `Strg`+`→` | nächster Titel |
| `Strg`+`←` | vorheriger Titel (mehrfach drücken geht weiter zurück) |
| `Strg`+`↑` | laufenden Titel zu den **Favoriten** hinzufügen |
| `Strg`+`↓` | laufenden Titel aus der Playlist **entfernen** und weiter |

Eine kurze Sprechblase über dem Radio-Button bestätigt beides; dieselben
Befehle stehen auch im Rechtsklick-Menü. Die Favoriten sind eine eigene
Playlist und stehen im Untermenü **Playlists** ganz oben. Entfernen wirkt auf
die YouTube-Playlist, aus der der Titel stammt – auch in „Mixed". Ist der
Titel ein Favorit (gelber Stern am Button), fliegt er dabei auch aus den
Favoriten; beim Abspielen der Favoriten nimmt es ihn nur aus den Favoriten. YouTube selbst bleibt
unverändert: Favoriten und entfernte Titel stehen in `playlist_edits.json`
neben der EXE. Wer einen Titel versehentlich entfernt hat, löscht ihn dort
aus dem Abschnitt `removed`. Die Kürzel lassen sich in `settings.json` ändern
(`hotkey_next_track`, `hotkey_previous_track`, `hotkey_favorite_track`,
`hotkey_remove_track`; leer = aus).

Gibt es mindestens zwei Playlists, steht im Untermenü oben zusätzlich
**„Mixed (alle Playlists)"**: Das spielt zufällig aus den Titeln sämtlicher
Playlists zusammen. „Mixed" ist kein gespeicherter Eintrag und passt sich
automatisch an, wenn Playlists dazukommen oder wegfallen.

In `stations.json` sieht eine Playlist so aus (`sources` statt `url`):

```json
{ "name": "Meine Playlist", "sources": ["https://www.youtube.com/playlist?list=…",
                                        "https://www.youtube.com/playlist?list=…"] }
```

Gedacht für öffentliche Playlists; auch einzelne Video-Links sind erlaubt, und
ein Link der Form `watch?v=…&list=…` lädt die ganze Playlist. Private Playlists
und Titel, die eine Anmeldung verlangen (privat, Altersbeschränkung), lassen
sich nicht abspielen und werden übersprungen. Die Auflösung übernimmt
[yt-dlp](https://github.com/yt-dlp/yt-dlp), die Wiedergabe wie bei den
Sendern VLC (bzw. ffplay). **yt-dlp gehört nicht zur App** und muss separat
vorhanden sein:

* **EXE:** `yt-dlp.exe` von der
  [offiziellen Release-Seite](https://github.com/yt-dlp/yt-dlp/releases/latest)
  herunterladen und neben `TaskbarRadio.exe` legen (oder irgendwo in den
  `PATH`). Das Rechtsklick-Menü bietet dafür „yt-dlp herunterladen …".
* **Aus dem Quellcode:** `pip install yt-dlp` genügt.

Fehlt yt-dlp, sind die Playlists im Menü ausgegraut; Sender, Wetter und Kurse
laufen normal. YouTube ändert seine Seiten oft – hört ein Mix irgendwann auf
zu funktionieren, hilft meist eine neue yt-dlp-Version (`yt-dlp.exe -U` bzw.
`pip install -U yt-dlp`).

**Sperre durch YouTube.** Bei sehr vielen Abrufen in kurzer Zeit verlangt
YouTube vorübergehend eine Bot-Prüfung für die eigene IP-Adresse. Die
Sprechblase zeigt dann „YouTube blockiert gerade Abrufe – später erneut
versuchen". Die App hört in dem Fall sofort auf und fragt 15 Minuten lang
nicht mehr nach, weil jeder weitere Versuch die Sperre verlängert. Im
normalen Betrieb (ein Abruf pro Titel) passiert das nicht; die Sperre löst
sich von selbst, meist innerhalb von Stunden.

## Kurs-Chip (Aktien)

Ganz links sitzt ein Chip mit **Firmenlogo, Ticker und rechts untereinander
dem aktuellen Kurs in Euro und der Veränderung in Prozent** (grün = im Plus,
rot = im Minus). Gibt es zu einem Ticker kein Logo (z. B. Krypto), entfällt es. Mehrere Ticker
wechseln im eingestellten Intervall durch; ein **Linksklick** öffnet den
TradingView-Chart des gerade gezeigten Tickers im Browser. Hovern zeigt Firmenname, Kurs in der Handelswährung und den
Zeitpunkt des Kurses.

Ticker und Intervall: **Rechtsklick → Einstellungen → „Aktien-Ticker
ändern …"** (ein Ticker pro Zeile, Reihenfolge = Wechselreihenfolge).
Aus- und einschalten: **„Aktienkurse anzeigen"**. Voreingestellt sind als
Beispiel Apple (`AAPL`), Microsoft (`MSFT`) und SAP (`SAP.DE`) im 8-Sekunden-Wechsel.

Die Daten kommen von Yahoo Finance (ohne API-Schlüssel, Abfrage alle zwei
Minuten) – die Ticker sind deshalb Yahoo-Symbole: US-Werte ohne Zusatz
(`AAPL`), Xetra mit `.DE` (`SAP.DE`), Krypto als `BTC-EUR`. Der Dialog prüft
jeden Ticker beim Übernehmen. Kurse in fremder Währung werden mit dem
aktuellen Wechselkurs in Euro umgerechnet; die Prozentzahl bezieht sich auf
den Schlusskurs des Vortags in der Handelswährung, zeigt also die Bewegung
der Aktie selbst. Je nach Börse sind die Kurse zeitverzögert, außerhalb der
Handelszeiten steht der letzte Schlusskurs da. In einer senkrechten
Taskleiste ist für den Chip kein Platz, dort entfällt er.

## Temperatur-Chip

Links neben dem Radio-Button sitzt ein zweiter Chip mit der aktuellen
Temperatur in °C (voreingestellt für **Berlin**, änderbar). Hovern zeigt Ort,
Temperatur auf eine Nachkommastelle, Wetterlage und die Beobachtungszeit;
Linksklick fragt sofort neu ab. Die Daten kommen von
[Open-Meteo](https://open-meteo.com) (kostenlos, kein API-Schlüssel) und werden
alle zehn Minuten geholt. Ohne Netz bleibt der letzte Wert bis zu einer Stunde
stehen, danach zeigt der Chip einen Strich.

Aus- und einschalten: **Rechtsklick → Einstellungen → „Temperatur anzeigen“**.
Daneben tauscht **„Temperatur neben der Uhr“** die Plätze der beiden Chips.
**„Wetter-Ort ändern …“** öffnet eine Ortssuche (Open-Meteo-Geocoding): Ort
eintippen, Enter, Treffer wählen, Übernehmen – die Koordinaten landen in
`settings.json` (`weather_location`, `weather_latitude`, `weather_longitude`)
und können dort auch von Hand geändert werden.

## Discord Rich Presence

Zeigt im Discord-Profil als **„Hört … zu“**-Status an, welcher Titel gerade
läuft und auf welchem Sender (bei VLC per ICY-Metadaten; bei `ffplay` nur der
Status, da dieses Backend keine Titel liefert). Die live tickende
Laufzeitanzeige zeigt die Zeit des **aktuellen Songs** (setzt bei jedem
Titelwechsel neu an); die **Gesamtzeit** seit dem letzten Wiedergabestart
steht minutengenau (z. B. „1 h 23 min“) neben dem Sendernamen – Senderwechsel
unterbrechen sie nicht, nur Stoppen/Neustarten.

1. Auf https://discord.com/developers/applications (im eigenen Discord-Account
   angemeldet) auf **New Application** klicken und einen Namen vergeben –
   das ist der Name, der standardmäßig neben dem Status erscheint.
2. Auf der Seite **General Information** die **Application ID** kopieren.
3. Die ID in `settings.json` neben der EXE eintragen:
   ```json
   { "discord_client_id": "1234567890123456789" }
   ```
   (Datei existiert erst nach dem ersten Start – Zeile ergänzen und speichern,
   `radio_taskbar.py` liest sie beim nächsten Start ein.)
4. Neu starten. Unter Rechtsklick → Einstellungen erscheint jetzt **„Discord-Status
   anzeigen“** (voreingestellt an) – darüber lässt sich die Anzeige jederzeit
   abschalten, ohne die Client-ID zu entfernen.

Optional, ebenfalls in `settings.json`:

| Schlüssel | Wirkung |
|-----------|---------|
| `discord_name` | Anzeigename im Status („Hört *Name* zu“). Leer = Name der Discord-Anwendung. |
| `discord_large_image` | Bild neben dem Status: entweder der **Asset-Schlüssel** eines im Developer-Portal unter *Rich Presence → Art Assets* hochgeladenen Bildes oder eine `https://`-URL. Leer = App-Icon der Discord-Anwendung. |

Als Bild eignet sich `assets/discord.png` (1024×1024, erzeugt `make_icon.py`):
im Developer-Portal hochladen – entweder als **App Icon** (dann ist kein
Schlüssel nötig) oder unter *Art Assets* mit einem Namen wie `radio` und dann
`"discord_large_image": "radio"` eintragen.

Ohne Client-ID oder ohne installiertes `pypresence` bleibt der Menüpunkt
einfach weg – der Rest der App läuft unverändert. Läuft Discord gerade nicht
oder wird es beendet, verbindet sich die App automatisch neu, sobald es wieder
da ist. Der gesamte Discord-Verkehr läuft in einem eigenen Thread; die
Bedienung wartet nie auf Discord.

Als EXE schreibt die App Fehlermeldungen (auch die von Discord) in
`TaskbarRadio.log` neben der EXE – die Datei wird bei jedem Start neu angelegt.

## Aus dem Quellcode starten

```bash
pip install -r requirements.txt
python radio_taskbar.py
```

`pythonw radio_taskbar.py` startet ohne Konsolenfenster; mit `python` sind
Fehlermeldungen sichtbar.

## EXE neu bauen

```bash
build.bat
```

Erzeugt `assets\radio.ico` und daraus `dist\TaskbarRadio.exe` (eine Datei, kein
Konsolenfenster, ~17 MB). VLC wird bewusst **nicht** mitgeliefert – die EXE
sucht die installierte libvlc zur Laufzeit.

Die EXE muss beendet sein, bevor neu gebaut wird, sonst sperrt Windows die
Datei.

## Dateien

| Datei | Zweck |
|-------|-------|
| `radio_taskbar.py` | Hauptprogramm: Buttons, Menü, Zustandslogik, Watchdog |
| `winui.py` | Win32-Schicht: Taskleisten-Geometrie, Layered Windows, Mausrad-Hook |
| `button_render.py` | zeichnet Button und Sprechblase (keine Bilddateien nötig) |
| `player.py` | Audio-Backends (VLC / ffplay) + Playlist-Auflösung |
| `youtube_mix.py` | YouTube-Playlist-Mixe: Auflösung per yt-dlp (extern), Zufallsreihenfolge, Titelwechsel |
| `config.py` | Senderliste und Einstellungen |
| `station_editor.py` | Dialog „Sender verwalten" (Hinzufügen, Ändern, Kategorien) |
| `weather.py` | Temperatur und Ortssuche über Open-Meteo (eigener Thread) |
| `stocks.py` | Aktienkurse über Yahoo Finance, Umrechnung in Euro (eigener Thread) |
| `stocks_dialog.py` | Dialog „Aktien-Ticker“ (Ticker-Liste, Wechselintervall) |
| `location_dialog.py` | Dialog „Wetter-Ort“ (Ortssuche) |
| `discord_presence.py` | Discord Rich Presence (Titel + Sender im Discord-Profil, eigener Thread) |
| `stations.json` | deine Senderliste (entsteht beim Benutzen, nicht im Repository) |
| `make_icon.py` | erzeugt EXE-Icon und Discord-Bild (nur beim Bauen) |
| `make_banner.py` | erzeugt das Bild oben in dieser README (`assets/banner.png`) |
| `build.bat` | baut die EXE |
| `radio_tray.py` | ältere Variante als Symbol im Infobereich (Rückfallebene) |

## Technische Hinweise

**Wie der Button in die Taskleiste kommt.** Windows bietet dafür keine
offizielle Schnittstelle. Die App legt pro Taskleiste ein eigenes Fenster an und
hängt es per `SetParent` als Kind von `Shell_TrayWnd` bzw.
`Shell_SecondaryTrayWnd` ein. Dadurch wandert es mit der Taskleiste mit,
verschwindet bei Auto-Hide und legt sich nie über andere Fenster. Gezeichnet
wird mit `UpdateLayeredWindow`, also mit echtem Alphakanal – der Button passt
sich damit jeder Taskleistenfarbe an.

Ein Timer gleicht jede Sekunde ab, ob Taskleisten dazugekommen oder
verschwunden sind, und korrigiert die Positionen. Startet der Explorer neu,
sterben die Buttons mit ihm – ein unsichtbares Host-Fenster überlebt das und
legt sie neu an.

**Warum ein Maus-Hook fürs Scrollen.** Windows schickt `WM_MOUSEWHEEL` an das
*fokussierte* Fenster, nicht an das unter dem Zeiger. („Inaktive Fenster beim
Daraufzeigen scrollen" ist nur eine optionale Systemeinstellung.) Für
verlässliches Scrollen beim Hovern bleibt daher nur ein globaler
Low-Level-Hook. Der reicht das Ereignis sofort per `PostMessage` weiter und
schluckt es, damit die Taskleiste nichts mitbekommt.

**„Pause" ist ein echtes Stoppen.** Bei einem Livestream gibt es keine Stelle,
an der man später weitermachen könnte – nach dem Start läuft der Sender wieder
live. Das entspricht dem Verhalten aller Radio-Player.

**Verbindungsabbrüche** fängt ein Watchdog ab: bricht der Stream weg, wird das
Symbol rot und alle 4 Sekunden ein neuer Verbindungsversuch gestartet, bis es
wieder läuft.

## Lizenz

Der Code dieses Projekts steht unter der [MIT-Lizenz](LICENSE).

Die benutzten Bibliotheken gehören nicht zum Repository; sie werden über
`requirements.txt` installiert und stehen unter ihren eigenen Lizenzen:
Pillow (MIT-CMU), pywin32 (PSF), python-vlc (LGPL 2.1+), pypresence (MIT),
pystray (LGPLv3) und PyInstaller (GPL mit Ausnahme für gebaute Programme).
VLC wird nicht mitgeliefert, sondern muss installiert sein. Eine mit
`build.bat` gebaute EXE enthält diese Bibliotheken; wer sie weitergibt, legt
die Lizenzhinweise bei. **yt-dlp** (Unlicense) ist bewusst nicht enthalten –
weder im Repository noch in der EXE – und wird von jedem Nutzer selbst
installiert.

Wetterdaten: [Open-Meteo](https://open-meteo.com) (CC BY 4.0). Kurse: Yahoo
Finance (inoffizielle Schnittstelle, nur für den privaten Gebrauch). YouTube-
Playlists werden über yt-dlp abgespielt; dabei gelten die Nutzungsbedingungen
von YouTube.
