import hashlib
import io
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from django.conf import settings
from PIL import Image, ImageDraw, ImageOps

from apps.studio.render import aod_on_pixel_ratio, backdrop, box, render, read_asset

from .expr import compile_expression_wearos

ANDROID_NS = "http://schemas.android.com/apk/res/android"
CANVAS_SIZE = 450
MAX_DRAWABLE_BYTES = 16 * 1024 * 1024
MAX_AOD_ON_PIXEL_RATIO = 0.15
XML_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _sanitize_xml_text(value):
    if value is None:
        return ""
    return XML_CONTROL_RE.sub("", str(value))

METRIC_EXPRESSIONS = {
    "battery_pct": "[BATTERY_PERCENT]",
    "steps": "[STEP_COUNT]",
    "heart_rate": "[HEART_RATE]",
    "calories": "[STEP_PERCENT]",
    "weather_temp": "[WEATHER.TEMPERATURE]",
}

DEFAULT_METRIC_TEMPLATES = {
    "battery_pct": "{value}%",
    "steps": "{value}",
    "heart_rate": "{value} BPM",
    "calories": "{value} kcal",
    "weather_temp": "{value}°C",
    "body_battery": "{value}",
}

DEFAULT_ARC_GOALS = {
    "battery_pct": 100,
    "steps": 10000,
    "heart_rate": 200,
    "calories": 100,
}


class BuildError(Exception):
    def __init__(self, code, diagnostics=None):
        super().__init__(code)
        self.code = code
        self.diagnostics = diagnostics or {"error": code}


JAVA_KEYWORDS = frozenset(
    {
        "abstract",
        "assert",
        "boolean",
        "break",
        "byte",
        "case",
        "catch",
        "char",
        "class",
        "const",
        "continue",
        "default",
        "do",
        "double",
        "else",
        "enum",
        "extends",
        "false",
        "final",
        "finally",
        "float",
        "for",
        "goto",
        "if",
        "implements",
        "import",
        "instanceof",
        "int",
        "interface",
        "long",
        "native",
        "new",
        "null",
        "package",
        "private",
        "protected",
        "public",
        "return",
        "short",
        "static",
        "strictfp",
        "super",
        "switch",
        "synchronized",
        "this",
        "throw",
        "throws",
        "transient",
        "true",
        "try",
        "void",
        "volatile",
        "while",
        "_",
    }
)


def sanitize_package_name(project):
    prefix = getattr(settings, "WEAROS_PACKAGE_PREFIX", "com.coowatch.watchface").strip(
        "."
    )
    raw = re.sub(r"[^a-z0-9_]+", "_", (project.slug or "watchface").lower()).strip("_")
    ident_source = str(getattr(project, "public_id", "") or project.slug or "watchface")
    suffix = "_" + hashlib.sha256(ident_source.encode("utf-8")).hexdigest()[:8]
    max_raw = max(4, 128 - len(prefix) - 1 - len(suffix))
    raw = raw[:max_raw].rstrip("_")
    if not raw or not raw[0].isalpha() or raw in JAVA_KEYWORDS:
        raw = ("wf_" + (raw or "face"))[:max_raw].rstrip("_")
    return f"{prefix}.{raw}{suffix}"


def _res_name(idx, layer_id):
    clean = re.sub(r"[^a-z0-9_]+", "_", layer_id.lower()).strip("_") or "layer"
    return f"layer_{idx}_{clean}"


def _font_family(layer):
    return "monospace" if layer.get("font") == "square" else "SYNC_TO_DEVICE"


def _font_px(layer, default_size=0.07):
    return max(12, round(layer.get("size", default_size) * CANVAS_SIZE * 0.85))


def _bounds(layer):
    ltype = layer["type"]
    if ltype == "arc":
        cx = layer["anchor"][0] * CANVAS_SIZE
        cy = layer["anchor"][1] * CANVAS_SIZE
        reach = (layer["radius"] + layer["stroke"] / 2.0) * CANVAS_SIZE
        x = round(cx - reach)
        y = round(cy - reach)
        side = max(2, round(reach * 2))
        return x, y, side, side
    left, top, right, bottom = box(layer, CANVAS_SIZE, CANVAS_SIZE)
    x = round(left)
    y = round(top)
    w = max(1, round(right - left))
    h = max(1, round(bottom - top))
    return x, y, w, h


def _aod_tint(layer, aod_cfg):
    return _sanitize_xml_text(
        layer.get("aodColor") or aod_cfg.get("dimColor") or "#8A8A8A"
    )


def _append_aod_variants(element, layer, aod_cfg, *, force_hide=False):
    aod_enabled = bool(aod_cfg.get("enabled", True))
    visible = (
        aod_enabled
        and not force_hide
        and layer.get("aodVisible") is True
        and layer.get("aodStyle", "keep") != "hide"
    )
    if not visible:
        ET.SubElement(
            element, "Variant", mode="AMBIENT", target="alpha", value="0"
        )
        return
    style = layer.get("aodStyle", "keep")
    if style == "dim":
        ET.SubElement(
            element, "Variant", mode="AMBIENT", target="alpha", value="153"
        )
        ET.SubElement(
            element,
            "Variant",
            mode="AMBIENT",
            target="tintColor",
            value=_aod_tint(layer, aod_cfg),
        )
    elif style == "outline":
        ET.SubElement(
            element,
            "Variant",
            mode="AMBIENT",
            target="tintColor",
            value=_aod_tint(layer, aod_cfg),
        )
        ET.SubElement(
            element, "Variant", mode="AMBIENT", target="alpha", value="178"
        )
    elif layer.get("aodColor"):
        ET.SubElement(
            element,
            "Variant",
            mode="AMBIENT",
            target="tintColor",
            value=_sanitize_xml_text(layer["aodColor"]),
        )


def _save_clean_png(image, dest: Path):
    image.info.clear()
    out = io.BytesIO()
    image.save(out, "PNG")
    dest.write_bytes(out.getvalue())


def _is_aod_outline(layer, aod_cfg, *, force_hide=False):
    return (
        bool(aod_cfg.get("enabled", True))
        and not force_hide
        and layer.get("aodVisible") is True
        and layer.get("aodStyle", "keep") == "outline"
    )


def _render_hand_bitmap(layer, dest: Path, *, outline=False):
    length_px = max(4, round(layer["length"] * CANVAS_SIZE))
    half_w = max(1.0, (layer["width"] * CANVAS_SIZE) / 2.0)
    pivot_r = layer.get("pivotRadius", 0.0) * CANVAS_SIZE
    box_size = max(length_px * 2 + 4, math.ceil(pivot_r * 2) + 4, 16)
    if box_size % 2 == 1:
        box_size += 1
    cx = cy = box_size / 2.0
    img = Image.new("RGBA", (box_size, box_size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    white = (255, 255, 255, 255)
    # Point straight up (12 o'clock / 0 degrees)
    poly = [
        (cx - half_w, cy),
        (cx - half_w * 0.65, cy - length_px),
        (cx + half_w * 0.65, cy - length_px),
        (cx + half_w, cy),
    ]
    if outline:
        draw.polygon(poly, fill=(0, 0, 0, 0), outline=white, width=1)
    else:
        draw.polygon(poly, fill=white)
    if pivot_r > 0:
        bbox = (cx - pivot_r, cy - pivot_r, cx + pivot_r, cy + pivot_r)
        if outline:
            draw.ellipse(bbox, fill=(0, 0, 0, 0), outline=white, width=1)
        else:
            draw.ellipse(bbox, fill=white)
    _save_clean_png(img, dest)
    return box_size


class WearOsWffEmitter:
    def emit(self, build, revision, assets, out_dir: Path):
        cff = revision.cff
        aod_cfg = cff.get("aod") or {"enabled": True}
        warnings = []
        res_dir = out_dir / "res"
        drawable_dir = res_dir / "drawable-nodpi"
        raw_dir = res_dir / "raw"
        drawable_dir.mkdir(parents=True, exist_ok=True)
        raw_dir.mkdir(parents=True, exist_ok=True)

        # 1. Theme backdrop & preview drawables
        theme_name = cff.get("theme", "tide")
        theme_img = backdrop(theme_name, CANVAS_SIZE, CANVAS_SIZE)
        _save_clean_png(theme_img, drawable_dir / "theme_backdrop.png")

        preview_img, _, _ = render(
            revision, clock="08:08", date="28", inspect=False, aod=False
        )
        _save_clean_png(preview_img, drawable_dir / "preview.png")
        _save_clean_png(preview_img, drawable_dir / "preview_circular.png")

        # 2. Layer assets & pre-rendered hand bitmaps
        layer_resources = {}
        hand_boxes = {}
        for idx, layer in enumerate(cff["layers"]):
            ltype = layer["type"]
            rname = _res_name(idx, layer["id"])
            if ltype == "image":
                asset = assets[layer["id"]]
                raw_bytes = read_asset(asset)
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
                target_dim = max(1, round(layer.get("size", 1) * CANVAS_SIZE))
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
                _save_clean_png(tile, drawable_dir / f"{rname}.png")
                layer_resources[layer["id"]] = rname
            elif ltype == "animation":
                target_dim = max(1, round(layer.get("size", 0.3) * CANVAS_SIZE))
                frame_names = []
                for fi in range(len(layer["frames"])):
                    asset = assets[f"{layer['id']}#{fi}"]
                    raw_bytes = read_asset(asset)
                    with Image.open(io.BytesIO(raw_bytes)) as src:
                        src = ImageOps.exif_transpose(src)
                        src.info.clear()
                        cropped = src.convert("RGBA")
                    if layer.get("fit", "contain") == "contain":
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
                    fname = f"{rname}_f{fi}"
                    _save_clean_png(tile, drawable_dir / f"{fname}.png")
                    frame_names.append(fname)
                layer_resources[layer["id"]] = frame_names
            elif ltype == "hand":
                box_size = _render_hand_bitmap(layer, drawable_dir / f"{rname}.png")
                if _is_aod_outline(
                    layer, aod_cfg, force_hide=(layer["unit"] == "second")
                ):
                    _render_hand_bitmap(
                        layer, drawable_dir / f"{rname}_aod.png", outline=True
                    )
                layer_resources[layer["id"]] = rname
                hand_boxes[layer["id"]] = box_size

        drawable_bytes = sum(
            p.stat().st_size for p in drawable_dir.iterdir() if p.is_file()
        )
        if drawable_bytes > MAX_DRAWABLE_BYTES:
            raise BuildError(
                "drawable_budget_exceeded",
                {
                    "error": "drawable_budget_exceeded",
                    "drawable_bytes": drawable_bytes,
                    "max_drawable_bytes": MAX_DRAWABLE_BYTES,
                    "warnings": warnings,
                },
            )

        # 3. Generate res/raw/watchface.xml
        watchface_el = self._build_watchface_xml(
            cff, aod_cfg, layer_resources, hand_boxes, warnings
        )
        xml_tree = ET.ElementTree(watchface_el)
        ET.indent(xml_tree, space="  ")
        xml_tree.write(
            raw_dir / "watchface.xml", encoding="utf-8", xml_declaration=True
        )

        # 4. Generate AndroidManifest.xml
        package_name = build.package_name or sanitize_package_name(build.project)
        manifest_el = self._build_manifest_xml(build, package_name)
        manifest_tree = ET.ElementTree(manifest_el)
        ET.indent(manifest_tree, space="  ")
        manifest_tree.write(
            out_dir / "AndroidManifest.xml", encoding="utf-8", xml_declaration=True
        )

        # 5. Compute AOD on-pixel ratio & enforce safety cap
        if aod_cfg.get("enabled", True):
            aod_img, _, _ = render(
                revision, clock="08:08", date="28", inspect=False, aod=True
            )
            ratio = round(aod_on_pixel_ratio(aod_img, CANVAS_SIZE, CANVAS_SIZE), 4)
        else:
            ratio = 0.0
        diagnostics = {
            "package_name": package_name,
            "drawable_bytes": drawable_bytes,
            "aod_on_pixel_ratio": ratio,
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

    def _build_watchface_xml(
        self, cff, aod_cfg, layer_resources, hand_boxes, warnings
    ):
        layers = cff["layers"]
        has_hand = any(l["type"] == "hand" for l in layers)
        has_time = any(l["type"] == "time" for l in layers)
        clock_type = (
            "HYBRID" if (has_hand and has_time) else ("ANALOG" if has_hand else "DIGITAL")
        )
        root = ET.Element(
            "WatchFace",
            width=str(CANVAS_SIZE),
            height=str(CANVAS_SIZE),
            clipShape="CIRCLE",
        )
        ET.SubElement(root, "Metadata", key="CLOCK_TYPE", value=clock_type)
        scene = ET.SubElement(root, "Scene", backgroundColor="#000000")

        # Base theme backdrop layer (hidden in ambient mode)
        bg = ET.SubElement(
            scene,
            "PartImage",
            x="0",
            y="0",
            width=str(CANVAS_SIZE),
            height=str(CANVAS_SIZE),
            alpha="255",
        )
        ET.SubElement(bg, "Image", resource="theme_backdrop")
        ET.SubElement(bg, "Variant", mode="AMBIENT", target="alpha", value="0")

        complication_slots = self._allocate_complication_slots(layers, warnings)

        for layer in layers:
            ltype = layer["type"]
            if ltype == "image":
                self._emit_image(scene, layer, aod_cfg, layer_resources[layer["id"]])
            elif ltype == "time":
                self._emit_time(scene, layer, aod_cfg)
            elif ltype == "date":
                self._emit_date(scene, layer, aod_cfg)
            elif ltype == "hand":
                self._emit_hand(
                    scene,
                    layer,
                    aod_cfg,
                    layer_resources[layer["id"]],
                    hand_boxes[layer["id"]],
                )
            elif ltype == "metric":
                self._emit_metric(scene, layer, aod_cfg, warnings)
            elif ltype == "arc":
                self._emit_arc(scene, layer, aod_cfg, warnings)
            elif ltype == "complication":
                self._emit_complication(
                    scene, layer, aod_cfg, complication_slots[layer["id"]], warnings
                )
            elif ltype == "animation":
                self._emit_animation(
                    scene, layer, aod_cfg, layer_resources[layer["id"]], warnings
                )

        return root

    def _emit_image(self, scene, layer, aod_cfg, resource_name):
        x, y, w, h = _bounds(layer)
        part = ET.SubElement(
            scene,
            "PartImage",
            x=str(x),
            y=str(y),
            width=str(w),
            height=str(h),
            alpha="255",
        )
        ET.SubElement(part, "Image", resource=resource_name)
        _append_aod_variants(part, layer, aod_cfg)

    def _emit_time(self, scene, layer, aod_cfg):
        x, y, w, h = _bounds(layer)
        dc = ET.SubElement(
            scene, "DigitalClock", x=str(x), y=str(y), width=str(w), height=str(h)
        )
        fmt = _sanitize_xml_text(layer.get("format", "HH:mm"))
        font_family = _sanitize_xml_text(_font_family(layer))
        font_size = str(_font_px(layer, 0.17))
        color = _sanitize_xml_text(layer.get("color", "#FFFFFF"))
        if fmt == "HH:mm:ss":
            active_tt = ET.SubElement(
                dc,
                "TimeText",
                format="HH:mm:ss",
                hourFormat="TWENTY_FOUR",
                x="0",
                y="0",
                width=str(w),
                height=str(h),
                align="CENTER",
            )
            ET.SubElement(
                active_tt, "Font", family=font_family, size=font_size, color=color
            )
            ET.SubElement(
                active_tt, "Variant", mode="AMBIENT", target="alpha", value="0"
            )
            aod_enabled = bool(aod_cfg.get("enabled", True))
            style = layer.get("aodStyle", "keep")
            if aod_enabled and layer.get("aodVisible") is True and style != "hide":
                ambient_alpha = (
                    "153" if style == "dim" else ("178" if style == "outline" else "255")
                )
                ambient_color = _sanitize_xml_text(
                    _aod_tint(layer, aod_cfg)
                    if style in ("dim", "outline")
                    else (layer.get("aodColor") or color)
                )
                ambient_tt = ET.SubElement(
                    dc,
                    "TimeText",
                    format="HH:mm",
                    hourFormat="TWENTY_FOUR",
                    x="0",
                    y="0",
                    width=str(w),
                    height=str(h),
                    align="CENTER",
                    alpha="0",
                )
                ambient_font = ET.SubElement(
                    ambient_tt,
                    "Font",
                    family=font_family,
                    size=font_size,
                    color="#000000" if style == "outline" else ambient_color,
                )
                if style == "outline":
                    ET.SubElement(
                        ambient_font, "Outline", color=ambient_color, width="2"
                    )
                ET.SubElement(
                    ambient_tt,
                    "Variant",
                    mode="AMBIENT",
                    target="alpha",
                    value=ambient_alpha,
                )
                if style == "dim" or (style != "outline" and layer.get("aodColor")):
                    ET.SubElement(
                        ambient_tt,
                        "Variant",
                        mode="AMBIENT",
                        target="tintColor",
                        value=ambient_color,
                    )
        else:
            hour_fmt = "TWELVE" if fmt == "hh:mm" else "TWENTY_FOUR"
            tt = ET.SubElement(
                dc,
                "TimeText",
                format=fmt,
                hourFormat=hour_fmt,
                x="0",
                y="0",
                width=str(w),
                height=str(h),
                align="CENTER",
            )
            ET.SubElement(tt, "Font", family=font_family, size=font_size, color=color)
            if _is_aod_outline(layer, aod_cfg):
                ambient_color = _aod_tint(layer, aod_cfg)
                ET.SubElement(
                    tt, "Variant", mode="AMBIENT", target="alpha", value="0"
                )
                ambient_tt = ET.SubElement(
                    dc,
                    "TimeText",
                    format=fmt,
                    hourFormat=hour_fmt,
                    x="0",
                    y="0",
                    width=str(w),
                    height=str(h),
                    align="CENTER",
                    alpha="0",
                )
                ambient_font = ET.SubElement(
                    ambient_tt,
                    "Font",
                    family=font_family,
                    size=font_size,
                    color="#000000",
                )
                ET.SubElement(
                    ambient_font, "Outline", color=ambient_color, width="2"
                )
                ET.SubElement(
                    ambient_tt,
                    "Variant",
                    mode="AMBIENT",
                    target="alpha",
                    value="178",
                )
            else:
                _append_aod_variants(dc, layer, aod_cfg)

    def _populate_date_font(self, font_el, layer):
        fmt = _sanitize_xml_text(layer.get("format", "dd"))
        tpl_el = ET.SubElement(font_el, "Template")
        if fmt == "yyyy-MM-dd":
            tpl_el.text = "%s-%s-%s"
            ET.SubElement(tpl_el, "Parameter", expression="[YEAR]")
            ET.SubElement(tpl_el, "Parameter", expression="[MONTH_Z]")
            ET.SubElement(tpl_el, "Parameter", expression="[DAY_Z]")
        elif fmt == "MM-dd":
            tpl_el.text = "%s-%s"
            ET.SubElement(tpl_el, "Parameter", expression="[MONTH]")
            ET.SubElement(tpl_el, "Parameter", expression="[DAY_OF_MONTH]")
        elif fmt == "EEE dd":
            tpl_el.text = "%s %s"
            ET.SubElement(tpl_el, "Parameter", expression="[DAY_OF_WEEK_S]")
            ET.SubElement(tpl_el, "Parameter", expression="[DAY_OF_MONTH]")
        else:
            tpl_el.text = "%s"
            ET.SubElement(tpl_el, "Parameter", expression="[DAY_OF_MONTH]")

    def _emit_date(self, scene, layer, aod_cfg):
        x, y, w, h = _bounds(layer)
        font_family = _sanitize_xml_text(_font_family(layer))
        font_size = str(_font_px(layer, 0.07))
        color = _sanitize_xml_text(layer.get("color", "#FFFFFF"))
        part = ET.SubElement(
            scene, "PartText", x=str(x), y=str(y), width=str(w), height=str(h)
        )
        text_el = ET.SubElement(part, "Text", align="CENTER")
        font_el = ET.SubElement(
            text_el,
            "Font",
            family=font_family,
            size=font_size,
            color=color,
        )
        self._populate_date_font(font_el, layer)
        if _is_aod_outline(layer, aod_cfg):
            ambient_color = _aod_tint(layer, aod_cfg)
            ET.SubElement(part, "Variant", mode="AMBIENT", target="alpha", value="0")
            aod_part = ET.SubElement(
                scene,
                "PartText",
                x=str(x),
                y=str(y),
                width=str(w),
                height=str(h),
                alpha="0",
            )
            aod_text = ET.SubElement(aod_part, "Text", align="CENTER")
            aod_font = ET.SubElement(
                aod_text,
                "Font",
                family=font_family,
                size=font_size,
                color="#000000",
            )
            ET.SubElement(aod_font, "Outline", color=ambient_color, width="2")
            self._populate_date_font(aod_font, layer)
            ET.SubElement(
                aod_part, "Variant", mode="AMBIENT", target="alpha", value="178"
            )
        else:
            _append_aod_variants(part, layer, aod_cfg)

    def _emit_hand(self, scene, layer, aod_cfg, resource_name, box_size):
        analog = ET.SubElement(
            scene,
            "AnalogClock",
            x="0",
            y="0",
            width=str(CANVAS_SIZE),
            height=str(CANVAS_SIZE),
        )
        unit = layer["unit"]
        tag = {
            "hour": "HourHand",
            "minute": "MinuteHand",
            "second": "SecondHand",
        }[unit]
        hx = round(layer["anchor"][0] * CANVAS_SIZE - box_size / 2.0)
        hy = round(layer["anchor"][1] * CANVAS_SIZE - box_size / 2.0)
        hand_el = ET.SubElement(
            analog,
            tag,
            resource=resource_name,
            x=str(hx),
            y=str(hy),
            width=str(box_size),
            height=str(box_size),
            pivotX="0.5",
            pivotY="0.5",
            tintColor=_sanitize_xml_text(layer.get("color", "#FFFFFF")),
        )
        if _is_aod_outline(layer, aod_cfg, force_hide=(unit == "second")):
            ET.SubElement(
                hand_el, "Variant", mode="AMBIENT", target="alpha", value="0"
            )
            aod_hand_el = ET.SubElement(
                analog,
                tag,
                resource=f"{resource_name}_aod",
                x=str(hx),
                y=str(hy),
                width=str(box_size),
                height=str(box_size),
                pivotX="0.5",
                pivotY="0.5",
                alpha="0",
                tintColor=_aod_tint(layer, aod_cfg),
            )
            ET.SubElement(
                aod_hand_el, "Variant", mode="AMBIENT", target="alpha", value="178"
            )
        else:
            _append_aod_variants(
                hand_el, layer, aod_cfg, force_hide=(unit == "second")
            )

    def _resolve_metric_expr(self, layer, warnings, allow_weather=True):
        if layer.get("expression"):
            return compile_expression_wearos(
                layer["expression"],
                fallback=layer.get("fallback") or "battery_pct",
                layer_id=layer["id"],
                warnings=warnings,
            )
        binding = layer["binding"]
        if binding == "body_battery":
            fallback = layer.get("fallback", "none")
            warnings.append(
                f"Layer '{layer['id']}': binding 'body_battery' is unsupported natively on Wear OS WFF; degraded to fallback '{fallback}'"
            )
            if fallback == "none" or fallback not in METRIC_EXPRESSIONS:
                return None
            binding = fallback
        if binding == "calories":
            warnings.append(
                f"Layer '{layer['id']}': binding 'calories' approximated via Wear OS [STEP_PERCENT]"
            )
        if not allow_weather and binding not in METRIC_EXPRESSIONS:
            return None
        return METRIC_EXPRESSIONS.get(binding)

    def _populate_metric_font(self, font_el, layer, expr):
        if expr is None:
            font_el.text = "--"
        else:
            tpl = _sanitize_xml_text(
                layer.get("template")
                or DEFAULT_METRIC_TEMPLATES.get(layer["binding"], "{value}")
            )
            if "{value}" in tpl:
                param_count = tpl.count("{value}")
                tpl_el = ET.SubElement(font_el, "Template")
                tpl_el.text = tpl.replace("%", "%%").replace("{value}", "%s")
                for _ in range(param_count):
                    ET.SubElement(tpl_el, "Parameter", expression=expr)
            else:
                font_el.text = tpl

    def _emit_metric(self, scene, layer, aod_cfg, warnings):
        x, y, w, h = _bounds(layer)
        font_family = _sanitize_xml_text(_font_family(layer))
        font_size = str(_font_px(layer, 0.07))
        color = _sanitize_xml_text(layer.get("color", "#FFFFFF"))
        expr = self._resolve_metric_expr(layer, warnings)
        part = ET.SubElement(
            scene, "PartText", x=str(x), y=str(y), width=str(w), height=str(h)
        )
        text_el = ET.SubElement(part, "Text", align="CENTER")
        font_el = ET.SubElement(
            text_el,
            "Font",
            family=font_family,
            size=font_size,
            color=color,
        )
        self._populate_metric_font(font_el, layer, expr)
        if _is_aod_outline(layer, aod_cfg):
            ambient_color = _aod_tint(layer, aod_cfg)
            ET.SubElement(part, "Variant", mode="AMBIENT", target="alpha", value="0")
            aod_part = ET.SubElement(
                scene,
                "PartText",
                x=str(x),
                y=str(y),
                width=str(w),
                height=str(h),
                alpha="0",
            )
            aod_text = ET.SubElement(aod_part, "Text", align="CENTER")
            aod_font = ET.SubElement(
                aod_text,
                "Font",
                family=font_family,
                size=font_size,
                color="#000000",
            )
            ET.SubElement(aod_font, "Outline", color=ambient_color, width="2")
            self._populate_metric_font(aod_font, layer, expr)
            ET.SubElement(
                aod_part, "Variant", mode="AMBIENT", target="alpha", value="178"
            )
        else:
            _append_aod_variants(part, layer, aod_cfg)

    def _emit_arc(self, scene, layer, aod_cfg, warnings):
        x, y, w, h = _bounds(layer)
        part = ET.SubElement(
            scene, "PartDraw", x=str(x), y=str(y), width=str(w), height=str(h)
        )
        stroke_px = max(2, round(layer["stroke"] * CANVAS_SIZE))
        arc_w = max(2, w - stroke_px)
        arc_h = max(2, h - stroke_px)
        center_x = str(round(w / 2.0, 2))
        center_y = str(round(h / 2.0, 2))
        start_angle = layer["startAngle"]
        sweep_angle = layer["sweepAngle"]
        end_angle = start_angle + sweep_angle

        if layer.get("trackColor"):
            track = ET.SubElement(
                part,
                "Arc",
                centerX=center_x,
                centerY=center_y,
                width=str(arc_w),
                height=str(arc_h),
                startAngle=str(start_angle),
                endAngle=str(end_angle),
            )
            ET.SubElement(
                track,
                "Stroke",
                color=_sanitize_xml_text(layer["trackColor"]),
                thickness=str(stroke_px),
                cap="ROUND",
            )

        binding = layer["binding"]
        expr = self._resolve_metric_expr(layer, warnings)
        if expr is None:
            fallback = layer.get("fallback", "battery_pct")
            binding = fallback if fallback in METRIC_EXPRESSIONS else "battery_pct"
            expr = METRIC_EXPRESSIONS[binding]
        goal = layer.get("goal") or DEFAULT_ARC_GOALS.get(binding, 100)
        transform_expr = (
            f"({start_angle} + ({sweep_angle}) * clamp(({expr}) / {goal}, 0, 1))"
        )

        fg = ET.SubElement(
            part,
            "Arc",
            centerX=center_x,
            centerY=center_y,
            width=str(arc_w),
            height=str(arc_h),
            startAngle=str(start_angle),
            endAngle=str(end_angle),
        )
        ET.SubElement(
            fg,
            "Stroke",
            color=_sanitize_xml_text(layer.get("color", "#FFFFFF")),
            thickness=str(stroke_px),
            cap="ROUND",
        )
        ET.SubElement(fg, "Transform", target="endAngle", value=transform_expr)
        if _is_aod_outline(layer, aod_cfg):
            ambient_color = _aod_tint(layer, aod_cfg)
            ET.SubElement(part, "Variant", mode="AMBIENT", target="alpha", value="0")
            aod_part = ET.SubElement(
                scene,
                "PartDraw",
                x=str(x),
                y=str(y),
                width=str(w),
                height=str(h),
                alpha="0",
            )
            aod_fg = ET.SubElement(
                aod_part,
                "Arc",
                centerX=center_x,
                centerY=center_y,
                width=str(arc_w),
                height=str(arc_h),
                startAngle=str(start_angle),
                endAngle=str(end_angle),
            )
            ET.SubElement(
                aod_fg,
                "Stroke",
                color=ambient_color,
                thickness=str(max(1, stroke_px // 3)),
                cap="ROUND",
            )
            ET.SubElement(aod_fg, "Transform", target="endAngle", value=transform_expr)
            ET.SubElement(
                aod_part, "Variant", mode="AMBIENT", target="alpha", value="178"
            )
        else:
            _append_aod_variants(part, layer, aod_cfg)

    def _allocate_complication_slots(self, layers, warnings):
        assigned = {}
        used = set()
        comp_layers = [l for l in layers if l["type"] == "complication"]
        for layer in comp_layers:
            if "slotId" in layer and layer["slotId"] is not None:
                sid = int(layer["slotId"])
                if sid in used:
                    raise BuildError(
                        "duplicate_complication_slot",
                        {
                            "error": "duplicate_complication_slot",
                            "slot_id": sid,
                            "layer_id": layer["id"],
                            "warnings": warnings,
                        },
                    )
                used.add(sid)
                assigned[layer["id"]] = sid
        for layer in comp_layers:
            if layer["id"] in assigned:
                continue
            sid = next((i for i in range(9) if i not in used), None)
            if sid is None:
                raise BuildError(
                    "too_many_complication_slots",
                    {
                        "error": "too_many_complication_slots",
                        "layer_id": layer["id"],
                        "warnings": warnings,
                    },
                )
            used.add(sid)
            assigned[layer["id"]] = sid
        return assigned

    def _emit_complication(self, scene, layer, aod_cfg, slot_id, warnings):
        x, y, w, h = _bounds(layer)
        provider_map = {
            "BATTERY": "WATCH_BATTERY",
            "STEP_COUNT": "STEP_COUNT",
            "DATE": "DAY_AND_DATE",
            "NEXT_EVENT": "NEXT_EVENT",
            "EMPTY": "EMPTY",
        }
        raw_provider = layer.get("defaultProvider", "EMPTY")
        if raw_provider in provider_map:
            default_sys_provider = provider_map[raw_provider]
        else:
            default_sys_provider = "EMPTY"
            warnings.append(
                f"Layer '{layer['id']}': complication defaultProvider '{raw_provider}' is not a native WFF defaultSystemProvider; falling back to '{default_sys_provider}'."
            )
        supported = [t for t in layer.get("supportedTypes", ["SHORT_TEXT"])]
        slot_type = _sanitize_xml_text(layer.get("slotType", "SHORT_TEXT"))
        slot = ET.SubElement(
            scene,
            "ComplicationSlot",
            x=str(x),
            y=str(y),
            width=str(w),
            height=str(h),
            slotId=str(slot_id),
            supportedTypes=" ".join(_sanitize_xml_text(t) for t in supported),
            isCustomizable="TRUE",
        )
        ET.SubElement(
            slot,
            "DefaultProviderPolicy",
            defaultSystemProvider=default_sys_provider,
            primaryProviderType=slot_type,
        )
        ET.SubElement(slot, "BoundingBox", x="0", y="0", width=str(w), height=str(h))
        comp = ET.SubElement(slot, "Complication", type=slot_type)
        if slot_type in ("SMALL_IMAGE", "MONOCHROMATIC_IMAGE"):
            part = ET.SubElement(
                comp, "PartImage", x="0", y="0", width=str(w), height=str(h)
            )
            img_tag = (
                "[COMPLICATION.MONOCHROMATIC_IMAGE]"
                if slot_type == "MONOCHROMATIC_IMAGE"
                else "[COMPLICATION.SMALL_IMAGE]"
            )
            ET.SubElement(part, "Image", resource=img_tag)
        else:
            part = ET.SubElement(
                comp, "PartText", x="0", y="0", width=str(w), height=str(h)
            )
            text_el = ET.SubElement(part, "Text", align="CENTER")
            font_size = str(max(12, round(h * 0.28)))
            font_el = ET.SubElement(
                text_el,
                "Font",
                family="SYNC_TO_DEVICE",
                size=font_size,
                color=_sanitize_xml_text(layer.get("color", "#FFFFFF")),
            )
            tpl = ET.SubElement(font_el, "Template")
            if slot_type == "LONG_TEXT":
                tpl.text = "%s %s"
                ET.SubElement(tpl, "Parameter", expression="[COMPLICATION.TITLE]")
                ET.SubElement(tpl, "Parameter", expression="[COMPLICATION.TEXT]")
            else:
                tpl.text = "%s"
                ET.SubElement(tpl, "Parameter", expression="[COMPLICATION.TEXT]")
        _append_aod_variants(slot, layer, aod_cfg)

    def _emit_animation(self, scene, layer, aod_cfg, frame_resources, warnings):
        x, y, w, h = _bounds(layer)
        fps = max(1, int(layer.get("fps", 4)))
        frame_duration_ms = max(80, round(1000 / fps))
        repeat_count = "-1" if layer.get("loop", True) else "1"
        part = ET.SubElement(
            scene,
            "PartAnimatedImage",
            x=str(x),
            y=str(y),
            width=str(w),
            height=str(h),
            alpha="255",
        )
        ET.SubElement(
            part,
            "AnimationController",
            play="ON_VISIBLE",
            repeatCount=repeat_count,
            frameDuration=str(frame_duration_ms),
        )
        seq = ET.SubElement(part, "SequenceImage")
        for rname in frame_resources:
            ET.SubElement(seq, "Image", resource=rname)
        if bool(aod_cfg.get("enabled", True)) and layer.get("aodVisible") is True:
            warnings.append(
                f"Layer '{layer['id']}': animation is paused/hidden in Wear OS AOD."
            )
        ET.SubElement(part, "Variant", mode="AMBIENT", target="alpha", value="0")

    def _build_manifest_xml(self, build, package_name):
        ET.register_namespace("android", ANDROID_NS)
        min_sdk = (
            max(36, int(getattr(settings, "ANDROID_PUSH_MIN_SDK", 36)))
            if build.signing_mode == "platform_push"
            else int(settings.ANDROID_MIN_SDK)
        )
        target_sdk = max(34, min_sdk)

        def attr(name):
            return f"{{{ANDROID_NS}}}{name}"

        manifest = ET.Element(
            "manifest",
            {
                "package": _sanitize_xml_text(package_name),
                attr("versionCode"): str(max(1, int(build.version_code or 1))),
                attr("versionName"): _sanitize_xml_text(
                    build.version_name or f"1.0.{build.revision.seq}"
                ),
            },
        )
        ET.SubElement(
            manifest,
            "uses-sdk",
            {
                attr("minSdkVersion"): str(min_sdk),
                attr("targetSdkVersion"): str(target_sdk),
            },
        )
        ET.SubElement(
            manifest,
            "uses-feature",
            {attr("name"): "android.hardware.type.watch"},
        )
        app = ET.SubElement(
            manifest,
            "application",
            {
                attr("label"): _sanitize_xml_text(
                    build.project.name or "Coowatch Face"
                )
                or "Coowatch Face",
                attr("hasCode"): "false",
            },
        )
        ET.SubElement(
            app,
            "property",
            {
                attr("name"): "com.google.wear.watchface.format.version",
                attr("value"): _sanitize_xml_text(settings.WEAROS_WFF_VERSION),
            },
        )
        ET.SubElement(
            app,
            "meta-data",
            {
                attr("name"): "com.google.android.wearable.watchface.preview",
                attr("resource"): "@drawable/preview",
            },
        )
        ET.SubElement(
            app,
            "meta-data",
            {
                attr("name"): "com.google.android.wearable.watchface.preview_circular",
                attr("resource"): "@drawable/preview_circular",
            },
        )
        return manifest
