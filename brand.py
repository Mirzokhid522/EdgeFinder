"""Your logo as an <img> tag, taken from ANV Dashboard.py so there is one copy of it."""
import base64
import io
import re
from functools import lru_cache
from pathlib import Path

from PIL import Image


@lru_cache(maxsize=None)
def img(height=40):
    source = (Path(__file__).parent / "ANV Dashboard.py").read_text(encoding="utf-8")
    logo = Image.open(io.BytesIO(base64.b64decode(re.search(r'_LOGO_B64 = "([^"]+)"', source)[1])))
    logo.thumbnail((height * 4, height * 2))
    png = io.BytesIO()
    logo.save(png, format="PNG")
    return ('<img alt="logo" style="height:%dpx;width:auto;display:block" src="data:image/png;base64,%s">'
            % (height, base64.b64encode(png.getvalue()).decode()))
