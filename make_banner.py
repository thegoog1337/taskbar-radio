"""Erzeugt assets/banner.png - das Bild ganz oben in der README.

Die Chips und die Sprechblase kommen aus ``button_render``, also genau so, wie
die App sie in die Taskleiste zeichnet. Alle Werte sind Beispiele (Berlin,
AAPL, ein erfundener Titel). Wird nur gebraucht, wenn sich das Aussehen der
App aendert; laeuft nur unter Windows (Segoe UI).
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

import button_render
import make_icon

WIDTH, HEIGHT = 1600, 470
BAR = 76                    # Hoehe der Taskleiste
CHIP = 56                   # Kantenlaenge der Chips in der Leiste
SCALE = 2                   # alles doppelt zeichnen und am Ende verkleinern

TOP = (17, 22, 33)
BOTTOM = (13, 33, 36)
TASKBAR = (28, 30, 36, 245)
TEXT = (242, 244, 247)
MUTED = (160, 168, 180)
ACCENT = make_icon.ACCENT[:3]

OUTPUT = Path(__file__).resolve().parent / "assets" / "banner.png"


def font(pixels: int, bold: bool = False) -> ImageFont.ImageFont:
    name = "segoeuib.ttf" if bold else "segoeui.ttf"
    try:
        return ImageFont.truetype(rf"C:\Windows\Fonts\{name}", pixels)
    except OSError:
        return ImageFont.load_default()


def gradient(width: int, height: int) -> Image.Image:
    image = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(image)
    for y in range(height):
        t = y / (height - 1)
        colour = tuple(round(a + (b - a) * t) for a, b in zip(TOP, BOTTOM))
        draw.line([(0, y), (width, y)], fill=colour + (255,))
    return image


def waves(width: int, height: int, s: int) -> Image.Image:
    """Grosse, weiche Funkwellen rechts oben - das Motiv des App-Icons."""
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    cx, cy = width * 0.70, height * 0.56
    for index, radius in enumerate((150, 260, 370, 480)):
        r = radius * s
        alpha = 46 - index * 9
        draw.arc([cx - r, cy - r, cx + r, cy + r], start=250, end=350,
                 fill=ACCENT + (alpha,), width=26 * s)
    draw.ellipse([cx - 34 * s, cy - 34 * s, cx + 34 * s, cy + 34 * s], fill=ACCENT + (60,))
    return layer.filter(ImageFilter.GaussianBlur(2 * s))


def shadow(image: Image.Image, radius: int, alpha: int = 120) -> Image.Image:
    mask = image.getchannel("A").point(lambda a: min(alpha, a))
    blur = Image.new("RGBA", image.size, (0, 0, 0, 0))
    blur.putalpha(mask)
    pad = radius * 3
    out = Image.new("RGBA", (image.width + 2 * pad, image.height + 2 * pad), (0, 0, 0, 0))
    out.alpha_composite(blur, (pad, pad))
    return out.filter(ImageFilter.GaussianBlur(radius)), pad


def paste_with_shadow(canvas: Image.Image, image: Image.Image, x: int, y: int, s: int) -> None:
    glow, pad = shadow(image, 10 * s)
    canvas.alpha_composite(glow, (x - pad, y - pad + 6 * s))
    canvas.alpha_composite(image, (x, y))


def taskbar(canvas: Image.Image, s: int) -> tuple[int, int]:
    """Zeichnet die Leiste samt Chips; gibt die Mitte des Radio-Buttons zurueck."""
    w, h = canvas.size
    bar_top = h - BAR * s
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([0, bar_top, w, h], fill=TASKBAR)
    draw.line([(0, bar_top), (w, bar_top)], fill=(255, 255, 255, 28), width=s)

    # Angedeutete Programm-Symbole links
    x = 26 * s
    for index in range(7):
        size = 36 * s
        y = bar_top + (BAR * s - size) // 2
        tone = (70, 76, 88, 255) if index else (96, 104, 120, 255)
        draw.rounded_rectangle([x, y, x + size, y + size], radius=9 * s, fill=tone)
        x += size + 18 * s

    # Uhr und Infobereich rechts
    clock_font = font(15 * s)
    right = w - 26 * s
    for line, dy in (("15:00", -11), ("26.11.2026", 11)):
        box = draw.textbbox((0, 0), line, font=clock_font)
        draw.text((right - (box[2] - box[0]) - box[0], bar_top + BAR * s // 2 + dy * s - (box[3] - box[1]) // 2 - box[1]),
                  line, font=clock_font, fill=(230, 232, 236, 255))
    x = right - 96 * s
    for _ in range(3):                      # Tray-Symbole
        x -= 30 * s
        y = bar_top + BAR * s // 2 - 9 * s
        draw.rounded_rectangle([x, y, x + 18 * s, y + 18 * s], radius=4 * s, fill=(120, 126, 138, 255))

    # Die drei Chips der App: Aktien, Wetter, Radio (Radio direkt an der Uhr)
    size = CHIP * s
    gap = 8 * s
    y = bar_top + (BAR * s - size) // 2
    radio = button_render.render("playing", True, None, size)
    weather = button_render.render_weather("18°", "sun", False, button_render.weather_width(size), size)
    stock_w = button_render.stocks_natural_width("AAPL", "212,48 €", "+1,32 %", False, size)
    stock = button_render.render_stocks("AAPL", "212,48 €", "+1,32 %", False, stock_w, size)

    x = x - 26 * s - size
    radio_x = x
    canvas.alpha_composite(radio, (x, y))
    x -= gap + weather.width
    canvas.alpha_composite(weather, (x, y))
    x -= gap + stock.width
    canvas.alpha_composite(stock, (x, y))
    return radio_x + size // 2, y


def main() -> None:
    s = SCALE
    w, h = WIDTH * s, HEIGHT * s
    canvas = gradient(w, h)
    canvas.alpha_composite(waves(w, h, s))

    # Logo und Titel links
    icon = make_icon.draw(132 * s)
    paste_with_shadow(canvas, icon, 80 * s, 92 * s, s)
    draw = ImageDraw.Draw(canvas)
    left = 80 * s + 132 * s + 40 * s
    draw.text((left, 84 * s), "Taskbar Radio", font=font(78 * s, bold=True), fill=TEXT)
    draw.text((left, 186 * s), "Webradio und YouTube-Playlists direkt in der Windows-Taskleiste",
              font=font(27 * s), fill=MUTED)

    # Feature-Pillen - auf eigener Ebene, damit die halbdurchsichtige Fuellung
    # sich mit dem Verlauf mischt, statt ihn zu ersetzen
    pills = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    pill_draw = ImageDraw.Draw(pills)
    x, y = left, 252 * s
    pill_font = font(19 * s, bold=True)
    ref = pill_draw.textbbox((0, 0), "Hg", font=pill_font)   # gleiche Grundlinie fuer alle
    for label in ("Live-Sender", "Playlists", "Favoriten", "Wetter", "Aktien", "Discord"):
        box = pill_draw.textbbox((0, 0), label, font=pill_font)
        pw, ph = box[2] - box[0] + 32 * s, 40 * s
        pill_draw.rounded_rectangle([x, y, x + pw, y + ph], radius=ph // 2,
                                    fill=ACCENT + (34,), outline=ACCENT + (170,), width=2 * s)
        pill_draw.text((x + 16 * s - box[0], y + (ph - (ref[3] - ref[1])) // 2 - ref[1]),
                       label, font=pill_font, fill=(214, 240, 226, 255))
        x += pw + 12 * s
    canvas.alpha_composite(pills)

    # Taskleiste mit Chips und Sprechblase ueber dem Radio-Button
    radio_cx, radio_top = taskbar(canvas, s)
    tip = button_render.render_tooltip(
        "SomaFM Groove Salad", "Nightdrive – Neon Avenue (Extended Mix)", 1.55 * s,
    )
    tx = min(radio_cx - tip.width // 2, w - tip.width - 20 * s)
    ty = radio_top - tip.height - 16 * s
    paste_with_shadow(canvas, tip, tx, ty, s)

    banner = canvas.resize((WIDTH, HEIGHT), Image.LANCZOS).convert("RGB")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    banner.save(OUTPUT, optimize=True)
    print(f"geschrieben: {OUTPUT}  ({WIDTH}x{HEIGHT})")


if __name__ == "__main__":
    main()
