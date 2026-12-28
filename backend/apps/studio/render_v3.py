"""High-fidelity headless renderer for CFF v3 (AI-Native Scene Graph)."""

import io
import math
import re
import xml.etree.ElementTree as ET
from datetime import date as _dt_date

from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageOps

from .cff_v3 import (
    DEFAULT_SIM_CONTEXT,
    GEOMETRY,
    eval_condition_v3,
    eval_expression_v3,
    iter_v3_nodes,
    resolve_color_ref,
    resolve_palette,
)
from .fonts import load_catalog_font, load_ttf_bytes

_MONTH_ABBR = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)
_WEEKDAYS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")

DEFAULT_METRIC_TEMPLATES_V3 = {
    "battery_pct": "{value}%",
    "steps": "{value}",
    "heart_rate": "{value} BPM",
    "calories": "{value} kcal",
    "weather_temp": "{value}°",
    "weather_condition": "{value}",
    "sunrise": "{value}",
    "sunset": "{value}",
    "body_battery": "{value}",
    "notification_count": "{value}",
    "bluetooth_connected": "{value}",
    "alarm_count": "{value}",
    "dnd": "{value}",
    "is_charging": "{value}",
}

DEFAULT_GOALS_V3 = {
    "battery_pct": 100.0,
    "steps": 10000.0,
    "heart_rate": 200.0,
    "calories": 600.0,
    "weather_temp": 40.0,
    "body_battery": 100.0,
}


def _rgba(hex_color: str, alpha_mult: float = 1.0) -> tuple[int, int, int, int]:
    raw = (hex_color or "#FFFFFF").strip()
    if len(raw) == 9 and raw.startswith("#"):
        r = int(raw[1:3], 16)
        g = int(raw[3:5], 16)
        b = int(raw[5:7], 16)
        a = int(raw[7:9], 16)
    else:
        try:
            rgb = ImageColor.getrgb(raw)
            r, g, b = rgb[0], rgb[1], rgb[2]
            a = rgb[3] if len(rgb) > 3 else 255
        except ValueError:
            r, g, b, a = 255, 255, 255, 255
    final_a = max(0, min(255, round(a * max(0.0, min(1.0, alpha_mult)))))
    return (r, g, b, final_a)


def _dim_hex(hex_color: str, factor: float = 0.6) -> str:
    r, g, b, _ = _rgba(hex_color)
    dr = max(1, round(r * factor)) if r else 0
    dg = max(1, round(g * factor)) if g else 0
    db = max(1, round(b * factor)) if b else 0
    return f"#{dr:02X}{dg:02X}{db:02X}"


def _parse_clock(clock: str) -> tuple[int, int, int]:
    parts = (clock or "16:56:37").split(":")
    hh = int(parts[0]) if parts and parts[0].isdigit() else 16
    mm = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 56
    ss = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 37
    return hh % 24, mm % 60, ss % 60


def _parse_date(date_str: str) -> tuple[int, int, int, str]:
    text = (date_str or "2026-01-07").strip()
    parts = text.split("-")
    year, month, day = 2026, 1, 7
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        year, month, day = int(parts[0]), int(parts[1]), int(parts[2])
    elif len(parts) == 2 and all(p.isdigit() for p in parts):
        month, day = int(parts[0]), int(parts[1])
    elif text.isdigit():
        day = int(text)
    try:
        d = _dt_date(year, month, day)
    except ValueError:
        d = _dt_date(2026, 1, 7)
    return d.year, d.month, d.day, _WEEKDAYS[d.weekday()]


def _format_time_v3(clock: str, fmt: str, aod: bool = False) -> str:
    hh, mm, ss = _parse_clock(clock)
    if aod and fmt in ("ss", ":ss"):
        return ""
    if aod and fmt == "HH:mm:ss":
        fmt = "HH:mm"
    if fmt == "HH:mm:ss":
        return f"{hh:02d}:{mm:02d}:{ss:02d}"
    if fmt == "hh:mm":
        return f"{(hh % 12) or 12:02d}:{mm:02d}"
    if fmt == "HH":
        return f"{hh:02d}"
    if fmt == "mm":
        return f"{mm:02d}"
    if fmt == "ss":
        return f"{ss:02d}"
    if fmt == ":ss":
        return f":{ss:02d}"
    if fmt == "a":
        return "PM" if hh >= 12 else "AM"
    return f"{hh:02d}:{mm:02d}"


def _format_date_v3(date_str: str, fmt: str, uppercase: bool = False) -> str:
    year, month, day, wd = _parse_date(date_str)
    mon = _MONTH_ABBR[month - 1]
    if fmt == "yyyy-MM-dd":
        out = f"{year:04d}-{month:02d}-{day:02d}"
    elif fmt == "MM-dd":
        out = f"{month:02d}-{day:02d}"
    elif fmt == "EEE dd":
        out = f"{wd} {day:02d}"
    elif fmt == "MMM d":
        out = f"{mon} {day}"
    elif fmt == "MMM dd":
        out = f"{mon} {day:02d}"
    elif fmt == "EEE, MMM d":
        out = f"{wd}, {mon} {day}"
    elif fmt == "EEE":
        out = wd
    else:
        out = f"{day:02d}"
    return out.upper() if uppercase else out


def _format_num(val: float) -> str:
    if abs(val - round(val)) < 1e-9:
        return str(int(round(val)))
    return f"{round(val, 2):g}"


def _metric_text_v3(node: dict, ctx: dict) -> str:
    binding = node["binding"]
    if node.get("expression"):
        raw = _format_num(eval_expression_v3(node["expression"], ctx))
    else:
        val = ctx.get(binding, DEFAULT_SIM_CONTEXT.get(binding, 0))
        raw = _format_num(float(val)) if isinstance(val, (int, float)) else str(val)
    tpl = node.get("template") or DEFAULT_METRIC_TEMPLATES_V3.get(binding, "{value}")
    text = tpl.replace("{value}", raw) if "{value}" in tpl else tpl
    return text.upper() if node.get("uppercase") else text


# --- Minimal Pure-Python SVG Path & XML Vector Rasterizer ---

_PATH_TOKEN_RE = re.compile(r"[MmLlHhVvCcQqZz]|[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?")


def _sample_cubic(p0, p1, p2, p3, steps=12):
    pts = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1 - t
        x = mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0]
        y = mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1]
        pts.append((x, y))
    return pts


def _sample_quad(p0, p1, p2, steps=10):
    pts = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1 - t
        x = mt**2 * p0[0] + 2 * mt * t * p1[0] + t**2 * p2[0]
        y = mt**2 * p0[1] + 2 * mt * t * p1[1] + t**2 * p2[1]
        pts.append((x, y))
    return pts


def _parse_svg_path_subpaths(d: str) -> list[tuple[list[tuple[float, float]], bool]]:
    tokens = _PATH_TOKEN_RE.findall(d or "")
    subpaths: list[tuple[list[tuple[float, float]], bool]] = []
    cur: list[tuple[float, float]] = []
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0
    cmd = ""
    i = 0

    def next_f() -> float:
        nonlocal i
        val = float(tokens[i])
        i += 1
        return val

    while i < len(tokens):
        tok = tokens[i]
        if tok.isalpha():
            cmd = tok
            i += 1
            if cmd in ("Z", "z"):
                if cur:
                    subpaths.append((cur, True))
                    cur = []
                cx, cy = sx, sy
                continue
        if not cmd:
            break
        try:
            if cmd == "M":
                if cur:
                    subpaths.append((cur, False))
                cx, cy = next_f(), next_f()
                sx, sy = cx, cy
                cur = [(cx, cy)]
                cmd = "L"
            elif cmd == "m":
                if cur:
                    subpaths.append((cur, False))
                cx += next_f()
                cy += next_f()
                sx, sy = cx, cy
                cur = [(cx, cy)]
                cmd = "l"
            elif cmd == "L":
                cx, cy = next_f(), next_f()
                cur.append((cx, cy))
            elif cmd == "l":
                cx += next_f()
                cy += next_f()
                cur.append((cx, cy))
            elif cmd == "H":
                cx = next_f()
                cur.append((cx, cy))
            elif cmd == "h":
                cx += next_f()
                cur.append((cx, cy))
            elif cmd == "V":
                cy = next_f()
                cur.append((cx, cy))
            elif cmd == "v":
                cy += next_f()
                cur.append((cx, cy))
            elif cmd == "C":
                p1 = (next_f(), next_f())
                p2 = (next_f(), next_f())
                p3 = (next_f(), next_f())
                cur.extend(_sample_cubic((cx, cy), p1, p2, p3))
                cx, cy = p3
            elif cmd == "c":
                p1 = (cx + next_f(), cy + next_f())
                p2 = (cx + next_f(), cy + next_f())
                p3 = (cx + next_f(), cy + next_f())
                cur.extend(_sample_cubic((cx, cy), p1, p2, p3))
                cx, cy = p3
            elif cmd == "Q":
                p1 = (next_f(), next_f())
                p2 = (next_f(), next_f())
                cur.extend(_sample_quad((cx, cy), p1, p2))
                cx, cy = p2
            elif cmd == "q":
                p1 = (cx + next_f(), cy + next_f())
                p2 = (cx + next_f(), cy + next_f())
                cur.extend(_sample_quad((cx, cy), p1, p2))
                cx, cy = p2
            else:
                i += 1
        except (IndexError, ValueError):
            break
    if cur:
        subpaths.append((cur, False))
    return subpaths


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def rasterize_svg_to_image(
    svg_bytes: bytes,
    target_w: int,
    target_h: int,
    *,
    override_fill: str | None = None,
    override_stroke: str | None = None,
    opacity: float = 1.0,
) -> Image.Image:
    """Rasterize a sanitized SVG into an RGBA PIL Image at 2x supersampling."""
    ss = 2
    pw, ph = max(2, target_w * ss), max(2, target_h * ss)
    img = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    try:
        root = ET.fromstring(svg_bytes)
    except ET.ParseError:
        return img.resize((max(1, target_w), max(1, target_h)), Image.Resampling.LANCZOS)

    vb = (root.attrib.get("viewBox") or "0 0 24 24").replace(",", " ").split()
    try:
        vx, vy, vw, vh = [float(x) for x in vb[:4]]
    except (ValueError, IndexError):
        vx, vy, vw, vh = 0.0, 0.0, 24.0, 24.0
    if vw <= 0 or vh <= 0:
        vw, vh = 24.0, 24.0
    scale = min(pw / vw, ph / vh)
    ox = (pw - vw * scale) / 2.0 - vx * scale
    oy = (ph - vh * scale) / 2.0 - vy * scale

    def tx(x: float) -> float:
        return ox + x * scale

    def ty(y: float) -> float:
        return oy + y * scale

    def resolve_paint(raw_val: str | None, override: str | None, default_none: bool = False):
        if raw_val == "none":
            return None
        if raw_val and raw_val != "currentColor":
            return _rgba(raw_val, opacity)
        if override:
            if raw_val is None and default_none:
                return None
            return _rgba(override, opacity)
        if not raw_val:
            return None if default_none else _rgba("#FFFFFF", opacity)
        return _rgba("#FFFFFF", opacity)

    def walk(elem, inherited_fill, inherited_stroke, inherited_sw):
        tag = _strip_ns(elem.tag)
        raw_fill = elem.attrib.get("fill", inherited_fill)
        raw_stroke = elem.attrib.get("stroke", inherited_stroke)
        try:
            sw = float(elem.attrib.get("stroke-width", inherited_sw))
        except ValueError:
            sw = inherited_sw
        sw_px = max(1, round(sw * scale))
        fill_col = resolve_paint(raw_fill, override_fill, default_none=(raw_fill == "none"))
        stroke_col = (
            resolve_paint(raw_stroke, override_stroke or override_fill, default_none=True)
            if raw_stroke and raw_stroke != "none"
            else None
        )

        if tag in ("svg", "g"):
            for child in elem:
                walk(child, raw_fill, raw_stroke, sw)
        elif tag == "rect":
            x = float(elem.attrib.get("x", 0))
            y = float(elem.attrib.get("y", 0))
            w = float(elem.attrib.get("width", 0))
            h = float(elem.attrib.get("height", 0))
            rx = float(elem.attrib.get("rx", 0)) * scale
            bbox = (tx(x), ty(y), tx(x + w), ty(y + h))
            if rx > 0:
                draw.rounded_rectangle(bbox, radius=rx, fill=fill_col, outline=stroke_col, width=sw_px)
            else:
                draw.rectangle(bbox, fill=fill_col, outline=stroke_col, width=sw_px)
        elif tag == "circle":
            cx = float(elem.attrib.get("cx", 0))
            cy = float(elem.attrib.get("cy", 0))
            r = float(elem.attrib.get("r", 0))
            bbox = (tx(cx - r), ty(cy - r), tx(cx + r), ty(cy + r))
            draw.ellipse(bbox, fill=fill_col, outline=stroke_col, width=sw_px)
        elif tag == "ellipse":
            cx = float(elem.attrib.get("cx", 0))
            cy = float(elem.attrib.get("cy", 0))
            rx = float(elem.attrib.get("rx", 0))
            ry = float(elem.attrib.get("ry", 0))
            bbox = (tx(cx - rx), ty(cy - ry), tx(cx + rx), ty(cy + ry))
            draw.ellipse(bbox, fill=fill_col, outline=stroke_col, width=sw_px)
        elif tag == "line":
            x1 = float(elem.attrib.get("x1", 0))
            y1 = float(elem.attrib.get("y1", 0))
            x2 = float(elem.attrib.get("x2", 0))
            y2 = float(elem.attrib.get("y2", 0))
            sc = stroke_col or fill_col
            if sc:
                draw.line((tx(x1), ty(y1), tx(x2), ty(y2)), fill=sc, width=sw_px)
        elif tag in ("polyline", "polygon"):
            nums = [float(n) for n in re.findall(r"[-+]?(?:\d*\.\d+|\d+)", elem.attrib.get("points", ""))]
            pts = [(tx(nums[i]), ty(nums[i + 1])) for i in range(0, len(nums) - 1, 2)]
            if len(pts) >= 2:
                if tag == "polygon":
                    draw.polygon(pts, fill=fill_col, outline=stroke_col, width=sw_px)
                else:
                    sc = stroke_col or fill_col
                    if sc:
                        draw.line(pts, fill=sc, width=sw_px, joint="curve")
        elif tag == "path":
            for pts, closed in _parse_svg_path_subpaths(elem.attrib.get("d", "")):
                tpts = [(tx(px), ty(py)) for px, py in pts]
                if len(tpts) < 2:
                    continue
                if closed and fill_col:
                    draw.polygon(tpts, fill=fill_col)
                if stroke_col:
                    draw.line(tpts + ([tpts[0]] if closed else []), fill=stroke_col, width=sw_px, joint="curve")
                elif not closed and fill_col:
                    draw.line(tpts, fill=fill_col, width=sw_px, joint="curve")

    walk(root, root.attrib.get("fill"), root.attrib.get("stroke"), 1.5)
    return img.resize((max(1, target_w), max(1, target_h)), Image.Resampling.LANCZOS)


def _tint_rgba_image(img: Image.Image, tint_hex: str | None, opacity: float = 1.0) -> Image.Image:
    rgba = img.convert("RGBA")
    if tint_hex:
        tr, tg, tb, ta = _rgba(tint_hex, 1.0)
        r, g, b, a = rgba.split()
        # Preserve luminance contrast while tinting monochrome/grayscale sprites cleanly
        lum = rgba.convert("L")
        tinted_r = lum.point(lambda p: round(p * tr / 255))
        tinted_g = lum.point(lambda p: round(p * tg / 255))
        tinted_b = lum.point(lambda p: round(p * tb / 255))
        if ta < 255:
            a = a.point(lambda p: round(p * ta / 255))
        rgba = Image.merge("RGBA", (tinted_r, tinted_g, tinted_b, a))
    if opacity < 0.999:
        r, g, b, a = rgba.split()
        a = a.point(lambda p: round(p * max(0.0, min(1.0, opacity))))
        rgba = Image.merge("RGBA", (r, g, b, a))
    return rgba


def _draw_background(canvas: Image.Image, cff: dict, palette: dict, assets_bytes: dict[str, bytes], aod: bool):
    w, h = canvas.size
    if aod:
        ImageDraw.Draw(canvas).rectangle((0, 0, w, h), fill=(0, 0, 0, 255))
        return
    bg = cff.get("background") or {"type": "solid", "baseColor": "#000000"}
    btype = bg.get("type", "solid")
    draw = ImageDraw.Draw(canvas)
    if btype == "theme":
        from .render import backdrop

        theme_img = backdrop(bg.get("theme", cff.get("theme", "tide")), w, h).convert("RGBA")
        canvas.alpha_composite(theme_img)
        return
    if btype == "image" and "$background" in assets_bytes:
        with Image.open(io.BytesIO(assets_bytes["$background"])) as src:
            fitted = ImageOps.fit(ImageOps.exif_transpose(src).convert("RGBA"), (w, h))
            canvas.alpha_composite(fitted)
        return
    if btype == "linearGradient" and bg.get("colors"):
        c0 = _rgba(resolve_color_ref(bg["colors"][0], palette, "#000000"))
        c1 = _rgba(resolve_color_ref(bg["colors"][-1], palette, "#111827"))
        for y in range(h):
            t = y / max(1, h - 1)
            col = tuple(round(c0[i] * (1 - t) + c1[i] * t) for i in range(3)) + (255,)
            draw.line((0, y, w, y), fill=col)
        return
    base_col = _rgba(resolve_color_ref(bg.get("baseColor"), palette, "#000000"))
    draw.rectangle((0, 0, w, h), fill=base_col)
    if btype == "pattern":
        pcol = _rgba(resolve_color_ref(bg.get("patternColor"), palette, "#0A2E14"))
        spacing = max(2, int(round(bg.get("lineSpacing", 4))))
        thickness = max(1, int(round(bg.get("lineThickness", 2))))
        pat = bg.get("pattern", "scanlines")
        if pat == "scanlines":
            for y in range(0, h, spacing):
                draw.rectangle((0, y, w, min(h, y + thickness - 1)), fill=pcol)
        elif pat == "grid":
            for y in range(0, h, spacing):
                draw.line((0, y, w, y), fill=pcol, width=thickness)
            for x in range(0, w, spacing):
                draw.line((x, 0, x, h), fill=pcol, width=thickness)
        elif pat == "dots":
            r = max(1, thickness // 2)
            for y in range(spacing // 2, h, spacing):
                for x in range(spacing // 2, w, spacing):
                    draw.ellipse((x - r, y - r, x + r, y + r), fill=pcol)


def _resolve_node_font(cff: dict, font_alias: str | None, px: int, weight: int, assets_bytes: dict[str, bytes]):
    fonts_cfg = cff.get("fonts") or {}
    cfg = fonts_cfg.get(font_alias or "")
    if cfg:
        if cfg.get("source") == "asset" and f"$font:{font_alias}" in assets_bytes:
            return load_ttf_bytes(assets_bytes[f"$font:{font_alias}"], px)
        return load_catalog_font(cfg.get("family"), px, weight=cfg.get("weight", weight))
    return load_catalog_font(font_alias, px, weight=weight)


def render_v3(
    cff: dict,
    assets_bytes: dict[str, bytes] | None = None,
    *,
    sim: dict | None = None,
    palette_name: str | None = None,
    aod: bool = False,
    mip_colors: int | None = None,
    mask_round: bool = True,
) -> tuple[Image.Image, list[str], list[str]]:
    """Render a CFF v3 document directly to an RGBA PIL Image + (errors, warnings)."""
    assets_bytes = assets_bytes or {}
    ctx = dict(DEFAULT_SIM_CONTEXT)
    if sim:
        ctx.update(sim)
    clock = str(ctx.get("clock") or f"{int(ctx.get('hour', 16)):02d}:{int(ctx.get('minute', 56)):02d}:{int(ctx.get('second', 37)):02d}")
    hh, mm, ss = _parse_clock(clock)
    ctx["hour"], ctx["minute"], ctx["second"] = float(hh), float(mm), float(ss)
    date_str = str(ctx.get("date") or "2026-01-07")
    _, _, day_num, _ = _parse_date(date_str)
    ctx["day"] = float(day_num)

    target = cff.get("target", "wearos-round-450")
    platform = (
        "apple"
        if target.startswith("apple")
        else "garmin"
        if target.startswith("garmin")
        else "wearos"
        if target.startswith("wearos")
        else "huawei"
    )
    geom = GEOMETRY[platform]
    canvas_cfg = cff.get("canvas") or {}
    w = int(canvas_cfg.get("width", geom["width"]))
    h = int(canvas_cfg.get("height", geom["height"]))
    shape = canvas_cfg.get("shape", "rect" if platform == "apple" else "round")

    palette = resolve_palette(cff, palette_name)
    aod_cfg = cff.get("aod") or {"enabled": True}
    aod_enabled = bool(aod_cfg.get("enabled", True))
    aod_dim_hex = resolve_color_ref(aod_cfg.get("dimColor"), palette, "#8A8A8A")

    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 255))
    _draw_background(canvas, cff, palette, assets_bytes, aod=aod)

    blocks: list[str] = []
    warnings: list[str] = []

    def node_aod_paint(node: dict, base_hex: str) -> tuple[bool, str, bool]:
        if not aod:
            return True, base_hex, False
        if not aod_enabled:
            return False, base_hex, False
        aod_node = node.get("aod")
        if aod_node is None:
            # By default in AOD, keep time/hand visible and hide heavy elements
            default_vis = node["type"] in ("time", "date", "hand", "group")
            return default_vis, _dim_hex(base_hex, 0.55), False
        if aod_node.get("visible") is False or aod_node.get("style") == "hide":
            return False, base_hex, False
        style = aod_node.get("style", "keep")
        custom_col = resolve_color_ref(aod_node.get("color"), palette, "") if aod_node.get("color") else ""
        if style == "keep":
            return True, custom_col or base_hex, False
        chosen = custom_col or aod_dim_hex
        if style == "dim":
            return True, _dim_hex(chosen, 0.7), False
        return True, chosen, True

    def draw_node(node: dict, ox: float, oy: float, parent_opacity: float):
        if not eval_condition_v3(node.get("when"), ctx):
            return
        op = float(node.get("opacity", 1.0))
        if node.get("opacityExpr"):
            op = max(0.0, min(1.0, eval_expression_v3(node["opacityExpr"], ctx)))
        eff_op = max(0.0, min(1.0, parent_opacity * op))
        if eff_op <= 0.001:
            return

        ntype = node["type"]
        nx = ox + float(node.get("x", 0.0))
        ny = oy + float(node.get("y", 0.0))

        if ntype == "group":
            if aod and node.get("aod") and node["aod"].get("visible") is False:
                return
            for child in node.get("children", []):
                draw_node(child, nx, ny, eff_op)
            return

        if ntype == "switch":
            if aod and node.get("aod") and node["aod"].get("visible") is False:
                return
            bval = ctx.get(node["binding"], DEFAULT_SIM_CONTEXT.get(node["binding"], ""))
            if node.get("expression"):
                bval = _format_num(eval_expression_v3(node["expression"], ctx))
            case_key = str(bval)
            chosen = (node.get("cases") or {}).get(case_key) or node.get("default")
            if chosen:
                merged = dict(chosen)
                merged.setdefault("x", 0.0)
                merged.setdefault("y", 0.0)
                if "w" in node and "w" not in merged:
                    merged["w"] = node["w"]
                if "h" in node and "h" not in merged:
                    merged["h"] = node["h"]
                draw_node(merged, nx, ny, eff_op)
            return

        if ntype in ("text", "time", "date", "metric"):
            base_hex = resolve_color_ref(node.get("color"), palette, "#FFFFFF")
            vis, paint_hex, is_outline = node_aod_paint(node, base_hex)
            if not vis:
                return
            if ntype == "text":
                txt = node["text"].upper() if node.get("uppercase") else node["text"]
            elif ntype == "time":
                txt = _format_time_v3(clock, node["format"], aod=aod)
            elif ntype == "date":
                txt = _format_date_v3(date_str, node["format"], uppercase=bool(node.get("uppercase")))
            else:
                txt = _metric_text_v3(node, ctx)
            if not txt:
                return
            px = max(8, round(float(node.get("size", 0.07)) * w))
            font = _resolve_node_font(cff, node.get("font"), px, int(node.get("weight", 600)), assets_bytes)
            align = node.get("align", "center")
            valign = node.get("valign", "middle")
            anchor_h = {"left": "l", "center": "m", "right": "r"}.get(align, "m")
            anchor_v = {"top": "a", "middle": "m", "bottom": "d"}.get(valign, "m")
            pil_anchor = anchor_h + anchor_v

            overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            odraw = ImageDraw.Draw(overlay)
            tx_px, ty_px = nx * w, ny * h

            if not aod and node.get("glow") and float(node["glow"].get("radius", 0)) > 0:
                glow_col = resolve_color_ref(node["glow"].get("color"), palette, paint_hex)
                glow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                ImageDraw.Draw(glow_layer).text(
                    (tx_px, ty_px), txt, font=font, fill=_rgba(glow_col, eff_op * 0.55), anchor=pil_anchor
                )
                glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=float(node["glow"]["radius"])))
                canvas.alpha_composite(glow_layer)

            if is_outline:
                odraw.text(
                    (tx_px, ty_px),
                    txt,
                    font=font,
                    fill=(0, 0, 0, round(255 * eff_op)),
                    stroke_width=2,
                    stroke_fill=_rgba(paint_hex, eff_op),
                    anchor=pil_anchor,
                )
            elif node.get("outline") and float(node["outline"].get("width", 0)) > 0:
                ocol = resolve_color_ref(node["outline"].get("color"), palette, "#000000")
                odraw.text(
                    (tx_px, ty_px),
                    txt,
                    font=font,
                    fill=_rgba(paint_hex, eff_op),
                    stroke_width=max(1, round(float(node["outline"]["width"]))),
                    stroke_fill=_rgba(ocol, eff_op),
                    anchor=pil_anchor,
                )
            else:
                odraw.text((tx_px, ty_px), txt, font=font, fill=_rgba(paint_hex, eff_op), anchor=pil_anchor)
            canvas.alpha_composite(overlay)
            return

        if ntype == "vector":
            base_hex = resolve_color_ref(node.get("fill") or node.get("stroke"), palette, "#FFFFFF")
            vis, paint_hex, is_outline = node_aod_paint(node, base_hex)
            if not vis:
                return
            fill_hex = resolve_color_ref(node.get("fill"), palette, "") if node.get("fill") else None
            stroke_hex = resolve_color_ref(node.get("stroke"), palette, "") if node.get("stroke") else None
            if aod:
                if fill_hex:
                    fill_hex = paint_hex
                if stroke_hex:
                    stroke_hex = paint_hex

            if node.get("svgAsset") or node.get("svgInline"):
                svg_bytes = (
                    node["svgInline"].encode("utf-8")
                    if node.get("svgInline")
                    else assets_bytes.get(node["id"], b"")
                )
                if not svg_bytes:
                    return
                tw = max(4, round(float(node.get("w", 0.08)) * w))
                th = max(4, round(float(node.get("h", 0.08)) * h))
                svg_img = rasterize_svg_to_image(
                    svg_bytes,
                    tw,
                    th,
                    override_fill=fill_hex,
                    override_stroke=stroke_hex,
                    opacity=eff_op,
                )
                if node.get("rotation"):
                    svg_img = svg_img.rotate(-float(node["rotation"]), expand=True, resample=Image.Resampling.BICUBIC)
                px_x = round(nx * w - svg_img.width / 2)
                px_y = round(ny * h - svg_img.height / 2)
                canvas.alpha_composite(svg_img, dest=(px_x, px_y))
                return

            overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            odraw = ImageDraw.Draw(overlay)
            sw_px = max(1, round(float(node.get("strokeWidth", 0.006)) * w))
            fill_rgba = _rgba(fill_hex, eff_op) if (fill_hex and not is_outline) else None
            stroke_rgba = _rgba(stroke_hex or paint_hex, eff_op) if (stroke_hex or is_outline) else None
            vshape = node.get("shape", "rect")

            if vshape == "line":
                x1 = (ox + float(node.get("x1", 0))) * w
                y1 = (oy + float(node.get("y1", 0))) * h
                x2 = (ox + float(node.get("x2", 0))) * w
                y2 = (oy + float(node.get("y2", 0))) * h
                odraw.line((x1, y1, x2, y2), fill=stroke_rgba or fill_rgba, width=sw_px)
            elif vshape in ("polyline", "polygon"):
                pts = [((ox + float(px)) * w, (oy + float(py)) * h) for px, py in (node.get("points") or [])]
                if len(pts) >= 2:
                    if vshape == "polygon":
                        odraw.polygon(pts, fill=fill_rgba, outline=stroke_rgba, width=sw_px)
                    else:
                        odraw.line(pts, fill=stroke_rgba or fill_rgba, width=sw_px, joint="curve")
            elif vshape in ("rect", "roundRect"):
                rw = float(node.get("w", 0.1)) * w
                rh = float(node.get("h", 0.1)) * h
                bbox = (nx * w - rw / 2, ny * h - rh / 2, nx * w + rw / 2, ny * h + rh / 2)
                rx = float(node.get("rx", 0.015 if vshape == "roundRect" else 0.0)) * w
                if rx > 0:
                    odraw.rounded_rectangle(bbox, radius=rx, fill=fill_rgba, outline=stroke_rgba, width=sw_px)
                else:
                    odraw.rectangle(bbox, fill=fill_rgba, outline=stroke_rgba, width=sw_px)
            elif vshape == "circle":
                r_px = float(node.get("r", float(node.get("w", 0.08)) / 2)) * w
                bbox = (nx * w - r_px, ny * h - r_px, nx * w + r_px, ny * h + r_px)
                odraw.ellipse(bbox, fill=fill_rgba, outline=stroke_rgba, width=sw_px)
            elif vshape == "ellipse":
                rw = float(node.get("w", 0.1)) * w
                rh = float(node.get("h", 0.06)) * h
                bbox = (nx * w - rw / 2, ny * h - rh / 2, nx * w + rw / 2, ny * h + rh / 2)
                odraw.ellipse(bbox, fill=fill_rgba, outline=stroke_rgba, width=sw_px)
            elif vshape == "path" and node.get("d"):
                tw = max(4, round(float(node.get("w", 0.1)) * w))
                th = max(4, round(float(node.get("h", 0.1)) * h))
                vb = node.get("viewBox", "0 0 24 24")
                svg_stub = f'<svg viewBox="{vb}" xmlns="http://www.w3.org/2000/svg"><path d="{node["d"]}" fill="{fill_hex or "none"}" stroke="{stroke_hex or "none"}" stroke-width="{max(1, sw_px)}"/></svg>'
                svg_img = rasterize_svg_to_image(
                    svg_stub.encode("utf-8"),
                    tw,
                    th,
                    override_fill=fill_hex,
                    override_stroke=stroke_hex,
                    opacity=eff_op,
                )
                canvas.alpha_composite(svg_img, dest=(round(nx * w - tw / 2), round(ny * h - th / 2)))
                return
            canvas.alpha_composite(overlay)
            return

        if ntype == "progress":
            base_hex = resolve_color_ref(node.get("color"), palette, "#18FF6D")
            vis, paint_hex, is_outline = node_aod_paint(node, base_hex)
            if not vis:
                return
            binding = node["binding"]
            val = (
                eval_expression_v3(node["expression"], ctx)
                if node.get("expression")
                else float(ctx.get(binding, DEFAULT_SIM_CONTEXT.get(binding, 50.0)))
            )
            goal = float(node.get("goal") or DEFAULT_GOALS_V3.get(binding, 100.0))
            ratio = max(0.0, min(1.0, val / max(1e-6, goal)))
            track_hex = resolve_color_ref(node.get("trackColor"), palette, "") if node.get("trackColor") else None

            overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            odraw = ImageDraw.Draw(overlay)
            pstyle = node["style"]

            if pstyle == "arc":
                r_px = float(node.get("radius", 0.44)) * w
                stroke_px = max(2, round(float(node.get("stroke", 0.02)) * w))
                bbox = (nx * w - r_px, ny * h - r_px, nx * w + r_px, ny * h + r_px)
                start = float(node.get("startAngle", -135))
                sweep = float(node.get("sweepAngle", 270))
                if track_hex and not is_outline:
                    s0, s1 = start - 90.0, start + sweep - 90.0
                    if sweep < 0:
                        s0, s1 = s1, s0
                    odraw.arc(bbox, s0, s1, fill=_rgba(track_hex, eff_op), width=stroke_px)
                if ratio > 0:
                    fg_sweep = sweep * ratio
                    s0, s1 = start - 90.0, start + fg_sweep - 90.0
                    if fg_sweep < 0:
                        s0, s1 = s1, s0
                    odraw.arc(bbox, s0, s1, fill=_rgba(paint_hex, eff_op), width=max(1, stroke_px // 3 if is_outline else stroke_px))
            elif pstyle == "bar":
                bw = float(node.get("w", 0.2)) * w
                bh = float(node.get("h", 0.03)) * h
                left, top = nx * w - bw / 2, ny * h - bh / 2
                cr = float(node.get("cornerRadius", 0.004)) * w
                if track_hex and not is_outline:
                    odraw.rounded_rectangle((left, top, left + bw, top + bh), radius=cr, fill=_rgba(track_hex, eff_op))
                if ratio > 0:
                    odraw.rounded_rectangle((left, top, left + bw * ratio, top + bh), radius=cr, fill=_rgba(paint_hex, eff_op))
                if node.get("frameStroke"):
                    odraw.rounded_rectangle((left, top, left + bw, top + bh), radius=cr, outline=_rgba(paint_hex, eff_op), width=2)
            elif pstyle == "segments":
                bw = float(node.get("w", 0.07)) * w
                bh = float(node.get("h", 0.04)) * h
                segs = max(2, int(node.get("segments", 4)))
                gap = float(node.get("gap", 0.005)) * w
                cap_w = max(2, round(bh * 0.22)) if node.get("batteryCap") else 0
                body_w = bw - cap_w
                left, top = nx * w - bw / 2, ny * h - bh / 2
                pad = 3 if node.get("frameStroke") else 0
                if node.get("frameStroke"):
                    odraw.rectangle((left, top, left + body_w, top + bh), outline=_rgba(paint_hex, eff_op), width=2)
                    if cap_w:
                        odraw.rectangle(
                            (left + body_w, top + bh * 0.26, left + bw, top + bh * 0.74),
                            fill=_rgba(paint_hex, eff_op),
                        )
                inner_w = max(2.0, body_w - pad * 2)
                inner_h = max(2.0, bh - pad * 2)
                seg_w = max(1.0, (inner_w - gap * (segs - 1)) / segs)
                lit = round(ratio * segs)
                for idx in range(segs):
                    sx = left + pad + idx * (seg_w + gap)
                    col = _rgba(paint_hex, eff_op) if idx < lit else (_rgba(track_hex, eff_op * 0.65) if track_hex else None)
                    if col:
                        odraw.rectangle((sx, top + pad, sx + seg_w, top + pad + inner_h), fill=col)
            canvas.alpha_composite(overlay)
            return

        if ntype == "hand":
            if aod and node["unit"] == "second":
                return
            base_hex = resolve_color_ref(node.get("color"), palette, "#FFFFFF")
            vis, paint_hex, is_outline = node_aod_paint(node, base_hex)
            if not vis:
                return
            unit = node["unit"]
            deg = ((hh % 12) + mm / 60.0) * 30.0 if unit == "hour" else ((mm + ss / 60.0) * 6.0 if unit == "minute" else ss * 6.0)
            rad = math.radians(deg - 90.0)
            cx, cy = nx * w, ny * h
            length_px = float(node["length"]) * w
            half_w = max(1.0, float(node["width"]) * w / 2.0)
            nx_v, ny_v = -math.sin(rad) * half_w, math.cos(rad) * half_w
            ex, ey = cx + length_px * math.cos(rad), cy + length_px * math.sin(rad)
            poly = [(cx - nx_v, cy - ny_v), (ex - nx_v * 0.65, ey - ny_v * 0.65), (ex + nx_v * 0.65, ey + ny_v * 0.65), (cx + nx_v, cy + ny_v)]
            overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            odraw = ImageDraw.Draw(overlay)
            if is_outline:
                odraw.polygon(poly, fill=(0, 0, 0, 255), outline=_rgba(paint_hex, eff_op), width=2)
            else:
                odraw.polygon(poly, fill=_rgba(paint_hex, eff_op))
            piv = float(node.get("pivotRadius", 0.0)) * w
            if piv > 0:
                odraw.ellipse((cx - piv, cy - piv, cx + piv, cy + piv), fill=_rgba(paint_hex, eff_op))
            canvas.alpha_composite(overlay)
            return

        if ntype == "image":
            vis, paint_hex, _ = node_aod_paint(node, resolve_color_ref(node.get("tint"), palette, "") or "#FFFFFF")
            if not vis:
                return
            raw_bytes = assets_bytes.get(node["id"])
            if not raw_bytes:
                return
            with Image.open(io.BytesIO(raw_bytes)) as src:
                img = ImageOps.exif_transpose(src).convert("RGBA")
                if node.get("crop"):
                    cx, cy, cw, ch = node["crop"]
                    iw, ih = img.size
                    img = img.crop((int(cx * iw), int(cy * ih), int((cx + cw) * iw), int((cy + ch) * ih)))
            tw, th = max(1, round(float(node["w"]) * w)), max(1, round(float(node["h"]) * h))
            fit = node.get("fit", "contain")
            if fit == "cover":
                img = ImageOps.fit(img, (tw, th))
            elif fit == "fill":
                img = img.resize((tw, th), Image.Resampling.LANCZOS)
            else:
                img = ImageOps.contain(img, (tw, th))
            tint_hex = resolve_color_ref(node.get("tint"), palette, "") if node.get("tint") else (paint_hex if aod else None)
            img = _tint_rgba_image(img, tint_hex, eff_op)
            if node.get("rotation"):
                img = img.rotate(-float(node["rotation"]), expand=True, resample=Image.Resampling.BICUBIC)
            canvas.alpha_composite(img, dest=(round(nx * w - img.width / 2), round(ny * h - img.height / 2)))
            return

        if ntype == "sprite":
            if aod and not (node.get("aod") and node["aod"].get("visible") is True):
                return
            fps = max(1, int(node.get("fps", 4)))
            tw, th = max(1, round(float(node["w"]) * w)), max(1, round(float(node["h"]) * h))
            frame_img = None
            if node.get("asset") and node["id"] in assets_bytes:
                cols = max(1, int(node.get("columns", 1)))
                rows = max(1, int(node.get("rows", 1)))
                total = max(1, int(node.get("frameCount", cols * rows)))
                fidx = int(ss * fps) % total
                col, row = fidx % cols, fidx // cols
                with Image.open(io.BytesIO(assets_bytes[node["id"]])) as sheet:
                    sheet = ImageOps.exif_transpose(sheet).convert("RGBA")
                    fw = sheet.width / cols
                    fh = sheet.height / rows
                    frame_img = sheet.crop((round(col * fw), round(row * fh), round((col + 1) * fw), round((row + 1) * fh)))
            elif node.get("frames"):
                fidx = int(ss * fps) % len(node["frames"])
                key = f"{node['id']}#{fidx}"
                if key in assets_bytes:
                    with Image.open(io.BytesIO(assets_bytes[key])) as fsrc:
                        frame_img = ImageOps.exif_transpose(fsrc).convert("RGBA")
            if frame_img is None:
                return
            frame_img = (
                ImageOps.fit(frame_img, (tw, th))
                if node.get("fit") == "cover"
                else ImageOps.contain(frame_img, (tw, th))
            )
            tint_hex = resolve_color_ref(node.get("tint"), palette, "") if node.get("tint") else None
            frame_img = _tint_rgba_image(frame_img, tint_hex, eff_op)
            if node.get("rotation"):
                frame_img = frame_img.rotate(-float(node["rotation"]), expand=True, resample=Image.Resampling.BICUBIC)
            canvas.alpha_composite(frame_img, dest=(round(nx * w - frame_img.width / 2), round(ny * h - frame_img.height / 2)))
            return

        if ntype == "complication":
            base_hex = resolve_color_ref(node.get("color"), palette, "#FFFFFF")
            vis, paint_hex, is_outline = node_aod_paint(node, base_hex)
            if not vis:
                return
            cw = float(node["w"]) * w
            ch = float(node["h"]) * h
            left, top = nx * w - cw / 2, ny * h - ch / 2
            overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            odraw = ImageDraw.Draw(overlay)
            bg_hex = resolve_color_ref(node.get("backgroundColor"), palette, "#111827") if node.get("backgroundColor") else "#111827"
            rad = max(4, round(min(cw, ch) * 0.22))
            if is_outline or aod:
                odraw.rounded_rectangle((left, top, left + cw, top + ch), radius=rad, fill=(0, 0, 0, 255), outline=_rgba(paint_hex, eff_op), width=2)
            else:
                odraw.rounded_rectangle((left, top, left + cw, top + ch), radius=rad, fill=_rgba(bg_hex, eff_op * 0.85), outline=_rgba(paint_hex, eff_op), width=2)
            lbl = node.get("label") or node.get("defaultProvider") or "SLOT"
            font = _resolve_node_font(cff, node.get("font"), max(10, round(ch * 0.34)), 600, assets_bytes)
            odraw.text((nx * w, ny * h), lbl, font=font, fill=_rgba(paint_hex, eff_op), anchor="mm")
            canvas.alpha_composite(overlay)

    for top_node in cff.get("nodes", []):
        draw_node(top_node, 0.0, 0.0, 1.0)

    if not any(n["type"] in ("time", "hand") for n in iter_v3_nodes(cff.get("nodes", []))):
        blocks.append("Missing time or hand node")

    if mip_colors in (16, 64):
        from apps.compiler.garmin import quantize_for_mip

        q_bytes = quantize_for_mip(canvas, colors=mip_colors, dither=True)
        with Image.open(io.BytesIO(q_bytes)) as qimg:
            canvas = qimg.convert("RGBA")

    if mask_round:
        mask = Image.new("L", (w, h), 0)
        radius_px = (w / 2.0) if shape == "round" else w * geom["radius"]
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius_px, fill=255)
        canvas = Image.composite(canvas, Image.new("RGBA", (w, h), (0, 0, 0, 0)), mask)

    return canvas, sorted(set(blocks)), sorted(set(warnings))


def render_v3_revision(revision, clock="16:56:37", date="2026-01-07", inspect=False, aod=False):
    from .design import validate_design
    from .render import read_asset

    assets = validate_design(revision.variant, revision.cff)
    assets_bytes = {key: read_asset(asset) for key, asset in assets.items()}
    return render_v3(
        revision.cff,
        assets_bytes,
        sim={"clock": clock, "date": date},
        aod=aod,
    )


def render_preview_matrix(
    cff: dict,
    assets_bytes: dict[str, bytes] | None = None,
    palette_name: str | None = None,
) -> dict:
    """Render 4 diagnostic views (active, aod, stress, garmin_mip64) + AOD ratio for agent self-critique."""
    from .render import aod_on_pixel_ratio, png

    active_img, blocks, warnings = render_v3(
        cff, assets_bytes, palette_name=palette_name, aod=False
    )
    aod_img, _, _ = render_v3(
        cff, assets_bytes, palette_name=palette_name, aod=True
    )
    stress_img, _, _ = render_v3(
        cff,
        assets_bytes,
        sim={
            "clock": "23:59:59",
            "date": "2026-12-28",
            "battery_pct": 100.0,
            "weather_temp": -12.0,
            "weather_condition": "cloudy",
            "notification_count": 5.0,
            "alarm_count": 2.0,
            "bluetooth_connected": 1.0,
        },
        palette_name=palette_name,
        aod=False,
    )
    mip_img, _, _ = render_v3(
        cff, assets_bytes, palette_name=palette_name, aod=False, mip_colors=64
    )
    w, h = aod_img.size
    aod_ratio = round(aod_on_pixel_ratio(aod_img, w, h), 4)
    return {
        "active_png": png(active_img),
        "aod_png": png(aod_img),
        "stress_png": png(stress_img),
        "mip64_png": png(mip_img),
        "aod_on_pixel_ratio": aod_ratio,
        "blocks": blocks,
        "warnings": warnings,
    }
