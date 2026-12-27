import io
import math
import re
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFont, ImageOps

from apps.studio.render import PALETTES, aod_on_pixel_ratio, backdrop, read_asset

from .expr import compile_expression_garmin, extract_expression_variables
from .wearos import BuildError, DEFAULT_ARC_GOALS, DEFAULT_METRIC_TEMPLATES, XML_CONTROL_RE

GARMIN_RESOLUTION_BUCKETS = {
    "round-454x454": (454, 454),
    "round-416x416": (416, 416),
    "round-390x390": (390, 390),
    "round-280x280": (280, 280),
    "round-260x260": (260, 260),
    "round-240x240": (240, 240),
    "round-208x208": (208, 208),
}

GARMIN_DEVICES = {
    "fenix847mm": {
        "name": "Garmin fēnix 8 AMOLED (47mm / 51mm)",
        "bucket": "round-454x454",
        "width": 454,
        "height": 454,
        "screen_type": "amoled",
        "palette_colors": 64,
        "dither": False,
        "memory_limit_bytes": 262144,
    },
    "epix2pro47mm": {
        "name": "Garmin epix Pro (Gen 2) 47mm",
        "bucket": "round-454x454",
        "width": 454,
        "height": 454,
        "screen_type": "amoled",
        "palette_colors": 64,
        "dither": False,
        "memory_limit_bytes": 131072,
    },
    "venu3": {
        "name": "Garmin Venu 3",
        "bucket": "round-454x454",
        "width": 454,
        "height": 454,
        "screen_type": "amoled",
        "palette_colors": 64,
        "dither": False,
        "memory_limit_bytes": 131072,
    },
    "fr965": {
        "name": "Garmin Forerunner 965",
        "bucket": "round-454x454",
        "width": 454,
        "height": 454,
        "screen_type": "amoled",
        "palette_colors": 64,
        "dither": False,
        "memory_limit_bytes": 131072,
    },
    "fenix843mm": {
        "name": "Garmin fēnix 8 AMOLED (43mm)",
        "bucket": "round-416x416",
        "width": 416,
        "height": 416,
        "screen_type": "amoled",
        "palette_colors": 64,
        "dither": False,
        "memory_limit_bytes": 262144,
    },
    "fr265": {
        "name": "Garmin Forerunner 265",
        "bucket": "round-416x416",
        "width": 416,
        "height": 416,
        "screen_type": "amoled",
        "palette_colors": 64,
        "dither": False,
        "memory_limit_bytes": 131072,
    },
    "venu2plus": {
        "name": "Garmin Venu 2 Plus",
        "bucket": "round-416x416",
        "width": 416,
        "height": 416,
        "screen_type": "amoled",
        "palette_colors": 64,
        "dither": False,
        "memory_limit_bytes": 98304,
    },
    "venu3s": {
        "name": "Garmin Venu 3S",
        "bucket": "round-390x390",
        "width": 390,
        "height": 390,
        "screen_type": "amoled",
        "palette_colors": 64,
        "dither": False,
        "memory_limit_bytes": 131072,
    },
    "fr265s": {
        "name": "Garmin Forerunner 265S",
        "bucket": "round-390x390",
        "width": 390,
        "height": 390,
        "screen_type": "amoled",
        "palette_colors": 64,
        "dither": False,
        "memory_limit_bytes": 131072,
    },
    "fr165": {
        "name": "Garmin Forerunner 165",
        "bucket": "round-390x390",
        "width": 390,
        "height": 390,
        "screen_type": "amoled",
        "palette_colors": 64,
        "dither": False,
        "memory_limit_bytes": 98304,
    },
    "fenix7x": {
        "name": "Garmin fēnix 7X",
        "bucket": "round-280x280",
        "width": 280,
        "height": 280,
        "screen_type": "mip",
        "palette_colors": 64,
        "dither": True,
        "memory_limit_bytes": 98304,
    },
    "fenix7": {
        "name": "Garmin fēnix 7",
        "bucket": "round-260x260",
        "width": 260,
        "height": 260,
        "screen_type": "mip",
        "palette_colors": 64,
        "dither": True,
        "memory_limit_bytes": 98304,
    },
    "fr955": {
        "name": "Garmin Forerunner 955",
        "bucket": "round-260x260",
        "width": 260,
        "height": 260,
        "screen_type": "mip",
        "palette_colors": 64,
        "dither": True,
        "memory_limit_bytes": 98304,
    },
    "fr255": {
        "name": "Garmin Forerunner 255",
        "bucket": "round-260x260",
        "width": 260,
        "height": 260,
        "screen_type": "mip",
        "palette_colors": 64,
        "dither": True,
        "memory_limit_bytes": 65536,
    },
    "fenix7s": {
        "name": "Garmin fēnix 7S",
        "bucket": "round-240x240",
        "width": 240,
        "height": 240,
        "screen_type": "mip",
        "palette_colors": 64,
        "dither": True,
        "memory_limit_bytes": 98304,
    },
    "fr55": {
        "name": "Garmin Forerunner 55",
        "bucket": "round-208x208",
        "width": 208,
        "height": 208,
        "screen_type": "mip",
        "palette_colors": 16,
        "dither": True,
        "memory_limit_bytes": 49152,
    },
}

GARMIN_MAX_AOD_ON_PIXEL_RATIO = 0.10
GARMIN_MEMORY_WARN_RATIO = 0.85
GARMIN_MEMORY_ERROR_RATIO = 0.95
GARMIN_CANVAS_REF = 454
IQ_NS = "http://www.garmin.com/xml/connectiq"

METRIC_DEFAULT_GOALS = {
    **DEFAULT_ARC_GOALS,
    "weather_temp": 40,
    "body_battery": 100,
}

_COMPLICATION_PROVIDER_TO_OPTION = {
    "BATTERY": (0, "battery_pct"),
    "STEP_COUNT": (1, "steps"),
    "HEART_RATE": (2, "heart_rate"),
    "WEATHER": (3, "weather_temp"),
    "DATE": (0, "battery_pct"),
    "NEXT_EVENT": (1, "steps"),
    "EMPTY": (5, "battery_pct"),
}


def _sanitize_xml_text(value):
    if value is None:
        return ""
    return XML_CONTROL_RE.sub("", str(value))


def _mc_str(value):
    clean = _sanitize_xml_text(value)
    escaped = (
        clean.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "")
        .replace("\n", " ")
        .replace("\t", " ")
    )
    return f'"{escaped}"'


def _mc_color(hex_color, fallback="#FFFFFF"):
    raw = (hex_color or fallback or "#FFFFFF").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", raw):
        return "0x" + raw[1:].upper()
    return "0x" + fallback.lstrip("#").upper()


def _dim_hex(hex_color, factor=0.65):
    r, g, b = ImageColor.getrgb(hex_color)
    dr = max(1, round(r * factor)) if r else 0
    dg = max(1, round(g * factor)) if g else 0
    db = max(1, round(b * factor)) if b else 0
    return f"#{dr:02X}{dg:02X}{db:02X}"


def _res_name(idx, layer_id):
    clean = re.sub(r"[^a-z0-9_]+", "_", layer_id.lower()).strip("_") or "layer"
    return f"layer_{idx}_{clean}"


def _complication_prop_keys(cff):
    keys = {}
    used = set()
    for idx, layer in enumerate(cff.get("layers", [])):
        if layer.get("type") != "complication":
            continue
        clean_id = re.sub(r"[^a-zA-Z0-9_]+", "_", layer["id"]).strip("_") or "slot"
        suffix = clean_id
        if suffix in used:
            suffix = f"{clean_id}_{idx}"
            while suffix in used:
                suffix = f"{suffix}_x"
        used.add(suffix)
        keys[layer["id"]] = (f"comp_{suffix}", f"CompTitle_{suffix}")
    return keys


def _encode_palette_png(image, *, colors=64):
    clean = image.copy()
    clean.info.clear()
    if clean.mode == "RGBA":
        quantized = clean.quantize(colors=colors, method=Image.Quantize.FASTOCTREE)
    else:
        quantized = clean.convert("RGB").quantize(
            colors=colors, method=Image.Quantize.MEDIANCUT
        )
    quantized.info.clear()
    buf = io.BytesIO()
    quantized.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _mediacut_quantize(rgb: Image.Image, *, colors: int, dither: bool) -> Image.Image:
    pal_img = rgb.quantize(
        colors=colors,
        method=Image.Quantize.MEDIANCUT,
        dither=Image.Dither.NONE,
    )
    if not dither:
        return pal_img
    return rgb.quantize(
        palette=pal_img,
        dither=Image.Dither.FLOYDSTEINBERG,
    )


def quantize_for_mip(image: Image.Image, *, colors: int = 64, dither: bool = True) -> bytes:
    """Quantize an image to a 64-color or 16-color MIP palette PNG with optional Floyd-Steinberg dithering."""
    target_colors = max(2, min(256, int(colors)))
    clean = image.copy()
    clean.info.clear()

    if clean.mode == "RGBA":
        alpha = clean.getchannel("A")
        min_alpha, _ = alpha.getextrema()
        if min_alpha < 255:
            rgb = Image.new("RGB", clean.size, (0, 0, 0))
            rgb.paste(clean, mask=alpha)
            q_rgb = _mediacut_quantize(
                rgb, colors=max(1, target_colors - 1), dither=dither
            )
            src_pal = q_rgb.getpalette() or [0, 0, 0]
            new_pal = [0, 0, 0] + src_pal[: (target_colors - 1) * 3]
            if len(new_pal) < target_colors * 3:
                new_pal.extend([0] * (target_colors * 3 - len(new_pal)))
            out_indices = [
                0 if a < 128 else (idx + 1)
                for idx, a in zip(q_rgb.getdata(), alpha.getdata())
            ]
            out_img = Image.new("P", clean.size)
            out_img.putpalette(new_pal)
            out_img.putdata(out_indices)
            out_img.info.clear()
            buf = io.BytesIO()
            out_img.save(buf, "PNG", optimize=True, transparency=0)
            return buf.getvalue()
        clean = clean.convert("RGB")
    elif clean.mode != "RGB":
        clean = clean.convert("RGB")

    quantized = _mediacut_quantize(clean, colors=target_colors, dither=dither)
    quantized.info.clear()
    buf = io.BytesIO()
    quantized.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _launcher_icon_png(theme_name):
    img = backdrop(theme_name, 40, 40)
    mask = Image.new("L", (40, 40), 0)
    ImageDraw.Draw(mask).ellipse((1, 1, 38, 38), fill=255)
    rgba = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
    rgba.paste(img.convert("RGBA"), (0, 0), mask)
    draw = ImageDraw.Draw(rgba)
    draw.line((20, 20, 20, 9), fill=(255, 255, 255, 255), width=2)
    draw.line((20, 20, 29, 20), fill=(255, 255, 255, 255), width=2)
    return _encode_palette_png(rgba, colors=32)


def _canonical_font_size(layer):
    if layer["type"] == "time":
        default_size = 0.17
    elif layer["type"] == "complication":
        return round(float(layer.get("size", 0.18)) * 0.28, 6)
    else:
        default_size = 0.07
    return round(float(layer.get("size", default_size)), 6)


def _layer_charset(layer):
    ltype = layer["type"]
    if ltype == "time":
        return "0123456789:"
    if ltype == "date":
        fmt = layer.get("format", "dd")
        if fmt in ("MM-dd", "yyyy-MM-dd"):
            return "0123456789-"
        if fmt == "EEE dd":
            return "0123456789 ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
        return "0123456789"
    if ltype == "metric":
        binding = layer["binding"]
        chars = list("0123456789-.")
        tpl = layer.get("template") or DEFAULT_METRIC_TEMPLATES.get(binding, "{value}")
        chars.extend(tpl.replace("{value}", ""))
        fb = layer.get("fallback")
        if fb and fb != "none" and not layer.get("template"):
            chars.extend(DEFAULT_METRIC_TEMPLATES.get(fb, "").replace("{value}", ""))
        return "".join(dict.fromkeys(chars))
    if ltype == "complication":
        chars = list(
            "0123456789-.%°ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz :"
        )
        if layer.get("label"):
            chars.extend(layer["label"])
        return "".join(dict.fromkeys(chars))
    return ""


def _collect_font_specs(layers, bucket_w):
    """Group text-bearing layers by canonical (font_style, norm_size) for consistent Rez.Fonts IDs."""
    specs = {}
    layer_to_font = {}
    for layer in layers:
        if layer["type"] not in ("time", "date", "metric", "complication"):
            continue
        style = layer.get("font", "round")
        norm_size = _canonical_font_size(layer)
        px = max(12, round(norm_size * bucket_w * 0.85))
        key = (style, norm_size)
        if key not in specs:
            idx = len(specs)
            specs[key] = {
                "font_id": f"font_{idx}",
                "style": style,
                "px": px,
                "chars": [],
            }
        for ch in _layer_charset(layer):
            if ch not in specs[key]["chars"]:
                specs[key]["chars"].append(ch)
        layer_to_font[layer["id"]] = specs[key]["font_id"]
    return list(specs.values()), layer_to_font


def _generate_bmfont(font_id, px, chars):
    """Rasterize character subset via Pillow into AngelCode .fnt text + PNG atlas."""
    font = ImageFont.load_default(size=px)
    ascent, descent = font.getmetrics()
    line_height = max(px, ascent + descent)
    base = ascent

    unique_chars = "".join(dict.fromkeys(chars)) or "0123456789"
    glyphs = []
    max_w = 256
    cur_x, cur_y, row_h = 1, 1, 0
    pad = 2

    for ch in unique_chars:
        bbox = font.getbbox(ch)
        xoffset = bbox[0] if bbox else 0
        yoffset = bbox[1] if bbox else 0
        xadvance = max(1, round(font.getlength(ch)))
        mask = font.getmask(ch, mode="L")
        gw, gh = mask.size
        if gw > 0 and gh > 0:
            if cur_x + gw + pad > max_w:
                cur_x = 1
                cur_y += row_h + pad
                row_h = 0
            glyphs.append(
                {
                    "id": ord(ch),
                    "x": cur_x,
                    "y": cur_y,
                    "width": gw,
                    "height": gh,
                    "xoffset": xoffset,
                    "yoffset": yoffset,
                    "xadvance": xadvance,
                    "mask": mask,
                }
            )
            cur_x += gw + pad
            row_h = max(row_h, gh)
        else:
            glyphs.append(
                {
                    "id": ord(ch),
                    "x": 0,
                    "y": 0,
                    "width": 0,
                    "height": 0,
                    "xoffset": 0,
                    "yoffset": 0,
                    "xadvance": xadvance,
                    "mask": None,
                }
            )

    atlas_w = max_w
    atlas_h = max(16, cur_y + row_h + pad)
    alpha = Image.new("L", (atlas_w, atlas_h), 0)
    for g in glyphs:
        if g["mask"] is not None:
            glyph_img = Image.new("L", (g["width"], g["height"]))
            glyph_img.putdata(list(g["mask"]))
            alpha.paste(glyph_img, (g["x"], g["y"]))

    white = Image.new("L", (atlas_w, atlas_h), 255)
    atlas_rgba = Image.merge("RGBA", (white, white, white, alpha))
    png_bytes = _encode_palette_png(atlas_rgba, colors=16)
    png_name = f"{font_id}.png"

    lines = [
        (
            f'info face="{font_id}" size={px} bold=0 italic=0 charset="" '
            f"unicode=1 stretchH=100 smooth=1 aa=1 padding=0,0,0,0 spacing=1,1 outline=0"
        ),
        (
            f"common lineHeight={line_height} base={base} scaleW={atlas_w} scaleH={atlas_h} "
            f"pages=1 packed=0 alphaChnl=0 redChnl=4 greenChnl=4 blueChnl=4"
        ),
        f'page id=0 file="{png_name}"',
        f"chars count={len(glyphs)}",
    ]
    for g in glyphs:
        lines.append(
            f"char id={g['id']} x={g['x']} y={g['y']} width={g['width']} height={g['height']} "
            f"xoffset={g['xoffset']} yoffset={g['yoffset']} xadvance={g['xadvance']} page=0 chnl=15"
        )
    fnt_bytes = ("\n".join(lines) + "\n").encode("utf-8")
    return fnt_bytes, png_bytes


def _render_asset_tile(raw_bytes, crop, fit, target_dim):
    with Image.open(io.BytesIO(raw_bytes)) as src:
        src = ImageOps.exif_transpose(src)
        src.info.clear()
        iw, ih = src.size
        cx, cy, cw, ch = crop
        cropped = src.crop(
            (
                math.floor(cx * iw),
                math.floor(cy * ih),
                math.ceil((cx + cw) * iw),
                math.ceil((cy + ch) * ih),
            )
        ).convert("RGBA")
    if fit == "contain":
        contained = ImageOps.contain(cropped, (target_dim, target_dim))
        tile = Image.new("RGBA", (target_dim, target_dim), (0, 0, 0, 0))
        tile.paste(
            contained,
            (
                (target_dim - contained.width) // 2,
                (target_dim - contained.height) // 2,
            ),
            contained,
        )
    else:
        tile = ImageOps.fit(cropped, (target_dim, target_dim))
    return tile


def _build_bucket_resources(
    cff,
    assets,
    bw,
    bh,
    raw_asset_cache=None,
    *,
    mip=False,
    palette_colors=64,
    dither=False,
    omit_backdrop=False,
    disabled_layers=None,
    static_animations=None,
):
    raw_asset_cache = raw_asset_cache if raw_asset_cache is not None else {}
    disabled_layers = set(disabled_layers or ())
    static_animations = set(static_animations or ())
    theme_name = cff.get("theme", "tide")

    def encode_img(img):
        if mip:
            return quantize_for_mip(img, colors=palette_colors, dither=dither)
        return _encode_palette_png(img, colors=palette_colors)

    drawables = []
    if omit_backdrop:
        backdrop_bytes = 0
    else:
        theme_png = encode_img(backdrop(theme_name, bw, bh))
        backdrop_bytes = len(theme_png)
        drawables.append(("theme_backdrop", "theme_backdrop.png", theme_png))

    images_meta = []
    layer_resources = {}

    for idx, layer in enumerate(cff.get("layers", [])):
        ltype = layer["type"]
        lid = layer["id"]
        if lid in disabled_layers:
            continue
        rname = _res_name(idx, lid)
        if ltype == "image":
            asset = assets[lid]
            if asset.public_id not in raw_asset_cache:
                raw_asset_cache[asset.public_id] = read_asset(asset)
            target_dim = max(1, round(layer.get("size", 1) * bw))
            tile = _render_asset_tile(
                raw_asset_cache[asset.public_id],
                layer["crop"],
                layer.get("fit", "cover"),
                target_dim,
            )
            png_bytes = encode_img(tile)
            drawables.append((rname, f"{rname}.png", png_bytes))
            images_meta.append(
                {
                    "id": lid,
                    "target_dim": target_dim,
                    "png_bytes": len(png_bytes),
                }
            )
            layer_resources[lid] = rname
        elif ltype == "animation":
            target_dim = max(1, round(layer.get("size", 0.3) * bw))
            frame_count = 1 if lid in static_animations else len(layer["frames"])
            frame_names = []
            for fi in range(frame_count):
                asset = assets[f"{lid}#{fi}"]
                if asset.public_id not in raw_asset_cache:
                    raw_asset_cache[asset.public_id] = read_asset(asset)
                tile = _render_asset_tile(
                    raw_asset_cache[asset.public_id],
                    [0, 0, 1, 1],
                    layer.get("fit", "contain"),
                    target_dim,
                )
                png_bytes = encode_img(tile)
                fname = f"{rname}_f{fi}"
                drawables.append((fname, f"{fname}.png", png_bytes))
                images_meta.append(
                    {
                        "id": f"{lid}#{fi}",
                        "target_dim": target_dim,
                        "png_bytes": len(png_bytes),
                    }
                )
                frame_names.append(fname)
            layer_resources[lid] = frame_names

    font_specs, layer_to_font = _collect_font_specs(cff.get("layers", []), bw)
    fonts_out = []
    fonts_meta = []
    for spec in font_specs:
        fnt_bytes, png_bytes = _generate_bmfont(
            spec["font_id"], spec["px"], spec["chars"]
        )
        fonts_out.append((spec["font_id"], fnt_bytes, png_bytes))
        fonts_meta.append(
            {
                "font_id": spec["font_id"],
                "fnt_bytes": len(fnt_bytes),
                "png_bytes": len(png_bytes),
            }
        )

    return {
        "backdrop_bytes": backdrop_bytes,
        "images": images_meta,
        "fonts": fonts_meta,
        "drawables": drawables,
        "fonts_files": fonts_out,
        "layer_resources": layer_resources,
        "layer_to_font": layer_to_font,
    }


def _resolve_target_devices(target_devices):
    devices = list(target_devices) if target_devices else list(GARMIN_DEVICES.keys())
    devices = list(dict.fromkeys(devices))
    for dev in devices:
        if dev not in GARMIN_DEVICES:
            raise BuildError(
                "invalid_target_device",
                {"error": "invalid_target_device", "device": dev},
            )
    return devices


def _estimate_bytes_for_res(
    layers, res, bw, bh, *, screen_type="amoled", palette_colors=64, omit_backdrop=False
):
    base_vm = 16384 + 512 * len(layers)
    if screen_type == "mip":
        if omit_backdrop:
            backdrop_bytes = 0
        else:
            backdrop_factor = 0.15 if palette_colors <= 16 else 0.25
            backdrop_bytes = max(
                res["backdrop_bytes"], round(bw * bh * backdrop_factor)
            )
        pixel_factor = 0.15 if palette_colors <= 16 else 0.25
    else:
        backdrop_bytes = res["backdrop_bytes"]
        pixel_factor = 0.20
    image_bytes = sum(
        max(img["png_bytes"], round(img["target_dim"] * img["target_dim"] * pixel_factor))
        for img in res["images"]
    )
    font_bytes = sum(f["fnt_bytes"] + 2 * f["png_bytes"] for f in res["fonts"])
    return base_vm + backdrop_bytes + image_bytes + font_bytes


def _evaluate_device_profile(cff, assets, dev_id, raw_cache, prebuilt_bucket_res=None):
    spec = GARMIN_DEVICES[dev_id]
    bucket = spec["bucket"]
    bw, bh = GARMIN_RESOLUTION_BUCKETS[bucket]
    screen_type = spec["screen_type"]
    palette_colors = spec["palette_colors"]
    dither = spec["dither"]
    limit_bytes = spec["memory_limit_bytes"]
    layers = cff.get("layers", [])

    if prebuilt_bucket_res is not None:
        base_res = prebuilt_bucket_res
    else:
        base_res = _build_bucket_resources(
            cff,
            assets,
            bw,
            bh,
            raw_asset_cache=raw_cache,
            mip=(screen_type == "mip"),
            palette_colors=palette_colors,
            dither=dither,
        )

    low_memory_mode = False
    omit_backdrop = False
    disabled_layers = []
    static_animations = []
    res = base_res
    estimated_bytes = _estimate_bytes_for_res(
        layers,
        res,
        bw,
        bh,
        screen_type=screen_type,
        palette_colors=palette_colors,
        omit_backdrop=False,
    )

    if screen_type == "mip" and estimated_bytes > GARMIN_MEMORY_WARN_RATIO * limit_bytes:
        low_memory_mode = True
        palette_colors = 16
        dither = True
        omit_backdrop = True
        disabled_set = set()
        static_set = set()

        large_images = [
            (idx, l)
            for idx, l in enumerate(layers)
            if l["type"] == "image" and l.get("size", 1.0) >= 0.6
        ]
        large_images.sort(key=lambda pair: (-pair[1].get("size", 1.0), pair[0]))

        small_images = [
            (idx, l)
            for idx, l in enumerate(layers)
            if l["type"] == "image" and l.get("size", 1.0) < 0.6
        ]
        small_images.sort(key=lambda pair: (-pair[1].get("size", 1.0), pair[0]))

        anim_layers = [(idx, l) for idx, l in enumerate(layers) if l["type"] == "animation"]

        def recompute():
            nonlocal res, estimated_bytes
            res = _build_bucket_resources(
                cff,
                assets,
                bw,
                bh,
                raw_asset_cache=raw_cache,
                mip=True,
                palette_colors=16,
                dither=True,
                omit_backdrop=True,
                disabled_layers=disabled_set,
                static_animations=static_set,
            )
            estimated_bytes = _estimate_bytes_for_res(
                layers,
                res,
                bw,
                bh,
                screen_type="mip",
                palette_colors=16,
                omit_backdrop=True,
            )

        recompute()
        while estimated_bytes > GARMIN_MEMORY_WARN_RATIO * limit_bytes:
            progressed = False
            for _, img_layer in large_images:
                lid = img_layer["id"]
                if lid not in disabled_set:
                    disabled_set.add(lid)
                    disabled_layers.append(lid)
                    progressed = True
                    break
            if not progressed:
                for _, anim_layer in anim_layers:
                    lid = anim_layer["id"]
                    if lid not in static_set and lid not in disabled_set:
                        static_set.add(lid)
                        static_animations.append(lid)
                        progressed = True
                        break
            if not progressed:
                for _, img_layer in small_images:
                    lid = img_layer["id"]
                    if lid not in disabled_set:
                        disabled_set.add(lid)
                        disabled_layers.append(lid)
                        progressed = True
                        break
            if not progressed:
                for _, anim_layer in anim_layers:
                    lid = anim_layer["id"]
                    if lid not in disabled_set:
                        disabled_set.add(lid)
                        disabled_layers.append(lid)
                        progressed = True
                        break
            if not progressed:
                break
            recompute()

    ratio = round(estimated_bytes / limit_bytes, 4)
    if ratio > GARMIN_MEMORY_ERROR_RATIO:
        status = "error"
    elif ratio > GARMIN_MEMORY_WARN_RATIO:
        status = "warning"
    else:
        status = "ok"

    return {
        "bucket": bucket,
        "screen_type": screen_type,
        "palette_colors": palette_colors,
        "dither": dither,
        "low_memory_mode": low_memory_mode,
        "omit_backdrop": omit_backdrop,
        "disabled_layers": disabled_layers,
        "static_animations": static_animations,
        "estimated_bytes": estimated_bytes,
        "limit_bytes": limit_bytes,
        "ratio": ratio,
        "status": status,
        "_res": res,
    }


def estimate_garmin_memory(revision, assets, target_devices=None, bucket_resources=None):
    devices = _resolve_target_devices(target_devices)
    cff = revision.cff
    raw_cache = {}
    base_cache = dict(bucket_resources) if bucket_resources is not None else {}

    result = {}
    for dev in devices:
        spec = GARMIN_DEVICES[dev]
        bucket = spec["bucket"]
        cache_key = (bucket, spec["screen_type"], spec["palette_colors"], spec["dither"])
        prebuilt = base_cache.get(bucket) if bucket_resources is not None else base_cache.get(cache_key)
        profile = _evaluate_device_profile(
            cff, assets, dev, raw_cache, prebuilt_bucket_res=prebuilt
        )
        if bucket_resources is None and cache_key not in base_cache and not profile["low_memory_mode"]:
            base_cache[cache_key] = profile["_res"]
        result[dev] = {
            "bucket": profile["bucket"],
            "screen_type": profile["screen_type"],
            "palette_colors": profile["palette_colors"],
            "dither": profile["dither"],
            "low_memory_mode": profile["low_memory_mode"],
            "disabled_layers": profile["disabled_layers"],
            "estimated_bytes": profile["estimated_bytes"],
            "limit_bytes": profile["limit_bytes"],
            "ratio": profile["ratio"],
            "status": profile["status"],
        }
    return result


class GarminCiqEmitter:
    def emit(self, build, revision, assets, out_dir: Path):
        cff = revision.cff
        aod_cfg = cff.get("aod") or {"enabled": True}
        target_devices = _resolve_target_devices(build.target_devices)
        active_buckets = list(
            dict.fromkeys(GARMIN_DEVICES[d]["bucket"] for d in target_devices)
        )
        warnings = []
        raw_cache = {}

        # 1. Evaluate per-device profiles (including MIP low-memory mode)
        profiles = {}
        standard_bucket_cache = {}
        for dev in target_devices:
            spec = GARMIN_DEVICES[dev]
            b_key = (spec["bucket"], spec["screen_type"], spec["palette_colors"], spec["dither"])
            prebuilt = standard_bucket_cache.get(b_key)
            prof = _evaluate_device_profile(
                cff, assets, dev, raw_cache, prebuilt_bucket_res=prebuilt
            )
            if not prof["low_memory_mode"] and b_key not in standard_bucket_cache:
                standard_bucket_cache[b_key] = prof["_res"]
            profiles[dev] = prof

        devices_diag = {
            dev: {
                "bucket": p["bucket"],
                "screen_type": p["screen_type"],
                "palette_colors": p["palette_colors"],
                "dither": p["dither"],
                "low_memory_mode": p["low_memory_mode"],
                "disabled_layers": p["disabled_layers"],
                "estimated_bytes": p["estimated_bytes"],
                "limit_bytes": p["limit_bytes"],
                "ratio": p["ratio"],
                "status": p["status"],
            }
            for dev, p in profiles.items()
        }

        # 2. Emit per-bucket resource directories (standard + low-memory when needed)
        lowmem_devs = [d for d, p in profiles.items() if p["low_memory_mode"]]
        unified_disabled = set()
        unified_static_anim = set()
        for d in lowmem_devs:
            unified_disabled.update(profiles[d]["disabled_layers"])
            unified_static_anim.update(profiles[d]["static_animations"])

        bucket_has_std = {
            b: any(
                GARMIN_DEVICES[d]["bucket"] == b and not profiles[d]["low_memory_mode"]
                for d in target_devices
            )
            for b in active_buckets
        }

        written_bucket_res = {}
        dev_resource_dir = {}
        for dev in target_devices:
            bucket = GARMIN_DEVICES[dev]["bucket"]
            is_low = profiles[dev]["low_memory_mode"]
            if is_low:
                dir_name = (
                    f"resources-{bucket}-lowmem"
                    if bucket_has_std[bucket]
                    else f"resources-{bucket}"
                )
            else:
                dir_name = f"resources-{bucket}"
            dev_resource_dir[dev] = dir_name
            if dir_name not in written_bucket_res:
                if is_low:
                    bw, bh = GARMIN_RESOLUTION_BUCKETS[bucket]
                    res_info = _build_bucket_resources(
                        cff,
                        assets,
                        bw,
                        bh,
                        raw_asset_cache=raw_cache,
                        mip=True,
                        palette_colors=16,
                        dither=True,
                        omit_backdrop=True,
                        disabled_layers=unified_disabled,
                        static_animations=unified_static_anim,
                    )
                else:
                    res_info = profiles[dev]["_res"]
                written_bucket_res[dir_name] = res_info
                self._write_bucket_dir(out_dir / dir_name, res_info)

        # 3. Base resources (strings, LauncherIcon, and complication settings if present)
        self._write_base_resources(out_dir / "resources", build, cff)

        # 4. manifest.xml & monkey.jungle
        self._write_manifest(out_dir / "manifest.xml", build, cff, target_devices)
        self._write_monkey_jungle(
            out_dir / "monkey.jungle",
            target_devices,
            dev_resource_dir,
            lowmem_devs=set(lowmem_devs),
        )

        # 5. Monkey C sources (shared source/ + mutually exclusive source-full/ and source-lowmem/)
        ref_res = next(iter(written_bucket_res.values()))
        # Use standard resource map if any standard device exists so all layers are known in source-full
        full_layer_resources = None
        for dev in target_devices:
            if not profiles[dev]["low_memory_mode"]:
                full_layer_resources = profiles[dev]["_res"]["layer_resources"]
                break
        if full_layer_resources is None:
            bw, bh = GARMIN_RESOLUTION_BUCKETS[active_buckets[0]]
            full_layer_resources = _build_bucket_resources(
                cff,
                assets,
                bw,
                bh,
                raw_asset_cache=raw_cache,
                mip=(GARMIN_DEVICES[target_devices[0]]["screen_type"] == "mip"),
                palette_colors=GARMIN_DEVICES[target_devices[0]]["palette_colors"],
                dither=GARMIN_DEVICES[target_devices[0]]["dither"],
            )["layer_resources"]

        self._write_sources(
            out_dir,
            cff,
            aod_cfg,
            full_layer_resources,
            ref_res["layer_to_font"],
            warnings,
            has_lowmem=bool(lowmem_devs),
            lowmem_disabled=unified_disabled,
            lowmem_static_anim=unified_static_anim,
        )

        # 6. Memory budget warnings & AOD lit-pixel ratio check
        for dev_id, dev_diag in devices_diag.items():
            if dev_diag["low_memory_mode"]:
                warnings.append(
                    f"Low-memory simplified rendering enabled on {dev_id}: "
                    f"palette={dev_diag['palette_colors']} colors, omitted theme_backdrop, "
                    f"disabled_layers={dev_diag['disabled_layers']}"
                )
            if dev_diag["status"] == "warning":
                warnings.append(
                    f"Memory budget warning on {dev_id}: {dev_diag['estimated_bytes']} / {dev_diag['limit_bytes']} B ({dev_diag['ratio']:.1%})"
                )

        has_amoled = any(
            GARMIN_DEVICES[d]["screen_type"] == "amoled" for d in target_devices
        )
        if aod_cfg.get("enabled", True):
            from apps.studio.render import render

            aod_img, _, _ = render(
                revision, clock="08:08", date="28", inspect=False, aod=True
            )
            aod_ratio = round(
                aod_on_pixel_ratio(aod_img, GARMIN_CANVAS_REF, GARMIN_CANVAS_REF), 4
            )
        else:
            aod_ratio = 0.0

        if has_amoled and aod_cfg.get("enabled", True):
            target_cap = aod_cfg.get("maxOnPixelRatio", GARMIN_MAX_AOD_ON_PIXEL_RATIO)
            if target_cap < aod_ratio <= GARMIN_MAX_AOD_ON_PIXEL_RATIO:
                warnings.append(
                    f"AOD on-pixel ratio {aod_ratio:.4f} exceeds target maxOnPixelRatio {target_cap:.4f}"
                )

        diagnostics = {
            "package_name": build.package_name or "",
            "target_devices": target_devices,
            "buckets": active_buckets,
            "aod_on_pixel_ratio": aod_ratio,
            "devices": devices_diag,
            "warnings": warnings,
        }

        if any(d["status"] == "error" for d in devices_diag.values()):
            diagnostics["error"] = "memory_budget_exceeded"
            raise BuildError("memory_budget_exceeded", diagnostics)

        if (
            has_amoled
            and aod_cfg.get("enabled", True)
            and aod_ratio > GARMIN_MAX_AOD_ON_PIXEL_RATIO
        ):
            diagnostics["error"] = "aod_on_pixel_ratio_exceeded"
            raise BuildError("aod_on_pixel_ratio_exceeded", diagnostics)

        return diagnostics

    def _write_base_resources(self, res_dir: Path, build, cff):
        strings_dir = res_dir / "strings"
        drawables_dir = res_dir / "drawables"
        strings_dir.mkdir(parents=True, exist_ok=True)
        drawables_dir.mkdir(parents=True, exist_ok=True)

        app_name = _sanitize_xml_text(build.project.name or "Coowatch Face") or "Coowatch Face"
        strings_root = ET.Element("strings")
        s_el = ET.SubElement(strings_root, "string", id="AppName")
        s_el.text = app_name

        comp_layers = [l for l in cff.get("layers", []) if l["type"] == "complication"]
        if comp_layers:
            for sid, label in (
                ("CompOptBattery", "Battery"),
                ("CompOptSteps", "Steps"),
                ("CompOptHeartRate", "Heart Rate"),
                ("CompOptWeather", "Weather"),
                ("CompOptCalories", "Calories"),
                ("CompOptEmpty", "Off"),
            ):
                opt_el = ET.SubElement(strings_root, "string", id=sid)
                opt_el.text = label

            settings_dir = res_dir / "settings"
            settings_dir.mkdir(parents=True, exist_ok=True)
            props_root = ET.Element("properties")
            settings_root = ET.Element("settings")

            comp_prop_keys = _complication_prop_keys(cff)
            for layer in comp_layers:
                prop_id, title_id = comp_prop_keys[layer["id"]]
                title_el = ET.SubElement(strings_root, "string", id=title_id)
                title_el.text = _sanitize_xml_text(layer.get("label") or layer["id"])
                default_val, _ = _COMPLICATION_PROVIDER_TO_OPTION.get(
                    layer.get("defaultProvider", "BATTERY"), (0, "battery_pct")
                )
                prop_el = ET.SubElement(
                    props_root, "property", id=prop_id, type="number"
                )
                prop_el.text = str(default_val)

                setting_el = ET.SubElement(
                    settings_root,
                    "setting",
                    propertyKey=f"@Properties.{prop_id}",
                    title=f"@Strings.{title_id}",
                )
                cfg_el = ET.SubElement(setting_el, "settingConfig", type="list")
                for val, sid in (
                    ("0", "CompOptBattery"),
                    ("1", "CompOptSteps"),
                    ("2", "CompOptHeartRate"),
                    ("3", "CompOptWeather"),
                    ("4", "CompOptCalories"),
                    ("5", "CompOptEmpty"),
                ):
                    entry_el = ET.SubElement(cfg_el, "listEntry", value=val)
                    entry_el.text = f"@Strings.{sid}"

            p_tree = ET.ElementTree(props_root)
            ET.indent(p_tree, space="  ")
            p_tree.write(
                settings_dir / "properties.xml", encoding="utf-8", xml_declaration=True
            )
            st_tree = ET.ElementTree(settings_root)
            ET.indent(st_tree, space="  ")
            st_tree.write(
                settings_dir / "settings.xml", encoding="utf-8", xml_declaration=True
            )

        s_tree = ET.ElementTree(strings_root)
        ET.indent(s_tree, space="  ")
        s_tree.write(strings_dir / "strings.xml", encoding="utf-8", xml_declaration=True)

        icon_bytes = _launcher_icon_png(cff.get("theme", "tide"))
        (drawables_dir / "launcher_icon.png").write_bytes(icon_bytes)
        drawables_root = ET.Element("drawables")
        ET.SubElement(
            drawables_root,
            "bitmap",
            id="LauncherIcon",
            filename="launcher_icon.png",
        )
        d_tree = ET.ElementTree(drawables_root)
        ET.indent(d_tree, space="  ")
        d_tree.write(drawables_dir / "drawables.xml", encoding="utf-8", xml_declaration=True)

    def _write_bucket_dir(self, bucket_dir: Path, res_info):
        drawables_dir = bucket_dir / "drawables"
        drawables_dir.mkdir(parents=True, exist_ok=True)

        drawables_root = ET.Element("drawables")
        for res_id, filename, raw_bytes in res_info["drawables"]:
            (drawables_dir / filename).write_bytes(raw_bytes)
            ET.SubElement(drawables_root, "bitmap", id=res_id, filename=filename)
        d_tree = ET.ElementTree(drawables_root)
        ET.indent(d_tree, space="  ")
        d_tree.write(drawables_dir / "drawables.xml", encoding="utf-8", xml_declaration=True)

        if res_info["fonts_files"]:
            fonts_dir = bucket_dir / "fonts"
            fonts_dir.mkdir(parents=True, exist_ok=True)
            fonts_root = ET.Element("fonts")
            for font_id, fnt_bytes, png_bytes in res_info["fonts_files"]:
                (fonts_dir / f"{font_id}.fnt").write_bytes(fnt_bytes)
                (fonts_dir / f"{font_id}.png").write_bytes(png_bytes)
                ET.SubElement(
                    fonts_root,
                    "font",
                    id=font_id,
                    filename=f"{font_id}.fnt",
                    antialias="true",
                )
            f_tree = ET.ElementTree(fonts_root)
            ET.indent(f_tree, space="  ")
            f_tree.write(fonts_dir / "fonts.xml", encoding="utf-8", xml_declaration=True)

    def _write_manifest(self, dest: Path, build, cff, target_devices):
        ET.register_namespace("iq", IQ_NS)

        def iq(tag):
            return f"{{{IQ_NS}}}{tag}"

        app_id = uuid.uuid5(
            uuid.NAMESPACE_DNS, f"coowatch-ciq-{build.project.public_id}"
        ).hex
        version = _sanitize_xml_text(
            build.version_name or f"1.0.{build.revision.seq}"
        ) or "1.0.0"

        manifest = ET.Element(iq("manifest"), {"version": "3"})
        app = ET.SubElement(
            manifest,
            iq("application"),
            {
                "entry": "CoowatchApp",
                "id": app_id,
                "launcherIcon": "@Drawables.LauncherIcon",
                "minSdkVersion": "3.4.0",
                "name": "@Strings.AppName",
                "type": "watchface",
                "version": version,
            },
        )
        products = ET.SubElement(app, iq("products"))
        for dev in target_devices:
            ET.SubElement(products, iq("product"), {"id": dev})

        perms = ET.SubElement(app, iq("permissions"))
        needs_sensor_history = False
        for layer in cff.get("layers", []):
            if layer.get("binding") in ("heart_rate", "body_battery"):
                needs_sensor_history = True
            if layer.get("fallback") in ("heart_rate", "body_battery"):
                needs_sensor_history = True
            if layer.get("type") == "complication":
                needs_sensor_history = True
            if layer.get("expression"):
                used_vars = extract_expression_variables(layer["expression"])
                if used_vars & {"heart_rate", "body_battery"}:
                    needs_sensor_history = True
        if needs_sensor_history:
            ET.SubElement(perms, iq("uses-permission"), {"id": "SensorHistory"})

        ET.SubElement(app, iq("languages"))

        tree = ET.ElementTree(manifest)
        ET.indent(tree, space="  ")
        tree.write(dest, encoding="utf-8", xml_declaration=True)

    def _write_monkey_jungle(
        self, dest: Path, target_devices, dev_resource_dir, *, lowmem_devs
    ):
        lines = [
            "project.manifest = manifest.xml",
            "base.sourcePath = source;source-full",
            "base.resourcePath = resources",
        ]
        for dev in target_devices:
            if dev in lowmem_devs:
                lines.append(f"{dev}.sourcePath = source;source-lowmem")
            res_dir_name = dev_resource_dir[dev]
            lines.append(f"{dev}.resourcePath = $({dev}.resourcePath);{res_dir_name}")
        dest.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _write_sources(
        self,
        out_dir: Path,
        cff,
        aod_cfg,
        layer_resources,
        layer_to_font,
        warnings,
        *,
        has_lowmem=False,
        lowmem_disabled=None,
        lowmem_static_anim=None,
    ):
        source_dir = out_dir / "source"
        source_full_dir = out_dir / "source-full"
        source_dir.mkdir(parents=True, exist_ok=True)
        source_full_dir.mkdir(parents=True, exist_ok=True)

        (source_dir / "CoowatchApp.mc").write_text(
            self._render_app_mc(), encoding="utf-8"
        )
        (source_dir / "CoowatchView.mc").write_text(
            self._render_view_mc(cff, aod_cfg, layer_resources, layer_to_font, warnings),
            encoding="utf-8",
        )
        (source_full_dir / "CoowatchLayerHelper.mc").write_text(
            self._render_layer_helper_mc(
                cff,
                layer_resources,
                low_memory=False,
            ),
            encoding="utf-8",
        )
        if has_lowmem:
            source_lowmem_dir = out_dir / "source-lowmem"
            source_lowmem_dir.mkdir(parents=True, exist_ok=True)
            (source_lowmem_dir / "CoowatchLayerHelper.mc").write_text(
                self._render_layer_helper_mc(
                    cff,
                    layer_resources,
                    low_memory=True,
                    disabled_layers=lowmem_disabled or set(),
                    static_animations=lowmem_static_anim or set(),
                ),
                encoding="utf-8",
            )

    def _render_app_mc(self):
        return """using Toybox.Application;
using Toybox.WatchUi;

class CoowatchApp extends Application.AppBase {
    function initialize() {
        AppBase.initialize();
    }

    function onStart(state) {
    }

    function onStop(state) {
    }

    function getInitialView() {
        return [ new CoowatchView() ];
    }
}
"""

    def _render_layer_helper_mc(
        self,
        cff,
        layer_resources,
        *,
        low_memory=False,
        disabled_layers=None,
        static_animations=None,
    ):
        disabled_layers = set(disabled_layers or ())
        static_animations = set(static_animations or ())
        layers = cff.get("layers", [])
        theme_name = cff.get("theme", "tide")
        theme_bg = _mc_color(PALETTES.get(theme_name, PALETTES["tide"])[0], "#031637")

        image_layers = [
            l
            for l in layers
            if l["type"] == "image" and not (low_memory and l["id"] in disabled_layers)
        ]
        anim_layers = [
            l
            for l in layers
            if l["type"] == "animation" and not (low_memory and l["id"] in disabled_layers)
        ]

        lines = [
            "using Toybox.WatchUi;",
            "using Toybox.Graphics;",
            "",
            "class CoowatchLayerHelper {",
            "    private var _bgBitmap = null;",
        ]
        for layer in image_layers:
            rname = layer_resources[layer["id"]]
            lines.append(f"    private var _img_{rname} = null;")
        for layer in anim_layers:
            lid = layer["id"]
            frames = layer_resources[lid]
            count = 1 if (low_memory and lid in static_animations) else len(frames)
            rbase = frames[0].rsplit("_f", 1)[0]
            for fi in range(count):
                lines.append(f"    private var _anim_{rbase}_f{fi} = null;")

        lines.extend(
            [
                "",
                "    function loadResources() {",
            ]
        )
        if not low_memory:
            lines.append(
                "        _bgBitmap = WatchUi.loadResource(Rez.Drawables.theme_backdrop);"
            )
        for layer in image_layers:
            rname = layer_resources[layer["id"]]
            lines.append(
                f"        _img_{rname} = WatchUi.loadResource(Rez.Drawables.{rname});"
            )
        for layer in anim_layers:
            lid = layer["id"]
            frames = layer_resources[lid]
            count = 1 if (low_memory and lid in static_animations) else len(frames)
            rbase = frames[0].rsplit("_f", 1)[0]
            for fi in range(count):
                lines.append(
                    f"        _anim_{rbase}_f{fi} = WatchUi.loadResource(Rez.Drawables.{rbase}_f{fi});"
                )
        lines.extend(
            [
                "    }",
                "",
                "    function drawBackdrop(dc, w, h) {",
            ]
        )
        if low_memory:
            lines.extend(
                [
                    f"        dc.setColor({theme_bg}, {theme_bg});",
                    "        dc.clear();",
                ]
            )
        else:
            lines.extend(
                [
                    "        if (_bgBitmap != null) {",
                    "            dc.drawBitmap(0, 0, _bgBitmap);",
                    "        }",
                ]
            )
        lines.extend(
            [
                "    }",
                "",
                "    function drawImageLayer(dc, layerKey, ax, ay, w, h, shiftX, shiftY) {",
            ]
        )
        for idx, layer in enumerate(image_layers):
            rname = layer_resources[layer["id"]]
            cond = "if" if idx == 0 else "} else if"
            lines.extend(
                [
                    f"        {cond} (layerKey == :{rname}) {{",
                    f"            if (_img_{rname} != null) {{",
                    f"                var bw = _img_{rname}.getWidth();",
                    f"                var bh = _img_{rname}.getHeight();",
                    f"                dc.drawBitmap((ax * w - bw / 2.0 + shiftX).toNumber(), (ay * h - bh / 2.0 + shiftY).toNumber(), _img_{rname});",
                    "            }",
                ]
            )
        if image_layers:
            lines.append("        }")
        lines.extend(
            [
                "    }",
                "",
                "    function drawAnimationLayer(dc, layerKey, ax, ay, w, h, sec, fps, isSleeping) {",
            ]
        )
        for idx, layer in enumerate(anim_layers):
            lid = layer["id"]
            frames = layer_resources[lid]
            rbase = frames[0].rsplit("_f", 1)[0]
            count = 1 if (low_memory and lid in static_animations) else len(frames)
            cond = "if" if idx == 0 else "} else if"
            lines.append(f"        {cond} (layerKey == :{rbase}) {{")
            if count == 1:
                lines.append(f"            var bmp = _anim_{rbase}_f0;")
            else:
                lines.extend(
                    [
                        f"            var frameCount = {count};",
                        "            var frameIdx = isSleeping ? 0 : ((sec * fps) % frameCount);",
                        f"            var arr = [{', '.join(f'_anim_{rbase}_f{fi}' for fi in range(count))}];",
                        "            var bmp = arr[frameIdx];",
                    ]
                )
            lines.extend(
                [
                    "            if (bmp != null) {",
                    "                var bw = bmp.getWidth();",
                    "                var bh = bmp.getHeight();",
                    "                dc.drawBitmap((ax * w - bw / 2.0).toNumber(), (ay * h - bh / 2.0).toNumber(), bmp);",
                    "            }",
                ]
            )
        if anim_layers:
            lines.append("        }")
        lines.extend(["    }", "}", ""])
        return "\n".join(lines)

    def _render_view_mc(self, cff, aod_cfg, layer_resources, layer_to_font, warnings):
        layers = cff.get("layers", [])
        aod_enabled = bool(aod_cfg.get("enabled", True))
        pixel_shift = bool(aod_cfg.get("pixelShift", True))
        dim_color = aod_cfg.get("dimColor") or "#8A8A8A"
        has_text = any(
            l["type"] in ("time", "date", "metric", "complication") for l in layers
        )

        font_ids = list(dict.fromkeys(layer_to_font.values()))
        comp_prop_keys = _complication_prop_keys(cff)

        lines = [
            "using Toybox.Application;",
            "using Toybox.WatchUi;",
            "using Toybox.Graphics;",
            "using Toybox.System;",
            "using Toybox.Time;",
            "using Toybox.Time.Gregorian;",
            "using Toybox.Lang;",
            "using Toybox.Math;",
            "",
            "class CoowatchView extends WatchUi.WatchFace {",
            "    private var _isSleeping = false;",
            "    private var _layerHelper = null;",
        ]
        if has_text:
            for fid in font_ids:
                lines.append(f"    private var _{fid} = null;")

        lines.extend(
            [
                "",
                "    function initialize() {",
                "        WatchFace.initialize();",
                "        _layerHelper = new CoowatchLayerHelper();",
                "    }",
                "",
                "    function onLayout(dc) {",
                "        _layerHelper.loadResources();",
            ]
        )
        if has_text:
            for fid in font_ids:
                lines.append(
                    f"        _{fid} = WatchUi.loadResource(Rez.Fonts.{fid});"
                )
        lines.extend(
            [
                "    }",
                "",
                "    function onEnterSleep() {",
                "        _isSleeping = true;",
                "        WatchUi.requestUpdate();",
                "    }",
                "",
                "    function onExitSleep() {",
                "        _isSleeping = false;",
                "        WatchUi.requestUpdate();",
                "    }",
                "",
                "    function onUpdate(dc) {",
                "        var w = dc.getWidth();",
                "        var h = dc.getHeight();",
                "        if (dc has :setAntiAlias) {",
                "            dc.setAntiAlias(true);",
                "        }",
                "        var clockTime = System.getClockTime();",
                "        var sysSettings = System.getDeviceSettings();",
                "        var burnIn = (sysSettings has :requiresBurnInProtection) ? sysSettings.requiresBurnInProtection : false;",
                "        var shiftX = 0;",
                "        var shiftY = 0;",
            ]
        )

        # Render active / MIP-sleep / AMOLED-AOD branches cleanly
        active_lines = []
        mip_sleep_lines = []
        aod_lines = []
        for idx, layer in enumerate(layers):
            ltype = layer["type"]
            if ltype == "complication":
                warnings.append(
                    f"Complication '{layer['id']}' mapped to Garmin App Properties configurable slot."
                )
                raw_provider = layer.get("defaultProvider", "BATTERY")
                if raw_provider in ("DATE", "NEXT_EVENT"):
                    _, mapped_binding = _COMPLICATION_PROVIDER_TO_OPTION[raw_provider]
                    warnings.append(
                        f"Complication '{layer['id']}' defaultProvider '{raw_provider}' has no direct Garmin slot option; mapped to '{mapped_binding}'."
                    )
            elif ltype == "animation" and aod_enabled and layer.get("aodVisible") is True:
                warnings.append(
                    f"Layer '{layer['id']}': animation is paused/hidden in Garmin AMOLED AOD."
                )
            active_lines.extend(
                self._emit_layer_mc(
                    idx,
                    layer,
                    aod=False,
                    sleeping=False,
                    dim_color=dim_color,
                    layer_resources=layer_resources,
                    layer_to_font=layer_to_font,
                    warnings=warnings,
                    comp_prop_keys=comp_prop_keys,
                )
            )
            if not (ltype == "hand" and layer.get("unit") == "second"):
                mip_sleep_lines.extend(
                    self._emit_layer_mc(
                        idx,
                        layer,
                        aod=False,
                        sleeping=True,
                        dim_color=dim_color,
                        layer_resources=layer_resources,
                        layer_to_font=layer_to_font,
                        warnings=None,
                        comp_prop_keys=comp_prop_keys,
                    )
                )
            aod_visible = (
                aod_enabled
                and layer.get("aodVisible") is True
                and layer.get("aodStyle", "keep") != "hide"
                and not (ltype == "hand" and layer.get("unit") == "second")
                and ltype != "animation"
            )
            if aod_visible:
                aod_lines.extend(
                    self._emit_layer_mc(
                        idx,
                        layer,
                        aod=True,
                        sleeping=True,
                        dim_color=dim_color,
                        layer_resources=layer_resources,
                        layer_to_font=layer_to_font,
                        warnings=None,
                        comp_prop_keys=comp_prop_keys,
                    )
                )

        lines.extend(
            [
                "        if (_isSleeping) {",
                "            if (burnIn) {",
                "                dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);",
                "                dc.clear();",
            ]
        )
        if not aod_enabled:
            lines.append("                return;")
        else:
            if pixel_shift:
                lines.extend(
                    [
                        "                shiftX = (clockTime.min % 5) - 2;",
                        "                shiftY = ((clockTime.min / 5) % 5) - 2;",
                    ]
                )
            lines.extend("                " + ln for ln in aod_lines)
        lines.extend(
            [
                "            } else {",
                "                _layerHelper.drawBackdrop(dc, w, h);",
            ]
        )
        lines.extend("                " + ln for ln in mip_sleep_lines)
        lines.extend(
            [
                "            }",
                "        } else {",
                "            _layerHelper.drawBackdrop(dc, w, h);",
            ]
        )
        lines.extend("            " + ln for ln in active_lines)
        lines.append("        }")

        lines.extend(
            [
                "    }",
                "",
                "    private function _drawOutlineText(dc, x, y, font, text, color) {",
                "        dc.setColor(color, Graphics.COLOR_TRANSPARENT);",
                "        dc.drawText(x - 1, y, font, text, Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);",
                "        dc.drawText(x + 1, y, font, text, Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);",
                "        dc.drawText(x, y - 1, font, text, Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);",
                "        dc.drawText(x, y + 1, font, text, Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);",
                "        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_TRANSPARENT);",
                "        dc.drawText(x, y, font, text, Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);",
                "    }",
                "",
                "    private function _readMetric(binding) {",
                "        if (binding == :battery_pct) {",
                "            var stats = System.getSystemStats();",
                "            if (stats != null && stats.battery != null) {",
                "                return stats.battery.toNumber();",
                "            }",
                "        } else if (binding == :steps) {",
                "            if (Toybox has :ActivityMonitor && Toybox.ActivityMonitor has :getInfo) {",
                "                var info = Toybox.ActivityMonitor.getInfo();",
                "                if (info != null && info.steps != null) {",
                "                    return info.steps.toNumber();",
                "                }",
                "            }",
                "        } else if (binding == :calories) {",
                "            if (Toybox has :ActivityMonitor && Toybox.ActivityMonitor has :getInfo) {",
                "                var info = Toybox.ActivityMonitor.getInfo();",
                "                if (info != null && info.calories != null) {",
                "                    return info.calories.toNumber();",
                "                }",
                "            }",
                "        } else if (binding == :heart_rate) {",
                "            if (Toybox has :Activity && Toybox.Activity has :getActivityInfo) {",
                "                var act = Toybox.Activity.getActivityInfo();",
                "                if (act != null && act.currentHeartRate != null) {",
                "                    return act.currentHeartRate.toNumber();",
                "                }",
                "            }",
                "            if (Toybox has :SensorHistory && Toybox.SensorHistory has :getHeartRateHistory) {",
                "                var hrIter = Toybox.SensorHistory.getHeartRateHistory({:period => 1, :order => Toybox.SensorHistory.ORDER_NEWEST_FIRST});",
                "                if (hrIter != null) {",
                "                    var hrSample = hrIter.next();",
                "                    if (hrSample != null && hrSample.data != null) {",
                "                        return hrSample.data.toNumber();",
                "                    }",
                "                }",
                "            }",
                "        } else if (binding == :weather_temp) {",
                "            if (Toybox has :Weather && Toybox.Weather has :getCurrentConditions) {",
                "                var cond = Toybox.Weather.getCurrentConditions();",
                "                if (cond != null && cond.temperature != null) {",
                "                    return cond.temperature.toNumber();",
                "                }",
                "            }",
                "        } else if (binding == :body_battery) {",
                "            if (Toybox has :SensorHistory && Toybox.SensorHistory has :getBodyBatteryHistory) {",
                "                var bbIter = Toybox.SensorHistory.getBodyBatteryHistory({:period => 1, :order => Toybox.SensorHistory.ORDER_NEWEST_FIRST});",
                "                if (bbIter != null) {",
                "                    var bbSample = bbIter.next();",
                "                    if (bbSample != null && bbSample.data != null) {",
                "                        return bbSample.data.toNumber();",
                "                    }",
                "                }",
                "            }",
                "        }",
                "        return null;",
                "    }",
                "",
                "    private function _resolveMetric(primary, fallback) {",
                "        var val = _readMetric(primary);",
                "        if (val == null && fallback != null) {",
                "            val = _readMetric(fallback);",
                "        }",
                "        return val;",
                "    }",
                "",
                "    private function _readComplication(propKey, defaultBinding) {",
                "        var slotChoice = null;",
                "        if (Toybox.Application has :Properties && Toybox.Application.Properties has :getValue) {",
                "            slotChoice = Toybox.Application.Properties.getValue(propKey);",
                "        }",
                "        var binding = defaultBinding;",
                "        if (slotChoice == 0) { binding = :battery_pct; }",
                "        else if (slotChoice == 1) { binding = :steps; }",
                "        else if (slotChoice == 2) { binding = :heart_rate; }",
                "        else if (slotChoice == 3) { binding = :weather_temp; }",
                "        else if (slotChoice == 4) { binding = :calories; }",
                '        else if (slotChoice == 5) { return "--"; }',
                "        var val = _readMetric(binding);",
                "        if (val == null && binding != defaultBinding) {",
                "            val = _readMetric(defaultBinding);",
                "        }",
                '        return (val != null) ? val.toString() : "--";',
                "    }",
                "",
                "    private function _readExprVar(sym, fallback) {",
                "        if (sym == :hour) { return System.getClockTime().hour.toFloat(); }",
                "        if (sym == :minute) { return System.getClockTime().min.toFloat(); }",
                "        if (sym == :second) { return System.getClockTime().sec.toFloat(); }",
                "        if (sym == :day) {",
                "            var dInfo = Gregorian.info(Time.now(), Time.FORMAT_SHORT);",
                "            return dInfo.day.toFloat();",
                "        }",
                "        var v = _resolveMetric(sym, fallback);",
                "        return (v != null) ? v.toFloat() : 0.0;",
                "    }",
                "",
                "    private function _safeDiv(a, b) {",
                "        var fb = b.toFloat();",
                "        if (fb == 0.0) { return 0.0; }",
                "        return a.toFloat() / fb;",
                "    }",
                "",
                "    private function _safeMod(a, b) {",
                "        var nb = b.toNumber();",
                "        if (nb == 0) { return 0.0; }",
                "        return (a.toNumber() % nb).toFloat();",
                "    }",
                "",
                "    private function _exprMin(a, b) { return (a < b) ? a.toFloat() : b.toFloat(); }",
                "    private function _exprMax(a, b) { return (a > b) ? a.toFloat() : b.toFloat(); }",
                "    private function _exprClamp(x, lo, hi) { return (x < lo) ? lo.toFloat() : ((x > hi) ? hi.toFloat() : x.toFloat()); }",
                "    private function _exprRound(x) { return Math.round(x).toFloat(); }",
                "    private function _exprAbs(x) { return (x < 0) ? (-x).toFloat() : x.toFloat(); }",
                "}",
            ]
        )
        return "\n".join(lines) + "\n"

    def _layer_aod_paint(self, layer, dim_color, aod):
        base = layer.get("color", "#FFFFFF")
        if not aod:
            return _mc_color(base), False
        style = layer.get("aodStyle", "keep")
        if style == "keep":
            return _mc_color(layer.get("aodColor") or base), False
        chosen = layer.get("aodColor") or dim_color or "#8A8A8A"
        if style == "dim":
            return _mc_color(_dim_hex(chosen, 0.65)), False
        return _mc_color(chosen), True

    def _emit_layer_mc(
        self,
        idx,
        layer,
        *,
        aod,
        sleeping=False,
        dim_color,
        layer_resources,
        layer_to_font,
        warnings=None,
        comp_prop_keys=None,
    ):
        ltype = layer["type"]
        ax, ay = layer["anchor"]
        out = []
        if ltype == "image":
            rname = layer_resources[layer["id"]]
            out.append(
                f"_layerHelper.drawImageLayer(dc, :{rname}, {ax:.6f}, {ay:.6f}, w, h, shiftX, shiftY);"
            )
            return out

        if ltype == "animation":
            frames = layer_resources[layer["id"]]
            rbase = frames[0].rsplit("_f", 1)[0]
            fps = max(1, int(layer.get("fps", 4)))
            sleep_arg = "true" if sleeping else "false"
            out.append(
                f"_layerHelper.drawAnimationLayer(dc, :{rbase}, {ax:.6f}, {ay:.6f}, w, h, clockTime.sec, {fps}, {sleep_arg});"
            )
            return out

        color_hex, is_outline = self._layer_aod_paint(layer, dim_color, aod)
        if ltype == "time":
            fid = layer_to_font[layer["id"]]
            fmt = layer.get("format", "HH:mm")
            if (aod or sleeping) and fmt == "HH:mm:ss":
                fmt = "HH:mm"
            if fmt == "HH:mm:ss":
                out.append(
                    f'var str_{idx} = Lang.format("$1$:$2$:$3$", [clockTime.hour.format("%02d"), clockTime.min.format("%02d"), clockTime.sec.format("%02d")]);'
                )
            elif fmt == "hh:mm":
                out.extend(
                    [
                        f"var h12_{idx} = clockTime.hour % 12;",
                        f"if (h12_{idx} == 0) {{ h12_{idx} = 12; }}",
                        f'var str_{idx} = Lang.format("$1$:$2$", [h12_{idx}.format("%02d"), clockTime.min.format("%02d")]);',
                    ]
                )
            else:
                out.append(
                    f'var str_{idx} = Lang.format("$1$:$2$", [clockTime.hour.format("%02d"), clockTime.min.format("%02d")]);'
                )
            out.extend(self._draw_text_mc(idx, ax, ay, fid, f"str_{idx}", color_hex, is_outline))
            return out

        if ltype == "date":
            fid = layer_to_font[layer["id"]]
            fmt = layer.get("format", "dd")
            if fmt == "yyyy-MM-dd":
                out.extend(
                    [
                        f"var dInfo_{idx} = Gregorian.info(Time.now(), Time.FORMAT_SHORT);",
                        f'var str_{idx} = Lang.format("$1$-$2$-$3$", [dInfo_{idx}.year.format("%04d"), dInfo_{idx}.month.format("%02d"), dInfo_{idx}.day.format("%02d")]);',
                    ]
                )
            elif fmt == "MM-dd":
                out.extend(
                    [
                        f"var dInfo_{idx} = Gregorian.info(Time.now(), Time.FORMAT_SHORT);",
                        f'var str_{idx} = Lang.format("$1$-$2$", [dInfo_{idx}.month.format("%02d"), dInfo_{idx}.day.format("%02d")]);',
                    ]
                )
            elif fmt == "EEE dd":
                out.extend(
                    [
                        f"var dInfo_{idx} = Gregorian.info(Time.now(), Time.FORMAT_MEDIUM);",
                        f'var str_{idx} = Lang.format("$1$ $2$", [dInfo_{idx}.day_of_week.toUpper(), dInfo_{idx}.day.format("%02d")]);',
                    ]
                )
            else:
                out.extend(
                    [
                        f"var dInfo_{idx} = Gregorian.info(Time.now(), Time.FORMAT_SHORT);",
                        f'var str_{idx} = dInfo_{idx}.day.format("%02d");',
                    ]
                )
            out.extend(self._draw_text_mc(idx, ax, ay, fid, f"str_{idx}", color_hex, is_outline))
            return out

        if ltype == "complication":
            fid = layer_to_font[layer["id"]]
            if comp_prop_keys and layer["id"] in comp_prop_keys:
                prop_key = comp_prop_keys[layer["id"]][0]
            else:
                clean_id = re.sub(r"[^a-zA-Z0-9_]+", "_", layer["id"]).strip("_") or "slot"
                prop_key = f"comp_{clean_id}"
            _, default_binding = _COMPLICATION_PROVIDER_TO_OPTION.get(
                layer.get("defaultProvider", "BATTERY"), (0, "battery_pct")
            )
            out.append(
                f'var str_{idx} = _readComplication({_mc_str(prop_key)}, :{default_binding});'
            )
            out.extend(self._draw_text_mc(idx, ax, ay, fid, f"str_{idx}", color_hex, is_outline))
            return out

        if ltype == "metric":
            fid = layer_to_font[layer["id"]]
            binding = layer["binding"]
            fb = layer.get("fallback")
            fb_sym = f":{fb}" if fb and fb != "none" else "null"
            tpl = layer.get("template") or DEFAULT_METRIC_TEMPLATES.get(binding, "{value}")
            if layer.get("expression"):
                mc_expr, _ = compile_expression_garmin(
                    layer["expression"],
                    fallback=fb or "battery_pct",
                    layer_id=layer["id"],
                    warnings=warnings,
                )
                out.extend(
                    [
                        f"var eval_{idx} = {mc_expr};",
                        f"var val_{idx} = (eval_{idx} == eval_{idx}.toNumber().toFloat()) ? eval_{idx}.toNumber() : eval_{idx};",
                    ]
                )
            else:
                out.append(f"var val_{idx} = _resolveMetric(:{binding}, {fb_sym});")
            out.append(f'var str_{idx} = "--";')
            out.append(f"if (val_{idx} != null) {{")
            if "{value}" in tpl:
                parts = tpl.split("{value}")
                expr = " + ".join(
                    p_expr
                    for p_expr in self._interleave_template(parts, f"val_{idx}.toString()")
                )
                out.append(f"    str_{idx} = {expr};")
            else:
                out.append(f"    str_{idx} = {_mc_str(tpl)};")
            out.append("}")
            out.extend(self._draw_text_mc(idx, ax, ay, fid, f"str_{idx}", color_hex, is_outline))
            return out

        if ltype == "hand":
            unit = layer["unit"]
            length = layer["length"]
            width = layer["width"]
            pivot_r = layer.get("pivotRadius", 0.0)
            if unit == "hour":
                deg_expr = "((clockTime.hour % 12) + clockTime.min / 60.0) * 30.0"
            elif unit == "minute":
                deg_expr = (
                    "(clockTime.min) * 6.0"
                    if (aod or sleeping)
                    else "(clockTime.min + clockTime.sec / 60.0) * 6.0"
                )
            else:
                deg_expr = "clockTime.sec * 6.0"
            out.extend(
                [
                    f"var rad_{idx} = ({deg_expr} - 90.0) * Math.PI / 180.0;",
                    f"var hx_{idx} = {ax:.6f} * w + shiftX;",
                    f"var hy_{idx} = {ay:.6f} * h + shiftY;",
                    f"var len_{idx} = {length:.6f} * w;",
                    f"var hw_{idx} = ({width:.6f} * w) / 2.0;",
                    f"if (hw_{idx} < 1.0) {{ hw_{idx} = 1.0; }}",
                    f"var cos_{idx} = Math.cos(rad_{idx});",
                    f"var sin_{idx} = Math.sin(rad_{idx});",
                    f"var nx_{idx} = -sin_{idx} * hw_{idx};",
                    f"var ny_{idx} = cos_{idx} * hw_{idx};",
                    f"var ex_{idx} = hx_{idx} + len_{idx} * cos_{idx};",
                    f"var ey_{idx} = hy_{idx} + len_{idx} * sin_{idx};",
                    f"var poly_{idx} = [",
                    f"    [(hx_{idx} - nx_{idx}).toNumber(), (hy_{idx} - ny_{idx}).toNumber()],",
                    f"    [(ex_{idx} - nx_{idx} * 0.65).toNumber(), (ey_{idx} - ny_{idx} * 0.65).toNumber()],",
                    f"    [(ex_{idx} + nx_{idx} * 0.65).toNumber(), (ey_{idx} + ny_{idx} * 0.65).toNumber()],",
                    f"    [(hx_{idx} + nx_{idx}).toNumber(), (hy_{idx} + ny_{idx}).toNumber()]",
                    "];",
                    f"dc.setColor({color_hex}, Graphics.COLOR_TRANSPARENT);",
                ]
            )
            if is_outline:
                out.extend(
                    [
                        "dc.setPenWidth(1);",
                        f"dc.drawLine(poly_{idx}[0][0], poly_{idx}[0][1], poly_{idx}[1][0], poly_{idx}[1][1]);",
                        f"dc.drawLine(poly_{idx}[1][0], poly_{idx}[1][1], poly_{idx}[2][0], poly_{idx}[2][1]);",
                        f"dc.drawLine(poly_{idx}[2][0], poly_{idx}[2][1], poly_{idx}[3][0], poly_{idx}[3][1]);",
                        f"dc.drawLine(poly_{idx}[3][0], poly_{idx}[3][1], poly_{idx}[0][0], poly_{idx}[0][1]);",
                    ]
                )
            else:
                out.append(f"dc.fillPolygon(poly_{idx});")
            if pivot_r > 0:
                out.extend(
                    [
                        f"var pr_{idx} = ({pivot_r:.6f} * w).toNumber();",
                        f"if (pr_{idx} > 0) {{",
                        f"    dc.{'drawCircle' if is_outline else 'fillCircle'}(hx_{idx}.toNumber(), hy_{idx}.toNumber(), pr_{idx});",
                        "}",
                    ]
                )
            return out

        if ltype == "arc":
            radius = layer["radius"]
            stroke = layer["stroke"]
            start_angle = layer["startAngle"]
            sweep_angle = layer["sweepAngle"]
            binding = layer["binding"]
            fb = layer.get("fallback")
            fb_sym = f":{fb}" if fb and fb != "none" else "null"
            goal = layer.get("goal") or METRIC_DEFAULT_GOALS.get(binding, 100)
            direction = (
                "Graphics.ARC_CLOCKWISE"
                if sweep_angle >= 0
                else "Graphics.ARC_COUNTER_CLOCKWISE"
            )
            start_ciq = (90 - round(start_angle)) % 360
            end_ciq = (90 - round(start_angle + sweep_angle)) % 360

            out.extend(
                [
                    f"var acx_{idx} = ({ax:.6f} * w + shiftX).toNumber();",
                    f"var acy_{idx} = ({ay:.6f} * h + shiftY).toNumber();",
                    f"var ar_{idx} = ({radius:.6f} * w).toNumber();",
                    f"var sw_{idx} = ({stroke:.6f} * w).toNumber();",
                    f"if (sw_{idx} < 1) {{ sw_{idx} = 1; }}",
                ]
            )
            if layer.get("trackColor") and not is_outline:
                t_col = (
                    _mc_color(_dim_hex(layer["trackColor"], 0.65))
                    if aod and layer.get("aodStyle") == "dim"
                    else _mc_color(layer["trackColor"])
                )
                if abs(sweep_angle) >= 360 or (
                    abs(sweep_angle) >= 0.5 and start_ciq == end_ciq
                ):
                    out.extend(
                        [
                            f"dc.setColor({t_col}, Graphics.COLOR_TRANSPARENT);",
                            f"dc.setPenWidth(sw_{idx});",
                            f"dc.drawCircle(acx_{idx}, acy_{idx}, ar_{idx});",
                        ]
                    )
                elif abs(sweep_angle) >= 0.5:
                    out.extend(
                        [
                            f"dc.setColor({t_col}, Graphics.COLOR_TRANSPARENT);",
                            f"dc.setPenWidth(sw_{idx});",
                            f"dc.drawArc(acx_{idx}, acy_{idx}, ar_{idx}, {direction}, {start_ciq}, {end_ciq});",
                        ]
                    )
            if layer.get("expression"):
                mc_expr, _ = compile_expression_garmin(
                    layer["expression"],
                    fallback=fb or "battery_pct",
                    layer_id=layer["id"],
                    warnings=warnings,
                )
                out.append(f"var aval_{idx} = {mc_expr};")
            else:
                out.append(f"var aval_{idx} = _resolveMetric(:{binding}, {fb_sym});")
            out.extend(
                [
                    f"var aratio_{idx} = (aval_{idx} != null) ? (aval_{idx}.toFloat() / {float(goal):.4f}) : 0.0;",
                    f"if (aratio_{idx} < 0.0) {{ aratio_{idx} = 0.0; }}",
                    f"if (aratio_{idx} > 1.0) {{ aratio_{idx} = 1.0; }}",
                    f"var fgSweep_{idx} = {float(sweep_angle):.4f} * aratio_{idx};",
                    f"var absFgSweep_{idx} = (fgSweep_{idx} < 0.0) ? -fgSweep_{idx} : fgSweep_{idx};",
                    f"if (aratio_{idx} > 0.0 && absFgSweep_{idx} >= 0.5) {{",
                    f"    var fgPen_{idx} = sw_{idx};",
                ]
            )
            if is_outline:
                out.append(
                    f"    fgPen_{idx} = (sw_{idx} / 3).toNumber(); if (fgPen_{idx} < 1) {{ fgPen_{idx} = 1; }}"
                )
            out.extend(
                [
                    f"    dc.setColor({color_hex}, Graphics.COLOR_TRANSPARENT);",
                    f"    dc.setPenWidth(fgPen_{idx});",
                    f"    var fgEnd_{idx} = (((90.0 - ({float(start_angle):.4f} + fgSweep_{idx})).toNumber()) % 360 + 360) % 360;",
                    f"    if (absFgSweep_{idx} >= 360.0 || (absFgSweep_{idx} >= 1.0 && fgEnd_{idx} == {start_ciq})) {{",
                    f"        dc.drawCircle(acx_{idx}, acy_{idx}, ar_{idx});",
                    "    } else {",
                    f"        dc.drawArc(acx_{idx}, acy_{idx}, ar_{idx}, {direction}, {start_ciq}, fgEnd_{idx});",
                    "    }",
                    "}",
                ]
            )
            return out

        return out

    def _draw_text_mc(self, idx, ax, ay, fid, var_name, color_hex, is_outline):
        x_expr = f"({ax:.6f} * w + shiftX).toNumber()"
        y_expr = f"({ay:.6f} * h + shiftY).toNumber()"
        if is_outline:
            return [
                f"if (_{fid} != null) {{",
                f"    _drawOutlineText(dc, {x_expr}, {y_expr}, _{fid}, {var_name}, {color_hex});",
                "}",
            ]
        return [
            f"if (_{fid} != null) {{",
            f"    dc.setColor({color_hex}, Graphics.COLOR_TRANSPARENT);",
            f"    dc.drawText({x_expr}, {y_expr}, _{fid}, {var_name}, Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);",
            "}",
        ]

    def _interleave_template(self, parts, val_expr):
        tokens = []
        for i, part in enumerate(parts):
            if part:
                tokens.append(_mc_str(part))
            if i < len(parts) - 1:
                tokens.append(val_expr)
        return tokens or [val_expr]
