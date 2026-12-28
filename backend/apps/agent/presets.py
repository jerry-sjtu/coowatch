"""High-craft SVG icons, procedural animated sprite sheets, and CFF v3 design blueprints."""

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

# Clean monochrome SVG icons (24x24 viewBox) for HUD watch faces
SVG_ICONS: dict[str, str] = {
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
        '<line x1="4.9" y1="4.9" x2="7.1" y2="7.1" stroke="currentColor" stroke-width="2.2"/>'
        '<line x1="16.9" y1="16.9" x2="19.1" y2="19.1" stroke="currentColor" stroke-width="2.2"/>'
        '<line x1="19.1" y1="4.9" x2="16.9" y2="7.1" stroke="currentColor" stroke-width="2.2"/>'
        '<line x1="7.1" y1="16.9" x2="4.9" y2="19.1" stroke="currentColor" stroke-width="2.2"/>'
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
        '<line x1="12" y1="5" x2="12" y2="7.5" stroke="currentColor" stroke-width="1.8"/>'
        '<line x1="6.5" y1="7.5" x2="8.2" y2="9.2" stroke="currentColor" stroke-width="1.8"/>'
        '<line x1="17.5" y1="7.5" x2="15.8" y2="9.2" stroke="currentColor" stroke-width="1.8"/>'
        '<polyline points="9,19.5 12,16.5 15,19.5" fill="none" stroke="currentColor" stroke-width="1.8"/>'
        '<line x1="12" y1="16.5" x2="12" y2="21" stroke="currentColor" stroke-width="1.8"/>'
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
        '<rect x="2" y="2" width="20" height="20" rx="2" fill="none" stroke="currentColor" stroke-width="1.8"/>'
        '<circle cx="12" cy="13" r="6" fill="none" stroke="currentColor" stroke-width="2"/>'
        '<polyline points="12,9.5 12,13 14.8,14.5" fill="none" stroke="currentColor" stroke-width="2"/>'
        '<line x1="5.5" y1="6" x2="8.5" y2="4.5" stroke="currentColor" stroke-width="2"/>'
        '<line x1="18.5" y1="6" x2="15.5" y2="4.5" stroke="currentColor" stroke-width="2"/>'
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
        '<polygon points="5.2,3.4 8.2,6.4 6.4,8.2 3.4,5.2" fill="currentColor"/>'
        '<polygon points="17.6,15.8 20.6,18.8 18.8,20.6 15.8,17.6" fill="currentColor"/>'
        '<polygon points="18.8,3.4 20.6,5.2 17.6,8.2 15.8,6.4" fill="currentColor"/>'
        '<polygon points="6.4,15.8 8.2,17.6 5.2,20.6 3.4,18.8" fill="currentColor"/>'
        '<circle cx="12" cy="12" r="2.7" fill="#021208"/>'
        "</svg>"
    ),
}


def generate_mascot_spritesheet_png(style: str = "classic_walk", frames: int = 6) -> bytes:
    """Procedurally render a crisp retro monochrome 6-frame walking mascot sprite sheet (transparent PNG)."""
    fw, fh = 128, 224
    sheet = Image.new("RGBA", (fw * frames, fh), (0, 0, 0, 0))
    fg = (240, 255, 245, 255)
    dark = (18, 42, 24, 255)

    for idx in range(frames):
        frame = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
        d = ImageDraw.Draw(frame)
        phase = (idx / frames) * math.tau
        bob = round(math.sin(phase * 2) * 3.5)
        stride = math.sin(phase)
        arm_swing = -math.sin(phase)

        cx = fw // 2
        head_y = 48 + bob

        # Hair crest (retro swoop)
        hair_poly = [
            (cx - 26, head_y - 10),
            (cx - 32, head_y - 30),
            (cx - 10, head_y - 22),
            (cx - 4, head_y - 34),
            (cx + 12, head_y - 24),
            (cx + 28, head_y - 26),
            (cx + 30, head_y - 8),
        ]
        if style == "helmet_scout":
            d.ellipse((cx - 30, head_y - 30, cx + 30, head_y + 18), fill=fg, outline=dark, width=3)
            d.rounded_rectangle((cx - 22, head_y - 12, cx + 22, head_y + 6), radius=5, fill=dark)
        else:
            d.polygon(hair_poly, fill=fg, outline=dark, width=3)
            # Head
            d.ellipse((cx - 25, head_y - 20, cx + 25, head_y + 24), fill=fg, outline=dark, width=3)
            # Ear
            d.ellipse((cx + 21, head_y - 2, cx + 31, head_y + 12), fill=fg, outline=dark, width=3)
            # Eyes + eyebrows + cheerful smile
            d.ellipse((cx - 14, head_y - 4, cx - 8, head_y + 5), fill=dark)
            d.ellipse((cx + 2, head_y - 4, cx + 8, head_y + 5), fill=dark)
            d.arc((cx - 16, head_y + 2, cx + 10, head_y + 18), 15, 165, fill=dark, width=3)

        # Jumpsuit torso
        torso_top = head_y + 26
        torso_bot = torso_top + 56
        d.rounded_rectangle(
            (cx - 24, torso_top, cx + 24, torso_bot), radius=8, fill=fg, outline=dark, width=3
        )
        # Collar & center seam
        d.line((cx, torso_top + 4, cx, torso_bot - 2), fill=dark, width=3)
        d.polygon([(cx - 12, torso_top), (cx, torso_top + 14), (cx + 12, torso_top)], fill=dark)
        # Chest emblem (radiation / retro badge)
        d.ellipse((cx + 5, torso_top + 18, cx + 17, torso_top + 30), outline=dark, width=2)
        d.ellipse((cx + 9, torso_top + 22, cx + 13, torso_top + 26), fill=dark)
        # Belt
        d.rectangle((cx - 24, torso_bot - 8, cx + 24, torso_bot), fill=dark)

        # Back arm & front arm
        l_arm_dx = round(arm_swing * 12)
        r_arm_dx = round(-arm_swing * 12)
        if style == "thumbs_up":
            # Right arm raised in thumbs-up pose
            d.line((cx + 22, torso_top + 12, cx + 44, torso_top + 2), fill=fg, width=14)
            d.line((cx + 22, torso_top + 12, cx + 44, torso_top + 2), fill=dark, width=3)
            d.ellipse((cx + 38, torso_top - 10, cx + 52, torso_top + 6), fill=fg, outline=dark, width=3)
            d.line((cx - 22, torso_top + 12, cx - 36, torso_top + 34, cx - 26, torso_top + 48), fill=fg, width=14)
            d.ellipse((cx - 34, torso_top + 42, cx - 18, torso_top + 56), fill=fg, outline=dark, width=3)
        else:
            # Left arm
            d.polygon(
                [
                    (cx - 22, torso_top + 6),
                    (cx - 38 + l_arm_dx, torso_top + 26),
                    (cx - 30 + l_arm_dx, torso_top + 50),
                    (cx - 18 + l_arm_dx, torso_top + 46),
                    (cx - 24 + l_arm_dx, torso_top + 28),
                    (cx - 14, torso_top + 16),
                ],
                fill=fg,
                outline=dark,
                width=3,
            )
            # Right arm
            d.polygon(
                [
                    (cx + 22, torso_top + 6),
                    (cx + 38 + r_arm_dx, torso_top + 26),
                    (cx + 30 + r_arm_dx, torso_top + 50),
                    (cx + 18 + r_arm_dx, torso_top + 46),
                    (cx + 24 + r_arm_dx, torso_top + 28),
                    (cx + 14, torso_top + 16),
                ],
                fill=fg,
                outline=dark,
                width=3,
            )

        # Walking legs + boots
        hip_y = torso_bot
        l_foot_x = cx - 12 + round(stride * 20)
        l_foot_y = hip_y + 54 - max(0, round(math.cos(phase) * 8))
        r_foot_x = cx + 12 - round(stride * 20)
        r_foot_y = hip_y + 54 - max(0, round(-math.cos(phase) * 8))

        for hip_x, fx, fy in ((cx - 11, l_foot_x, l_foot_y), (cx + 11, r_foot_x, r_foot_y)):
            d.polygon(
                [
                    (hip_x - 10, hip_y),
                    (hip_x + 10, hip_y),
                    (fx + 10, fy),
                    (fx - 10, fy),
                ],
                fill=fg,
                outline=dark,
                width=3,
            )
            # Boot
            d.rounded_rectangle((fx - 14, fy - 4, fx + 16, fy + 10), radius=4, fill=fg, outline=dark, width=3)

        sheet.alpha_composite(frame, dest=(idx * fw, 0))

    out = io.BytesIO()
    sheet.save(out, "PNG")
    return out.getvalue()


def ensure_project_svg_asset(project, user, svg_text: str, proof: str = "AI-generated original SVG") -> Asset:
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


def ensure_project_png_asset(project, user, png_bytes: bytes, proof: str = "AI-generated original artwork") -> Asset:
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


def build_pipboy_cff_v3(
    project,
    user,
    platform: str = "wearos",
    *,
    palette_default: str = "pipboy_green",
    mascot_style: str = "classic_walk",
    mascot_asset_id: str | None = None,
) -> dict:
    """Create a complete Pip-Boy Retro CRT HUD CFF v3 design with registered SVG icons & walking sprite sheet."""
    geom = GEOMETRY[platform]
    icons = {
        name: str(ensure_project_svg_asset(project, user, svg, f"AI-authored Pip-Boy HUD icon ({name})").public_id)
        for name, svg in SVG_ICONS.items()
    }
    if mascot_asset_id:
        mascot_uid = mascot_asset_id
    else:
        sprite_bytes = generate_mascot_spritesheet_png(style=mascot_style, frames=6)
        mascot_uid = str(
            ensure_project_png_asset(
                project, user, sprite_bytes, f"AI-generated walking mascot sprite sheet ({mascot_style})"
            ).public_id
        )

    return {
        "schemaVersion": 3,
        "profileVersion": 1,
        "name": "Pip-Boy Retro CRT HUD",
        "target": geom["target"],
        "canvas": {
            "width": geom["width"],
            "height": geom["height"],
            "shape": "rect" if platform == "apple" else "round",
        },
        "palettes": {
            "default": palette_default,
            "presets": {
                "pipboy_green": {
                    "bg": "#021208",
                    "scanline": "#082C15",
                    "accent": "#18FF6D",
                    "accentDim": "#0B5C29",
                },
                "new_vegas_amber": {
                    "bg": "#150D02",
                    "scanline": "#2D1D06",
                    "accent": "#FFB627",
                    "accentDim": "#66450B",
                },
                "vault_blue": {
                    "bg": "#031018",
                    "scanline": "#092536",
                    "accent": "#38D6FF",
                    "accentDim": "#114D63",
                },
            },
        },
        "fonts": {
            "hud_bold": {
                "source": "catalog",
                "family": "Monofonto Condensed",
                "weight": 700,
                "license": "OFL-1.1",
            },
            "hud_mono": {
                "source": "catalog",
                "family": "Share Tech Mono",
                "weight": 600,
                "license": "OFL-1.1",
            },
        },
        "background": {
            "type": "pattern",
            "baseColor": "$bg",
            "pattern": "scanlines",
            "patternColor": "$scanline",
            "lineSpacing": 6,
            "lineThickness": 2,
        },
        "aod": {
            "enabled": platform != "apple",
            "maxOnPixelRatio": 0.10,
            "dimColor": "$accentDim",
            "pixelShift": True,
        },
        "nodes": [
            {
                "id": "top_weather_bar",
                "name": "Top Weather Bar",
                "type": "group",
                "x": 0.5,
                "y": 0.185,
                "aod": {"visible": False},
                "children": [
                    {
                        "id": "top_line_l",
                        "type": "vector",
                        "shape": "line",
                        "x1": -0.21,
                        "y1": 0.015,
                        "x2": -0.065,
                        "y2": 0.015,
                        "stroke": "$accent",
                        "strokeWidth": 0.007,
                    },
                    {
                        "id": "top_line_r",
                        "type": "vector",
                        "shape": "line",
                        "x1": 0.065,
                        "y1": 0.015,
                        "x2": 0.21,
                        "y2": 0.015,
                        "stroke": "$accent",
                        "strokeWidth": 0.007,
                    },
                    {
                        "id": "weather_icon",
                        "type": "switch",
                        "binding": "weather_condition",
                        "x": -0.115,
                        "y": -0.018,
                        "w": 0.052,
                        "h": 0.052,
                        "cases": {
                            "clear_night": {
                                "id": "wx_moon",
                                "type": "vector",
                                "svgAsset": icons["moon"],
                                "fill": "$accent",
                                "stroke": "$accent",
                            },
                            "clear_day": {
                                "id": "wx_sun",
                                "type": "vector",
                                "svgAsset": icons["sun"],
                                "fill": "$accent",
                                "stroke": "$accent",
                            },
                            "cloudy": {
                                "id": "wx_cloud",
                                "type": "vector",
                                "svgAsset": icons["cloud"],
                                "fill": "$accent",
                                "stroke": "$accent",
                            },
                        },
                        "default": {
                            "id": "wx_default",
                            "type": "vector",
                            "svgAsset": icons["moon"],
                            "fill": "$accent",
                            "stroke": "$accent",
                        },
                    },
                    {
                        "id": "temp_val",
                        "type": "metric",
                        "binding": "weather_temp",
                        "template": "{value}°",
                        "x": 0.0,
                        "y": 0.0,
                        "font": "hud_bold",
                        "size": 0.072,
                        "align": "center",
                        "color": "$accent",
                    },
                ],
            },
            {
                "id": "hud_tabs",
                "name": "HUD Nav Tabs",
                "type": "group",
                "x": 0.5,
                "y": 0.285,
                "aod": {"visible": False},
                "children": [
                    {
                        "id": "tab_bracket",
                        "type": "vector",
                        "shape": "polyline",
                        "points": [
                            [-0.37, 0.0],
                            [-0.295, 0.0],
                            [-0.295, 0.036],
                            [-0.145, 0.036],
                            [-0.145, 0.0],
                            [-0.105, 0.0],
                        ],
                        "stroke": "$accent",
                        "strokeWidth": 0.007,
                    },
                    {
                        "id": "tab_sep_1",
                        "type": "vector",
                        "shape": "line",
                        "x1": 0.015,
                        "y1": 0.0,
                        "x2": 0.065,
                        "y2": 0.0,
                        "stroke": "$accent",
                        "strokeWidth": 0.007,
                    },
                    {
                        "id": "tab_sep_2",
                        "type": "vector",
                        "shape": "line",
                        "x1": 0.185,
                        "y1": 0.0,
                        "x2": 0.23,
                        "y2": 0.0,
                        "stroke": "$accent",
                        "strokeWidth": 0.007,
                    },
                    {
                        "id": "tab_sep_3",
                        "type": "vector",
                        "shape": "line",
                        "x1": 0.345,
                        "y1": 0.0,
                        "x2": 0.40,
                        "y2": 0.0,
                        "stroke": "$accent",
                        "strokeWidth": 0.007,
                    },
                    {
                        "id": "tab_tim",
                        "type": "text",
                        "text": "TIM",
                        "x": -0.22,
                        "y": -0.004,
                        "font": "hud_mono",
                        "size": 0.052,
                        "align": "center",
                        "color": "$accent",
                    },
                    {
                        "id": "tab_sta",
                        "type": "text",
                        "text": "STA",
                        "x": -0.045,
                        "y": -0.004,
                        "font": "hud_mono",
                        "size": 0.052,
                        "align": "center",
                        "color": "$accent",
                    },
                    {
                        "id": "tab_wtr",
                        "type": "text",
                        "text": "WTR",
                        "x": 0.125,
                        "y": -0.004,
                        "font": "hud_mono",
                        "size": 0.052,
                        "align": "center",
                        "color": "$accent",
                    },
                    {
                        "id": "tab_map",
                        "type": "text",
                        "text": "MAP",
                        "x": 0.288,
                        "y": -0.004,
                        "font": "hud_mono",
                        "size": 0.052,
                        "align": "center",
                        "color": "$accent",
                    },
                ],
            },
            {
                "id": "clock_hm",
                "name": "Primary Time",
                "type": "time",
                "format": "HH:mm",
                "x": 0.585,
                "y": 0.455,
                "font": "hud_bold",
                "size": 0.162,
                "align": "right",
                "color": "$accent",
                "glow": {"color": "$accent", "radius": 3},
                "aod": {"visible": True, "style": "outline", "color": "$accentDim"},
            },
            {
                "id": "date_md",
                "name": "Month & Day",
                "type": "date",
                "format": "MMM d",
                "uppercase": True,
                "x": 0.455,
                "y": 0.595,
                "font": "hud_bold",
                "size": 0.064,
                "align": "right",
                "color": "$accent",
                "aod": {"visible": True, "style": "dim", "color": "$accentDim"},
            },
            {
                "id": "clock_ss",
                "name": "Seconds",
                "type": "time",
                "format": ":ss",
                "x": 0.585,
                "y": 0.595,
                "font": "hud_bold",
                "size": 0.064,
                "align": "right",
                "color": "$accent",
                "aod": {"visible": False},
            },
            {
                "id": "sunrise_val",
                "name": "Sunrise Time",
                "type": "metric",
                "binding": "sunrise",
                "x": 0.515,
                "y": 0.678,
                "font": "hud_mono",
                "size": 0.052,
                "align": "right",
                "color": "$accent",
                "aod": {"visible": False},
            },
            {
                "id": "sunrise_icon",
                "name": "Sunrise Icon",
                "type": "vector",
                "svgAsset": icons["sunrise"],
                "x": 0.558,
                "y": 0.678,
                "w": 0.058,
                "h": 0.058,
                "fill": "$accent",
                "stroke": "$accent",
                "aod": {"visible": False},
            },
            {
                "id": "battery_txt",
                "name": "Battery Text",
                "type": "metric",
                "binding": "battery_pct",
                "template": "{value}%",
                "x": 0.515,
                "y": 0.752,
                "font": "hud_mono",
                "size": 0.052,
                "align": "right",
                "color": "$accent",
                "aod": {"visible": False},
            },
            {
                "id": "battery_bar",
                "name": "Battery Icon",
                "type": "progress",
                "style": "segments",
                "segments": 4,
                "gap": 0.004,
                "frameStroke": True,
                "batteryCap": True,
                "binding": "battery_pct",
                "goal": 100,
                "x": 0.558,
                "y": 0.752,
                "w": 0.062,
                "h": 0.036,
                "color": "$accent",
                "trackColor": "$accentDim",
                "aod": {"visible": False},
            },
            {
                "id": "mascot_walk",
                "name": "Walking Mascot",
                "type": "sprite",
                "asset": mascot_uid,
                "columns": 6,
                "rows": 1,
                "frameCount": 6,
                "fps": 6,
                "loop": True,
                "x": 0.695,
                "y": 0.585,
                "w": 0.21,
                "h": 0.39,
                "fit": "contain",
                "tint": "$accent",
                "aod": {"visible": False},
            },
            {
                "id": "status_rail",
                "name": "Status Indicators",
                "type": "group",
                "x": 0.835,
                "y": 0.545,
                "aod": {"visible": False},
                "children": [
                    {
                        "id": "status_mail",
                        "name": "Notifications Indicator",
                        "type": "vector",
                        "svgAsset": icons["mail"],
                        "x": 0.0,
                        "y": -0.072,
                        "w": 0.058,
                        "h": 0.058,
                        "fill": "$accent",
                        "stroke": "$accent",
                        "opacityExpr": "notification_count > 0 ? 1.0 : 0.28",
                    },
                    {
                        "id": "status_alarm",
                        "name": "Alarm Indicator",
                        "type": "vector",
                        "svgAsset": icons["alarm"],
                        "x": 0.0,
                        "y": 0.0,
                        "w": 0.058,
                        "h": 0.058,
                        "fill": "$accent",
                        "stroke": "$accent",
                        "opacityExpr": "alarm_count > 0 ? 1.0 : 0.28",
                    },
                    {
                        "id": "status_bluetooth",
                        "name": "Bluetooth Indicator",
                        "type": "vector",
                        "svgAsset": icons["bluetooth"],
                        "x": 0.0,
                        "y": 0.072,
                        "w": 0.058,
                        "h": 0.058,
                        "fill": "$accent",
                        "stroke": "$accent",
                        "opacityExpr": "bluetooth_connected > 0 ? 1.0 : 0.28",
                    },
                ],
            },
            {
                "id": "bottom_bar",
                "name": "Bottom Settings Bar",
                "type": "group",
                "x": 0.5,
                "y": 0.855,
                "aod": {"visible": False},
                "children": [
                    {
                        "id": "bot_line_l",
                        "type": "vector",
                        "shape": "line",
                        "x1": -0.14,
                        "y1": 0.0,
                        "x2": -0.055,
                        "y2": 0.0,
                        "stroke": "$accent",
                        "strokeWidth": 0.007,
                    },
                    {
                        "id": "bot_line_r",
                        "type": "vector",
                        "shape": "line",
                        "x1": 0.055,
                        "y1": 0.0,
                        "x2": 0.14,
                        "y2": 0.0,
                        "stroke": "$accent",
                        "strokeWidth": 0.007,
                    },
                    {
                        "id": "settings_gear",
                        "name": "Settings Shortcut",
                        "type": "vector",
                        "svgAsset": icons["gear"],
                        "x": 0.0,
                        "y": 0.0,
                        "w": 0.068,
                        "h": 0.068,
                        "fill": "$accent",
                        "stroke": "$accent",
                        "tapAction": {"kind": "launch", "target": "settings"},
                    },
                ],
            },
        ],
    }
