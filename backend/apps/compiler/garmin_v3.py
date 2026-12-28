"""Garmin Connect IQ (Monkey C + TTF BMFont) compiler for CFF v3 Scene Graph."""

import io
import math
import re
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from apps.studio.cff_v3 import (
    DEFAULT_SIM_CONTEXT,
    iter_v3_nodes,
    resolve_color_ref,
    resolve_palette,
)
from apps.studio.fonts import load_catalog_font, load_ttf_bytes
from apps.studio.render import aod_on_pixel_ratio, read_asset
from apps.studio.render_v3 import (
    DEFAULT_GOALS_V3,
    DEFAULT_METRIC_TEMPLATES_V3,
    _draw_background,
    rasterize_svg_to_image,
    render_v3,
)

from .garmin import (
    GARMIN_CANVAS_REF,
    GARMIN_DEVICES,
    GARMIN_MAX_AOD_ON_PIXEL_RATIO,
    GARMIN_MEMORY_ERROR_RATIO,
    GARMIN_MEMORY_WARN_RATIO,
    GARMIN_RESOLUTION_BUCKETS,
    IQ_NS,
    _encode_palette_png,
    _launcher_icon_png,
    _mc_color,
    _mc_str,
    _resolve_target_devices,
    quantize_for_mip,
)
from .wearos import BuildError


def _safe_id(prefix: str, raw: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_]+", "_", raw or "item").strip("_") or "item"
    return f"{prefix}_{clean}"[:36]


def _generate_ttf_bmfont(font_id: str, pil_font, chars: str, px: int):
    """Generate a Connect IQ BMFont (.fnt + 16-color indexed .png) using a real TTF font."""
    uniq_chars = "".join(dict.fromkeys(chars or "0123456789: "))
    glyphs = []
    max_h = max(12, px)
    tmp = ImageDraw.Draw(Image.new("L", (4, 4), 0))
    for ch in uniq_chars:
        bbox = tmp.textbbox((0, 0), ch, font=pil_font)
        gw = max(4, bbox[2] - bbox[0] + 2)
        gh = max(8, bbox[3] - bbox[1] + 2)
        adv = max(gw, round(tmp.textlength(ch, font=pil_font)))
        glyphs.append((ch, bbox[0], bbox[1], gw, gh, adv))
        max_h = max(max_h, gh)

    cols = max(1, math.ceil(math.sqrt(len(glyphs))))
    cell_w = max((g[3] for g in glyphs), default=12) + 4
    cell_h = max_h + 4
    rows = max(1, math.ceil(len(glyphs) / cols))
    atlas = Image.new("RGBA", (cols * cell_w, rows * cell_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(atlas)

    lines = [
        f'info face="{font_id}" size={px} bold=0 italic=0 charset="" unicode=1 stretchH=100 smooth=1 aa=1 padding=0,0,0,0 spacing=1,1',
        f"common lineHeight={cell_h} base={max_h} scaleW={atlas.width} scaleH={atlas.height} pages=1 packed=0",
        f'page id=0 file="{font_id}.png"',
        f"chars count={len(glyphs)}",
    ]
    for idx, (ch, bx0, by0, gw, gh, adv) in enumerate(glyphs):
        col, row = idx % cols, idx // cols
        x, y = col * cell_w + 2, row * cell_h + 2
        draw.text((x - bx0, y - by0), ch, font=pil_font, fill=(255, 255, 255, 255))
        lines.append(
            f"char id={ord(ch)} x={x} y={y} width={gw} height={gh} xoffset=0 yoffset=0 xadvance={adv} page=0 chnl=15"
        )
    return "\n".join(lines) + "\n", _encode_palette_png(atlas, colors=16)


class GarminCiqEmitterV3:
    """Compile CFF v3 Scene Graph into a Garmin Connect IQ Monkey C project."""

    def emit(self, build, revision, assets, out_dir: Path):
        cff = revision.cff
        aod_cfg = cff.get("aod") or {"enabled": True}
        warnings: list[str] = []
        assets_bytes = {key: read_asset(asset) for key, asset in assets.items()}
        palette = resolve_palette(cff)

        target_devices = _resolve_target_devices(build.target_devices)
        buckets_needed = sorted({GARMIN_DEVICES[d]["bucket"] for d in target_devices})

        # AOD burn-in ratio check for AMOLED devices
        has_amoled = any(GARMIN_DEVICES[d]["screen_type"] == "amoled" for d in target_devices)
        if aod_cfg.get("enabled", True):
            aod_img, _, _ = render_v3(cff, assets_bytes, aod=True)
            aod_ratio = round(aod_on_pixel_ratio(aod_img, GARMIN_CANVAS_REF, GARMIN_CANVAS_REF), 4)
        else:
            aod_ratio = 0.0
        if has_amoled and aod_cfg.get("enabled", True) and aod_ratio > GARMIN_MAX_AOD_ON_PIXEL_RATIO:
            raise BuildError(
                "garmin_aod_on_pixel_ratio_exceeded",
                {
                    "error": "garmin_aod_on_pixel_ratio_exceeded",
                    "aod_on_pixel_ratio": aod_ratio,
                    "limit": GARMIN_MAX_AOD_ON_PIXEL_RATIO,
                },
            )

        # Collect font specs and bitmap resources across buckets
        all_nodes = list(iter_v3_nodes(cff.get("nodes", [])))
        font_specs: dict[tuple[str, float], dict] = {}
        node_to_font: dict[str, str] = {}
        for node in all_nodes:
            if node["type"] not in ("text", "time", "date", "metric", "complication"):
                continue
            alias = node.get("font") or "default"
            nsize = round(float(node.get("size", 0.07)), 4)
            key = (alias, nsize)
            if key not in font_specs:
                fid = f"FntV3_{len(font_specs)}"
                font_specs[key] = {"id": fid, "alias": alias, "size": nsize, "chars": set("0123456789:-.%° /")}
            spec = font_specs[key]
            if node["type"] == "text":
                txt = node["text"].upper() if node.get("uppercase") else node["text"]
                spec["chars"].update(txt)
            elif node["type"] == "date":
                spec["chars"].update("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-, ")
            elif node["type"] == "metric":
                tpl = node.get("template") or DEFAULT_METRIC_TEMPLATES_V3.get(node["binding"], "{value}")
                spec["chars"].update(tpl.replace("{value}", ""))
                if node.get("uppercase"):
                    spec["chars"].update("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
            node_to_font[node["id"]] = spec["id"]

        res_dir = out_dir / "resources"
        res_dir.mkdir(parents=True, exist_ok=True)
        (res_dir / "drawables").mkdir(parents=True, exist_ok=True)
        (res_dir / "drawables" / "launcher_icon.png").write_bytes(_launcher_icon_png(cff.get("theme", "jade")))
        (res_dir / "drawables" / "drawables.xml").write_text(
            '<drawables>\n  <bitmap id="LauncherIcon" filename="launcher_icon.png" />\n</drawables>\n',
            encoding="utf-8",
        )
        (res_dir / "strings").mkdir(parents=True, exist_ok=True)
        app_name = build.project.name or "Coowatch Face"
        (res_dir / "strings" / "strings.xml").write_text(
            f'<strings>\n  <string id="AppName">{app_name}</string>\n  <string id="PaletteTitle">Theme Palette</string>\n</strings>\n',
            encoding="utf-8",
        )

        # Settings for palettes
        presets = (cff.get("palettes") or {}).get("presets") or {}
        if presets:
            settings_dir = res_dir / "settings"
            settings_dir.mkdir(parents=True, exist_ok=True)
            preset_names = list(presets.keys())
            default_idx = preset_names.index(cff["palettes"]["default"]) if cff["palettes"].get("default") in preset_names else 0
            (settings_dir / "properties.xml").write_text(
                f'<properties>\n  <property id="palette_idx" type="number">{default_idx}</property>\n</properties>\n',
                encoding="utf-8",
            )
            entries = "\n".join(
                f'        <listEntry value="{i}">@Strings.PalOpt_{i}</listEntry>' for i in range(len(preset_names))
            )
            (settings_dir / "settings.xml").write_text(
                f'<settings>\n  <setting propertyKey="@Properties.palette_idx" title="@Strings.PaletteTitle">\n    <settingConfig type="list">\n{entries}\n    </settingConfig>\n  </setting>\n</settings>\n',
                encoding="utf-8",
            )
            extra_strings = "\n".join(
                f'  <string id="PalOpt_{i}">{pname.replace("_", " ").title()}</string>'
                for i, pname in enumerate(preset_names)
            )
            (res_dir / "strings" / "strings.xml").write_text(
                f'<strings>\n  <string id="AppName">{app_name}</string>\n  <string id="PaletteTitle">Theme Palette</string>\n{extra_strings}\n</strings>\n',
                encoding="utf-8",
            )

        # Emit per-bucket resources & estimate memory per device
        bucket_sizes: dict[str, int] = {}
        node_bitmap_ids: dict[str, str] = {}
        for bucket in buckets_needed:
            bw, bh = GARMIN_RESOLUTION_BUCKETS[bucket]
            bdir = out_dir / f"resources-{bucket}"
            (bdir / "drawables").mkdir(parents=True, exist_ok=True)
            (bdir / "fonts").mkdir(parents=True, exist_ok=True)

            is_mip = any(
                GARMIN_DEVICES[d]["bucket"] == bucket and GARMIN_DEVICES[d]["screen_type"] == "mip"
                for d in target_devices
            )
            p_colors = 16 if bw <= 208 else 64

            def enc(im: Image.Image) -> bytes:
                return quantize_for_mip(im, colors=p_colors, dither=is_mip) if is_mip else _encode_palette_png(im, colors=64)

            total_bytes = 0
            drawable_entries = []
            # Background bitmap only when needed (pattern/image/gradient/theme)
            bg_type = (cff.get("background") or {}).get("type", "solid")
            if bg_type != "solid":
                bg_img = Image.new("RGBA", (bw, bh), (0, 0, 0, 255))
                _draw_background(bg_img, cff, palette, assets_bytes, aod=False)
                bg_bytes = enc(bg_img)
                (bdir / "drawables" / "v3_bg.png").write_bytes(bg_bytes)
                drawable_entries.append('  <bitmap id="V3Bg" filename="v3_bg.png" />')
                total_bytes += len(bg_bytes)

            for idx, node in enumerate(all_nodes):
                nid = node["id"]
                ntype = node["type"]
                bid = _safe_id(f"Bmp{idx}", nid)
                if ntype == "image" and nid in assets_bytes:
                    tw, th = max(4, round(float(node["w"]) * bw)), max(4, round(float(node["h"]) * bh))
                    with Image.open(io.BytesIO(assets_bytes[nid])) as src:
                        fitted = ImageOps.contain(ImageOps.exif_transpose(src).convert("RGBA"), (tw, th))
                    raw = enc(fitted)
                    (bdir / "drawables" / f"{bid}.png").write_bytes(raw)
                    drawable_entries.append(f'  <bitmap id="{bid}" filename="{bid}.png" />')
                    node_bitmap_ids[nid] = bid
                    total_bytes += len(raw)
                elif ntype == "sprite" and (nid in assets_bytes or f"{nid}#0" in assets_bytes):
                    tw, th = max(4, round(float(node["w"]) * bw)), max(4, round(float(node["h"]) * bh))
                    if nid in assets_bytes:
                        cols = max(1, int(node.get("columns", 1)))
                        rows = max(1, int(node.get("rows", 1)))
                        with Image.open(io.BytesIO(assets_bytes[nid])) as sheet:
                            sheet = ImageOps.exif_transpose(sheet).convert("RGBA")
                            frame0 = sheet.crop((0, 0, round(sheet.width / cols), round(sheet.height / rows)))
                            fitted = ImageOps.contain(frame0, (tw, th))
                    else:
                        with Image.open(io.BytesIO(assets_bytes[f"{nid}#0"])) as f0:
                            fitted = ImageOps.contain(ImageOps.exif_transpose(f0).convert("RGBA"), (tw, th))
                    raw = enc(fitted)
                    (bdir / "drawables" / f"{bid}.png").write_bytes(raw)
                    drawable_entries.append(f'  <bitmap id="{bid}" filename="{bid}.png" />')
                    node_bitmap_ids[nid] = bid
                    total_bytes += len(raw)
                elif ntype == "vector" and (node.get("svgAsset") or node.get("svgInline")):
                    tw, th = max(8, round(float(node.get("w", 0.08)) * bw)), max(8, round(float(node.get("h", 0.08)) * bh))
                    svg_bytes = node["svgInline"].encode("utf-8") if node.get("svgInline") else assets_bytes.get(nid, b"")
                    if svg_bytes:
                        col = resolve_color_ref(node.get("fill") or node.get("stroke"), palette, "#FFFFFF")
                        im = rasterize_svg_to_image(svg_bytes, tw, th, override_fill=col, override_stroke=col)
                        raw = enc(im)
                        (bdir / "drawables" / f"{bid}.png").write_bytes(raw)
                        drawable_entries.append(f'  <bitmap id="{bid}" filename="{bid}.png" />')
                        node_bitmap_ids[nid] = bid
                        total_bytes += len(raw)

            (bdir / "drawables" / "drawables.xml").write_text(
                "<drawables>\n" + "\n".join(drawable_entries) + "\n</drawables>\n",
                encoding="utf-8",
            )

            font_entries = []
            for spec in font_specs.values():
                px = max(10, round(spec["size"] * bw))
                fcfg = (cff.get("fonts") or {}).get(spec["alias"])
                if fcfg and fcfg.get("source") == "asset" and f"$font:{spec['alias']}" in assets_bytes:
                    pil_f = load_ttf_bytes(assets_bytes[f"$font:{spec['alias']}"], px)
                else:
                    fam = fcfg.get("family") if fcfg else spec["alias"]
                    wt = int(fcfg.get("weight", 600)) if fcfg else 600
                    pil_f = load_catalog_font(fam, px, weight=wt)
                fnt_txt, fnt_png = _generate_ttf_bmfont(spec["id"], pil_f, "".join(sorted(spec["chars"])), px)
                (bdir / "fonts" / f"{spec['id']}.fnt").write_text(fnt_txt, encoding="utf-8")
                (bdir / "fonts" / f"{spec['id']}.png").write_bytes(fnt_png)
                font_entries.append(f'  <font id="{spec["id"]}" filename="{spec["id"]}.fnt" antialias="true" />')
                total_bytes += len(fnt_png) + len(fnt_txt.encode("utf-8"))

            (bdir / "fonts" / "fonts.xml").write_text(
                "<fonts>\n" + "\n".join(font_entries) + "\n</fonts>\n",
                encoding="utf-8",
            )
            bucket_sizes[bucket] = total_bytes

        # Device memory diagnostics
        devices_diag = {}
        for dev_id in target_devices:
            dev = GARMIN_DEVICES[dev_id]
            est = 14000 + int(bucket_sizes.get(dev["bucket"], 0) * 1.35)
            lim = dev["memory_limit_bytes"]
            ratio = round(est / lim, 4)
            low_mem = dev["screen_type"] == "mip" and ratio > 0.7
            status = "error" if ratio >= GARMIN_MEMORY_ERROR_RATIO else ("warning" if ratio >= GARMIN_MEMORY_WARN_RATIO else "ok")
            devices_diag[dev_id] = {
                "bucket": dev["bucket"],
                "screen_type": dev["screen_type"],
                "palette_colors": dev["palette_colors"],
                "dither": dev["dither"],
                "low_memory_mode": low_mem,
                "estimated_bytes": est,
                "limit_bytes": lim,
                "ratio": ratio,
                "status": status,
            }

        # Manifest, monkey.jungle, and Monkey C source
        self._write_manifest(out_dir / "manifest.xml", build, target_devices)
        self._write_jungle(out_dir / "monkey.jungle", target_devices)
        src_dir = out_dir / "source"
        src_dir.mkdir(parents=True, exist_ok=True)
        (src_dir / "CoowatchApp.mc").write_text(self._render_app_mc(), encoding="utf-8")
        (src_dir / "CoowatchView.mc").write_text(
            self._render_view_mc(cff, palette, node_to_font, node_bitmap_ids, warnings),
            encoding="utf-8",
        )

        return {
            "schema_version": 3,
            "target_devices": target_devices,
            "buckets": buckets_needed,
            "aod_on_pixel_ratio": aod_ratio,
            "devices": devices_diag,
            "warnings": warnings,
        }

    def _write_manifest(self, dest: Path, build, target_devices):
        ET.register_namespace("iq", IQ_NS)

        def iq(tag):
            return f"{{{IQ_NS}}}{tag}"

        app_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"coowatch:garmin:{build.project.public_id}"))
        manifest = ET.Element(iq("manifest"), version="3")
        app = ET.SubElement(
            manifest,
            iq("application"),
            entry="CoowatchApp",
            id=app_id,
            launcherIcon="@Drawables.LauncherIcon",
            minApiLevel="3.2.0",
            name="@Strings.AppName",
            type="watchface",
            version=build.version_name or "1.0.0",
        )
        prods = ET.SubElement(app, iq("products"))
        for dev_id in target_devices:
            ET.SubElement(prods, iq("product"), id=dev_id)
        ET.SubElement(app, iq("permissions"))
        langs = ET.SubElement(app, iq("languages"))
        ET.SubElement(langs, iq("language")).text = "eng"
        tree = ET.ElementTree(manifest)
        ET.indent(tree, space="  ")
        tree.write(dest, encoding="utf-8", xml_declaration=True)

    def _write_jungle(self, dest: Path, target_devices):
        lines = ["project.manifest = manifest.xml", "base.sourcePath = source", "base.resourcePath = resources"]
        for dev_id in target_devices:
            bucket = GARMIN_DEVICES[dev_id]["bucket"]
            lines.append(f"{dev_id}.resourcePath = $(base.resourcePath);resources-{bucket}")
        dest.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _render_app_mc(self) -> str:
        return (
            "import Toybox.Application;\n"
            "import Toybox.WatchUi;\n\n"
            "class CoowatchApp extends Application.AppBase {\n"
            "    function initialize() { AppBase.initialize(); }\n"
            "    function getInitialView() { return [new CoowatchView()]; }\n"
            "    function onSettingsChanged() { WatchUi.requestUpdate(); }\n"
            "}\n"
        )

    def _render_view_mc(self, cff, palette, node_to_font, node_bitmap_ids, warnings) -> str:
        bg_hex = resolve_color_ref((cff.get("background") or {}).get("baseColor"), palette, "#000000")
        has_bg_bmp = (cff.get("background") or {}).get("type", "solid") != "solid"

        lines = [
            "import Toybox.ActivityMonitor;",
            "import Toybox.Graphics;",
            "import Toybox.Lang;",
            "import Toybox.System;",
            "import Toybox.Time;",
            "import Toybox.Time.Gregorian;",
            "import Toybox.WatchUi;",
            "",
            "class CoowatchView extends WatchUi.WatchFace {",
            "    private var _isSleeping as Boolean = false;",
            "    private var _fonts as Dictionary = {};",
            "    private var _bitmaps as Dictionary = {};",
            "",
            "    function initialize() { WatchFace.initialize(); }",
            "    function onEnterSleep() as Void { _isSleeping = true; WatchUi.requestUpdate(); }",
            "    function onExitSleep() as Void { _isSleeping = false; WatchUi.requestUpdate(); }",
            "",
            "    function onLayout(dc as Graphics.Dc) as Void {",
        ]
        for fid in sorted(set(node_to_font.values())):
            lines.append(f'        _fonts["{fid}"] = WatchUi.loadResource(Rez.Fonts.{fid});')
        if has_bg_bmp:
            lines.append('        _bitmaps["V3Bg"] = WatchUi.loadResource(Rez.Drawables.V3Bg);')
        for bid in sorted(set(node_bitmap_ids.values())):
            lines.append(f'        _bitmaps["{bid}"] = WatchUi.loadResource(Rez.Drawables.{bid});')
        lines.extend(
            [
                "    }",
                "",
                "    function onUpdate(dc as Graphics.Dc) as Void {",
                "        var w = dc.getWidth();",
                "        var h = dc.getHeight();",
                f"        dc.setColor(Graphics.COLOR_BLACK, _isSleeping ? Graphics.COLOR_BLACK : {_mc_color(bg_hex)});",
                "        dc.clear();",
            ]
        )
        if has_bg_bmp:
            lines.append('        if (!_isSleeping && _bitmaps.hasKey("V3Bg")) { dc.drawBitmap(0, 0, _bitmaps["V3Bg"]); }')

        lines.extend(
            [
                "        var clockTime = System.getClockTime();",
                "        var nowInfo = Gregorian.info(Time.now(), Time.FORMAT_MEDIUM);",
                "        var sysStats = System.getSystemStats();",
                "        var devSettings = System.getDeviceSettings();",
                "        var actInfo = ActivityMonitor.getInfo();",
                "        var battPct = sysStats.battery.toNumber();",
                "        var steps = (actInfo != null && actInfo.steps != null) ? actInfo.steps : 0;",
                "        var btConnected = devSettings.phoneConnected ? 1 : 0;",
                "        var notifCount = (devSettings has :notificationCount && devSettings.notificationCount != null) ? devSettings.notificationCount : 0;",
                "        var alarmCount = (devSettings has :alarmCount && devSettings.alarmCount != null) ? devSettings.alarmCount : 0;",
            ]
        )

        def emit_mc_nodes(nodes, ox=0.0, oy=0.0):
            for node in nodes:
                nid = node["id"]
                ntype = node["type"]
                nx = ox + float(node.get("x", 0.0))
                ny = oy + float(node.get("y", 0.0))
                if node.get("tapAction"):
                    warnings.append(f"Node '{nid}': tapAction ignored on Garmin Connect IQ watch face.")
                if ntype == "group":
                    emit_mc_nodes(node.get("children", []), nx, ny)
                    continue
                if ntype == "switch":
                    default_node = node.get("default") or next(iter((node.get("cases") or {}).values()), None)
                    if default_node:
                        emit_mc_nodes([default_node], nx, ny)
                    continue

                aod_node = node.get("aod") or {}
                hide_in_sleep = aod_node.get("visible") is False or aod_node.get("style") == "hide" or ntype in ("sprite", "image")
                indent = "        "
                if hide_in_sleep:
                    lines.append("        if (!_isSleeping) {")
                    indent = "            "

                if ntype in ("text", "time", "date", "metric"):
                    col = _mc_color(resolve_color_ref(node.get("color"), palette, "#FFFFFF"))
                    fid = node_to_font.get(nid)
                    fexpr = f'_fonts["{fid}"]' if fid else "Graphics.FONT_SMALL"
                    just = {
                        "left": "Graphics.TEXT_JUSTIFY_LEFT | Graphics.TEXT_JUSTIFY_VCENTER",
                        "right": "Graphics.TEXT_JUSTIFY_RIGHT | Graphics.TEXT_JUSTIFY_VCENTER",
                    }.get(node.get("align", "center"), "Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER")

                    if ntype == "text":
                        txt = node["text"].upper() if node.get("uppercase") else node["text"]
                        val_expr = _mc_str(txt)
                    elif ntype == "time":
                        fmt = node["format"]
                        if fmt == ":ss":
                            val_expr = '":" + clockTime.sec.format("%02d")'
                        elif fmt == "ss":
                            val_expr = 'clockTime.sec.format("%02d")'
                        elif fmt == "HH:mm:ss":
                            val_expr = 'clockTime.hour.format("%02d") + ":" + clockTime.min.format("%02d") + ":" + clockTime.sec.format("%02d")'
                        else:
                            val_expr = 'clockTime.hour.format("%02d") + ":" + clockTime.min.format("%02d")'
                    elif ntype == "date":
                        fmt = node["format"]
                        if fmt in ("MMM d", "MMM dd"):
                            val_expr = '(nowInfo.month.toString().toUpper() + " " + nowInfo.day.toString())'
                        else:
                            val_expr = 'nowInfo.day.format("%02d")'
                    else:
                        binding = node["binding"]
                        if binding == "battery_pct":
                            val_expr = 'battPct.toString() + "%"'
                        elif binding == "steps":
                            val_expr = "steps.toString()"
                        elif binding == "weather_temp":
                            val_expr = '"17°"'
                        elif binding == "sunrise":
                            val_expr = _mc_str(str(DEFAULT_SIM_CONTEXT["sunrise"]))
                        else:
                            val_expr = _mc_str(str(DEFAULT_SIM_CONTEXT.get(binding, "--")))

                    lines.append(f"{indent}dc.setColor({col}, Graphics.COLOR_TRANSPARENT);")
                    lines.append(
                        f"{indent}dc.drawText((w * {nx:.4f}).toNumber(), (h * {ny:.4f}).toNumber(), {fexpr}, {val_expr}, {just});"
                    )
                elif ntype == "vector":
                    if nid in node_bitmap_ids:
                        bid = node_bitmap_ids[nid]
                        bw_r = float(node.get("w", 0.08))
                        bh_r = float(node.get("h", 0.08))
                        lines.append(
                            f'{indent}if (_bitmaps.hasKey("{bid}")) {{ dc.drawBitmap((w * {nx - bw_r/2:.4f}).toNumber(), (h * {ny - bh_r/2:.4f}).toNumber(), _bitmaps["{bid}"]); }}'
                        )
                    elif node.get("shape") == "line":
                        col = _mc_color(resolve_color_ref(node.get("stroke"), palette, "#FFFFFF"))
                        x1, y1 = ox + float(node.get("x1", 0)), oy + float(node.get("y1", 0))
                        x2, y2 = ox + float(node.get("x2", 0)), oy + float(node.get("y2", 0))
                        lines.append(f"{indent}dc.setColor({col}, Graphics.COLOR_TRANSPARENT);")
                        lines.append(
                            f"{indent}dc.drawLine((w * {x1:.4f}).toNumber(), (h * {y1:.4f}).toNumber(), (w * {x2:.4f}).toNumber(), (h * {y2:.4f}).toNumber());"
                        )
                    elif node.get("shape") == "polyline":
                        col = _mc_color(resolve_color_ref(node.get("stroke"), palette, "#FFFFFF"))
                        pts = node.get("points") or []
                        lines.append(f"{indent}dc.setColor({col}, Graphics.COLOR_TRANSPARENT);")
                        for i in range(len(pts) - 1):
                            x1, y1 = ox + float(pts[i][0]), oy + float(pts[i][1])
                            x2, y2 = ox + float(pts[i + 1][0]), oy + float(pts[i + 1][1])
                            lines.append(
                                f"{indent}dc.drawLine((w * {x1:.4f}).toNumber(), (h * {y1:.4f}).toNumber(), (w * {x2:.4f}).toNumber(), (h * {y2:.4f}).toNumber());"
                            )
                elif ntype == "progress":
                    col = _mc_color(resolve_color_ref(node.get("color"), palette, "#18FF6D"))
                    bw_r = float(node.get("w", 0.07))
                    bh_r = float(node.get("h", 0.04))
                    lines.append(f"{indent}dc.setColor({col}, Graphics.COLOR_TRANSPARENT);")
                    lines.append(
                        f"{indent}dc.drawRectangle((w * {nx - bw_r/2:.4f}).toNumber(), (h * {ny - bh_r/2:.4f}).toNumber(), (w * {bw_r:.4f}).toNumber(), (h * {bh_r:.4f}).toNumber());"
                    )
                    lines.append(
                        f"{indent}dc.fillRectangle((w * {nx - bw_r/2:.4f}).toNumber() + 2, (h * {ny - bh_r/2:.4f}).toNumber() + 2, ((w * {bw_r:.4f} - 4) * battPct / 100).toNumber(), (h * {bh_r:.4f}).toNumber() - 4);"
                    )
                elif ntype in ("image", "sprite") and nid in node_bitmap_ids:
                    bid = node_bitmap_ids[nid]
                    bw_r = float(node.get("w", 0.2))
                    bh_r = float(node.get("h", 0.2))
                    lines.append(
                        f'{indent}if (_bitmaps.hasKey("{bid}")) {{ dc.drawBitmap((w * {nx - bw_r/2:.4f}).toNumber(), (h * {ny - bh_r/2:.4f}).toNumber(), _bitmaps["{bid}"]); }}'
                    )

                if hide_in_sleep:
                    lines.append("        }")

        emit_mc_nodes(cff.get("nodes", []))
        lines.extend(["    }", "}", ""])
        return "\n".join(lines)
