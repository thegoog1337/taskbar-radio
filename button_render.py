"""Zeichnet den Taskleisten-Button als PIL-Bild mit Alphakanal.

Das Bild wird per ``winui.paint_layered`` direkt ins Fenster geblittet, daher
braucht es keine Hintergrundfarbe - der Button liegt mit echter Transparenz
auf der Taskleiste, egal ob hell, dunkel oder mit Akzentfarbe.

Das Symbol zeigt die *Aktion* eines Linksklicks:
gestoppt -> Play-Dreieck, laeuft -> Pause-Balken.
"""

from __future__ import annotations

import io
import math
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

# Zustand -> Symbolfarbe
_COLORS = {
    "idle":      (232, 234, 238, 255),
    "buffering": (242, 184, 88, 255),
    "playing":   (104, 224, 168, 255),
    "error":     (240, 114, 114, 255),
}

_CHIP_IDLE = 18     # dezenter Schimmer, damit die Flaeche klickbar bleibt
_CHIP_HOVER = 52    # Hover-Highlight wie bei echten Taskleisten-Buttons

_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\segoeuib.ttf",   # Segoe UI Bold
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
)


@lru_cache(maxsize=8)
def _font(pixels: int) -> ImageFont.ImageFont:
    for path in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, pixels)
        except OSError:
            continue
    return ImageFont.load_default()


def _chip(draw: ImageDraw.ImageDraw, size: int, hover: bool) -> None:
    _chip_box(draw, size, size, hover)


def _chip_box(draw: ImageDraw.ImageDraw, width: int, height: int, hover: bool) -> None:
    alpha = _CHIP_HOVER if hover else _CHIP_IDLE
    draw.rounded_rectangle(
        [0, 0, width - 1, height - 1], radius=max(3, height // 5),
        fill=(255, 255, 255, alpha),
    )


def _play(draw: ImageDraw.ImageDraw, size: int, color) -> None:
    # Etwas nach rechts versetzt, sonst wirkt das Dreieck linkslastig.
    left = size * 0.36
    right = size * 0.70
    top = size * 0.28
    bottom = size * 0.72
    draw.polygon([(left, top), (left, bottom), (right, size / 2)], fill=color)


def _pause(draw: ImageDraw.ImageDraw, size: int, color) -> None:
    top, bottom = round(size * 0.29), round(size * 0.71)
    width = max(2, round(size * 0.11))
    gap = max(2, round(size * 0.13))
    center = size // 2
    # Bewusst rectangle statt rounded_rectangle: bei so schmalen Balken laesst
    # PIL sonst die mittlere Pixelspalte ungefuellt.
    for left in (center - gap // 2 - width, center + gap - gap // 2):
        draw.rectangle([left, top, left + width - 1, bottom], fill=color)


def _volume(draw: ImageDraw.ImageDraw, size: int, volume: int, color) -> None:
    """Zahl plus Balken - Rueckmeldung beim Scrollen ueber dem Button."""
    label = str(volume)
    font = _font(max(8, round(size * (0.40 if len(label) < 3 else 0.34))))

    box = draw.textbbox((0, 0), label, font=font)
    x = (size - (box[2] - box[0])) / 2 - box[0]
    y = (size * 0.42 - (box[3] - box[1])) / 2 - box[1]
    draw.text((x, y), label, font=font, fill=color)

    margin = max(3, round(size * 0.16))
    bar_top = round(size * 0.74)
    bar_bottom = bar_top + max(1, round(size * 0.09)) - 1
    draw.rectangle([margin, bar_top, size - margin - 1, bar_bottom], fill=(255, 255, 255, 60))
    if volume > 0:
        filled = margin + round((size - 2 * margin - 1) * volume / 100)
        draw.rectangle([margin, bar_top, filled, bar_bottom], fill=color)


_STAR = (255, 206, 64, 255)         # Favoriten-Stern
_STAR_EDGE = (24, 24, 28, 230)      # dunkler Rand - lesbar auf heller und dunkler Leiste


@lru_cache(maxsize=8)
def _star(size: int) -> Image.Image:
    """Gefuellter fuenfzackiger Stern mit dunklem Rand, ``size`` x ``size``."""
    scale = 4
    big = size * scale
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    cx = cy = big / 2
    outer, inner = big * 0.48, big * 0.20

    def points(r_outer: float, r_inner: float) -> list[tuple[float, float]]:
        corners = []
        for k in range(10):
            radius = r_outer if k % 2 == 0 else r_inner
            angle = math.pi / 2 + k * math.pi / 5       # Spitze nach oben
            corners.append((cx + radius * math.cos(angle), cy - radius * math.sin(angle) + big * 0.03))
        return corners

    draw.polygon(points(outer, inner), fill=_STAR_EDGE)
    edge = big * 0.10
    draw.polygon(points(outer - edge, inner - edge * 0.45), fill=_STAR)
    return image.resize((size, size), Image.LANCZOS)


@lru_cache(maxsize=256)
def render(state: str, hover: bool, volume: int | None, size: int,
           favorite: bool = False) -> Image.Image:
    """Button-Bild fuer den aktuellen Zustand.

    ``volume`` ungleich ``None`` blendet statt des Symbols kurz die
    Lautstaerke ein (wird nach dem Scrollen wieder zurueckgesetzt).
    ``favorite`` setzt oben rechts einen gelben Stern: Der laufende Titel ist
    ein Favorit.
    """
    color = _COLORS.get(state, _COLORS["idle"])
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    _chip(draw, size, hover)
    if volume is not None:
        _volume(draw, size, volume, color)
    elif state == "playing":
        _pause(draw, size, color)
    else:
        _play(draw, size, color)
    if favorite and volume is None:
        star = _star(max(7, round(size * 0.36)))
        image.alpha_composite(star, (size - star.width, 0))
    return image


def weather_width(size: int) -> int:
    """Breite des Temperatur-Chips - Symbol plus "-12°" muessen hineinpassen."""
    return round(size * 2.1)


_SUN = (250, 204, 72, 255)
_MOON = (226, 228, 236, 255)
_CLOUD = (214, 218, 226, 255)
_CLOUD_DARK = (168, 174, 186, 255)
_RAIN = (110, 178, 246, 255)
_SNOW = (240, 244, 250, 255)
_BOLT = (255, 214, 64, 255)
_FOG = (188, 192, 200, 255)

_ICON_SCALE = 4     # Symbole werden vergroessert gezeichnet und verkleinert


def _cloud_shape(draw: ImageDraw.ImageDraw, s: float, color, y_shift: float = 0.0) -> None:
    """Wolke aus drei Kreisen und einem Sockel, Koordinaten relativ zu s."""
    base_top, base_bottom = 0.52 * s + y_shift, 0.80 * s + y_shift
    draw.ellipse([0.08 * s, 0.42 * s + y_shift, 0.50 * s, 0.82 * s + y_shift], fill=color)
    draw.ellipse([0.30 * s, 0.22 * s + y_shift, 0.78 * s, 0.72 * s + y_shift], fill=color)
    draw.ellipse([0.56 * s, 0.42 * s + y_shift, 0.94 * s, 0.82 * s + y_shift], fill=color)
    draw.rounded_rectangle([0.20 * s, base_top, 0.86 * s, base_bottom],
                           radius=0.12 * s, fill=color)


def _sun_shape(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, s: float) -> None:
    ray = max(1, round(0.075 * s))
    for k in range(8):
        angle = k * 3.14159 / 4
        dx, dy = _COS[k], _SIN[k]
        draw.line([(cx + dx * r * 1.35, cy + dy * r * 1.35),
                   (cx + dx * r * 1.85, cy + dy * r * 1.85)], fill=_SUN, width=ray)
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=_SUN)


_COS = (1.0, 0.7071, 0.0, -0.7071, -1.0, -0.7071, 0.0, 0.7071)
_SIN = (0.0, 0.7071, 1.0, 0.7071, 0.0, -0.7071, -1.0, -0.7071)


def _weather_icon(name: str, size: int) -> Image.Image:
    """Kleines Wettersymbol, ``size`` x ``size`` Pixel."""
    s = size * _ICON_SCALE
    image = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    stroke = max(1, round(0.09 * s))

    if name == "sun":
        _sun_shape(draw, 0.5 * s, 0.5 * s, 0.26 * s, s)
    elif name == "moon":
        draw.ellipse([0.18 * s, 0.14 * s, 0.86 * s, 0.82 * s], fill=_MOON)
        draw.ellipse([0.36 * s, 0.02 * s, 1.06 * s, 0.72 * s], fill=(0, 0, 0, 0))
    elif name == "partly":
        _sun_shape(draw, 0.66 * s, 0.34 * s, 0.17 * s, s * 0.7)
        _cloud_shape(draw, s * 0.92, _CLOUD, y_shift=0.10 * s)
    elif name == "cloud":
        _cloud_shape(draw, s, _CLOUD, y_shift=-0.05 * s)
    elif name == "fog":
        for y in (0.30, 0.50, 0.70):
            draw.rounded_rectangle([0.12 * s, (y - 0.06) * s, 0.88 * s, (y + 0.06) * s],
                                   radius=0.06 * s, fill=_FOG)
    elif name in ("rain", "snow", "storm"):
        _cloud_shape(draw, s * 0.95, _CLOUD_DARK if name == "storm" else _CLOUD,
                     y_shift=-0.22 * s)
        if name == "rain":
            for x in (0.30, 0.50, 0.70):
                draw.line([(x * s + 0.05 * s, 0.66 * s), (x * s - 0.04 * s, 0.94 * s)],
                          fill=_RAIN, width=stroke)
        elif name == "snow":
            r = 0.065 * s
            for x, y in ((0.30, 0.74), (0.50, 0.88), (0.70, 0.74)):
                draw.ellipse([x * s - r, y * s - r, x * s + r, y * s + r], fill=_SNOW)
        else:
            draw.polygon([(0.56 * s, 0.58 * s), (0.40 * s, 0.82 * s), (0.52 * s, 0.82 * s),
                          (0.44 * s, 1.00 * s), (0.66 * s, 0.72 * s), (0.54 * s, 0.72 * s),
                          (0.62 * s, 0.58 * s)], fill=_BOLT)
    return image.resize((size, size), Image.LANCZOS)


@lru_cache(maxsize=128)
def render_weather(label: str, icon: str | None, hover: bool,
                   width: int, height: int) -> Image.Image:
    """Temperatur-Chip: Wettersymbol links, Kurztext (z. B. "18°") rechts."""
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    _chip_box(draw, width, height, hover)

    pad = max(3, round(height * 0.12))
    icon_size = round(height * 0.62) if icon else 0
    gap = max(2, round(height * 0.08)) if icon else 0
    text_room = width - 2 * pad - icon_size - gap

    color = _COLORS["idle"] if label != "–" else (160, 164, 172, 255)
    pixels = max(8, round(height * 0.50))
    while True:
        font = _font(pixels)
        box = draw.textbbox((0, 0), label, font=font)
        text_width = box[2] - box[0]
        if text_width <= text_room or pixels <= 8:
            break
        pixels -= 1
    text_height = box[3] - box[1]

    content = icon_size + gap + text_width
    x = (width - content) / 2
    if icon:
        glyph = _weather_icon(icon, icon_size)
        image.alpha_composite(glyph, (round(x), (height - icon_size) // 2))
        x += icon_size + gap
    draw.text((x - box[0], (height - text_height) / 2 - box[1]), label, font=font, fill=color)
    return image


def _stock_metrics(height: int) -> tuple[int, int, int, int, int]:
    """(Rand, Abstand, Logo-Kante, Ticker-Schrift, Zahlen-Schrift bei zwei Zeilen)."""
    return (max(4, round(height * 0.20)), max(3, round(height * 0.18)),
            round(height * 0.64), max(8, round(height * 0.42)), max(7, round(height * 0.37)))


@lru_cache(maxsize=512)
def stocks_natural_width(symbol: str, price: str, change: str, has_icon: bool,
                         height: int) -> int:
    """Breite, die dieser Inhalt ohne Luft braucht. Die App nimmt das Maximum
    ueber alle eingestellten Ticker - so sitzt der Chip knapp, ohne beim
    Durchwechseln seine Breite zu aendern."""
    pad, gap, icon_size, ticker_px, number_px = _stock_metrics(height)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))

    def text_width(text: str, pixels: int) -> int:
        box = probe.textbbox((0, 0), text, font=_font(pixels))
        return box[2] - box[0]

    numbers = [text for text in (price, change) if text] or ["–"]
    pixels = number_px if len(numbers) == 2 else ticker_px
    width = 2 * pad + text_width(symbol, ticker_px) + round(gap * 1.6)
    width += max(text_width(text, pixels) for text in numbers)
    if has_icon:
        width += icon_size + gap
    return width


_UP = _COLORS["playing"]
_DOWN = _COLORS["error"]
_MUTED = (160, 164, 172, 255)
_PRICE = (206, 210, 218, 255)


@lru_cache(maxsize=64)
def _stock_icon(data: bytes, size: int) -> Image.Image | None:
    """Logo als ``size`` x ``size`` Kachel mit runden Ecken; ``None`` bei
    unlesbaren Bilddaten."""
    try:
        logo = Image.open(io.BytesIO(data)).convert("RGBA")
    except Exception:
        return None
    # Transparente Logos sind oft dunkel gezeichnet - auf der dunklen
    # Taskleiste waeren sie unsichtbar, deshalb weiss hinterlegen.
    tile = Image.new("RGBA", logo.size, (255, 255, 255, 255))
    tile.alpha_composite(logo)
    tile = tile.resize((size * _ICON_SCALE, size * _ICON_SCALE), Image.LANCZOS)
    mask = Image.new("L", tile.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, tile.width - 1, tile.height - 1], radius=tile.width // 5, fill=255
    )
    tile.putalpha(mask)
    return tile.resize((size, size), Image.LANCZOS)


def _fit(draw: ImageDraw.ImageDraw, text: str, pixels: int, room: float):
    """Groesste Schrift <= ``pixels``, mit der ``text`` in ``room`` passt."""
    while True:
        font = _font(pixels)
        box = draw.textbbox((0, 0), text, font=font)
        if box[2] - box[0] <= room or pixels <= 7:
            return font, box
        pixels -= 1


@lru_cache(maxsize=256)
def render_stocks(symbol: str, price: str, change: str, hover: bool,
                  width: int, height: int, icon: bytes | None = None) -> Image.Image:
    """Kurs-Chip: Firmenlogo, Ticker und rechts untereinander Kurs in Euro
    und Veraenderung in Prozent.

    ``change`` beginnt mit "+" oder "−" und bestimmt damit die Farbe; ohne
    Kurs (``price`` leer) steht rechts nur ein Strich. ``icon`` sind die
    Bilddaten des Logos - ohne Logo rueckt der Ticker nach links.
    """
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    _chip_box(draw, width, height, hover)

    pad, gap, icon_size, ticker_px, number_px = _stock_metrics(height)
    x = pad

    glyph = _stock_icon(icon, icon_size) if icon else None
    if glyph is not None:
        image.alpha_composite(glyph, (x, (height - glyph.height) // 2))
        x += glyph.width + gap

    # Rechter Block: zwei rechtsbuendige Zeilen in gleicher Schriftgroesse.
    lines = [(price, _PRICE)] if price else [("–", _MUTED)]
    if price and change:
        lines.append((change, _UP if change.startswith("+") else _DOWN))
    block_room = (width - pad - x) * 0.62
    pixels = number_px if len(lines) == 2 else ticker_px
    for text, _ in lines:
        font, _box = _fit(draw, text, pixels, block_room)
        pixels = font.size if hasattr(font, "size") else pixels
    number_font = _font(pixels)
    boxes = [draw.textbbox((0, 0), text, font=number_font) for text, _ in lines]
    block_width = max(box[2] - box[0] for box in boxes)

    # Zeilen an der Ziffernhoehe ausrichten, nicht an Vorzeichen oder Komma.
    digit = draw.textbbox((0, 0), "0", font=number_font)
    digit_height = digit[3] - digit[1]
    if len(lines) == 2:
        spacing = max(2, round(height * 0.11))
        top = (height - 2 * digit_height - spacing) / 2
        tops = [top, top + digit_height + spacing]
    else:
        tops = [(height - digit_height) / 2]
    for (text, color), box, line_top in zip(lines, boxes, tops):
        draw.text((width - pad - (box[2] - box[0]) - box[0], line_top - digit[1]),
                  text, font=number_font, fill=color)

    # Ticker fuellt den Platz dazwischen, linksbuendig hinter dem Logo.
    room = width - pad - block_width - gap - x
    font, box = _fit(draw, symbol, ticker_px, room)
    reference = draw.textbbox((0, 0), "0", font=font)
    y = (height - (reference[3] - reference[1])) / 2 - reference[1]
    draw.text((x - box[0], y), symbol, font=font, fill=_COLORS["idle"])
    return image


@lru_cache(maxsize=32)
def render_tooltip(title: str, subtitle: str, scale: float) -> Image.Image:
    """Kleine Sprechblase mit Sender und laufendem Titel."""
    title_font = _font(max(9, round(12 * scale)))
    sub_font = _font(max(8, round(11 * scale)))
    pad = max(6, round(9 * scale))
    gap = max(1, round(3 * scale))

    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    title_box = probe.textbbox((0, 0), title, font=title_font)
    lines = [(title, title_font, title_box, (245, 246, 248, 255))]
    if subtitle:
        sub_box = probe.textbbox((0, 0), subtitle, font=sub_font)
        lines.append((subtitle, sub_font, sub_box, (176, 180, 188, 255)))

    width = max(box[2] - box[0] for _, _, box, _ in lines) + 2 * pad
    height = sum(box[3] - box[1] for _, _, box, _ in lines) + gap * (len(lines) - 1) + 2 * pad

    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    radius = max(3, round(6 * scale))
    draw.rounded_rectangle(
        [0, 0, width - 1, height - 1], radius=radius,
        fill=(32, 32, 36, 242), outline=(255, 255, 255, 34),
    )

    y = pad
    for text, font, box, color in lines:
        draw.text((pad - box[0], y - box[1]), text, font=font, fill=color)
        y += (box[3] - box[1]) + gap
    return image


if __name__ == "__main__":  # Vorschau auf dunklem Grund
    demos = [
        ("idle", False, None), ("idle", True, None),
        ("buffering", False, None), ("playing", False, None),
        ("playing", True, None), ("error", False, None),
        ("playing", True, 80), ("playing", True, 100), ("playing", True, 0),
    ]
    scale, size = 4, 32
    strip = Image.new("RGBA", (size * len(demos) * scale, size * scale), (32, 32, 32, 255))
    for index, (state, hover, volume) in enumerate(demos):
        tile = render(state, hover, volume, size).resize(
            (size * scale, size * scale), Image.NEAREST
        )
        strip.alpha_composite(tile, (index * size * scale, 0))
    strip.show()
