"""Install our tab icon in Streamlit's static files (run once, at Docker build time).

page_icon in app.py only swaps the icon with JavaScript after the page loads, and Streamlit
answers /favicon.ico and /apple-touch-icon.png with its HTML page. Safari asks for those and,
getting HTML instead of an image, shows no icon at all. So we give it every format it looks for.
"""

import hashlib
import re
import sys
from pathlib import Path

from PIL import Image

import streamlit

src = Path(sys.argv[1])  # src/favicon.png
static = Path(streamlit.__file__).parent / "static"
icon = Image.open(src).convert("RGBA")

# 1. Replace Streamlit's default favicon.png, and add the two files browsers look for by name
icon.save(static / "favicon.png")
icon.save(static / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
# Apple fills transparent pixels with black, so the touch icon gets the dashboard's background
touch = Image.new("RGBA", icon.size, "#f6f4ef")
touch.alpha_composite(icon)
touch.convert("RGB").resize((180, 180), Image.LANCZOS).save(static / "apple-touch-icon.png")

# 2. Point the page at them. Browsers keep a site's icon for a long time, so each version of
#    the icon gets its own URL: "?v=" + a fingerprint of the image, which changes when it does.
v = hashlib.sha256(src.read_bytes()).hexdigest()[:8]
html_path = static / "index.html"
html = html_path.read_text()
links = (
    f'<link rel="icon" type="image/png" sizes="256x256" href="./favicon.png?v={v}" />'
    f'<link rel="icon" href="./favicon.ico?v={v}" sizes="any" />'
    f'<link rel="apple-touch-icon" href="./apple-touch-icon.png?v={v}" />'
)
html, n = re.subn(r'<link rel="shortcut icon"[^>]*>', links, html)
if n != 1:
    sys.exit("install_icon: Streamlit's index.html changed, the favicon link wasn't found")
html_path.write_text(html)
print(f"install_icon: done (version {v})")
