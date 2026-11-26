"""Erzeugt assets/radio.ico (EXE-Icon) und assets/discord.png (Bild fuer den
Discord-Status).

Wird nur beim Bauen gebraucht (build.bat ruft es auf), nicht zur Laufzeit.
Motiv: ein Sendepunkt mit drei Funkwellen auf dunklem, abgerundetem Quadrat -
bewusst schlicht, damit es auch bei 16x16 noch lesbar bleibt. Gezeichnet wird
vergroessert und dann heruntergerechnet, das gibt saubere Kanten.

Das PNG kommt im Discord Developer Portal unter Rich Presence -> Art Assets
(oder als App Icon) hoch; siehe README, Abschnitt Discord Rich Presence.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

SIZES = (16, 24, 32, 48, 64, 128, 256)
SUPERSAMPLE = 8
DISCORD_SIZE = 1024         # Discord empfiehlt 1024x1024, Minimum 512

BACKGROUND = (20, 26, 38, 255)      # dunkles Blaugrau
ACCENT = (46, 178, 118, 255)        # dasselbe Gruen wie der laufende Button
ACCENT_SOFT = (46, 178, 118, 150)   # aeusserste Welle etwas zurueckgenommen

ASSETS = Path(__file__).resolve().parent / "assets"
ICON_OUTPUT = ASSETS / "radio.ico"
DISCORD_OUTPUT = ASSETS / "discord.png"


def draw(size: int, *, rounded: bool = True) -> Image.Image:
    """Zeichnet das Motiv in ``size`` x ``size`` Pixeln (RGBA)."""
    big = size * SUPERSAMPLE
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    canvas = ImageDraw.Draw(image)

    radius = big * (0.22 if rounded else 0.0)
    canvas.rounded_rectangle([0, 0, big - 1, big - 1], radius=radius, fill=BACKGROUND)

    # Sendepunkt unten links, Wellen laufen nach oben rechts.
    cx, cy = big * 0.32, big * 0.68
    dot = big * 0.075
    canvas.ellipse([cx - dot, cy - dot, cx + dot, cy + dot], fill=ACCENT)

    stroke = max(1, int(big * 0.075))
    for index, reach in enumerate((0.20, 0.33, 0.46)):
        r = big * reach
        colour = ACCENT_SOFT if index == 2 else ACCENT
        canvas.arc([cx - r, cy - r, cx + r, cy + r], start=270, end=360,
                   fill=colour, width=stroke)

    return image.resize((size, size), Image.LANCZOS)


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)

    frames = [draw(size) for size in SIZES]
    frames[-1].save(ICON_OUTPUT, format="ICO", sizes=[(s, s) for s in SIZES])
    print(f"geschrieben: {ICON_OUTPUT}  ({', '.join(f'{s}x{s}' for s in SIZES)})")

    draw(DISCORD_SIZE).save(DISCORD_OUTPUT, format="PNG", optimize=True)
    print(f"geschrieben: {DISCORD_OUTPUT}  ({DISCORD_SIZE}x{DISCORD_SIZE})")


if __name__ == "__main__":
    main()
