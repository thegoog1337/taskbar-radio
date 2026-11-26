"""Tray-Icons zur Laufzeit zeichnen - keine Binaerdateien noetig.

Das Icon zeigt die *Aktion*, die ein Linksklick ausloest:
gestoppt -> Play-Dreieck, laeuft -> Pause-Balken.
Die Farbe kodiert den Zustand (grau/orange/gruen/rot).
"""

from __future__ import annotations

from functools import lru_cache

from PIL import Image, ImageDraw

SIZE = 64

# Zustand -> (Hintergrundfarbe, Symbol)
_STATES = {
    "idle":      ((122, 128, 141, 255), "play"),
    "buffering": ((214, 158, 46, 255),  "play"),
    "playing":   ((46, 178, 118, 255),  "pause"),
    "error":     ((214, 79, 79, 255),   "play"),
}

_FG = (255, 255, 255, 255)


def _draw_play(draw: ImageDraw.ImageDraw) -> None:
    # Optisch zentriert: das Dreieck wirkt sonst nach links versetzt.
    draw.polygon([(26, 19), (26, 45), (47, 32)], fill=_FG)


def _draw_pause(draw: ImageDraw.ImageDraw) -> None:
    draw.rounded_rectangle([23, 20, 29, 44], radius=2, fill=_FG)
    draw.rounded_rectangle([35, 20, 41, 44], radius=2, fill=_FG)


_SYMBOLS = {"play": _draw_play, "pause": _draw_pause}


@lru_cache(maxsize=len(_STATES))
def icon_for(state: str) -> Image.Image:
    """Liefert das Icon fuer ``idle``/``buffering``/``playing``/``error``."""
    background, symbol = _STATES.get(state, _STATES["idle"])

    image = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse([2, 2, SIZE - 3, SIZE - 3], fill=background)
    _SYMBOLS[symbol](draw)
    return image


if __name__ == "__main__":  # Vorschau aller Zustaende
    strip = Image.new("RGBA", (SIZE * len(_STATES), SIZE), (255, 255, 255, 255))
    for index, state in enumerate(_STATES):
        strip.paste(icon_for(state), (index * SIZE, 0), icon_for(state))
    strip.show()
