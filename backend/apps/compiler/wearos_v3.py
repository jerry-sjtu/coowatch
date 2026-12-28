"""Wear OS Watch Face Format (WFF) compiler for CFF v3 Scene Graph."""

import io
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from django.conf import settings
from PIL import Image, ImageOps

from apps.studio.cff_v3 import (
    DEFAULT_SIM_CONTEXT,
    iter_v3_nodes,
    parse_expression_v3,
    resolve_color_ref,
    resolve_palette,
)
from apps.studio.fonts import resolve_catalog_ttf_path
from apps.studio.render import aod_on_pixel_ratio, read_asset
from apps.studio.render_v3 import (
    DEFAULT_GOALS_V3,
    DEFAULT_METRIC_TEMPLATES_V3,
    _draw_background,
    rasterize_svg_to_image,
    render_v3,
)

from .wearos import (
    ANDROID_NS,
    CANVAS_SIZE,
    MAX_AOD_ON_PIXEL_RATIO,
    MAX_DRAWABLE_BYTES,
    BuildError,
    _render_hand_bitmap,
    _sanitize_xml_text,
    _save_clean_png,
    sanitize_package_name,
)

WFF_V3_VARS = {
    "battery_pct": "[BATTERY_PERCENT]",
    "steps": "[STEP_COUNT]",
    "heart_rate": "[HEART_RATE]",
    "calories": "[STEP_PERCENT]",
    "weather_temp": "[WEATHER.TEMPERATURE]",
    "weather_condition": "[WEATHER.CONDITION]",
    "sunrise": "[DAY_OF_YEAR]",
    "sunset": "[DAY_OF_YEAR]",
    "notification_count": "[UNREAD_NOTIFICATION_COUNT]",
    "bluetooth_connected": "[IS_BATTERY_LOW]",
    "alarm_count": "[UNREAD_NOTIFICATION_COUNT]",
    "dnd": "0",
    "is_charging": "[BATTERY_IS_CHARGING]",
    "hour": "[HOUR_0_23]",
    "minute": "[MINUTE]",
    "second": "[SECOND]",
    "day": "[DAY_OF_MONTH]",
}

WFF_ALIGN_MAP = {
    "left": "START",
    "center": "CENTER",
    "right": "END",
}

WFF_LAUNCH_MAP = {
    "settings": "SETTINGS",
    "weather": "WEATHER",
    "alarm": "ALARM",
    "calendar": "CALENDAR",
    "heart_rate": "HEALTH",
    "steps": "HEALTH",
    "battery": "BATTERY",
    "messages": "MESSAGES",
}


def _safe_res(prefix: str, raw: str) -> str:
    clean = re.sub(r"[^a-z0-9_]+", "_", (raw or "item").lower()).strip("_") or "item"
    return f"{prefix}_{clean}"[:48]


def _compile_v3_expr_wff(expr: str, *, fallback: str = "battery_pct") -> str:
    ast_node = parse_expression_v3(expr)

    def emit(n: dict) -> str:
        k = n["k"]
        if k == "num":
            v = float(n["v"])
            return str(int(v)) if v.is_integer() else f"{v:g}"
        if k == "var":
            name = n["name"]
            if name == "body_battery":
                return WFF_V3_VARS.get(fallback, "[BATTERY_PERCENT]")
            return WFF_V3_VARS.get(name, "0")
        if k == "unary":
            inner = emit(n["v"])
            if n["op"] == "!":
                return f"(!({inner}))"
            return f"({n['op']}({inner}))"
        if k == "ternary":
            return f"(({emit(n['c'])}) ? ({emit(n['t'])}) : ({emit(n['f'])}))"
        if k == "bin":
            l_s, r_s = emit(n["l"]), emit(n["r"])
            return f"({l_s} {n['op']} {r_s})"
        if k == "call":
            fn = n["fn"]
            args = [emit(a) for a in n["args"]]
            if fn == "min":
                return f"(({args[0]}) < ({args[1]}) ? ({args[0]}) : ({args[1]}))"
            if fn == "max":
                return f"(({args[0]}) > ({args[1]}) ? ({args[0]}) : ({args[1]}))"
            return f"{fn}({', '.join(args)})"
        return "0"

    return emit(ast_node)


class WearOsWffEmitterV3:
    """Compile CFF v3 Scene Graph into a full Wear OS Watch Face Format package tree."""

    def emit(self, build, revision, assets, out_dir: Path):
        cff = revision.cff
        aod_cfg = cff.get("aod") or {"enabled": True}
        warnings: list[str] = []
        res_dir = out_dir / "res"
        drawable_dir = res_dir / "drawable-nodpi"
        font_dir = res_dir / "font"
        raw_dir = res_dir / "raw"
        drawable_dir.mkdir(parents=True, exist_ok=True)
        font_dir.mkdir(parents=True, exist_ok=True)
        raw_dir.mkdir(parents=True, exist_ok=True)

        assets_bytes = {key: read_asset(asset) for key, asset in assets.items()}
        palette = resolve_palette(cff)

        # Build palette token -> index mapping for WFF ColorConfiguration
        palettes_cfg = cff.get("palettes") or {}
        presets = palettes_cfg.get("presets") or {}
        token_order: list[str] = []
        if presets:
            first_preset = presets.get(palettes_cfg.get("default")) or next(iter(presets.values()))
            token_order = list(first_preset.keys())
        token_index = {tok: idx for idx, tok in enumerate(token_order)}

        def wff_color(color_ref: str | None, fallback: str = "#FFFFFF") -> str:
            if color_ref and color_ref.startswith("$"):
                tok = color_ref[1:]
                if tok in token_index and len(presets) >= 1:
                    return f"[CONFIGURATION.theme_palette.{token_index[tok]}]"
            return _sanitize_xml_text(resolve_color_ref(color_ref, palette, fallback))

        # 1. Previews & background drawable
        preview_img, _, _ = render_v3(cff, assets_bytes, aod=False)
        _save_clean_png(preview_img, drawable_dir / "preview.png")
        _save_clean_png(preview_img, drawable_dir / "preview_circular.png")

        bg_canvas = Image.new("RGBA", (CANVAS_SIZE, CANVAS_SIZE), (0, 0, 0, 255))
        _draw_background(bg_canvas, cff, palette, assets_bytes, aod=False)
        _save_clean_png(bg_canvas, drawable_dir / "v3_backdrop.png")

        # 2. Bundle TTF fonts into res/font/
        font_res_map: dict[str, str] = {}
        for alias, fcfg in (cff.get("fonts") or {}).items():
            fname = _safe_res("font", alias)
            ttf_bytes = None
            if fcfg.get("source") == "asset" and f"$font:{alias}" in assets_bytes:
                ttf_bytes = assets_bytes[f"$font:{alias}"]
            else:
                path = resolve_catalog_ttf_path(fcfg.get("family"), weight=int(fcfg.get("weight", 600)))
                if path and path.is_file():
                    ttf_bytes = path.read_bytes()
            if ttf_bytes:
                (font_dir / f"{fname}.ttf").write_bytes(ttf_bytes)
                font_res_map[alias] = fname

        # 3. Rasterize images, SVGs, sprite sheets, and hands
        node_resources: dict[str, object] = {}
        hand_boxes: dict[str, int] = {}
        for idx, node in enumerate(iter_v3_nodes(cff.get("nodes", []))):
            nid = node["id"]
            ntype = node["type"]
            rname = _safe_res(f"n{idx}", nid)
            if ntype == "image" and nid in assets_bytes:
                with Image.open(io.BytesIO(assets_bytes[nid])) as src:
                    src = ImageOps.exif_transpose(src).convert("RGBA")
                    if node.get("crop"):
                        cx, cy, cw, ch = node["crop"]
                        iw, ih = src.size
                        src = src.crop((int(cx * iw), int(cy * ih), int((cx + cw) * iw), int((cy + ch) * ih)))
                tw = max(4, round(float(node["w"]) * CANVAS_SIZE))
                th = max(4, round(float(node["h"]) * CANVAS_SIZE))
                tile = (
                    ImageOps.fit(src, (tw, th))
                    if node.get("fit") == "cover"
                    else ImageOps.contain(src, (tw, th))
                )
                _save_clean_png(tile, drawable_dir / f"{rname}.png")
                node_resources[nid] = rname
            elif ntype == "sprite":
                tw = max(4, round(float(node["w"]) * CANVAS_SIZE))
                th = max(4, round(float(node["h"]) * CANVAS_SIZE))
                frame_names: list[str] = []
                if node.get("asset") and nid in assets_bytes:
                    cols = max(1, int(node.get("columns", 1)))
                    rows = max(1, int(node.get("rows", 1)))
                    total = max(1, int(node.get("frameCount", cols * rows)))
                    with Image.open(io.BytesIO(assets_bytes[nid])) as sheet:
                        sheet = ImageOps.exif_transpose(sheet).convert("RGBA")
                        fw, fh = sheet.width / cols, sheet.height / rows
                        for fi in range(total):
                            c, r = fi % cols, fi // cols
                            frame = sheet.crop((round(c * fw), round(r * fh), round((c + 1) * fw), round((r + 1) * fh)))
                            fitted = ImageOps.contain(frame, (tw, th))
                            fname = f"{rname}_f{fi}"
                            _save_clean_png(fitted, drawable_dir / f"{fname}.png")
                            frame_names.append(fname)
                elif node.get("frames"):
                    for fi in range(len(node["frames"])):
                        key = f"{nid}#{fi}"
                        if key not in assets_bytes:
                            continue
                        with Image.open(io.BytesIO(assets_bytes[key])) as fsrc:
                            fitted = ImageOps.contain(ImageOps.exif_transpose(fsrc).convert("RGBA"), (tw, th))
                        fname = f"{rname}_f{fi}"
                        _save_clean_png(fitted, drawable_dir / f"{fname}.png")
                        frame_names.append(fname)
                node_resources[nid] = frame_names
            elif ntype == "vector" and (node.get("svgAsset") or node.get("svgInline") or node.get("shape") == "path"):
                tw = max(8, round(float(node.get("w", 0.08)) * CANVAS_SIZE))
                th = max(8, round(float(node.get("h", 0.08)) * CANVAS_SIZE))
                if node.get("svgInline"):
                    svg_bytes = node["svgInline"].encode("utf-8")
                elif node.get("svgAsset"):
                    svg_bytes = assets_bytes.get(nid, b"")
                else:
                    vb = node.get("viewBox", "0 0 24 24")
                    svg_bytes = f'<svg viewBox="{vb}" xmlns="http://www.w3.org/2000/svg"><path d="{node.get("d", "")}" fill="#FFFFFF"/></svg>'.encode("utf-8")
                if svg_bytes:
                    # Render monochrome white mask so WFF tintColor supports live ColorConfiguration switching!
                    mask_img = rasterize_svg_to_image(
                        svg_bytes, tw, th, override_fill="#FFFFFF", override_stroke="#FFFFFF"
                    )
                    _save_clean_png(mask_img, drawable_dir / f"{rname}.png")
                    node_resources[nid] = rname
            elif ntype == "hand":
                box_size = _render_hand_bitmap(
                    {"length": node["length"], "width": node["width"], "pivotRadius": node.get("pivotRadius", 0.0)},
                    drawable_dir / f"{rname}.png",
                )
                node_resources[nid] = rname
                hand_boxes[nid] = box_size

        drawable_bytes = sum(p.stat().st_size for p in drawable_dir.iterdir() if p.is_file())
        if drawable_bytes > MAX_DRAWABLE_BYTES:
            raise BuildError(
                "drawable_budget_exceeded",
                {"error": "drawable_budget_exceeded", "drawable_bytes": drawable_bytes, "max_drawable_bytes": MAX_DRAWABLE_BYTES},
            )

        # 4. Build res/raw/watchface.xml
        watchface_el = self._build_xml(
            cff, aod_cfg, presets, token_order, wff_color, font_res_map, node_resources, hand_boxes, warnings
        )
        xml_tree = ET.ElementTree(watchface_el)
        ET.indent(xml_tree, space="  ")
        xml_tree.write(raw_dir / "watchface.xml", encoding="utf-8", xml_declaration=True)

        # 5. AndroidManifest.xml
        package_name = build.package_name or sanitize_package_name(build.project)
        manifest_el = self._build_manifest_xml(build, package_name)
        manifest_tree = ET.ElementTree(manifest_el)
        ET.indent(manifest_tree, space="  ")
        manifest_tree.write(out_dir / "AndroidManifest.xml", encoding="utf-8", xml_declaration=True)

        # 6. AOD on-pixel ratio check
        if aod_cfg.get("enabled", True):
            aod_img, _, _ = render_v3(cff, assets_bytes, aod=True)
            ratio = round(aod_on_pixel_ratio(aod_img, CANVAS_SIZE, CANVAS_SIZE), 4)
        else:
            ratio = 0.0

        diagnostics = {
            "package_name": package_name,
            "schema_version": 3,
            "drawable_bytes": drawable_bytes,
            "aod_on_pixel_ratio": ratio,
            "bundled_fonts": sorted(font_res_map.keys()),
            "palette_presets": sorted(presets.keys()),
            "warnings": warnings,
        }
        if aod_cfg.get("enabled", True):
            max_ratio = aod_cfg.get("maxOnPixelRatio", 0.10)
            if ratio > MAX_AOD_ON_PIXEL_RATIO:
                diagnostics["error"] = "aod_on_pixel_ratio_exceeded"
                raise BuildError("aod_on_pixel_ratio_exceeded", diagnostics)
            if ratio > max_ratio:
                warnings.append(
                    f"AOD on-pixel ratio {ratio:.3f} exceeds target maxOnPixelRatio {max_ratio:.3f}"
                )
        return diagnostics

    def _build_xml(
        self, cff, aod_cfg, presets, token_order, wff_color, font_res_map, node_resources, hand_boxes, warnings
    ):
        all_nodes = list(iter_v3_nodes(cff.get("nodes", [])))
        has_hand = any(n["type"] == "hand" for n in all_nodes)
        has_time = any(n["type"] == "time" for n in all_nodes)
        clock_type = "HYBRID" if (has_hand and has_time) else ("ANALOG" if has_hand else "DIGITAL")

        root = ET.Element("WatchFace", width=str(CANVAS_SIZE), height=str(CANVAS_SIZE), clipShape="CIRCLE")
        ET.SubElement(root, "Metadata", key="CLOCK_TYPE", value=clock_type)

        if presets and token_order:
            uconf = ET.SubElement(root, "UserConfigurations")
            cc = ET.SubElement(
                uconf,
                "ColorConfiguration",
                id="theme_palette",
                displayName="Theme Palette",
                defaultValue=_sanitize_xml_text(cff["palettes"]["default"]),
            )
            for pname, ptokens in presets.items():
                colors_str = " ".join(
                    _sanitize_xml_text(ptokens.get(tok, "#FFFFFF")) for tok in token_order
                )
                ET.SubElement(
                    cc,
                    "ColorOption",
                    id=_sanitize_xml_text(pname),
                    displayName=_sanitize_xml_text(pname.replace("_", " ").title()),
                    colors=colors_str,
                )

        scene = ET.SubElement(root, "Scene", backgroundColor="#000000")
        bg_part = ET.SubElement(
            scene, "PartImage", x="0", y="0", width=str(CANVAS_SIZE), height=str(CANVAS_SIZE), alpha="255"
        )
        ET.SubElement(bg_part, "Image", resource="v3_backdrop")
        ET.SubElement(bg_part, "Variant", mode="AMBIENT", target="alpha", value="0")

        next_slot_id = 0

        def attach_aod_and_exprs(el, node):
            aod_node = node.get("aod")
            aod_enabled = bool(aod_cfg.get("enabled", True))
            if aod_node is None:
                vis = aod_enabled and node["type"] in ("time", "date", "hand", "group")
                style = "dim"
            else:
                vis = aod_enabled and aod_node.get("visible", True) is not False and aod_node.get("style") != "hide"
                style = aod_node.get("style", "keep")
            if not vis:
                ET.SubElement(el, "Variant", mode="AMBIENT", target="alpha", value="0")
            elif style == "dim":
                ET.SubElement(el, "Variant", mode="AMBIENT", target="alpha", value="145")
            elif style == "outline":
                ET.SubElement(el, "Variant", mode="AMBIENT", target="alpha", value="178")

            if node.get("opacityExpr"):
                wff_expr = _compile_v3_expr_wff(node["opacityExpr"])
                ET.SubElement(el, "Transform", target="alpha", value=f"round(clamp(({wff_expr}), 0, 1) * 255)")
            if node.get("when"):
                wff_cond = _compile_v3_expr_wff(node["when"])
                ET.SubElement(el, "Transform", target="alpha", value=f"(({wff_cond}) ? 255 : 0)")
            if node.get("tapAction") and node["tapAction"].get("kind") == "launch":
                target_app = WFF_LAUNCH_MAP.get(node["tapAction"]["target"], "SETTINGS")
                ET.SubElement(el, "Launch", target=target_app)

        def emit_node(parent, node, ox: float, oy: float):
            nonlocal next_slot_id
            nid = node["id"]
            ntype = node["type"]
            nx = ox + float(node.get("x", 0.0))
            ny = oy + float(node.get("y", 0.0))
            alpha_str = str(max(0, min(255, round(float(node.get("opacity", 1.0)) * 255))))

            if ntype == "group":
                grp = ET.SubElement(
                    parent, "Group", name=nid, x="0", y="0", width=str(CANVAS_SIZE), height=str(CANVAS_SIZE), alpha=alpha_str
                )
                for child in node.get("children", []):
                    emit_node(grp, child, nx, ny)
                attach_aod_and_exprs(grp, node)
                return

            if ntype == "switch":
                cond = ET.SubElement(parent, "Condition")
                exprs_el = ET.SubElement(cond, "Expressions")
                bvar = WFF_V3_VARS.get(node["binding"], "[WEATHER.CONDITION]")
                cases = node.get("cases") or {}
                for cidx, (ckey, cnode) in enumerate(cases.items()):
                    ename = f"{nid}_c{cidx}"
                    e = ET.SubElement(exprs_el, "Expression", name=ename)
                    e.text = f'({bvar} == "{_sanitize_xml_text(ckey)}")'
                for cidx, (_, cnode) in enumerate(cases.items()):
                    cmp_el = ET.SubElement(cond, "Compare", expression=f"{nid}_c{cidx}")
                    merged = dict(cnode)
                    merged.setdefault("x", 0.0)
                    merged.setdefault("y", 0.0)
                    if "w" in node and "w" not in merged:
                        merged["w"] = node["w"]
                    if "h" in node and "h" not in merged:
                        merged["h"] = node["h"]
                    emit_node(cmp_el, merged, nx, ny)
                if node.get("default"):
                    def_el = ET.SubElement(cond, "Default")
                    merged = dict(node["default"])
                    merged.setdefault("x", 0.0)
                    merged.setdefault("y", 0.0)
                    if "w" in node and "w" not in merged:
                        merged["w"] = node["w"]
                    if "h" in node and "h" not in merged:
                        merged["h"] = node["h"]
                    emit_node(def_el, merged, nx, ny)
                return

            if ntype in ("text", "time", "date", "metric"):
                px = max(10, round(float(node.get("size", 0.07)) * CANVAS_SIZE))
                est_w = max(px * 3, round(float(node.get("w", 0.6)) * CANVAS_SIZE) if "w" in node else px * 5)
                est_h = max(px + 8, round(px * 1.3))
                align = node.get("align", "center")
                wff_align = WFF_ALIGN_MAP.get(align, "CENTER")
                if align == "right":
                    bx = round(nx * CANVAS_SIZE - est_w)
                elif align == "left":
                    bx = round(nx * CANVAS_SIZE)
                else:
                    bx = round(nx * CANVAS_SIZE - est_w / 2)
                by = round(ny * CANVAS_SIZE - est_h / 2)
                font_alias = node.get("font")
                family = f"@font/{font_res_map[font_alias]}" if font_alias in font_res_map else "SYNC_TO_DEVICE"
                color = wff_color(node.get("color"), "#FFFFFF")

                if ntype == "time":
                    fmt = node["format"]
                    dc = ET.SubElement(
                        parent, "DigitalClock", x=str(bx), y=str(by), width=str(est_w), height=str(est_h), alpha=alpha_str
                    )
                    if fmt in ("ss", ":ss", "HH", "mm", "a"):
                        part = ET.SubElement(dc, "PartText", x="0", y="0", width=str(est_w), height=str(est_h))
                        t_el = ET.SubElement(part, "Text", align=wff_align)
                        f_el = ET.SubElement(t_el, "Font", family=family, size=str(px), color=color)
                        tpl = ET.SubElement(f_el, "Template")
                        if fmt == ":ss":
                            tpl.text = ":%s"
                            ET.SubElement(tpl, "Parameter", expression="[SECOND_Z]")
                        elif fmt == "ss":
                            tpl.text = "%s"
                            ET.SubElement(tpl, "Parameter", expression="[SECOND_Z]")
                        elif fmt == "HH":
                            tpl.text = "%s"
                            ET.SubElement(tpl, "Parameter", expression="[HOUR_0_23_Z]")
                        elif fmt == "mm":
                            tpl.text = "%s"
                            ET.SubElement(tpl, "Parameter", expression="[MINUTE_Z]")
                        else:
                            tpl.text = "%s"
                            ET.SubElement(tpl, "Parameter", expression="[AMPM_STRING]")
                    else:
                        hour_fmt = "TWELVE" if fmt == "hh:mm" else "TWENTY_FOUR"
                        tt = ET.SubElement(
                            dc, "TimeText", format=fmt, hourFormat=hour_fmt, x="0", y="0", width=str(est_w), height=str(est_h), align=wff_align
                        )
                        ET.SubElement(tt, "Font", family=family, size=str(px), color=color)
                    attach_aod_and_exprs(dc, node)
                    return

                part = ET.SubElement(
                    parent, "PartText", x=str(bx), y=str(by), width=str(est_w), height=str(est_h), alpha=alpha_str
                )
                t_el = ET.SubElement(part, "Text", align=wff_align)
                f_el = ET.SubElement(t_el, "Font", family=family, size=str(px), color=color)
                if ntype == "text":
                    txt = node["text"].upper() if node.get("uppercase") else node["text"]
                    f_el.text = _sanitize_xml_text(txt)
                elif ntype == "date":
                    tpl = ET.SubElement(f_el, "Template")
                    fmt = node["format"]
                    if fmt == "MMM d":
                        tpl.text = "%s %s"
                        ET.SubElement(tpl, "Parameter", expression="[MONTH_S]")
                        ET.SubElement(tpl, "Parameter", expression="[DAY_OF_MONTH]")
                    elif fmt == "MMM dd":
                        tpl.text = "%s %s"
                        ET.SubElement(tpl, "Parameter", expression="[MONTH_S]")
                        ET.SubElement(tpl, "Parameter", expression="[DAY_Z]")
                    elif fmt == "EEE, MMM d":
                        tpl.text = "%s, %s %s"
                        ET.SubElement(tpl, "Parameter", expression="[DAY_OF_WEEK_S]")
                        ET.SubElement(tpl, "Parameter", expression="[MONTH_S]")
                        ET.SubElement(tpl, "Parameter", expression="[DAY_OF_MONTH]")
                    elif fmt == "EEE dd":
                        tpl.text = "%s %s"
                        ET.SubElement(tpl, "Parameter", expression="[DAY_OF_WEEK_S]")
                        ET.SubElement(tpl, "Parameter", expression="[DAY_Z]")
                    elif fmt == "yyyy-MM-dd":
                        tpl.text = "%s-%s-%s"
                        ET.SubElement(tpl, "Parameter", expression="[YEAR]")
                        ET.SubElement(tpl, "Parameter", expression="[MONTH_Z]")
                        ET.SubElement(tpl, "Parameter", expression="[DAY_Z]")
                    elif fmt == "MM-dd":
                        tpl.text = "%s-%s"
                        ET.SubElement(tpl, "Parameter", expression="[MONTH_Z]")
                        ET.SubElement(tpl, "Parameter", expression="[DAY_Z]")
                    else:
                        tpl.text = "%s"
                        ET.SubElement(tpl, "Parameter", expression="[DAY_Z]")
                else:
                    binding = node["binding"]
                    if binding in ("sunrise", "sunset"):
                        f_el.text = str(DEFAULT_SIM_CONTEXT.get(binding, "07:23"))
                        warnings.append(
                            f"Node '{nid}': '{binding}' uses static fallback text on Wear OS WFF unless bound to a ComplicationSlot."
                        )
                    else:
                        expr = (
                            _compile_v3_expr_wff(node["expression"], fallback=node.get("fallback") or "battery_pct")
                            if node.get("expression")
                            else WFF_V3_VARS.get(binding, "[BATTERY_PERCENT]")
                        )
                        tpl_str = node.get("template") or DEFAULT_METRIC_TEMPLATES_V3.get(binding, "{value}")
                        if "{value}" in tpl_str:
                            tpl = ET.SubElement(f_el, "Template")
                            tpl.text = _sanitize_xml_text(tpl_str.replace("%", "%%").replace("{value}", "%s"))
                            for _ in range(tpl_str.count("{value}")):
                                ET.SubElement(tpl, "Parameter", expression=expr)
                        else:
                            f_el.text = _sanitize_xml_text(tpl_str)
                attach_aod_and_exprs(part, node)
                return

            if ntype == "vector":
                if nid in node_resources:
                    tw = max(8, round(float(node.get("w", 0.08)) * CANVAS_SIZE))
                    th = max(8, round(float(node.get("h", 0.08)) * CANVAS_SIZE))
                    bx = round(nx * CANVAS_SIZE - tw / 2)
                    by = round(ny * CANVAS_SIZE - th / 2)
                    part = ET.SubElement(
                        parent,
                        "PartImage",
                        x=str(bx),
                        y=str(by),
                        width=str(tw),
                        height=str(th),
                        alpha=alpha_str,
                        tintColor=wff_color(node.get("fill") or node.get("stroke"), "#FFFFFF"),
                    )
                    ET.SubElement(part, "Image", resource=str(node_resources[nid]))
                    attach_aod_and_exprs(part, node)
                    return

                vshape = node.get("shape", "rect")
                sw_px = max(1, round(float(node.get("strokeWidth", 0.006)) * CANVAS_SIZE))
                stroke_c = wff_color(node.get("stroke"), "#FFFFFF") if node.get("stroke") else None
                fill_c = wff_color(node.get("fill"), "#FFFFFF") if node.get("fill") else None
                part = ET.SubElement(
                    parent, "PartDraw", x="0", y="0", width=str(CANVAS_SIZE), height=str(CANVAS_SIZE), alpha=alpha_str
                )
                if vshape == "line":
                    x1, y1 = round((ox + float(node.get("x1", 0))) * CANVAS_SIZE), round((oy + float(node.get("y1", 0))) * CANVAS_SIZE)
                    x2, y2 = round((ox + float(node.get("x2", 0))) * CANVAS_SIZE), round((oy + float(node.get("y2", 0))) * CANVAS_SIZE)
                    ln = ET.SubElement(part, "Line", startX=str(x1), startY=str(y1), endX=str(x2), endY=str(y2))
                    ET.SubElement(ln, "Stroke", color=stroke_c or fill_c or "#FFFFFF", thickness=str(sw_px))
                elif vshape == "polyline":
                    pts = node.get("points") or []
                    for i in range(len(pts) - 1):
                        x1, y1 = round((ox + float(pts[i][0])) * CANVAS_SIZE), round((oy + float(pts[i][1])) * CANVAS_SIZE)
                        x2, y2 = round((ox + float(pts[i + 1][0])) * CANVAS_SIZE), round((oy + float(pts[i + 1][1])) * CANVAS_SIZE)
                        ln = ET.SubElement(part, "Line", startX=str(x1), startY=str(y1), endX=str(x2), endY=str(y2))
                        ET.SubElement(ln, "Stroke", color=stroke_c or fill_c or "#FFFFFF", thickness=str(sw_px))
                else:
                    tw = max(4, round(float(node.get("w", float(node.get("r", 0.04)) * 2)) * CANVAS_SIZE))
                    th = max(4, round(float(node.get("h", float(node.get("r", 0.04)) * 2)) * CANVAS_SIZE))
                    bx, by = round(nx * CANVAS_SIZE - tw / 2), round(ny * CANVAS_SIZE - th / 2)
                    tag = "Ellipse" if vshape in ("circle", "ellipse") else ("RoundRectangle" if vshape == "roundRect" else "Rectangle")
                    attrs = {"x": str(bx), "y": str(by), "width": str(tw), "height": str(th)}
                    if tag == "RoundRectangle":
                        rx = str(max(2, round(float(node.get("rx", 0.015)) * CANVAS_SIZE)))
                        attrs["cornerRadiusX"] = rx
                        attrs["cornerRadiusY"] = rx
                    el_s = ET.SubElement(part, tag, **attrs)
                    if fill_c:
                        ET.SubElement(el_s, "Fill", color=fill_c)
                    if stroke_c:
                        ET.SubElement(el_s, "Stroke", color=stroke_c, thickness=str(sw_px))
                attach_aod_and_exprs(part, node)
                return

            if ntype == "progress":
                pstyle = node["style"]
                binding = node["binding"]
                expr = (
                    _compile_v3_expr_wff(node["expression"])
                    if node.get("expression")
                    else WFF_V3_VARS.get(binding, "[BATTERY_PERCENT]")
                )
                goal = float(node.get("goal") or DEFAULT_GOALS_V3.get(binding, 100.0))
                fg_c = wff_color(node.get("color"), "#18FF6D")
                tr_c = wff_color(node.get("trackColor"), "#1F2937") if node.get("trackColor") else None
                if pstyle == "arc":
                    r_px = round(float(node.get("radius", 0.44)) * CANVAS_SIZE)
                    st_px = max(2, round(float(node.get("stroke", 0.02)) * CANVAS_SIZE))
                    side = r_px * 2 + st_px
                    bx, by = round(nx * CANVAS_SIZE - side / 2), round(ny * CANVAS_SIZE - side / 2)
                    part = ET.SubElement(parent, "PartDraw", x=str(bx), y=str(by), width=str(side), height=str(side), alpha=alpha_str)
                    start_a, sweep_a = float(node.get("startAngle", -135)), float(node.get("sweepAngle", 270))
                    if tr_c:
                        tr = ET.SubElement(part, "Arc", centerX=str(side / 2), centerY=str(side / 2), width=str(r_px * 2), height=str(r_px * 2), startAngle=str(start_a), endAngle=str(start_a + sweep_a))
                        ET.SubElement(tr, "Stroke", color=tr_c, thickness=str(st_px), cap="ROUND")
                    fg = ET.SubElement(part, "Arc", centerX=str(side / 2), centerY=str(side / 2), width=str(r_px * 2), height=str(r_px * 2), startAngle=str(start_a), endAngle=str(start_a + sweep_a))
                    ET.SubElement(fg, "Stroke", color=fg_c, thickness=str(st_px), cap="ROUND")
                    ET.SubElement(fg, "Transform", target="endAngle", value=f"({start_a} + ({sweep_a}) * clamp(({expr}) / {goal:g}, 0, 1))")
                    attach_aod_and_exprs(part, node)
                else:
                    bw = max(8, round(float(node.get("w", 0.12)) * CANVAS_SIZE))
                    bh = max(4, round(float(node.get("h", 0.04)) * CANVAS_SIZE))
                    bx, by = round(nx * CANVAS_SIZE - bw / 2), round(ny * CANVAS_SIZE - bh / 2)
                    part = ET.SubElement(parent, "PartDraw", x=str(bx), y=str(by), width=str(bw), height=str(bh), alpha=alpha_str)
                    if tr_c:
                        tr = ET.SubElement(part, "Rectangle", x="0", y="0", width=str(bw), height=str(bh))
                        ET.SubElement(tr, "Fill", color=tr_c)
                    fg = ET.SubElement(part, "Rectangle", x="0", y="0", width=str(bw), height=str(bh))
                    ET.SubElement(fg, "Fill", color=fg_c)
                    ET.SubElement(fg, "Transform", target="width", value=f"round({bw} * clamp(({expr}) / {goal:g}, 0, 1))")
                    if node.get("frameStroke"):
                        fr = ET.SubElement(part, "Rectangle", x="0", y="0", width=str(bw), height=str(bh))
                        ET.SubElement(fr, "Stroke", color=fg_c, thickness="2")
                    attach_aod_and_exprs(part, node)
                return

            if ntype == "image" and nid in node_resources:
                tw, th = max(4, round(float(node["w"]) * CANVAS_SIZE)), max(4, round(float(node["h"]) * CANVAS_SIZE))
                bx, by = round(nx * CANVAS_SIZE - tw / 2), round(ny * CANVAS_SIZE - th / 2)
                attrs = {"x": str(bx), "y": str(by), "width": str(tw), "height": str(th), "alpha": alpha_str}
                if node.get("tint"):
                    attrs["tintColor"] = wff_color(node["tint"])
                part = ET.SubElement(parent, "PartImage", **attrs)
                ET.SubElement(part, "Image", resource=str(node_resources[nid]))
                attach_aod_and_exprs(part, node)
                return

            if ntype == "sprite" and node_resources.get(nid):
                tw, th = max(4, round(float(node["w"]) * CANVAS_SIZE)), max(4, round(float(node["h"]) * CANVAS_SIZE))
                bx, by = round(nx * CANVAS_SIZE - tw / 2), round(ny * CANVAS_SIZE - th / 2)
                attrs = {"x": str(bx), "y": str(by), "width": str(tw), "height": str(th), "alpha": alpha_str}
                if node.get("tint"):
                    attrs["tintColor"] = wff_color(node["tint"])
                part = ET.SubElement(parent, "PartAnimatedImage", **attrs)
                fps = max(1, int(node.get("fps", 6)))
                ET.SubElement(
                    part,
                    "AnimationController",
                    play="ON_VISIBLE",
                    repeatCount="-1" if node.get("loop", True) else "1",
                    frameDuration=str(max(40, round(1000 / fps))),
                )
                seq = ET.SubElement(part, "SequenceImage")
                for fname in node_resources[nid]:
                    ET.SubElement(seq, "Image", resource=fname)
                ET.SubElement(part, "Variant", mode="AMBIENT", target="alpha", value="0")
                return

            if ntype == "hand" and nid in node_resources:
                analog = ET.SubElement(parent, "AnalogClock", x="0", y="0", width=str(CANVAS_SIZE), height=str(CANVAS_SIZE))
                tag = {"hour": "HourHand", "minute": "MinuteHand", "second": "SecondHand"}[node["unit"]]
                bs = hand_boxes[nid]
                hx, hy = round(nx * CANVAS_SIZE - bs / 2), round(ny * CANVAS_SIZE - bs / 2)
                h_el = ET.SubElement(
                    analog, tag, resource=str(node_resources[nid]), x=str(hx), y=str(hy), width=str(bs), height=str(bs), pivotX="0.5", pivotY="0.5", tintColor=wff_color(node.get("color"))
                )
                attach_aod_and_exprs(h_el, node)
                return

            if ntype == "complication":
                sid = node.get("slotId")
                if sid is None:
                    sid = next_slot_id
                    next_slot_id += 1
                tw, th = max(12, round(float(node["w"]) * CANVAS_SIZE)), max(12, round(float(node["h"]) * CANVAS_SIZE))
                bx, by = round(nx * CANVAS_SIZE - tw / 2), round(ny * CANVAS_SIZE - th / 2)
                stype = _sanitize_xml_text(node.get("slotType", "SHORT_TEXT"))
                slot = ET.SubElement(
                    parent,
                    "ComplicationSlot",
                    x=str(bx),
                    y=str(by),
                    width=str(tw),
                    height=str(th),
                    slotId=str(sid),
                    supportedTypes=" ".join(node.get("supportedTypes", ["SHORT_TEXT"])),
                    isCustomizable="TRUE",
                )
                ET.SubElement(slot, "DefaultProviderPolicy", defaultSystemProvider="EMPTY", primaryProviderType=stype)
                ET.SubElement(slot, "BoundingBox", x="0", y="0", width=str(tw), height=str(th))
                comp = ET.SubElement(slot, "Complication", type=stype)
                p = ET.SubElement(comp, "PartText", x="0", y="0", width=str(tw), height=str(th))
                t = ET.SubElement(p, "Text", align="CENTER")
                f = ET.SubElement(t, "Font", family="SYNC_TO_DEVICE", size=str(max(12, round(th * 0.34))), color=wff_color(node.get("color")))
                tpl = ET.SubElement(f, "Template")
                tpl.text = "%s"
                ET.SubElement(tpl, "Parameter", expression="[COMPLICATION.TEXT]")
                attach_aod_and_exprs(slot, node)

        for top in cff.get("nodes", []):
            emit_node(scene, top, 0.0, 0.0)

        return root

    def _build_manifest_xml(self, build, package_name):
        from .wearos import WearOsWffEmitter

        return WearOsWffEmitter()._build_manifest_xml(build, package_name)
