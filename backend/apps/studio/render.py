"""Reference rendering for the pilot device profiles and guest previews."""

import io
import math
import random
from datetime import date as _dt_date
from functools import lru_cache

from django.http import Http404, HttpResponse
from django.views.decorators.http import require_GET
from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFont, ImageOps, ImageStat

from apps.assets import storage
from apps.assets.services import MAX_SIZE

from .design import GEOMETRY, eval_expression, sha, validate_design

PALETTES = {
    "tide": ("#031637", "#074e96", "#8adbf9"),
    "dusk": ("#1f103f", "#824ca2", "#ffbfad"),
    "jade": ("#041f29", "#047f79", "#b1ffe4"),
    "ember": ("#2e0e17", "#b14530", "#ffd489"),
    "ink": ("#0b1020", "#373f58", "#d8deef"),
}

SAMPLE_METRICS = {
    "battery_pct": ("85", 85.0, 100.0, "{value}%"),
    "steps": ("6420", 6420.0, 10000.0, "{value}"),
    "heart_rate": ("72", 72.0, 200.0, "{value} BPM"),
    "calories": ("320", 320.0, 600.0, "{value} kcal"),
    "weather_temp": ("22", 22.0, 40.0, "{value}°C"),
    "body_battery": ("78", 78.0, 100.0, "{value}"),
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


@lru_cache(maxsize=15)
def themed(platform, theme):
    g = GEOMETRY[platform]
    return png(backdrop(theme, g["width"] * 2, g["height"] * 2))


@require_GET
def theme_image(request, platform, theme):
    geom = GEOMETRY.get(platform)
    if (
        theme not in PALETTES
        or not isinstance(geom, dict)
        or "width" not in geom
        or "height" not in geom
    ):
        raise Http404
    return HttpResponse(themed(platform, theme), content_type="image/png")


def read_asset(asset):
    data = storage.read(asset.object_key, MAX_SIZE)
    if sha(data) != asset.digest:
        raise ValueError("digest")
    return data


def _parse_clock(clock):
    parts = clock.split(":")
    hh = int(parts[0]) if parts and parts[0].isdigit() else 8
    mm = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 8
    ss = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
    return hh, mm, ss


def _parse_date_parts(value):
    text = (value or "").strip()
    parts = text.split("-")
    year, month, day = 2026, 8, 28
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        year, month, day = int(parts[0]), int(parts[1]), int(parts[2])
    elif len(parts) == 2 and all(p.isdigit() for p in parts):
        month, day = int(parts[0]), int(parts[1])
    else:
        digits = "".join(ch for ch in (parts[-1] if parts else "") if ch.isdigit())
        if digits:
            day = int(digits)
    try:
        d = _dt_date(year, month, day)
    except ValueError:
        d = _dt_date(2026, 8, 28)
    weekday = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")[d.weekday()]
    return d.year, d.month, d.day, weekday


def _parse_day(date):
    return _parse_date_parts(date)[2]


def _expression_context(clock, date):
    hh, mm, ss = _parse_clock(clock)
    return {
        "battery_pct": SAMPLE_METRICS["battery_pct"][1],
        "steps": SAMPLE_METRICS["steps"][1],
        "heart_rate": SAMPLE_METRICS["heart_rate"][1],
        "calories": SAMPLE_METRICS["calories"][1],
        "weather_temp": SAMPLE_METRICS["weather_temp"][1],
        "body_battery": SAMPLE_METRICS["body_battery"][1],
        "hour": float(hh),
        "minute": float(mm),
        "second": float(ss),
        "day": float(_parse_day(date)),
    }


def _format_eval_number(val):
    if abs(val - round(val)) < 1e-9:
        return str(int(round(val)))
    return f"{round(val, 2):g}"


def _format_time(clock, fmt):
    hh, mm, ss = _parse_clock(clock)
    if fmt == "HH:mm:ss":
        return f"{hh:02d}:{mm:02d}:{ss:02d}"
    if fmt == "hh:mm":
        return f"{(hh % 12) or 12:02d}:{mm:02d}"
    return f"{hh:02d}:{mm:02d}"


def _format_date(date, fmt):
    year, month, day, weekday = _parse_date_parts(date)
    if fmt == "yyyy-MM-dd":
        return f"{year:04d}-{month:02d}-{day:02d}"
    if fmt == "MM-dd":
        return f"{month:02d}-{day:02d}"
    if fmt == "EEE dd":
        return f"{weekday} {day:02d}"
    return f"{day:02d}"


def _metric_text(layer, clock="08:08", date="28"):
    raw, _, _, default_tpl = SAMPLE_METRICS[layer["binding"]]
    if "expression" in layer:
        raw = _format_eval_number(
            eval_expression(layer["expression"], _expression_context(clock, date))
        )
    tpl = layer.get("template") or default_tpl
    return tpl.replace("{value}", raw) if "{value}" in tpl else tpl


def _layer_text(layer, clock, date, aod=False):
    if layer["type"] == "time":
        fmt = layer.get("format", "HH:mm")
        if aod and fmt == "HH:mm:ss":
            fmt = "HH:mm"
        return _format_time(clock, fmt)
    if layer["type"] == "date":
        return _format_date(date, layer.get("format", "dd"))
    if layer["type"] == "metric":
        return _metric_text(layer, clock, date)
    return ""


def box(layer, w, h, clock="08:08", date="28"):
    x, y = layer["anchor"]
    ltype = layer["type"]
    if ltype == "image":
        size = layer.get("size", 1)
        a, b = size * w, size * h
    elif ltype == "animation":
        size = layer.get("size", 0.3)
        a, b = size * w, size * h
    elif ltype == "complication":
        size = layer.get("size", 0.18)
        a, b = size * w, size * h
    elif ltype == "hand":
        reach = layer["length"] * w
        return x * w - reach, y * h - reach, x * w + reach, y * h + reach
    elif ltype == "arc":
        reach = (layer["radius"] + layer["stroke"] / 2) * w
        return x * w - reach, y * h - reach, x * w + reach, y * h + reach
    elif ltype == "time":
        size = layer.get("size", 0.17)
        w_mult = 4.5 if layer.get("format") == "HH:mm:ss" else 3.04
        a, b = size * w * w_mult, size * w * 1.12
    elif ltype == "date":
        size = layer.get("size", 0.07)
        fmt = layer.get("format", "dd")
        w_mult = (
            1.37
            if fmt == "dd"
            else 2.9
            if fmt == "MM-dd"
            else 5.8
            if fmt == "yyyy-MM-dd"
            else 3.5
        )
        a, b = size * w * w_mult, size * w * 1.12
    else:
        size = layer.get("size", 0.07)
        text = _metric_text(layer, clock, date)
        w_mult = max(1.37, len(text) * 0.62)
        a, b = size * w * w_mult, size * w * 1.12
    return x * w - a / 2, y * h - b / 2, x * w + a / 2, y * h + b / 2


def _dim_rgb(color, factor=0.65):
    r, g, b = ImageColor.getrgb(color)
    return (
        max(1, round(r * factor)) if r else 0,
        max(1, round(g * factor)) if g else 0,
        max(1, round(b * factor)) if b else 0,
    )


def _aod_paint(layer, aod_cfg, aod):
    base = layer.get("color", "#FFFFFF")
    if not aod:
        return base, False
    style = layer.get("aodStyle", "keep")
    if style == "keep":
        return layer.get("aodColor") or base, False
    chosen = layer.get("aodColor") or aod_cfg.get("dimColor") or "#8A8A8A"
    if style == "dim":
        return _dim_rgb(chosen, 0.65), False
    return chosen, True


def draw_digits(canvas, layer, value, color=None, outline=False):
    w, h = canvas.size
    size = w * layer.get("size", 0.17 if layer["type"] == "time" else 0.07)
    color = color or layer["color"]
    pen = ImageDraw.Draw(canvas)
    if value and all(ch in "0123456789:" for ch in value):
        if len(value) == 5:
            half_w = 1.46
        elif len(value) == 2:
            half_w = 0.625
        else:
            total_w = sum(0.31 if c == ":" else 0.72 for c in value) - 0.19
            half_w = max(0.31, total_w / 2)
        x = layer["anchor"][0] * w - size * half_w
        y = layer["anchor"][1] * h - size / 2
        stroke = max(1, round(size * 0.096))

        def dot(u, v, fill, radius):
            pen.ellipse((u - radius, v - radius, u + radius, v + radius), fill=fill)

        for ch in value:
            if ch == ":":
                dot(x + 0.065 * size, y + 0.33 * size, color, stroke / 2)
                dot(x + 0.065 * size, y + 0.67 * size, color, stroke / 2)
                x += 0.31 * size
                continue
            for index in GEOMETRY["digits"][int(ch)]:
                a, b, c, d = GEOMETRY["strokes"][int(index)]
                line = (x + a * size, y + b * size, x + c * size, y + d * size)
                pen.line(line, fill=color, width=stroke)
                if layer.get("font") != "square":
                    dot(*line[:2], color, stroke / 2)
                    dot(*line[2:], color, stroke / 2)
                if outline and stroke >= 3:
                    inner = max(1, stroke - 2)
                    pen.line(line, fill="#000000", width=inner)
            x += 0.72 * size
        return
    font = ImageFont.load_default(size=max(8, round(size * 0.85)))
    cx, cy = layer["anchor"][0] * w, layer["anchor"][1] * h
    if outline:
        pen.text(
            (cx, cy),
            value,
            fill="#000000",
            font=font,
            anchor="mm",
            stroke_width=1,
            stroke_fill=color,
        )
    else:
        pen.text((cx, cy), value, fill=color, font=font, anchor="mm")


def draw_hand(canvas, layer, clock, color, outline=False):
    w, h = canvas.size
    parts = clock.split(":")
    hh = int(parts[0]) if parts and parts[0].isdigit() else 8
    mm = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 8
    ss = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
    unit = layer["unit"]
    if unit == "hour":
        deg = ((hh % 12) + mm / 60.0) * 30.0
    elif unit == "minute":
        deg = (mm + ss / 60.0) * 6.0
    else:
        deg = ss * 6.0
    rad = math.radians(deg - 90.0)
    cx, cy = layer["anchor"][0] * w, layer["anchor"][1] * h
    length_px = layer["length"] * w
    half_w = max(1.0, (layer["width"] * w) / 2.0)
    nx, ny = -math.sin(rad) * half_w, math.cos(rad) * half_w
    ex, ey = cx + length_px * math.cos(rad), cy + length_px * math.sin(rad)
    poly = [
        (cx - nx, cy - ny),
        (ex - nx * 0.65, ey - ny * 0.65),
        (ex + nx * 0.65, ey + ny * 0.65),
        (cx + nx, cy + ny),
    ]
    pen = ImageDraw.Draw(canvas)
    if outline:
        pen.polygon(poly, fill="#000000", outline=color, width=1)
    else:
        pen.polygon(poly, fill=color)
    pivot_r = layer.get("pivotRadius", 0.0) * w
    if pivot_r > 0:
        bbox = (cx - pivot_r, cy - pivot_r, cx + pivot_r, cy + pivot_r)
        if outline:
            pen.ellipse(bbox, fill="#000000", outline=color, width=1)
        else:
            pen.ellipse(bbox, fill=color)


def _pil_arc(pen, bbox, start_deg, sweep_deg, fill, width):
    if sweep_deg == 0:
        return
    pil_start = start_deg - 90.0
    pil_end = pil_start + sweep_deg
    if sweep_deg < 0:
        pil_start, pil_end = pil_end, pil_start
    pen.arc(bbox, pil_start, pil_end, fill=fill, width=width)


def draw_arc(canvas, layer, color, outline=False, aod=False, clock="08:08", date="28"):
    w, h = canvas.size
    cx, cy = layer["anchor"][0] * w, layer["anchor"][1] * h
    radius_px = layer["radius"] * w
    stroke_px = max(1, round(layer["stroke"] * w))
    bbox = (cx - radius_px, cy - radius_px, cx + radius_px, cy + radius_px)
    pen = ImageDraw.Draw(canvas)
    start = layer["startAngle"]
    sweep = layer["sweepAngle"]
    if not outline and layer.get("trackColor"):
        track_color = (
            _dim_rgb(layer["trackColor"], 0.65)
            if aod and layer.get("aodStyle") == "dim"
            else layer["trackColor"]
        )
        _pil_arc(pen, bbox, start, sweep, track_color, stroke_px)
    _, val, default_goal, _ = SAMPLE_METRICS[layer["binding"]]
    if "expression" in layer:
        val = eval_expression(layer["expression"], _expression_context(clock, date))
    goal = layer.get("goal") or default_goal
    ratio = max(0.0, min(1.0, val / goal))
    fg_width = max(1, stroke_px // 3) if outline else stroke_px
    _pil_arc(pen, bbox, start, sweep * ratio, color, fg_width)


_COMPLICATION_LABELS = {
    "BATTERY": "BAT 85%",
    "STEP_COUNT": "6420",
    "HEART_RATE": "72 BPM",
    "DATE": "28",
    "NEXT_EVENT": "EVENT",
    "WEATHER": "22°C",
    "EMPTY": "--",
}


def draw_complication(canvas, layer, color, outline=False, aod=False):
    w, h = canvas.size
    left, top, right, bottom = box(layer, w, h)
    pen = ImageDraw.Draw(canvas)
    radius = max(4, round(min(right - left, bottom - top) * 0.28))
    if outline or aod:
        pen.rounded_rectangle(
            (left, top, right, bottom),
            radius=radius,
            fill="#000000",
            outline=color,
            width=max(1, round((right - left) * 0.03)),
        )
    else:
        bg_fill = layer.get("backgroundColor") or "#1F2937"
        pen.rounded_rectangle(
            (left, top, right, bottom),
            radius=radius,
            fill=bg_fill,
            outline=color,
            width=1,
        )
    label = (
        layer.get("label")
        or _COMPLICATION_LABELS.get(layer.get("defaultProvider"))
        or layer["slotType"][:6]
    )
    font = ImageFont.load_default(size=max(8, round((bottom - top) * 0.28)))
    cx, cy = (left + right) / 2.0, (top + bottom) / 2.0
    pen.text((cx, cy), label, fill=color, font=font, anchor="mm")


def image_layer(canvas, layer, asset, aod=False):
    x, y, width, height = layer.get("crop", [0, 0, 1, 1])
    with Image.open(io.BytesIO(read_asset(asset))) as raw:
        raw = ImageOps.exif_transpose(raw)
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
    target_w = max(1, round(right - left))
    target_h = max(1, round(bottom - top))
    if layer.get("fit") == "contain":
        contained = ImageOps.contain(cropped, (target_w, target_h))
        tile = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
        tile.paste(
            contained,
            ((target_w - contained.width) // 2, (target_h - contained.height) // 2),
            contained,
        )
    else:
        tile = ImageOps.fit(cropped, (target_w, target_h))
    if aod and layer.get("aodStyle") == "dim":
        r_b, g_b, b_b, a_b = tile.split()
        a_b = a_b.point(lambda v: round(v * 0.6))
        tile = Image.merge("RGBA", (r_b, g_b, b_b, a_b))
    canvas.paste(tile, (round(left), round(top)), tile)


def aod_on_pixel_ratio(image, width, height):
    if width <= 0 or height <= 0:
        return 0.0
    if image.size != (width, height):
        image = image.resize((width, height))
    if image.mode == "RGBA":
        rgb = Image.new("RGB", (width, height), (0, 0, 0))
        rgb.paste(image, mask=image.split()[3])
    else:
        rgb = image.convert("RGB")
    r_b, g_b, b_b = rgb.split()
    lit = ImageChops.lighter(ImageChops.lighter(r_b, g_b), b_b).point(
        lambda v: 255 if v > 0 else 0
    )
    circle = Image.new("L", (width, height), 0)
    cx, cy = width / 2.0, height / 2.0
    rad = min(width, height) / 2.0
    ImageDraw.Draw(circle).ellipse(
        (cx - rad, cy - rad, cx + rad - 1, cy + rad - 1), fill=255
    )
    stat = ImageStat.Stat(lit, mask=circle)
    return (stat.mean[0] / 255.0) if stat.count[0] else 0.0


def _in_safe_area_box(left, top, right, bottom, w, h, g):
    r = w * g["radius"]
    for x in (left, right):
        for y in (top, bottom):
            dx = max(r - x, x - w + r, 0)
            dy = max(r - y, y - h + r, 0)
            if math.hypot(dx, dy) > r - w * 0.015:
                return False
    return True


def _in_safe_area_radial(cx, cy, reach, w, h, g):
    r = w * g["radius"]
    m = w * 0.015
    dx = max(r - cx, cx - w + r, 0)
    dy = max(r - cy, cy - h + r, 0)
    return (
        math.hypot(dx, dy) + reach <= r - m
        and cx - reach >= m
        and cx + reach <= w - m
        and cy - reach >= m
        and cy + reach <= h - m
    )


def render(revision, clock="08:08", date="28", inspect=False, aod=False):
    v = revision.variant
    cff = revision.cff
    if isinstance(cff, dict) and cff.get("schemaVersion") == 3:
        from .render_v3 import render_v3_revision

        return render_v3_revision(revision, clock=clock, date=date, inspect=inspect, aod=aod)
    g = GEOMETRY[v.platform]
    w, h = g["width"], g["height"]
    canvas = (
        Image.new("RGB", (w, h), "#000000")
        if aod
        else backdrop(cff.get("theme", "tide"), w, h)
    )
    assets = validate_design(v, cff)
    aod_cfg = cff.get("aod") or {}
    aod_enabled = bool(aod_cfg.get("enabled", True))
    blocks, warnings = [], []
    texts = []
    for layer in cff["layers"]:
        key = layer["id"]
        ltype = layer["type"]
        if ltype == "animation":
            if aod:
                if (
                    inspect
                    and aod_enabled
                    and layer.get("aodVisible") is True
                    and layer.get("aodStyle") != "hide"
                ):
                    warnings.append(f"{key} Animation disabled in AOD")
                continue
            _, _, ss = _parse_clock(clock)
            fps = layer.get("fps", 4)
            frame_idx = (ss * fps) % len(layer["frames"])
            frame_asset = assets[f"{key}#{frame_idx}"]
            image_layer(
                canvas,
                {**layer, "crop": [0, 0, 1, 1], "fit": layer.get("fit", "contain")},
                frame_asset,
                aod=False,
            )
            if inspect:
                left, top, right, bottom = box(layer, w, h, clock, date)
                if not _in_safe_area_box(left, top, right, bottom, w, h, g):
                    blocks.append(f"{key} Out of safe area")
                if texts:
                    blocks.append(f"{key} Place background below text")
            continue
        if aod and (
            not aod_enabled
            or layer.get("aodVisible") is not True
            or layer.get("aodStyle") == "hide"
            or (ltype == "hand" and layer.get("unit") == "second")
        ):
            continue
        if ltype == "image":
            image_layer(canvas, layer, assets[key], aod=aod)
            if texts:
                blocks.append(f"{key} Place background below text")
            continue
        paint_color, is_outline = _aod_paint(layer, aod_cfg, aod)
        if ltype in ("hand", "arc"):
            cx, cy = layer["anchor"][0] * w, layer["anchor"][1] * h
            reach = (
                layer["length"] * w
                if ltype == "hand"
                else (layer["radius"] + layer["stroke"] / 2) * w
            )
            if inspect:
                if not _in_safe_area_radial(cx, cy, reach, w, h, g):
                    blocks.append(f"{key} Out of safe area")
                if ltype == "arc":
                    mid_rad = math.radians(
                        layer["startAngle"] + layer["sweepAngle"] / 2.0 - 90.0
                    )
                    rad_px = layer["radius"] * w
                    sx = cx + rad_px * math.cos(mid_rad)
                    sy = cy + rad_px * math.sin(mid_rad)
                else:
                    sx, sy = cx, cy
                sample_box = (
                    max(0, round(sx - 12)),
                    max(0, round(sy - 12)),
                    min(w, round(sx + 12)),
                    min(h, round(sy + 12)),
                )
                if sample_box[2] > sample_box[0] and sample_box[3] > sample_box[1]:
                    bg = ImageStat.Stat(canvas.crop(sample_box).convert("L")).mean[0]
                    fg = Image.new("RGB", (1, 1), paint_color).convert("L").getpixel(
                        (0, 0)
                    )
                    if abs(bg - fg) < 80:
                        warnings.append(f"{key} Low contrast")
            if ltype == "hand":
                draw_hand(canvas, layer, clock, paint_color, outline=is_outline)
            else:
                draw_arc(
                    canvas,
                    layer,
                    paint_color,
                    outline=is_outline,
                    aod=aod,
                    clock=clock,
                    date=date,
                )
            continue
        left, top, right, bottom = box(layer, w, h, clock, date)
        if inspect:
            if not _in_safe_area_box(left, top, right, bottom, w, h, g):
                blocks.append(f"{key} Out of safe area")
            for other, (l, t, a, b) in texts:
                if max(l, left) < min(a, right) and max(t, top) < min(b, bottom):
                    blocks.append(f"{key} overlaps with {other}")
            if ltype in ("time", "date") and any(
                ltype == entry["type"]
                for entry in cff["layers"]
                if entry["id"] != key
            ):
                blocks.append(f"{key} Duplicate field")
            texts.append((key, (left, top, right, bottom)))
            crop_box = (
                max(0, round(left)),
                max(0, round(top)),
                min(w, round(right)),
                min(h, round(bottom)),
            )
            if crop_box[2] > crop_box[0] and crop_box[3] > crop_box[1]:
                bg = ImageStat.Stat(canvas.crop(crop_box).convert("L")).mean[0]
                fg = Image.new("RGB", (1, 1), paint_color).convert("L").getpixel((0, 0))
                if abs(bg - fg) < 80:
                    warnings.append(f"{key} Low contrast")
        if ltype == "complication":
            draw_complication(canvas, layer, paint_color, outline=is_outline, aod=aod)
        else:
            draw_digits(
                canvas,
                layer,
                _layer_text(layer, clock, date, aod=aod),
                color=paint_color,
                outline=is_outline,
            )
    if not any(n["type"] in ("time", "hand") for n in cff["layers"]):
        blocks.append("Missing time layer")
    mask = Image.new("L", (w, h))
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, w - 1, h - 1), radius=w * g["radius"], fill=255
    )
    canvas = Image.composite(
        canvas.convert("RGBA"), Image.new("RGBA", canvas.size), mask
    )
    return canvas, sorted(set(blocks)), sorted(set(warnings))
