"""CFF v3 (AI-Native Scene Graph) validation, expression engine, traversal, and projection."""

import copy
import json
import math
import re
from pathlib import Path

from jsonschema import Draft7Validator
from rest_framework.exceptions import ValidationError

from apps.assets.models import Asset
from apps.assets.services import verify_svg

ROOT = Path(__file__).parent
SCHEMA_V3 = Draft7Validator(json.loads((ROOT / "cff_v3.schema.json").read_text()))
GEOMETRY = json.loads((ROOT / "geometry.json").read_text())

EXPR_V3_VARIABLES = frozenset(
    {
        "battery_pct",
        "steps",
        "heart_rate",
        "calories",
        "weather_temp",
        "body_battery",
        "notification_count",
        "bluetooth_connected",
        "alarm_count",
        "dnd",
        "is_charging",
        "hour",
        "minute",
        "second",
        "day",
    }
)
EXPR_V3_FUNCTIONS = {
    "min": 2,
    "max": 2,
    "clamp": 3,
    "round": 1,
    "abs": 1,
}
EXPR_V3_MAX_DEPTH = 10
EXPR_V3_MAX_NODES = 64
_HEX_RE = re.compile(r"^#[a-fA-F0-9]{6}([a-fA-F0-9]{2})?$")
_TOKEN_RE = re.compile(r"^\$([a-zA-Z][a-zA-Z0-9_]{0,31})$")

DEFAULT_SIM_CONTEXT = {
    "battery_pct": 50.0,
    "steps": 6420.0,
    "heart_rate": 72.0,
    "calories": 320.0,
    "weather_temp": 17.0,
    "weather_condition": "clear_night",
    "sunrise": "07:23",
    "sunset": "18:41",
    "body_battery": 78.0,
    "notification_count": 0.0,
    "bluetooth_connected": 1.0,
    "alarm_count": 0.0,
    "dnd": 0.0,
    "is_charging": 0.0,
    "hour": 16.0,
    "minute": 56.0,
    "second": 37.0,
    "day": 7.0,
}

# --- Safe Recursive-Descent Expression Parser (arithmetic, comparisons, logical, ternary) ---

_LEX_SPEC = re.compile(
    r"\s*(?:"
    r"(?P<num>\d+(?:\.\d+)?|\.\d+)"
    r"|(?P<op>==|!=|>=|<=|&&|\|\||[+\-*/%><?:!(),])"
    r"|(?P<ident>[a-zA-Z_][a-zA-Z0-9_]*)"
    r")"
)


def _tokenize_v3(expr: str):
    if not isinstance(expr, str) or not (1 <= len(expr.strip()) <= 160):
        raise ValidationError("Invalid v3 expression length")
    src = expr.strip()
    pos = 0
    tokens = []
    while pos < len(src):
        m = _LEX_SPEC.match(src, pos)
        if not m or m.end() == pos:
            raise ValidationError(f"Invalid character in expression near '{src[pos:pos+8]}'")
        pos = m.end()
        if m.group("num") is not None:
            raw = m.group("num")
            if "." not in raw and re.match(r"^0+[1-9]", raw):
                raise ValidationError("Leading zeros are not allowed in integer literals")
            val = float(raw)
            if not math.isfinite(val):
                raise ValidationError("Non-finite constant in expression")
            tokens.append(("NUM", val))
        elif m.group("op") is not None:
            tokens.append(("OP", m.group("op")))
        elif m.group("ident") is not None:
            ident = m.group("ident")
            if ident in ("and", "or", "not"):
                op_map = {"and": "&&", "or": "||", "not": "!"}
                tokens.append(("OP", op_map[ident]))
            elif ident == "true":
                tokens.append(("NUM", 1.0))
            elif ident == "false":
                tokens.append(("NUM", 0.0))
            else:
                tokens.append(("IDENT", ident))
    return tokens


def parse_expression_v3(expr: str) -> dict:
    tokens = _tokenize_v3(expr)
    idx = 0

    def peek():
        return tokens[idx] if idx < len(tokens) else None

    def consume():
        nonlocal idx
        tok = tokens[idx]
        idx += 1
        return tok

    def parse_ternary():
        cond = parse_or()
        if peek() == ("OP", "?"):
            consume()
            t_branch = parse_ternary()
            if peek() != ("OP", ":"):
                raise ValidationError("Expected ':' in ternary expression")
            consume()
            f_branch = parse_ternary()
            return {"k": "ternary", "c": cond, "t": t_branch, "f": f_branch}
        return cond

    def parse_or():
        left = parse_and()
        while peek() == ("OP", "||"):
            consume()
            right = parse_and()
            left = {"k": "bin", "op": "||", "l": left, "r": right}
        return left

    def parse_and():
        left = parse_cmp()
        while peek() == ("OP", "&&"):
            consume()
            right = parse_cmp()
            left = {"k": "bin", "op": "&&", "l": left, "r": right}
        return left

    def parse_cmp():
        left = parse_add()
        while peek() and peek()[0] == "OP" and peek()[1] in ("==", "!=", ">", "<", ">=", "<="):
            op = consume()[1]
            right = parse_add()
            left = {"k": "bin", "op": op, "l": left, "r": right}
        return left

    def parse_add():
        left = parse_mul()
        while peek() and peek()[0] == "OP" and peek()[1] in ("+", "-"):
            op = consume()[1]
            right = parse_mul()
            left = {"k": "bin", "op": op, "l": left, "r": right}
        return left

    def parse_mul():
        left = parse_unary()
        while peek() and peek()[0] == "OP" and peek()[1] in ("*", "/", "%"):
            op = consume()[1]
            right = parse_unary()
            left = {"k": "bin", "op": op, "l": left, "r": right}
        return left

    def parse_unary():
        if peek() and peek()[0] == "OP" and peek()[1] in ("+", "-", "!"):
            op = consume()[1]
            return {"k": "unary", "op": op, "v": parse_unary()}
        return parse_primary()

    def parse_primary():
        tok = peek()
        if not tok:
            raise ValidationError("Unexpected end of expression")
        if tok[0] == "NUM":
            consume()
            return {"k": "num", "v": tok[1]}
        if tok[0] == "IDENT":
            name = consume()[1]
            if peek() == ("OP", "("):
                consume()
                args = []
                if peek() != ("OP", ")"):
                    args.append(parse_ternary())
                    while peek() == ("OP", ","):
                        consume()
                        args.append(parse_ternary())
                if peek() != ("OP", ")"):
                    raise ValidationError("Unclosed function call in expression")
                consume()
                return {"k": "call", "fn": name, "args": args}
            return {"k": "var", "name": name}
        if tok == ("OP", "("):
            consume()
            inner = parse_ternary()
            if peek() != ("OP", ")"):
                raise ValidationError("Unmatched parenthesis in expression")
            consume()
            return inner
        raise ValidationError("Invalid expression syntax")

    ast_node = parse_ternary()
    if idx < len(tokens):
        raise ValidationError("Unexpected trailing tokens in expression")

    node_count = 0

    def validate(node, depth):
        nonlocal node_count
        if depth > EXPR_V3_MAX_DEPTH:
            raise ValidationError("Expression exceeds maximum depth")
        node_count += 1
        if node_count > EXPR_V3_MAX_NODES:
            raise ValidationError("Expression exceeds maximum complexity")
        k = node["k"]
        if k == "num":
            return
        if k == "var":
            if node["name"] not in EXPR_V3_VARIABLES:
                raise ValidationError(f"Disallowed v3 expression variable: {node['name']}")
            return
        if k == "unary":
            validate(node["v"], depth + 1)
            return
        if k == "bin":
            validate(node["l"], depth + 1)
            validate(node["r"], depth + 1)
            if node["op"] in ("/", "%") and node["r"]["k"] == "num" and node["r"]["v"] == 0.0:
                raise ValidationError("Literal division or modulo by zero is not allowed")
            return
        if k == "ternary":
            validate(node["c"], depth + 1)
            validate(node["t"], depth + 1)
            validate(node["f"], depth + 1)
            return
        if k == "call":
            fn = node["fn"]
            if fn not in EXPR_V3_FUNCTIONS:
                raise ValidationError(f"Disallowed v3 function: {fn}")
            if len(node["args"]) != EXPR_V3_FUNCTIONS[fn]:
                raise ValidationError(f"Function '{fn}' requires {EXPR_V3_FUNCTIONS[fn]} argument(s)")
            for a in node["args"]:
                validate(a, depth + 1)
            return

    validate(ast_node, 1)
    return ast_node


def _eval_ast_v3(node: dict, ctx: dict) -> float:
    k = node["k"]
    if k == "num":
        return float(node["v"])
    if k == "var":
        raw = ctx.get(node["name"], 0.0)
        return float(raw) if isinstance(raw, (int, float, bool)) else 0.0
    if k == "unary":
        val = _eval_ast_v3(node["v"], ctx)
        if node["op"] == "+":
            return val
        if node["op"] == "-":
            return -val
        return 0.0 if val else 1.0
    if k == "ternary":
        return (
            _eval_ast_v3(node["t"], ctx)
            if _eval_ast_v3(node["c"], ctx) != 0.0
            else _eval_ast_v3(node["f"], ctx)
        )
    if k == "bin":
        op = node["op"]
        if op == "&&":
            return 1.0 if (_eval_ast_v3(node["l"], ctx) != 0.0 and _eval_ast_v3(node["r"], ctx) != 0.0) else 0.0
        if op == "||":
            return 1.0 if (_eval_ast_v3(node["l"], ctx) != 0.0 or _eval_ast_v3(node["r"], ctx) != 0.0) else 0.0
        lval = _eval_ast_v3(node["l"], ctx)
        rval = _eval_ast_v3(node["r"], ctx)
        if op == "+":
            return lval + rval
        if op == "-":
            return lval - rval
        if op == "*":
            return lval * rval
        if op == "/":
            return 0.0 if rval == 0.0 else lval / rval
        if op == "%":
            return 0.0 if rval == 0.0 else lval % rval
        if op == "==":
            return 1.0 if abs(lval - rval) < 1e-9 else 0.0
        if op == "!=":
            return 1.0 if abs(lval - rval) >= 1e-9 else 0.0
        if op == ">":
            return 1.0 if lval > rval else 0.0
        if op == "<":
            return 1.0 if lval < rval else 0.0
        if op == ">=":
            return 1.0 if lval >= rval else 0.0
        if op == "<=":
            return 1.0 if lval <= rval else 0.0
    if k == "call":
        fn = node["fn"]
        args = [_eval_ast_v3(a, ctx) for a in node["args"]]
        if fn == "min":
            return min(args[0], args[1])
        if fn == "max":
            return max(args[0], args[1])
        if fn == "clamp":
            return max(args[1], min(args[2], args[0]))
        if fn == "round":
            return float(round(args[0]))
        if fn == "abs":
            return abs(args[0])
    return 0.0


def eval_expression_v3(expr: str, ctx: dict | None = None) -> float:
    ast_node = parse_expression_v3(expr)
    res = _eval_ast_v3(ast_node, ctx or {})
    return float(res) if math.isfinite(res) else 0.0


def eval_condition_v3(expr: str | None, ctx: dict | None = None) -> bool:
    if not expr:
        return True
    return eval_expression_v3(expr, ctx) != 0.0


# --- Color Token Resolution & Traversal ---


def resolve_palette(cff: dict, preset_name: str | None = None) -> dict[str, str]:
    palettes = cff.get("palettes") or {}
    presets = palettes.get("presets") or {}
    if not presets:
        return {}
    chosen = preset_name if (preset_name and preset_name in presets) else palettes.get("default")
    if chosen in presets:
        return dict(presets[chosen])
    first_key = next(iter(presets))
    return dict(presets[first_key])


def resolve_color_ref(color_ref: str | None, palette: dict[str, str], fallback: str = "#FFFFFF") -> str:
    if not color_ref:
        return fallback
    m = _TOKEN_RE.match(color_ref)
    if m:
        return palette.get(m.group(1), fallback)
    if _HEX_RE.match(color_ref):
        return color_ref
    return fallback


def iter_v3_nodes(nodes: list[dict]):
    """Yield every node in a CFF v3 scene graph recursively."""
    for node in nodes or []:
        yield node
        ntype = node.get("type")
        if ntype == "group":
            yield from iter_v3_nodes(node.get("children", []))
        elif ntype == "switch":
            for case_node in (node.get("cases") or {}).values():
                yield from iter_v3_nodes([case_node])
            if node.get("default"):
                yield from iter_v3_nodes([node["default"]])


def collect_v3_asset_refs(cff: dict) -> dict[str, tuple[str, str]]:
    """Return {ref_key: (asset_uuid, expected_kind)} for all assets referenced by CFF v3."""
    refs: dict[str, tuple[str, str]] = {}
    bg = cff.get("background") or {}
    if bg.get("type") == "image" and bg.get("asset"):
        refs["$background"] = (bg["asset"], "artwork")

    for alias, font_cfg in (cff.get("fonts") or {}).items():
        if font_cfg.get("source") == "asset" and font_cfg.get("asset"):
            refs[f"$font:{alias}"] = (font_cfg["asset"], "font")

    for node in iter_v3_nodes(cff.get("nodes", [])):
        nid = node["id"]
        ntype = node["type"]
        if ntype == "image" and node.get("asset"):
            refs[nid] = (node["asset"], "artwork")
        elif ntype == "sprite":
            if node.get("asset"):
                refs[nid] = (node["asset"], "artwork")
            for idx, frame_uid in enumerate(node.get("frames") or []):
                refs[f"{nid}#{idx}"] = (frame_uid, "artwork")
        elif ntype == "vector" and node.get("svgAsset"):
            refs[nid] = (node["svgAsset"], "svg")
    return refs


def collect_v3_asset_uuids(cff: dict) -> list[str]:
    return [uid for uid, _ in collect_v3_asset_refs(cff).values()]


def validate_v3_design(variant, cff: dict) -> dict[str, Asset]:
    errors = sorted(SCHEMA_V3.iter_errors(cff), key=lambda e: list(e.path))
    if errors:
        first = errors[0]
        path = ".".join(str(p) for p in first.path) or "$"
        raise ValidationError(f"CFF v3 schema error at {path}: {first.message}")

    expected_target = GEOMETRY[variant.platform]["target"]
    if cff.get("target") != expected_target:
        raise ValidationError(
            f"CFF v3 target '{cff.get('target')}' does not match platform '{variant.platform}' ({expected_target})"
        )

    palettes = cff.get("palettes")
    known_tokens: set[str] = set()
    if palettes:
        default_name = palettes.get("default")
        presets = palettes.get("presets") or {}
        if default_name not in presets:
            raise ValidationError(f"Default palette '{default_name}' is not defined in palettes.presets")
        for preset_tokens in presets.values():
            known_tokens.update(preset_tokens.keys())

    def check_color_ref(ref_val, field_name: str):
        if not ref_val or not isinstance(ref_val, str):
            return
        m = _TOKEN_RE.match(ref_val)
        if m and m.group(1) not in known_tokens:
            raise ValidationError(f"Unknown palette token '{ref_val}' in {field_name}")

    aod = cff.get("aod") or {}
    check_color_ref(aod.get("dimColor"), "aod.dimColor")
    bg = cff.get("background") or {}
    check_color_ref(bg.get("baseColor"), "background.baseColor")
    check_color_ref(bg.get("patternColor"), "background.patternColor")
    for c in bg.get("colors") or []:
        check_color_ref(c, "background.colors")
    if bg.get("type") == "image" and not bg.get("asset"):
        raise ValidationError("Image background requires 'asset'")

    for alias, font_cfg in (cff.get("fonts") or {}).items():
        if font_cfg["source"] == "asset" and not font_cfg.get("asset"):
            raise ValidationError(f"Font '{alias}' with source='asset' requires 'asset' UUID")
        if font_cfg["source"] == "catalog" and not font_cfg.get("family"):
            raise ValidationError(f"Font '{alias}' with source='catalog' requires 'family'")

    seen_ids: set[str] = set()
    slot_ids: set[int] = set()
    total_nodes = 0

    for node in iter_v3_nodes(cff.get("nodes", [])):
        total_nodes += 1
        if total_nodes > 256:
            raise ValidationError("CFF v3 scene graph exceeds 256 total nodes")
        nid = node["id"]
        if nid in seen_ids:
            raise ValidationError(f"Duplicate node ID '{nid}'")
        seen_ids.add(nid)

        for expr_key in ("when", "opacityExpr", "expression"):
            if expr_key in node and node[expr_key] is not None:
                parse_expression_v3(node[expr_key])

        for col_key in ("color", "fill", "stroke", "trackColor", "tint", "backgroundColor"):
            check_color_ref(node.get(col_key), f"{nid}.{col_key}")
        if node.get("aod"):
            check_color_ref(node["aod"].get("color"), f"{nid}.aod.color")
        if node.get("outline"):
            check_color_ref(node["outline"].get("color"), f"{nid}.outline.color")
        if node.get("glow"):
            check_color_ref(node["glow"].get("color"), f"{nid}.glow.color")

        ntype = node["type"]
        if ntype == "image" and "crop" in node:
            cx, cy, cw, ch = node["crop"]
            if min(cw, ch) < 0.01 or cx + cw > 1.000001 or cy + ch > 1.000001:
                raise ValidationError(f"Crop bounds exceed source image on node '{nid}'")
        elif ntype == "sprite":
            if not node.get("asset") and not node.get("frames"):
                raise ValidationError(f"Sprite node '{nid}' must specify either 'asset' (sprite sheet) or 'frames'")
        elif ntype == "vector" and node.get("svgInline"):
            try:
                verify_svg(node["svgInline"].encode("utf-8"))
            except ValueError as exc:
                raise ValidationError(f"Unsafe or invalid inline SVG on node '{nid}'") from exc
        elif ntype == "complication" and "slotId" in node:
            sid = node["slotId"]
            if sid in slot_ids:
                raise ValidationError(f"Duplicate complication slotId {sid}")
            slot_ids.add(sid)

    asset_refs = collect_v3_asset_refs(cff)
    if not asset_refs:
        return {}

    needed_uuids = {u for u, _ in asset_refs.values()}
    items = {
        str(a.public_id): a
        for a in Asset.objects.filter(
            project=variant.project,
            state="ready",
            kind__in=("artwork", "svg", "font"),
            public_id__in=needed_uuids,
        ).select_related("license")
    }
    resolved: dict[str, Asset] = {}
    for ref_key, (asset_uid, expected_kind) in asset_refs.items():
        asset = items.get(asset_uid)
        if not asset:
            raise ValidationError(f"Asset '{asset_uid}' unavailable or does not belong to this project")
        if asset.kind != expected_kind:
            raise ValidationError(
                f"Asset '{asset_uid}' for '{ref_key}' has kind '{asset.kind}', expected '{expected_kind}'"
            )
        resolved[ref_key] = asset
    return resolved


def template_v3(platform: str) -> dict:
    geom = GEOMETRY[platform]
    is_apple = platform == "apple"
    return {
        "schemaVersion": 3,
        "profileVersion": 1,
        "target": geom["target"],
        "canvas": {
            "width": geom["width"],
            "height": geom["height"],
            "shape": "rect" if is_apple else "round",
        },
        "palettes": {
            "default": "obsidian",
            "presets": {
                "obsidian": {
                    "bg": "#06090F",
                    "surface": "#121A26",
                    "accent": "#38BDF8",
                    "accentDim": "#1E3A5F",
                    "text": "#F8FAFC",
                },
                "phosphor": {
                    "bg": "#021208",
                    "surface": "#082A14",
                    "accent": "#18FF6D",
                    "accentDim": "#0B5C29",
                    "text": "#18FF6D",
                },
            },
        },
        "fonts": {
            "display": {"source": "catalog", "family": "Monofonto Condensed", "weight": 700, "license": "OFL-1.1"},
            "mono": {"source": "catalog", "family": "Share Tech Mono", "weight": 500, "license": "OFL-1.1"},
        },
        "background": {"type": "solid", "baseColor": "$bg"},
        "aod": {
            "enabled": not is_apple,
            "maxOnPixelRatio": 0.10,
            "dimColor": "$accentDim",
            "pixelShift": True,
        },
        "nodes": [
            {
                "id": "clock",
                "type": "time",
                "format": "HH:mm",
                "x": 0.5,
                "y": 0.42,
                "font": "display",
                "size": 0.21,
                "align": "center",
                "color": "$text",
                "aod": {"visible": True, "style": "outline"},
            },
            {
                "id": "date_label",
                "type": "date",
                "format": "MMM d",
                "uppercase": True,
                "x": 0.5,
                "y": 0.60,
                "font": "mono",
                "size": 0.065,
                "align": "center",
                "color": "$accent",
                "aod": {"visible": True, "style": "dim"},
            },
        ],
    }


def upgrade_v2_to_v3(cff_v2: dict) -> dict:
    """Losslessly upgrade a legacy CFF v1/v2 document into CFF v3."""
    if cff_v2.get("schemaVersion") == 3:
        return copy.deepcopy(cff_v2)
    target = cff_v2.get("target", "wearos-round-450")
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
    nodes = []
    for layer in cff_v2.get("layers", []):
        ltype = layer["type"]
        ax, ay = layer.get("anchor", [0.5, 0.5])
        aod = {
            "visible": bool(layer.get("aodVisible", ltype in ("time", "date"))),
            "style": layer.get("aodStyle", "keep"),
        }
        if layer.get("aodColor"):
            aod["color"] = layer["aodColor"]
        font_alias = "mono" if layer.get("font") == "square" else "sans"
        if ltype == "image":
            sz = layer.get("size", 1.0)
            nodes.append(
                {
                    "id": layer["id"],
                    "type": "image",
                    "asset": layer["asset"],
                    "x": ax,
                    "y": ay,
                    "w": sz,
                    "h": sz,
                    "fit": layer.get("fit", "cover"),
                    "crop": layer.get("crop", [0, 0, 1, 1]),
                    "aod": aod,
                }
            )
        elif ltype == "time":
            nodes.append(
                {
                    "id": layer["id"],
                    "type": "time",
                    "format": layer.get("format", "HH:mm"),
                    "x": ax,
                    "y": ay,
                    "font": font_alias,
                    "size": layer.get("size", 0.17),
                    "color": layer.get("color", "#FFFFFF"),
                    "align": "center",
                    "aod": aod,
                }
            )
        elif ltype == "date":
            nodes.append(
                {
                    "id": layer["id"],
                    "type": "date",
                    "format": layer.get("format", "dd"),
                    "x": ax,
                    "y": ay,
                    "font": font_alias,
                    "size": layer.get("size", 0.07),
                    "color": layer.get("color", "#FFFFFF"),
                    "align": "center",
                    "aod": aod,
                }
            )
        elif ltype == "metric":
            node = {
                "id": layer["id"],
                "type": "metric",
                "binding": layer["binding"],
                "x": ax,
                "y": ay,
                "font": font_alias,
                "size": layer.get("size", 0.07),
                "color": layer.get("color", "#FFFFFF"),
                "align": "center",
                "aod": aod,
            }
            for opt in ("template", "expression", "fallback"):
                if opt in layer:
                    node[opt] = layer[opt]
            nodes.append(node)
        elif ltype == "arc":
            node = {
                "id": layer["id"],
                "type": "progress",
                "style": "arc",
                "binding": layer["binding"],
                "x": ax,
                "y": ay,
                "radius": layer["radius"],
                "stroke": layer["stroke"],
                "startAngle": layer["startAngle"],
                "sweepAngle": layer["sweepAngle"],
                "color": layer["color"],
                "aod": aod,
            }
            for opt in ("trackColor", "goal", "expression", "fallback"):
                if opt in layer:
                    node[opt] = layer[opt]
            nodes.append(node)
        elif ltype == "hand":
            nodes.append(
                {
                    "id": layer["id"],
                    "type": "hand",
                    "unit": layer["unit"],
                    "x": ax,
                    "y": ay,
                    "length": layer["length"],
                    "width": layer["width"],
                    "pivotRadius": layer.get("pivotRadius", 0.0),
                    "color": layer["color"],
                    "aod": aod,
                }
            )
        elif ltype == "complication":
            sz = layer.get("size", 0.18)
            node = {
                "id": layer["id"],
                "type": "complication",
                "slotType": layer["slotType"],
                "supportedTypes": layer["supportedTypes"],
                "x": ax,
                "y": ay,
                "w": sz,
                "h": sz,
                "color": layer["color"],
                "aod": aod,
            }
            for opt in ("slotId", "defaultProvider", "backgroundColor", "label"):
                if opt in layer:
                    node[opt] = layer[opt]
            nodes.append(node)
        elif ltype == "animation":
            sz = layer.get("size", 0.3)
            nodes.append(
                {
                    "id": layer["id"],
                    "type": "sprite",
                    "frames": list(layer["frames"]),
                    "fps": layer["fps"],
                    "loop": layer.get("loop", True),
                    "x": ax,
                    "y": ay,
                    "w": sz,
                    "h": sz,
                    "fit": layer.get("fit", "contain"),
                    "aod": aod,
                }
            )
    aod_cfg = copy.deepcopy(cff_v2.get("aod")) or {"enabled": platform != "apple"}
    return {
        "schemaVersion": 3,
        "profileVersion": 1,
        "target": target,
        "canvas": {
            "width": geom["width"],
            "height": geom["height"],
            "shape": "rect" if platform == "apple" else "round",
        },
        "fonts": {
            "sans": {"source": "catalog", "family": "Inter", "weight": 600, "license": "OFL-1.1"},
            "mono": {"source": "catalog", "family": "Share Tech Mono", "weight": 600, "license": "OFL-1.1"},
        },
        "background": {"type": "theme", "theme": cff_v2.get("theme", "tide")},
        "aod": aod_cfg,
        "nodes": nodes,
    }


def map_v3_to_platform(src_cff: dict, target_platform: str) -> tuple[dict, list[str]]:
    """Project a CFF v3 document cleanly to another watch platform with structured warnings."""
    geom = GEOMETRY[target_platform]
    derived = copy.deepcopy(src_cff)
    derived["target"] = geom["target"]
    derived["canvas"] = {
        "width": geom["width"],
        "height": geom["height"],
        "shape": "rect" if target_platform == "apple" else "round",
    }
    warnings: list[str] = []

    aod = derived.setdefault("aod", {"enabled": target_platform != "apple"})
    if target_platform == "garmin" and aod.get("maxOnPixelRatio", 0.10) > 0.10:
        aod["maxOnPixelRatio"] = 0.10
        warnings.append("Clamped aod.maxOnPixelRatio to 0.10 for Garmin AMOLED burn-in compliance.")
    elif target_platform == "apple":
        aod["enabled"] = False
        warnings.append("Apple Photos target disables custom AOD configuration.")

    for node in iter_v3_nodes(derived.get("nodes", [])):
        nid = node["id"]
        if target_platform == "garmin":
            if node.get("tapAction"):
                warnings.append(
                    f"Node '{nid}': tapAction is not supported on Garmin Connect IQ watch faces; icon kept as visual-only."
                )
            if node.get("type") == "sprite":
                warnings.append(
                    f"Sprite '{nid}': Garmin MIP / low-memory devices automatically fall back to static frame 0 when RAM budget is tight."
                )
        elif target_platform == "wearos":
            if node.get("binding") == "body_battery":
                node.setdefault("fallback", "battery_pct")
                warnings.append(
                    f"Node '{nid}': Garmin 'body_battery' falls back to '{node['fallback']}' on Wear OS."
                )

    return derived, warnings


def merge_v3(base: dict, head: dict, proposed: dict, choices: dict) -> tuple[dict, list[str]]:
    """Three-way merge for CFF v3 top-level nodes, palettes, background, and AOD."""
    conflicts: list[str] = []

    def choose(key, b, h, p):
        if p == b or p == h:
            return h
        if h == b:
            return p
        if choices.get(key) not in ("main", "proposal"):
            conflicts.append(key)
        return p if choices.get(key) == "proposal" else h

    maps = [{n["id"]: n for n in c.get("nodes", [])} for c in (base, head, proposed)]
    ids = list(dict.fromkeys(k for m in maps for k in m))
    selected = {k: choose(k, *(m.get(k) for m in maps)) for k in ids}
    order = choose("$order", *(list(m) for m in maps))
    for m in maps[1:]:
        keys = list(m)
        for i, k in enumerate(keys):
            if k not in order and selected[k]:
                order.insert(
                    next((order.index(n) for n in keys[i + 1 :] if n in order), len(order)),
                    k,
                )
    merged = copy.deepcopy(head)
    merged["schemaVersion"] = 3
    merged["background"] = choose(
        "$background", *(c.get("background") for c in (base, head, proposed))
    )
    merged["palettes"] = choose(
        "$palettes", *(c.get("palettes") for c in (base, head, proposed))
    )
    merged["fonts"] = choose("$fonts", *(c.get("fonts") for c in (base, head, proposed)))
    merged["aod"] = choose("$aod", *(c.get("aod") for c in (base, head, proposed)))
    merged["nodes"] = [selected[k] for k in order if selected[k]]
    return merged, conflicts
