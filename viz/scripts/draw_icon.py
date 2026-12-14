"""Draw the dashboard's icon (src/favicon.png): a trading card with a rising price line.

Run from viz/:  uv run python scripts/draw_icon.py
Designed on a 64 x 64 grid and drawn 16 times bigger, then scaled down, so the edges are smooth.
Every shape keeps at least 3 units of space from the next one: in a 16 px browser tab,
shapes that touch blur into one.
"""

from PIL import Image, ImageDraw

RED, PINK, YELLOW = "#cc2a1e", "#f2e0da", "#f2c230"  # palette of the slides: red card, pale pink frame, yellow line
S = 16  # drawing scale


def k(*values: float) -> list[float]:
    return [v * S for v in values]


img = Image.new("RGBA", (64 * S, 64 * S), (0, 0, 0, 0))
draw = ImageDraw.Draw(img)

draw.rounded_rectangle(k(12, 2, 52, 62), radius=8 * S, fill=RED)                   # the card
draw.rounded_rectangle(k(17, 7, 47, 57), radius=4 * S, outline=PINK, width=2 * S)   # its frame

points = [(23, 42), (29, 35), (34, 39), (41, 27)]  # price line, ending in a dot
for (x0, y0), (x1, y1) in zip(points, points[1:]):
    draw.line(k(x0, y0, x1, y1), fill=YELLOW, width=4 * S)
for i, (x, y) in enumerate(points):  # round joints and ends
    r = 3 if i == len(points) - 1 else 2
    draw.ellipse(k(x - r, y - r, x + r, y + r), fill=YELLOW)

img.resize((256, 256), Image.LANCZOS).save("src/favicon.png")
print("draw_icon: src/favicon.png")
