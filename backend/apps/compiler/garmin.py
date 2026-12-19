import hashlib
import io
import math
import re
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFont, ImageOps

from apps.studio.render import aod_on_pixel_ratio, backdrop, read_asset

from .wearos import BuildError, DEFAULT_ARC_GOALS, DEFAULT_METRIC_TEMPLATES, XML_CONTROL_RE

GARMIN_RESOLUTION_BUCKETS = {
    "round-454x454": (454, 454),
    "round-416x416": (416, 416),
    "round-390x390": (390, 390),
}

GARMIN_DEVICES = {
    "fenix847mm": {
        "name": "Garmin fēnix 8 AMOLED (47mm / 51mm)",
        "bucket": "round-454x454",
        "width": 454,
        "height": 454,
        "memory_limit_bytes": 262144,
    },
    "epix2pro47mm": {
        "name": "Garmin epix Pro (Gen 2) 47mm",
        "bucket": "round-454x454",
        "width": 454,
        "height": 454,
        "memory_limit_bytes": 131072,
    },
    "venu3": {
        "name": "Garmin Venu 3",
        "bucket": "round-454x454",
        "width": 454,
        "height": 454,
        "memory_limit_bytes": 131072,
    },
    "fr965": {
        "name": "Garmin Forerunner 965",
        "bucket": "round-454x454",
        "width": 454,
        "height": 454,
        "memory_limit_bytes": 131072,
    },
    "fenix843mm": {
        "name": "Garmin fēnix 8 AMOLED (43mm)",
        "bucket": "round-416x416",
        "width": 416,
        "height": 416,
        "memory_limit_bytes": 262144,
    },
    "fr265": {
        "name": "Garmin Forerunner 265",
        "bucket": "round-416x416",
        "width": 416,
        "height": 416,
        "memory_limit_bytes": 131072,
    },
    "venu2plus": {
        "name": "Garmin Venu 2 Plus",
        "bucket": "round-416x416",
        "width": 416,
        "height": 416,
        "memory_limit_bytes": 98304,
    },
    "venu3s": {
        "name": "Garmin Venu 3S",
        "bucket": "round-390x390",
        "width": 390,
        "height": 390,
        "memory_limit_bytes": 131072,
    },
    "fr265s": {
        "name": "Garmin Forerunner 265S",
        "bucket": "round-390x390",
        "width": 390,
        "height": 390,
        "memory_limit_bytes": 131072,
    },
    "fr165": {
        "name": "Garmin Forerunner 165",
        "bucket": "round-390x390",
        "width": 390,
        "height": 390,
        "memory_limit_bytes": 98304,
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
    default_size = 0.17 if layer["type"] == "time" else 0.07
    return round(float(layer.get("size", default_size)), 6)


def _font_px(layer, bucket_w):
    return max(12, round(_canonical_font_size(layer) * bucket_w * 0.85))


def _layer_charset(layer):
    ltype = layer["type"]
    if ltype == "time":
        return "0123456789:"
    if ltype == "date":
        fmt = layer.get("format", "dd")
        if fmt == "MM-dd":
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
    return ""


def _collect_font_specs(layers, bucket_w):
    """Group text-bearing layers by canonical (font_style, norm_size) for consistent Rez.Fonts IDs."""
    specs = {}
    layer_to_font = {}
    for layer in layers:
        if layer["type"] not in ("time", "date", "metric"):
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


def _build_bucket_resources(cff, assets, bw, bh, raw_asset_cache=None):
    raw_asset_cache = raw_asset_cache if raw_asset_cache is not None else {}
    theme_name = cff.get("theme", "tide")
    theme_png = _encode_palette_png(backdrop(theme_name, bw, bh), colors=64)

    drawables = [("theme_backdrop", "theme_backdrop.png", theme_png)]
    images_meta = []
    layer_resources = {}

    for idx, layer in enumerate(cff.get("layers", [])):
        if layer["type"] != "image":
            continue
        rname = _res_name(idx, layer["id"])
        asset = assets[layer["id"]]
        if asset.public_id not in raw_asset_cache:
            raw_asset_cache[asset.public_id] = read_asset(asset)
        raw_bytes = raw_asset_cache[asset.public_id]
        with Image.open(io.BytesIO(raw_bytes)) as src:
            src = ImageOps.exif_transpose(src)
            src.info.clear()
            iw, ih = src.size
            cx, cy, cw, ch = layer["crop"]
            cropped = src.crop(
                (
                    math.floor(cx * iw),
                    math.floor(cy * ih),
                    math.ceil((cx + cw) * iw),
                    math.ceil((cy + ch) * ih),
                )
            ).convert("RGBA")
        target_dim = max(1, round(layer.get("size", 1) * bw))
        if layer.get("fit") == "contain":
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
        png_bytes = _encode_palette_png(tile, colors=64)
        drawables.append((rname, f"{rname}.png", png_bytes))
        images_meta.append(
            {
                "id": layer["id"],
                "target_dim": target_dim,
                "png_bytes": len(png_bytes),
            }
        )
        layer_resources[layer["id"]] = rname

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
        "backdrop_bytes": len(theme_png),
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


def estimate_garmin_memory(revision, assets, target_devices=None, bucket_resources=None):
    devices = _resolve_target_devices(target_devices)
    cff = revision.cff
    layers = cff.get("layers", [])
    base_vm = 16384 + 512 * len(layers)

    if bucket_resources is None:
        bucket_resources = {}
        raw_cache = {}
        for dev in devices:
            bucket = GARMIN_DEVICES[dev]["bucket"]
            if bucket not in bucket_resources:
                bw, bh = GARMIN_RESOLUTION_BUCKETS[bucket]
                bucket_resources[bucket] = _build_bucket_resources(
                    cff, assets, bw, bh, raw_asset_cache=raw_cache
                )

    result = {}
    for dev in devices:
        spec = GARMIN_DEVICES[dev]
        bucket = spec["bucket"]
        res = bucket_resources[bucket]
        backdrop_bytes = res["backdrop_bytes"]
        image_bytes = sum(
            max(img["png_bytes"], round(img["target_dim"] * img["target_dim"] * 0.20))
            for img in res["images"]
        )
        font_bytes = sum(f["fnt_bytes"] + 2 * f["png_bytes"] for f in res["fonts"])
        estimated_bytes = base_vm + backdrop_bytes + image_bytes + font_bytes
        limit_bytes = spec["memory_limit_bytes"]
        ratio = round(estimated_bytes / limit_bytes, 4)
        if ratio > GARMIN_MEMORY_ERROR_RATIO:
            status = "error"
        elif ratio > GARMIN_MEMORY_WARN_RATIO:
            status = "warning"
        else:
            status = "ok"
        result[dev] = {
            "bucket": bucket,
            "estimated_bytes": estimated_bytes,
            "limit_bytes": limit_bytes,
            "ratio": ratio,
            "status": status,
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

        # 1. Generate per-bucket resources (drawables + subsetted BMFonts)
        bucket_resources = {}
        raw_cache = {}
        for bucket in active_buckets:
            bw, bh = GARMIN_RESOLUTION_BUCKETS[bucket]
            res_info = _build_bucket_resources(
                cff, assets, bw, bh, raw_asset_cache=raw_cache
            )
            bucket_resources[bucket] = res_info
            self._write_bucket_dir(out_dir / f"resources-{bucket}", res_info)

        # 2. Base resources (strings + LauncherIcon)
        self._write_base_resources(out_dir / "resources", build, cff)

        # 3. manifest.xml & monkey.jungle
        self._write_manifest(out_dir / "manifest.xml", build, cff, target_devices)
        self._write_monkey_jungle(out_dir / "monkey.jungle", target_devices)

        # 4. Monkey C source files
        ref_bucket = bucket_resources[active_buckets[0]]
        self._write_sources(
            out_dir / "source",
            cff,
            aod_cfg,
            ref_bucket["layer_resources"],
            ref_bucket["layer_to_font"],
        )

        # 5. Memory budget preflight & AOD lit-pixel ratio check
        devices_diag = estimate_garmin_memory(
            revision,
            assets,
            target_devices=target_devices,
            bucket_resources=bucket_resources,
        )
        for dev_id, dev_diag in devices_diag.items():
            if dev_diag["status"] == "warning":
                warnings.append(
                    f"Memory budget warning on {dev_id}: {dev_diag['estimated_bytes']} / {dev_diag['limit_bytes']} B ({dev_diag['ratio']:.1%})"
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

        if aod_cfg.get("enabled", True):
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

        if aod_cfg.get("enabled", True) and aod_ratio > GARMIN_MAX_AOD_ON_PIXEL_RATIO:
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
        needs_sensor_history = any(
            layer.get("binding") in ("heart_rate", "body_battery")
            or layer.get("fallback") in ("heart_rate", "body_battery")
            for layer in cff.get("layers", [])
        )
        if needs_sensor_history:
            ET.SubElement(perms, iq("uses-permission"), {"id": "SensorHistory"})

        ET.SubElement(app, iq("languages"))

        tree = ET.ElementTree(manifest)
        ET.indent(tree, space="  ")
        tree.write(dest, encoding="utf-8", xml_declaration=True)

    def _write_monkey_jungle(self, dest: Path, target_devices):
        lines = [
            "project.manifest = manifest.xml",
            "base.sourcePath = source",
            "base.resourcePath = resources",
        ]
        for dev in target_devices:
            bucket = GARMIN_DEVICES[dev]["bucket"]
            lines.append(f"{dev}.resourcePath = $({dev}.resourcePath);resources-{bucket}")
        dest.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _write_sources(self, source_dir: Path, cff, aod_cfg, layer_resources, layer_to_font):
        source_dir.mkdir(parents=True, exist_ok=True)
        (source_dir / "CoowatchApp.mc").write_text(
            self._render_app_mc(), encoding="utf-8"
        )
        (source_dir / "CoowatchView.mc").write_text(
            self._render_view_mc(cff, aod_cfg, layer_resources, layer_to_font),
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

    def _render_view_mc(self, cff, aod_cfg, layer_resources, layer_to_font):
        layers = cff.get("layers", [])
        aod_enabled = bool(aod_cfg.get("enabled", True))
        pixel_shift = bool(aod_cfg.get("pixelShift", True))
        dim_color = aod_cfg.get("dimColor") or "#8A8A8A"
        has_text = any(l["type"] in ("time", "date", "metric") for l in layers)

        font_ids = list(dict.fromkeys(layer_to_font.values()))
        image_layers = [l for l in layers if l["type"] == "image"]

        lines = [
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
            "    private var _bgBitmap = null;",
        ]
        for layer in image_layers:
            rname = layer_resources[layer["id"]]
            lines.append(f"    private var _img_{rname} = null;")
        if has_text:
            for fid in font_ids:
                lines.append(f"    private var _{fid} = null;")

        lines.extend(
            [
                "",
                "    function initialize() {",
                "        WatchFace.initialize();",
                "    }",
                "",
                "    function onLayout(dc) {",
                "        _bgBitmap = WatchUi.loadResource(Rez.Drawables.theme_backdrop);",
            ]
        )
        for layer in image_layers:
            rname = layer_resources[layer["id"]]
            lines.append(
                f"        _img_{rname} = WatchUi.loadResource(Rez.Drawables.{rname});"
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
                "        var shiftX = 0;",
                "        var shiftY = 0;",
            ]
        )

        # Render active / AOD branches cleanly
        active_lines = []
        aod_lines = []
        for idx, layer in enumerate(layers):
            ltype = layer["type"]
            active_lines.extend(
                self._emit_layer_mc(
                    idx,
                    layer,
                    aod=False,
                    dim_color=dim_color,
                    layer_resources=layer_resources,
                    layer_to_font=layer_to_font,
                )
            )
            aod_visible = (
                aod_enabled
                and layer.get("aodVisible") is True
                and layer.get("aodStyle", "keep") != "hide"
                and not (ltype == "hand" and layer.get("unit") == "second")
            )
            if aod_visible:
                aod_lines.extend(
                    self._emit_layer_mc(
                        idx,
                        layer,
                        aod=True,
                        dim_color=dim_color,
                        layer_resources=layer_resources,
                        layer_to_font=layer_to_font,
                    )
                )

        lines.extend(
            [
                "        if (_isSleeping) {",
                "            dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);",
                "            dc.clear();",
            ]
        )
        if not aod_enabled:
            lines.append("            return;")
        else:
            if pixel_shift:
                lines.extend(
                    [
                        "            shiftX = (clockTime.min % 5) - 2;",
                        "            shiftY = ((clockTime.min / 5) % 5) - 2;",
                    ]
                )
            lines.extend("            " + ln for ln in aod_lines)
        lines.extend(
            [
                "        } else {",
                "            if (_bgBitmap != null) {",
                "                dc.drawBitmap(0, 0, _bgBitmap);",
                "            }",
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

    def _emit_layer_mc(self, idx, layer, *, aod, dim_color, layer_resources, layer_to_font):
        ltype = layer["type"]
        ax, ay = layer["anchor"]
        out = []
        if ltype == "image":
            rname = layer_resources[layer["id"]]
            out.extend(
                [
                    f"if (_img_{rname} != null) {{",
                    f"    var bw_{idx} = _img_{rname}.getWidth();",
                    f"    var bh_{idx} = _img_{rname}.getHeight();",
                    f"    dc.drawBitmap(({ax:.6f} * w - bw_{idx} / 2.0 + shiftX).toNumber(), ({ay:.6f} * h - bh_{idx} / 2.0 + shiftY).toNumber(), _img_{rname});",
                    "}",
                ]
            )
            return out

        color_hex, is_outline = self._layer_aod_paint(layer, dim_color, aod)
        if ltype == "time":
            fid = layer_to_font[layer["id"]]
            fmt = layer.get("format", "HH:mm")
            if aod and fmt == "HH:mm:ss":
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
            if fmt == "MM-dd":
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

        if ltype == "metric":
            fid = layer_to_font[layer["id"]]
            binding = layer["binding"]
            fb = layer.get("fallback")
            fb_sym = f":{fb}" if fb and fb != "none" else "null"
            tpl = layer.get("template") or DEFAULT_METRIC_TEMPLATES.get(binding, "{value}")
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
                    if aod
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
            out.extend(
                [
                    f"var aval_{idx} = _resolveMetric(:{binding}, {fb_sym});",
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
