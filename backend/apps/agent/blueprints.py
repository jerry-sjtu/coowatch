"""General-purpose visual asset helpers, reference-image palette extraction, and diverse CFF v3 starters."""

import base64
import io
import math
import uuid

from PIL import Image, ImageDraw

from apps.assets import storage
from apps.assets.models import Asset
from apps.assets.services import verify_svg
from apps.studio.cff_v3 import GEOMETRY
from apps.studio.design import sha
from apps.studio.models import License

# Reusable monochrome vector icon primitives (24x24 viewBox, currentColor for palette tinting)
COMMON_SVG_ICONS: dict[str, str] = {
    "moon": (
        '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M15.5 3.5C10.5 4.2 7 8.4 7.5 13.4C8 18.4 12.2 21.8 17.2 21.2C18.6 21 19.9 20.5 21 19.7'
        'C16.8 20.1 13.1 17.2 12.6 13C12.1 8.8 14.9 4.9 18.9 3.8C17.8 3.5 16.6 3.4 15.5 3.5Z" '
        'fill="none" stroke="currentColor" stroke-width="2.2"/>'
        "</svg>"
    ),
    "sun": (
        '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg">'
        '<circle cx="12" cy="12" r="4.5" fill="currentColor"/>'
        '<line x1="12" y1="2" x2="12" y2="5" stroke="currentColor" stroke-width="2.2"/>'
        '<line x1="12" y1="19" x2="12" y2="22" stroke="currentColor" stroke-width="2.2"/>'
        '<line x1="2" y1="12" x2="5" y2="12" stroke="currentColor" stroke-width="2.2"/>'
        '<line x1="19" y1="12" x2="22" y2="12" stroke="currentColor" stroke-width="2.2"/>'
        "</svg>"
    ),
    "cloud": (
        '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M6.5 19H18C20.2 19 22 17.2 22 15C22 12.9 20.4 11.2 18.4 11'
        'C17.8 7.6 14.9 5 11.4 5C7.5 5 4.4 8.1 4.4 12C2.9 12.5 2 13.9 2 15.5C2 17.4 4 19 6.5 19Z" '
        'fill="none" stroke="currentColor" stroke-width="2.2"/>'
        "</svg>"
    ),
    "sunrise": (
        '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="2" y="2" width="20" height="20" rx="2" fill="none" stroke="currentColor" stroke-width="2"/>'
        '<line x1="4" y1="14" x2="20" y2="14" stroke="currentColor" stroke-width="1.8"/>'
        '<path d="M7.5 14C7.5 11.5 9.5 9.5 12 9.5C14.5 9.5 16.5 11.5 16.5 14Z" fill="currentColor"/>'
        '<polyline points="9,19.5 12,16.5 15,19.5" fill="none" stroke="currentColor" stroke-width="1.8"/>'
        "</svg>"
    ),
    "mail": (
        '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="2.5" y="4.5" width="19" height="15" rx="1.5" fill="none" stroke="currentColor" stroke-width="2.2"/>'
        '<polyline points="3.5,6 12,13 20.5,6" fill="none" stroke="currentColor" stroke-width="2.2"/>'
        "</svg>"
    ),
    "alarm": (
        '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg">'
        '<circle cx="12" cy="13" r="7" fill="none" stroke="currentColor" stroke-width="2"/>'
        '<polyline points="12,9 12,13 15,14.5" fill="none" stroke="currentColor" stroke-width="2"/>'
        '<line x1="5" y1="5.5" x2="8" y2="3.5" stroke="currentColor" stroke-width="2"/>'
        '<line x1="19" y1="5.5" x2="16" y2="3.5" stroke="currentColor" stroke-width="2"/>'
        "</svg>"
    ),
    "bluetooth": (
        '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg">'
        '<rect x="2" y="2" width="20" height="20" rx="2" fill="currentColor"/>'
        '<polyline points="8.5,8.5 15.5,15.5 12,19 12,5 15.5,8.5 8.5,15.5" fill="none" stroke="#021208" stroke-width="2.2"/>'
        "</svg>"
    ),
    "gear": (
        '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg">'
        '<circle cx="12" cy="12" r="5.5" fill="currentColor"/>'
        '<rect x="10.2" y="2" width="3.6" height="4.2" fill="currentColor"/>'
        '<rect x="10.2" y="17.8" width="3.6" height="4.2" fill="currentColor"/>'
        '<rect x="2" y="10.2" width="4.2" height="3.6" fill="currentColor"/>'
        '<rect x="17.8" y="10.2" width="4.2" height="3.6" fill="currentColor"/>'
        '<circle cx="12" cy="12" r="2.7" fill="#021208"/>'
        "</svg>"
    ),
    "heart": (
        '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg">'
        '<path d="M12 20.5L4.5 13C2.2 10.7 2.2 7 4.5 4.8C6.6 2.8 9.8 3.2 12 5.6C14.2 3.2 17.4 2.8 19.5 4.8'
        'C21.8 7 21.8 10.7 19.5 13L12 20.5Z" fill="currentColor"/>'
        "</svg>"
    ),
}


def ensure_project_svg_asset(project, user, svg_text: str, proof: str = "AI-authored vector SVG") -> Asset:
    clean_bytes = verify_svg(svg_text.encode("utf-8"))
    digest = sha(clean_bytes)
    existing = Asset.objects.filter(project=project, kind="svg", state="ready", digest=digest).first()
    if existing:
        return existing
    key = f"private/agent/{project.public_id.hex}/{uuid.uuid4().hex}.svg"
    storage.put(key, clean_bytes)
    asset = Asset.objects.create(
        project=project,
        author=user,
        kind="svg",
        state="ready",
        size=len(clean_bytes),
        object_key=key,
        digest=digest,
    )
    License.objects.get_or_create(
        asset=asset,
        defaults={
            "author": user,
            "region": "*",
            "proof": proof[:300],
            "commercial": True,
            "remix": True,
        },
    )
    return asset


def ensure_project_png_asset(project, user, png_bytes: bytes, proof: str = "AI-generated artwork") -> Asset:
    digest = sha(png_bytes)
    existing = Asset.objects.filter(project=project, kind="artwork", state="ready", digest=digest).first()
    if existing:
        return existing
    key = f"private/agent/{project.public_id.hex}/{uuid.uuid4().hex}.png"
    storage.put(key, png_bytes)
    asset = Asset.objects.create(
        project=project,
        author=user,
        kind="artwork",
        state="ready",
        size=len(png_bytes),
        object_key=key,
        digest=digest,
    )
    License.objects.get_or_create(
        asset=asset,
        defaults={
            "author": user,
            "region": "*",
            "proof": proof[:300],
            "commercial": True,
            "remix": True,
        },
    )
    return asset


def decode_data_url_image(data_url: str) -> bytes | None:
    if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
        return None
    parts = data_url.split(",", 1)
    if len(parts) != 2:
        return None
    try:
        raw = base64.b64decode(parts[1], validate=True)
        with Image.open(io.BytesIO(raw)) as img:
            out = io.BytesIO()
            img.convert("RGBA").save(out, "PNG")
            return out.getvalue()
    except Exception:  # noqa: BLE001
        return None


def extract_palette_from_image(image_bytes: bytes) -> dict:
    """Analyze a user-supplied reference image to extract bg/surface/accent/accentDim/text palette tokens."""
    with Image.open(io.BytesIO(image_bytes)) as src:
        thumb = src.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR)
        quant = thumb.quantize(colors=8, method=Image.Quantize.MEDIANCUT)
        pal = quant.getpalette() or []
        counts = sorted(quant.getcolors() or [], reverse=True)

    colors = []
    for _, idx in counts:
        if idx * 3 + 2 < len(pal):
            r, g, b = pal[idx * 3], pal[idx * 3 + 1], pal[idx * 3 + 2]
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            sat = (max(r, g, b) - min(r, g, b)) / max(1, max(r, g, b))
            colors.append((r, g, b, lum, sat))

    if not colors:
        return {
            "bg": "#06090F",
            "surface": "#121A26",
            "accent": "#38BDF8",
            "accentDim": "#1E3A5F",
            "text": "#F8FAFC",
            "isDark": True,
        }

    darkest = min(colors, key=lambda c: c[3])
    most_vivid = max(colors, key=lambda c: c[4] * 1.4 + (c[3] / 255.0) * 0.6)
    brightest = max(colors, key=lambda c: c[3])

    def to_hex(rgb):
        return f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"

    bg_rgb = darkest[:3]
    acc_rgb = most_vivid[:3] if most_vivid[4] > 0.18 else brightest[:3]
    # Ensure accent has enough luminance against dark watch screen
    if 0.299 * acc_rgb[0] + 0.587 * acc_rgb[1] + 0.114 * acc_rgb[2] < 95:
        acc_rgb = tuple(min(255, int(c * 1.6 + 60)) for c in acc_rgb)
    dim_rgb = tuple(max(12, int(c * 0.36)) for c in acc_rgb)
    surf_rgb = tuple(min(255, int(c * 0.22 + bg_rgb[i] * 0.78)) for i, c in enumerate(acc_rgb))
    text_rgb = brightest[:3] if brightest[3] > 170 else (242, 246, 250)

    return {
        "bg": to_hex(bg_rgb),
        "surface": to_hex(surf_rgb),
        "accent": to_hex(acc_rgb),
        "accentDim": to_hex(dim_rgb),
        "text": to_hex(text_rgb),
        "isDark": darkest[3] < 120,
    }


def generate_procedural_artwork(prompt: str, variant_idx: int = 0, accent_hex: str = "#38BDF8") -> bytes:
    """Generate a clean procedural transparent PNG artwork/motif when no external image API is configured."""
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx = cy = size // 2
    r = int(accent_hex[1:3], 16) if len(accent_hex) >= 7 else 56
    g = int(accent_hex[3:5], 16) if len(accent_hex) >= 7 else 189
    b = int(accent_hex[5:7], 16) if len(accent_hex) >= 7 else 248
    fg = (r, g, b, 235)
    soft = (r, g, b, 90)
    lower = (prompt or "").lower()

    if any(k in lower for k in ("机械", "陀飞轮", "chronograph", "gear", "skeleton", "analog", "指针")):
        # Precision gear / tourbillon escapement emblem
        teeth = 12 + variant_idx * 4
        outer_r, inner_r = 92, 74
        pts = []
        for i in range(teeth * 2):
            ang = (i / (teeth * 2)) * math.tau
            rad = outer_r if i % 2 == 0 else inner_r
            pts.append((cx + math.cos(ang) * rad, cy + math.sin(ang) * rad))
        d.polygon(pts, outline=fg, fill=soft, width=3)
        d.ellipse((cx - 48, cy - 48, cx + 48, cy + 48), outline=fg, width=4)
        for i in range(4 + variant_idx):
            ang = (i / (4 + variant_idx)) * math.tau
            d.line((cx, cy, cx + math.cos(ang) * 48, cy + math.sin(ang) * 48), fill=fg, width=4)
        d.ellipse((cx - 14, cy - 14, cx + 14, cy + 14), fill=fg)
    elif any(k in lower for k in ("水墨", "山水", "东方", "zen", "ink", "minimal", "极简")):
        # Organic brush-stroke ring / mountain silhouette
        for k in range(3):
            rr = 78 + k * 7
            d.arc((cx - rr, cy - rr, cx + rr, cy + rr), 20 + variant_idx * 30, 310 + variant_idx * 15, fill=fg if k == 0 else soft, width=5 - k)
        d.polygon([(36, 180), (96, 118 - variant_idx * 8), (144, 152), (186, 108 + variant_idx * 6), (220, 180)], fill=soft, outline=fg)
    else:
        # Geometric orbital / radar / cyber motif
        for rr in (96, 68, 40):
            d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=soft if rr != 68 else fg, width=2 if rr != 68 else 3)
        ang = (variant_idx * 55 + 35) * math.pi / 180
        d.pieslice((cx - 94, cy - 94, cx + 94, cy + 94), math.degrees(ang) - 25, math.degrees(ang), fill=soft)
        d.line((cx, cy, cx + math.cos(ang) * 94, cy + math.sin(ang) * 94), fill=fg, width=3)
        d.ellipse((cx - 8, cy - 8, cx + 8, cy + 8), fill=fg)

    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def synthesize_cff_v3_from_prompt(
    project,
    user,
    platform: str,
    prompt: str,
    *,
    archetype: str | None = None,
    extracted_palette: dict | None = None,
    artwork_asset_id: str | None = None,
) -> dict:
    """Synthesize a clean, genre-matched CFF v3 watch face from free-form text and/or reference image palette."""
    lower = (prompt or "").lower()
    geom = GEOMETRY[platform]

    if not archetype:
        if any(k in lower for k in ("pip", "辐射", "fallout", "crt", "扫描线", "像素小人")):
            archetype = "retro_hud"
        elif any(k in lower for k in ("指针", "机械", "模拟", "chronograph", "analog", "陀飞轮", "包豪斯", "bauhaus", "表针")):
            archetype = "analog_chrono"
        elif any(k in lower for k in ("运动", "战术", "仪表", "sport", "tactical", "健身", "跑步", "garmin", "心率")):
            archetype = "tactical_telemetry"
        elif any(k in lower for k in ("极简", "水墨", "禅", "minimal", "zen", "艺术", "优雅")):
            archetype = "minimal_editorial"
        else:
            archetype = "cyber_hud"

    if archetype == "retro_hud":
        from .presets import build_pipboy_cff_v3

        cff = build_pipboy_cff_v3(project, user, platform=platform)
        if extracted_palette:
            cff["palettes"]["presets"]["reference_match"] = {
                "bg": extracted_palette["bg"],
                "scanline": extracted_palette["surface"],
                "accent": extracted_palette["accent"],
                "accentDim": extracted_palette["accentDim"],
            }
            cff["palettes"]["default"] = "reference_match"
        return cff

    pal_primary = extracted_palette or (
        {"bg": "#0B0E14", "surface": "#181E2A", "accent": "#E5B869", "accentDim": "#6E5528", "text": "#F8FAFC"}
        if archetype == "analog_chrono"
        else {"bg": "#070B12", "surface": "#111A29", "accent": "#FF5A36", "accentDim": "#6E2617", "text": "#F8FAFC"}
        if archetype == "tactical_telemetry"
        else {"bg": "#0C0F14", "surface": "#1A202C", "accent": "#C9B38C", "accentDim": "#5A4E3B", "text": "#F8FAFC"}
        if archetype == "minimal_editorial"
        else {"bg": "#050A14", "surface": "#0E1D34", "accent": "#38BDF8", "accentDim": "#164E63", "text": "#E0F2FE"}
    )

    palettes = {
        "default": "primary",
        "presets": {
            "primary": {k: v for k, v in pal_primary.items() if isinstance(v, str) and v.startswith("#")},
            "stealth": {"bg": "#040608", "surface": "#12161C", "accent": "#22D3EE", "accentDim": "#164E63", "text": "#F1F5F9"},
            "amber": {"bg": "#120B03", "surface": "#261808", "accent": "#F59E0B", "accentDim": "#78350F", "text": "#FEF3C7"},
        },
    }

    if archetype == "analog_chrono":
        ticks = []
        for i in range(12):
            ang = math.radians(i * 30 - 90)
            r0 = 0.41 if i % 3 == 0 else 0.435
            r1 = 0.47
            ticks.append(
                {
                    "id": f"tick_{i}",
                    "type": "vector",
                    "shape": "line",
                    "x1": round(0.5 + math.cos(ang) * r0, 4),
                    "y1": round(0.5 + math.sin(ang) * r0, 4),
                    "x2": round(0.5 + math.cos(ang) * r1, 4),
                    "y2": round(0.5 + math.sin(ang) * r1, 4),
                    "stroke": "$accent" if i % 3 == 0 else "$accentDim",
                    "strokeWidth": 0.011 if i % 3 == 0 else 0.005,
                    "aod": {"visible": i % 3 == 0, "style": "dim"},
                }
            )
        nodes = [
            {"id": "bezel_ring", "type": "vector", "shape": "circle", "x": 0.5, "y": 0.5, "r": 0.475, "stroke": "$accentDim", "strokeWidth": 0.006},
            {"id": "dial_ticks", "name": "Hour Indices", "type": "group", "x": 0.0, "y": 0.0, "children": ticks},
            *(
                [{"id": "center_emblem", "name": "Dial Artwork", "type": "image", "asset": artwork_asset_id, "x": 0.5, "y": 0.5, "w": 0.56, "h": 0.56, "opacity": 0.35, "aod": {"visible": False}}]
                if artwork_asset_id
                else []
            ),
            {"id": "brand_mark", "name": "Dial Label", "type": "text", "text": "CHRONOGRAPH", "x": 0.5, "y": 0.27, "font": "mono", "size": 0.038, "color": "$accent", "align": "center", "aod": {"visible": False}},
            {"id": "sub_batt_arc", "name": "Power Reserve Arc", "type": "progress", "style": "arc", "binding": "battery_pct", "x": 0.30, "y": 0.5, "radius": 0.11, "stroke": 0.014, "startAngle": -135, "sweepAngle": 270, "color": "$accent", "trackColor": "$surface", "aod": {"visible": False}},
            {"id": "sub_batt_txt", "type": "metric", "binding": "battery_pct", "template": "{value}%", "x": 0.30, "y": 0.5, "font": "mono", "size": 0.042, "color": "$text", "align": "center", "aod": {"visible": False}},
            {"id": "sub_steps_arc", "name": "Steps Subdial", "type": "progress", "style": "arc", "binding": "steps", "goal": 10000, "x": 0.70, "y": 0.5, "radius": 0.11, "stroke": 0.014, "startAngle": -135, "sweepAngle": 270, "color": "$accent", "trackColor": "$surface", "aod": {"visible": False}},
            {"id": "sub_steps_txt", "type": "metric", "binding": "steps", "template": "{value}", "x": 0.70, "y": 0.5, "font": "mono", "size": 0.038, "color": "$text", "align": "center", "aod": {"visible": False}},
            {"id": "date_box", "type": "vector", "shape": "roundRect", "x": 0.5, "y": 0.73, "w": 0.22, "h": 0.075, "rx": 0.015, "fill": "$surface", "stroke": "$accentDim", "strokeWidth": 0.005, "aod": {"visible": False}},
            {"id": "date_val", "name": "Date Window", "type": "date", "format": "EEE dd", "uppercase": True, "x": 0.5, "y": 0.73, "font": "mono", "size": 0.046, "color": "$text", "align": "center", "aod": {"visible": True, "style": "dim"}},
            {"id": "hour_hand", "name": "Hour Hand", "type": "hand", "unit": "hour", "x": 0.5, "y": 0.5, "length": 0.24, "width": 0.024, "pivotRadius": 0.024, "color": "$text", "aod": {"visible": True, "style": "outline"}},
            {"id": "minute_hand", "name": "Minute Hand", "type": "hand", "unit": "minute", "x": 0.5, "y": 0.5, "length": 0.36, "width": 0.016, "pivotRadius": 0.018, "color": "$accent", "aod": {"visible": True, "style": "outline"}},
            {"id": "second_hand", "name": "Second Hand", "type": "hand", "unit": "second", "x": 0.5, "y": 0.5, "length": 0.40, "width": 0.006, "pivotRadius": 0.010, "color": "$accent", "aod": {"visible": False}},
        ]
        title = "Precision Analog Chronograph"
    elif archetype == "tactical_telemetry":
        heart_uid = str(ensure_project_svg_asset(project, user, COMMON_SVG_ICONS["heart"], "AI-authored heart icon").public_id)
        nodes = [
            {"id": "outer_steps", "name": "Steps Arc", "type": "progress", "style": "arc", "binding": "steps", "goal": 10000, "x": 0.5, "y": 0.5, "radius": 0.455, "stroke": 0.022, "startAngle": -145, "sweepAngle": 120, "color": "$accent", "trackColor": "$surface", "aod": {"visible": False}},
            {"id": "outer_batt", "name": "Battery Arc", "type": "progress", "style": "arc", "binding": "battery_pct", "goal": 100, "x": 0.5, "y": 0.5, "radius": 0.455, "stroke": 0.022, "startAngle": 25, "sweepAngle": 120, "color": "$text", "trackColor": "$surface", "aod": {"visible": False}},
            {"id": "top_date", "name": "Date Header", "type": "date", "format": "EEE, MMM d", "uppercase": True, "x": 0.5, "y": 0.22, "font": "mono", "size": 0.052, "color": "$accent", "align": "center", "aod": {"visible": True, "style": "dim"}},
            {"id": "clock_main", "name": "Digital Time", "type": "time", "format": "HH:mm", "x": 0.455, "y": 0.43, "font": "display", "size": 0.185, "color": "$text", "align": "center", "aod": {"visible": True, "style": "outline"}},
            {"id": "clock_sec", "name": "Seconds", "type": "time", "format": ":ss", "x": 0.775, "y": 0.468, "font": "mono", "size": 0.056, "color": "$accent", "align": "left", "aod": {"visible": False}},
            {"id": "divider", "type": "vector", "shape": "line", "x1": 0.18, "y1": 0.59, "x2": 0.82, "y2": 0.59, "stroke": "$accentDim", "strokeWidth": 0.006, "aod": {"visible": False}},
            {"id": "hr_icon", "type": "vector", "svgAsset": heart_uid, "x": 0.28, "y": 0.69, "w": 0.052, "h": 0.052, "fill": "$accent", "aod": {"visible": False}},
            {"id": "hr_val", "name": "Heart Rate", "type": "metric", "binding": "heart_rate", "template": "{value}", "x": 0.33, "y": 0.69, "font": "mono", "size": 0.058, "color": "$text", "align": "left", "aod": {"visible": False}},
            {"id": "steps_val", "name": "Steps Metric", "type": "metric", "binding": "steps", "template": "{value} STP", "x": 0.74, "y": 0.69, "font": "mono", "size": 0.052, "color": "$text", "align": "right", "aod": {"visible": False}},
            {"id": "batt_bar", "name": "Battery Segments", "type": "progress", "style": "segments", "segments": 5, "frameStroke": True, "batteryCap": True, "binding": "battery_pct", "x": 0.5, "y": 0.81, "w": 0.16, "h": 0.044, "color": "$accent", "trackColor": "$surface", "aod": {"visible": False}},
        ]
        title = "Tactical Telemetry Sport HUD"
    elif archetype == "minimal_editorial":
        nodes = [
            {"id": "outer_hairline", "type": "vector", "shape": "circle", "x": 0.5, "y": 0.5, "r": 0.46, "stroke": "$accentDim", "strokeWidth": 0.004, "aod": {"visible": False}},
            *(
                [{"id": "editorial_art", "name": "Artwork Accent", "type": "image", "asset": artwork_asset_id, "x": 0.5, "y": 0.5, "w": 0.72, "h": 0.72, "opacity": 0.42, "aod": {"visible": False}}]
                if artwork_asset_id
                else []
            ),
            {"id": "hour_big", "name": "Hours", "type": "time", "format": "HH", "x": 0.5, "y": 0.32, "font": "display", "size": 0.24, "color": "$text", "align": "center", "aod": {"visible": True, "style": "outline"}},
            {"id": "mid_rule", "type": "vector", "shape": "line", "x1": 0.36, "y1": 0.465, "x2": 0.64, "y2": 0.465, "stroke": "$accentDim", "strokeWidth": 0.005, "aod": {"visible": False}},
            {"id": "min_big", "name": "Minutes", "type": "time", "format": "mm", "x": 0.5, "y": 0.61, "font": "display", "size": 0.24, "color": "$accent", "align": "center", "aod": {"visible": True, "style": "dim"}},
            {"id": "date_sub", "name": "Date Line", "type": "date", "format": "EEE, MMM d", "uppercase": True, "x": 0.5, "y": 0.81, "font": "mono", "size": 0.046, "color": "$accent", "align": "center", "aod": {"visible": True, "style": "dim"}},
        ]
        title = "Minimal Editorial Stacked Dial"
    else:
        # Modern Cyber / Sci-Fi HUD
        nodes = [
            {"id": "ring_bg", "type": "vector", "shape": "circle", "x": 0.5, "y": 0.5, "r": 0.45, "stroke": "$accentDim", "strokeWidth": 0.005, "aod": {"visible": False}},
            *(
                [{"id": "motif_art", "name": "Visual Motif", "type": "image", "asset": artwork_asset_id, "x": 0.72, "y": 0.54, "w": 0.28, "h": 0.28, "opacity": 0.85, "aod": {"visible": False}}]
                if artwork_asset_id
                else []
            ),
            {"id": "wx_top", "name": "Weather", "type": "metric", "binding": "weather_temp", "template": "{value}°", "x": 0.5, "y": 0.18, "font": "mono", "size": 0.06, "color": "$accent", "align": "center", "aod": {"visible": False}},
            {"id": "clock_main", "name": "Primary Clock", "type": "time", "format": "HH:mm", "x": 0.55 if artwork_asset_id else 0.5, "y": 0.44, "font": "display", "size": 0.175, "color": "$text", "align": "right" if artwork_asset_id else "center", "glow": {"color": "$accent", "radius": 3}, "aod": {"visible": True, "style": "outline"}},
            {"id": "date_line", "name": "Date", "type": "date", "format": "EEE, MMM d", "uppercase": True, "x": 0.55 if artwork_asset_id else 0.5, "y": 0.60, "font": "mono", "size": 0.055, "color": "$accent", "align": "right" if artwork_asset_id else "center", "aod": {"visible": True, "style": "dim"}},
            {"id": "batt_arc", "name": "Battery Ring", "type": "progress", "style": "arc", "binding": "battery_pct", "x": 0.5, "y": 0.5, "radius": 0.44, "stroke": 0.018, "startAngle": -135, "sweepAngle": 270, "color": "$accent", "trackColor": "$surface", "aod": {"visible": False}},
            {"id": "batt_txt", "name": "Battery", "type": "metric", "binding": "battery_pct", "template": "BAT {value}%", "x": 0.5, "y": 0.77, "font": "mono", "size": 0.048, "color": "$text", "align": "center", "aod": {"visible": False}},
        ]
        title = "Custom AI-Designed Watch Face"

    return {
        "schemaVersion": 3,
        "profileVersion": 1,
        "name": title,
        "target": geom["target"],
        "canvas": {
            "width": geom["width"],
            "height": geom["height"],
            "shape": "rect" if platform == "apple" else "round",
        },
        "palettes": palettes,
        "fonts": {
            "display": {"source": "catalog", "family": "Monofonto Condensed", "weight": 700, "license": "OFL-1.1"},
            "mono": {"source": "catalog", "family": "Share Tech Mono", "weight": 600, "license": "OFL-1.1"},
        },
        "background": {
            "type": "pattern" if archetype == "cyber_hud" else "solid",
            "baseColor": "$bg",
            **({"pattern": "grid", "patternColor": "$surface", "lineSpacing": 18, "lineThickness": 1} if archetype == "cyber_hud" else {}),
        },
        "aod": {
            "enabled": platform != "apple",
            "maxOnPixelRatio": 0.10,
            "dimColor": "$accentDim",
            "pixelShift": True,
        },
        "nodes": nodes,
    }
