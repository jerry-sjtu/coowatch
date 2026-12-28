"""Commercial-safe built-in font catalog and TTF loader for CFF v3."""

import io
from functools import lru_cache
from pathlib import Path

from PIL import ImageFont

# Maps curated commercial-safe font catalog names to best available local TTF paths
# and CSS font stacks so headless renders, Garmin BMFont, Wear OS bundles, and
# browser previews stay visually consistent.
FONT_CATALOG = {
    "Share Tech Mono": {
        "license": "OFL-1.1",
        "category": "monospace",
        "css": "'Share Tech Mono', 'Liberation Mono', 'DejaVu Sans Mono', monospace",
        "candidates": [
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
            "/usr/share/fonts/truetype/freefont/FreeMonoBold.ttf",
        ],
        "regular_candidates": [
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
            "/usr/share/fonts/truetype/freefont/FreeMono.ttf",
        ],
    },
    "Monofonto Condensed": {
        "license": "OFL-1.1",
        "category": "condensed",
        "css": "'Oswald', 'Liberation Sans Narrow', 'DejaVu Sans Condensed', sans-serif",
        "candidates": [
            "/usr/share/fonts/truetype/liberation/LiberationSansNarrow-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ],
        "regular_candidates": [
            "/usr/share/fonts/truetype/liberation/LiberationSansNarrow-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ],
    },
    "Chakra Petch": {
        "license": "OFL-1.1",
        "category": "display",
        "css": "'Chakra Petch', 'Liberation Sans Narrow', 'DejaVu Sans', sans-serif",
        "candidates": [
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ],
        "regular_candidates": [
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ],
    },
    "JetBrains Mono": {
        "license": "OFL-1.1",
        "category": "monospace",
        "css": "'JetBrains Mono', 'DejaVu Sans Mono', monospace",
        "candidates": [
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
        ],
        "regular_candidates": [
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
        ],
    },
    "Orbitron": {
        "license": "OFL-1.1",
        "category": "display",
        "css": "'Orbitron', 'DejaVu Sans', sans-serif",
        "candidates": [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ],
        "regular_candidates": [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ],
    },
    "Inter": {
        "license": "OFL-1.1",
        "category": "sans-serif",
        "css": "'Inter', 'Liberation Sans', 'DejaVu Sans', system-ui, sans-serif",
        "candidates": [
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ],
        "regular_candidates": [
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ],
    },
}

_FALLBACK_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
]


def resolve_catalog_ttf_path(family: str | None, weight: int = 600) -> Path | None:
    entry = FONT_CATALOG.get(family or "")
    paths = []
    if entry:
        if weight >= 600:
            paths.extend(entry["candidates"])
            paths.extend(entry["regular_candidates"])
        else:
            paths.extend(entry["regular_candidates"])
            paths.extend(entry["candidates"])
    paths.extend(_FALLBACK_PATHS)
    for raw in paths:
        p = Path(raw)
        if p.is_file():
            return p
    return None


@lru_cache(maxsize=128)
def load_catalog_font(family: str | None, px: int, weight: int = 600):
    size = max(8, int(px))
    path = resolve_catalog_ttf_path(family, weight)
    if path is not None:
        try:
            return ImageFont.truetype(str(path), size=size)
        except OSError:
            pass
    return ImageFont.load_default(size=size)


def load_ttf_bytes(data: bytes, px: int):
    size = max(8, int(px))
    try:
        return ImageFont.truetype(io.BytesIO(data), size=size)
    except OSError:
        return ImageFont.load_default(size=size)


def list_font_catalog() -> list[dict]:
    return [
        {
            "family": family,
            "license": meta["license"],
            "category": meta["category"],
            "css": meta["css"],
            "available": resolve_catalog_ttf_path(family) is not None,
        }
        for family, meta in FONT_CATALOG.items()
    ]
