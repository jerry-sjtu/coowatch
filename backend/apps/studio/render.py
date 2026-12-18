"""Reference rendering for the pilot device profiles and guest previews."""

import io
import math
import random
from functools import lru_cache

from django.http import Http404, HttpResponse
from django.views.decorators.http import require_GET
from PIL import Image, ImageColor, ImageDraw, ImageOps, ImageStat

from apps.assets import storage
from apps.assets.services import MAX_SIZE

from .design import GEOMETRY, sha, validate_design

PALETTES = {
    "tide": ("#031637", "#074e96", "#8adbf9"),
    "dusk": ("#1f103f", "#824ca2", "#ffbfad"),
    "jade": ("#041f29", "#047f79", "#b1ffe4"),
    "ember": ("#2e0e17", "#b14530", "#ffd489"),
    "ink": ("#0b1020", "#373f58", "#d8deef"),
}


def png(image):
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def backdrop(theme, width, height, seed=None):
    top, middle, light = map(ImageColor.getrgb, PALETTES[theme])
    image = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(image)
    for y in range(height):
        ratio = (y / height) ** 1.5
        draw.line(
            (0, y, width, y),
            fill=tuple(round(a * (1 - ratio) + b * ratio) for a, b in zip(top, middle)),
        )
    rng = random.Random(seed)
    phase = rng.random() * 5 if seed else 0
    if seed:
        cx = width * rng.uniform(0.25, 0.75)
        cy = height * rng.uniform(0.58, 0.74)
        r = width * 0.06
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=light)
    for i in range(52):
        wave = []
        for x in range(161):
            u = x / 160
            v = (
                0.73
                + i * 0.006
                + 0.07 * math.sin(5 * u + i / 18 + phase)
                + 0.03 * math.sin(11 * u - i / 15)
            )
            wave.append((u * width, v * height))
        draw.line(
            wave,
            fill=light
            if i % 5 == 0
            else tuple((a + b) // 2 for a, b in zip(light, middle)),
            width=max(1, round(width / 800)),
        )
    return image


@lru_cache(maxsize=10)
def themed(platform, theme):
    g = GEOMETRY[platform]
    return png(backdrop(theme, g["width"] * 2, g["height"] * 2))


@require_GET
def theme_image(request, platform, theme):
    if theme not in PALETTES or platform not in ("apple", "huawei"):
        raise Http404
    return HttpResponse(themed(platform, theme), content_type="image/png")


def read_asset(asset):
    data = storage.read(asset.object_key, MAX_SIZE)
    if sha(data) != asset.digest:
        raise ValueError("digest")
    return data


def box(layer, w, h):
    x, y = layer["anchor"]
    size = layer.get("size", {"image": 1, "time": 0.17, "date": 0.07}[layer["type"]])
    if layer["type"] == "image":
        a, b = size * w, size * h
    else:
        a, b = size * w * (3.04 if layer["type"] == "time" else 1.37), size * w * 1.12
    return x * w - a / 2, y * h - b / 2, x * w + a / 2, y * h + b / 2


def draw_digits(canvas, layer, value):
    w, h = canvas.size
    size = w * layer.get("size", 0.17 if len(value) == 5 else 0.07)
    x = layer["anchor"][0] * w - size * (1.46 if len(value) == 5 else 0.625)
    y = layer["anchor"][1] * h - size / 2
    pen = ImageDraw.Draw(canvas)
    color = layer["color"]
    stroke = max(1, round(size * 0.096))

    def dot(u, v):
        r = stroke / 2
        pen.ellipse((u - r, v - r, u + r, v + r), fill=color)

    for ch in value:
        if ch == ":":
            dot(x + 0.065 * size, y + 0.33 * size)
            dot(x + 0.065 * size, y + 0.67 * size)
            x += 0.31 * size
            continue
        for index in GEOMETRY["digits"][int(ch)]:
            a, b, c, d = GEOMETRY["strokes"][int(index)]
            line = (x + a * size, y + b * size, x + c * size, y + d * size)
            pen.line(line, fill=color, width=stroke)
            if layer.get("font") != "square":
                dot(*line[:2])
                dot(*line[2:])
        x += 0.72 * size


def image_layer(canvas, layer, asset):
    x, y, width, height = layer["crop"]
    with Image.open(io.BytesIO(read_asset(asset))) as raw:
        a, b = raw.size
        cropped = raw.crop(
            (
                math.floor(x * a),
                math.floor(y * b),
                math.ceil((x + width) * a),
                math.ceil((y + height) * b),
            )
        ).convert("RGBA")
    left, top, right, bottom = box(layer, *canvas.size)
    tile = ImageOps.fit(
        cropped, (max(1, round(right - left)), max(1, round(bottom - top)))
    )
    canvas.paste(tile, (round(left), round(top)), tile)


def render(revision, clock="08:08", date="28", inspect=False):
    v = revision.variant
    cff = revision.cff
    g = GEOMETRY[v.platform]
    w, h = g["width"], g["height"]
    canvas = backdrop(cff.get("theme", "tide"), w, h)
    assets = validate_design(v, cff)
    blocks, warnings = [], []
    texts = []
    for layer in cff["layers"]:
        key = layer["id"]
        if layer["type"] == "image":
            image_layer(canvas, layer, assets[key])
            if texts:
                blocks.append(f"{key} Place background below text")
            continue
        left, top, right, bottom = box(layer, w, h)
        if inspect:
            r = w * g["radius"]
            for x in (left, right):
                for y in (top, bottom):
                    dx = max(r - x, x - w + r, 0)
                    dy = max(r - y, y - h + r, 0)
                    if math.hypot(dx, dy) > r - w * 0.015:
                        blocks.append(f"{key} Out of safe area")
            for other, (l, t, a, b) in texts:
                if max(l, left) < min(a, right) and max(t, top) < min(b, bottom):
                    blocks.append(f"{key} overlaps with {other}")
            if any(
                layer["type"] == entry["type"]
                for entry in cff["layers"]
                if entry["id"] != key
            ):
                blocks.append(f"{key} Duplicate field")
            texts.append((key, (left, top, right, bottom)))
            bg = ImageStat.Stat(
                canvas.crop((left, top, right, bottom)).convert("L")
            ).mean[0]
            fg = Image.new("RGB", (1, 1), layer["color"]).convert("L").getpixel((0, 0))
            if abs(bg - fg) < 80:
                warnings.append(f"{key} Low contrast")
        draw_digits(canvas, layer, clock if layer["type"] == "time" else date)
    if not any(n["type"] == "time" for n in cff["layers"]):
        blocks.append("Missing time layer")
    mask = Image.new("L", (w, h))
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, w - 1, h - 1), radius=w * g["radius"], fill=255
    )
    canvas = Image.composite(
        canvas.convert("RGBA"), Image.new("RGBA", canvas.size), mask
    )
    return canvas, sorted(set(blocks)), sorted(set(warnings))
