import ast
import copy
import hashlib
import io
import json
import math
import re
import tokenize
from pathlib import Path

from jsonschema import Draft7Validator
from rest_framework.exceptions import ValidationError

from apps.assets.models import Asset

ROOT = Path(__file__).parent
SCHEMA = Draft7Validator(json.loads((ROOT / "cff.schema.json").read_text()))
GEOMETRY = json.loads((ROOT / "geometry.json").read_text())


def canonical(data):
    return json.dumps(
        data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def uid(obj):
    return str(obj.public_id) if obj else None


def template(platform):
    if platform in ("wearos", "garmin"):
        return {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": GEOMETRY[platform]["target"],
            "theme": "tide",
            "aod": {
                "enabled": True,
                "maxOnPixelRatio": 0.10,
                "dimColor": "#8A8A8A",
                "pixelShift": True,
            },
            "layers": [
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.34],
                    "size": 0.17,
                    "color": "#FFFFFF",
                    "format": "HH:mm",
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
                {
                    "id": "day",
                    "type": "date",
                    "anchor": [0.5, 0.53],
                    "size": 0.07,
                    "color": "#FFFFFF",
                    "format": "dd",
                    "aodVisible": True,
                },
                {
                    "id": "battery_ring",
                    "type": "arc",
                    "anchor": [0.5, 0.5],
                    "binding": "battery_pct",
                    "radius": 0.45,
                    "stroke": 0.025,
                    "startAngle": -135,
                    "sweepAngle": 270,
                    "color": "#4ADE80",
                    "trackColor": "#1F2937",
                    "aodVisible": False,
                },
            ],
        }
    layers = (
        [GEOMETRY["appleClock"]]
        if platform == "apple"
        else [
            {
                "id": "clock",
                "type": "time",
                "anchor": [0.5, 0.34],
                "size": 0.17,
                "color": "#FFFFFF",
                "format": "HH:mm",
            },
            {
                "id": "day",
                "type": "date",
                "anchor": [0.5, 0.53],
                "size": 0.07,
                "color": "#FFFFFF",
                "format": "dd",
            },
        ]
    )
    return {
        "schemaVersion": 1,
        "profileVersion": 1,
        "target": GEOMETRY[platform]["target"],
        "theme": "tide",
        "layers": layers,
    }


def artwork(project):
    return Asset.objects.filter(project=project, state="ready", kind="artwork")


def validate_design(variant, cff):
    if (
        not SCHEMA.is_valid(cff)
        or cff["target"] != GEOMETRY[variant.platform]["target"]
    ):
        raise ValidationError("CFF schema, target device, or profile version mismatch")
    layers = cff["layers"]
    if len({l["id"] for l in layers}) != len(layers):
        raise ValidationError("Duplicate layer ID")
    text = [l for l in layers if l["type"] != "image"]
    if variant.platform == "apple" and (
        text != [GEOMETRY["appleClock"]] or layers[-1] != text[0]
    ):
        raise ValidationError("Apple system clock is read-only and must be on the top layer")
    assets = {}
    slot_ids = set()
    for layer in layers:
        ltype = layer["type"]
        if ltype == "image":
            if {"color", "font", "format"} & layer.keys():
                raise ValidationError("Image layers cannot have text properties")
            x, y, w, h = layer["crop"]
            if min(w, h) < 0.01 or x + w > 1.000001 or y + h > 1.000001:
                raise ValidationError("Crop bounds exceed source image")
            assets[layer["id"]] = layer["asset"]
        elif ltype == "animation":
            if {"color", "font", "format", "crop", "asset"} & layer.keys():
                raise ValidationError("Animation layers cannot have text or crop properties")
            if not (0.03 <= layer.get("size", 0.3) <= 1.5):
                raise ValidationError("Animation size out of bounds")
            for idx, frame_uid in enumerate(layer["frames"]):
                assets[f"{layer['id']}#{idx}"] = frame_uid
        elif ltype == "complication":
            if {"asset", "crop", "fit"} & layer.keys():
                raise ValidationError("Complication layers cannot have image properties")
            if not (0.05 <= layer.get("size", 0.18) <= 0.45):
                raise ValidationError("Complication size out of bounds")
            if "slotId" in layer:
                sid = layer["slotId"]
                if sid in slot_ids:
                    raise ValidationError("Duplicate complication slotId")
                slot_ids.add(sid)
        else:
            if {"asset", "crop", "fit"} & layer.keys() or layer.get("size", 0.1) > 0.4:
                raise ValidationError("Unsupported text layer properties")
            if ltype in ("metric", "arc") and "expression" in layer:
                parse_expression(layer["expression"])
    items = {
        uid(a): a
        for a in artwork(variant.project)
        .select_related("license")
        .filter(public_id__in=assets.values())
    }
    if set(assets.values()) - items.keys():
        raise ValidationError("Asset unavailable or does not belong to this project")
    return {layer: items[key] for layer, key in assets.items()}


def _requires_cff_v2(cff):
    if cff.get("target") in ("wearos-round-450", "garmin-round-454"):
        return True
    layers = cff.get("layers", [])
    if len(layers) > 12:
        return True
    for layer in layers:
        ltype = layer.get("type")
        if ltype not in ("image", "time", "date"):
            return True
        if {"aodVisible", "aodStyle", "aodColor"} & layer.keys():
            return True
        if ltype == "image" and layer.get("fit") != "cover":
            return True
        if ltype == "time" and layer.get("format") != "HH:mm":
            return True
        if ltype == "date" and layer.get("format") != "dd":
            return True
    return False


def merge(base, head, proposed, choices):
    conflicts = []

    def choose(key, b, h, p):
        if p == b or p == h:
            return h
        if h == b:
            return p
        if choices.get(key) not in ("main", "proposal"):
            conflicts.append(key)
        return p if choices.get(key) == "proposal" else h

    maps = [{l["id"]: l for l in c["layers"]} for c in (base, head, proposed)]
    ids = list(dict.fromkeys(k for m in maps for k in m))
    selected = {k: choose(k, *(m.get(k) for m in maps)) for k in ids}
    order = choose("$order", *(list(m) for m in maps))
    # Place additions from the other branch before their next surviving neighbour.
    for m in maps[1:]:
        keys = list(m)
        for i, k in enumerate(keys):
            if k not in order and selected[k]:
                order.insert(
                    next(
                        (order.index(n) for n in keys[i + 1 :] if n in order),
                        len(order),
                    ),
                    k,
                )
    merged_layers = [selected[k] for k in order if selected[k]]
    schema_version = choose(
        "$schemaVersion",
        *(c.get("schemaVersion", 1) for c in (base, head, proposed)),
    )
    merged = {
        **head,
        "schemaVersion": schema_version,
        "theme": choose(
            "$theme", *(c.get("theme", "tide") for c in (base, head, proposed))
        ),
        "layers": merged_layers,
    }
    if _requires_cff_v2(merged):
        merged["schemaVersion"] = 2
    if merged["schemaVersion"] == 2:
        aod = choose("$aod", *(c.get("aod") for c in (base, head, proposed)))
        if aod is None:
            aod = (
                head.get("aod")
                or proposed.get("aod")
                or base.get("aod")
                or {"enabled": True}
            )
        merged["aod"] = aod
    else:
        merged.pop("aod", None)
    return merged, conflicts


def transformed(layer):
    return (
        layer.get("crop", [0, 0, 1, 1]) != [0, 0, 1, 1]
        or layer["anchor"] != [0.5, 0.5]
        or layer.get("size", 1) != 1
    )


def check_usage(variant, cff, assets, user, base, source=None):
    """A non-remixable image may stay in place while a collaborator edits other layers."""
    from django.utils.timezone import now

    from .models import Reference

    original = {l["id"]: l for l in base.cff["layers"]} if base else {}
    sourced = (
        {l["id"]: l for l in source.cff["layers"]}
        if source and source.variant_id == variant.pk
        else {}
    )
    for layer in cff["layers"]:
        ltype = layer["type"]
        if ltype == "image":
            ref_keys = [layer["id"]]
        elif ltype == "animation":
            ref_keys = [f"{layer['id']}#{i}" for i in range(len(layer["frames"]))]
        else:
            continue
        for ref_key in ref_keys:
            asset = assets[ref_key]
            license = getattr(asset, "license", None)
            if license and license.expires and license.expires <= now():
                raise ValidationError(
                    "Asset license expired; please remove or replace it"
                )
            if not license or license.remix:
                continue
            unchanged = (
                original.get(layer["id"]) == layer or sourced.get(layer["id"]) == layer
            )
            if not unchanged and user.pk != asset.author_id:
                raise ValidationError(
                    "Asset is not licensed for remixing and cannot be inserted or modified"
                )
            if transformed(layer):
                raise ValidationError(
                    "Non-remixable assets cannot be cropped, scaled, or moved"
                )
            if (
                source and source.variant_id != variant.pk and not unchanged
            ) or Reference.objects.filter(asset=asset).exclude(
                revision__variant=variant
            ).exists():
                raise ValidationError("Cross-platform reuse requires a remix license")


def forbidden_remix(revision):
    """Revalidate versions saved before remix checks were introduced."""
    from .models import Reference

    restricted = list(
        revision.reference_set.filter(asset__license__remix=False).values_list(
            "layer", "asset_id"
        )
    )
    if not restricted:
        return False
    layer_ids = {ref_layer.split("#", 1)[0] for ref_layer, _ in restricted}
    asset_ids = {asset_id for _, asset_id in restricted}
    return (
        any(
            transformed(layer)
            for layer in revision.cff["layers"]
            if layer["id"] in layer_ids
        )
        or Reference.objects.filter(asset_id__in=asset_ids)
        .exclude(revision__variant_id=revision.variant_id)
        .exists()
    )


EXPR_VARIABLES = frozenset(
    {
        "battery_pct",
        "steps",
        "heart_rate",
        "calories",
        "weather_temp",
        "body_battery",
        "hour",
        "minute",
        "second",
        "day",
    }
)
EXPR_FUNCTIONS = {
    "min": 2,
    "max": 2,
    "clamp": 3,
    "round": 1,
    "abs": 1,
}
EXPR_RE = re.compile(r"^[a-zA-Z0-9_+\-*/%().,\s]+$")
DECIMAL_NUM_RE = re.compile(r"^(?:\d+(?:\.\d*)?|\.\d+)$")
EXPR_MAX_DEPTH = 6
EXPR_MAX_NODES = 32


def _eval_expr_node(node, context):
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.Name):
        return float(context.get(node.id, 0.0))
    if isinstance(node, ast.UnaryOp):
        val = _eval_expr_node(node.operand, context)
        return val if isinstance(node.op, ast.UAdd) else -val
    if isinstance(node, ast.BinOp):
        left = _eval_expr_node(node.left, context)
        right = _eval_expr_node(node.right, context)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            return 0.0 if right == 0.0 else left / right
        if isinstance(node.op, ast.Mod):
            return 0.0 if right == 0.0 else left % right
    if isinstance(node, ast.Call):
        fname = node.func.id
        args = [_eval_expr_node(arg, context) for arg in node.args]
        if fname == "min":
            return min(args[0], args[1])
        if fname == "max":
            return max(args[0], args[1])
        if fname == "clamp":
            return max(args[1], min(args[2], args[0]))
        if fname == "round":
            return float(round(args[0]))
        if fname == "abs":
            return abs(args[0])
    raise ValidationError("Unsupported expression node")


def _try_const_value(node):
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.UnaryOp):
        inner = _try_const_value(node.operand)
        if inner is None:
            return None
        return inner if isinstance(node.op, ast.UAdd) else -inner
    if isinstance(node, ast.BinOp):
        left = _try_const_value(node.left)
        right = _try_const_value(node.right)
        if left is None or right is None:
            return None
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            if right == 0.0:
                raise ValidationError("Division by zero in expression")
            return left / right
        if isinstance(node.op, ast.Mod):
            if right == 0.0:
                raise ValidationError("Modulo by zero in expression")
            return left % right
    if isinstance(node, ast.Call):
        args = [_try_const_value(arg) for arg in node.args]
        if any(a is None for a in args):
            return None
        fname = node.func.id
        if fname == "min":
            return min(args[0], args[1])
        if fname == "max":
            return max(args[0], args[1])
        if fname == "clamp":
            return max(args[1], min(args[2], args[0]))
        if fname == "round":
            return float(round(args[0]))
        if fname == "abs":
            return abs(args[0])
    return None


def parse_expression(expr: str):
    if not isinstance(expr, str):
        raise ValidationError("Expression must be a string")
    stripped = expr.strip()
    if not (1 <= len(expr) <= 64) or not stripped or not EXPR_RE.match(expr):
        raise ValidationError("Invalid expression characters or length")
    try:
        for tok in tokenize.generate_tokens(io.StringIO(stripped).readline):
            if tok.type == tokenize.NUMBER and not DECIMAL_NUM_RE.fullmatch(tok.string):
                raise ValidationError("Invalid numeric literal in expression")
    except tokenize.TokenError as exc:
        raise ValidationError("Invalid expression syntax") from exc
    try:
        tree = ast.parse(stripped, mode="eval")
    except SyntaxError as exc:
        raise ValidationError("Invalid expression syntax") from exc

    node_count = 0

    def walk(node, depth):
        nonlocal node_count
        if depth > EXPR_MAX_DEPTH:
            raise ValidationError("Expression exceeds maximum nesting depth")
        node_count += 1
        if node_count > EXPR_MAX_NODES:
            raise ValidationError("Expression exceeds maximum node count")
        if isinstance(node, ast.Constant):
            if (
                isinstance(node.value, bool)
                or not isinstance(node.value, (int, float))
                or not math.isfinite(node.value)
            ):
                raise ValidationError("Expression constants must be finite numbers")
            return
        if isinstance(node, ast.Name):
            if not isinstance(node.ctx, ast.Load) or node.id not in EXPR_VARIABLES:
                raise ValidationError(f"Disallowed expression variable: {node.id}")
            return
        if isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, (ast.UAdd, ast.USub)):
                raise ValidationError("Disallowed unary operator in expression")
            walk(node.operand, depth + 1)
            return
        if isinstance(node, ast.BinOp):
            if not isinstance(
                node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod)
            ):
                raise ValidationError("Disallowed binary operator in expression")
            walk(node.left, depth + 1)
            walk(node.right, depth + 1)
            if isinstance(node.op, (ast.Div, ast.Mod)):
                const_right = _try_const_value(node.right)
                if const_right is not None and const_right == 0.0:
                    raise ValidationError("Literal division or modulo by zero is not allowed")
            return
        if isinstance(node, ast.Call):
            if (
                not isinstance(node.func, ast.Name)
                or node.func.id not in EXPR_FUNCTIONS
                or node.keywords
            ):
                raise ValidationError("Disallowed function call in expression")
            expected_arity = EXPR_FUNCTIONS[node.func.id]
            if len(node.args) != expected_arity:
                raise ValidationError(
                    f"Function '{node.func.id}' requires {expected_arity} argument(s)"
                )
            for arg in node.args:
                walk(arg, depth + 1)
            return
        raise ValidationError("Disallowed syntax in expression")

    walk(tree.body, 1)
    return tree


def eval_expression(expr: str, context: dict) -> float:
    tree = parse_expression(expr)
    result = _eval_expr_node(tree.body, context or {})
    if not math.isfinite(result):
        return 0.0
    return float(result)


_GARMIN_SAFE_LIMIT = 0.4849  # radius 0.5 - margin 0.015 with float safety margin
_WEAROS_SAFE_LIMIT = 0.4899  # radius 0.5 - margin 0.01 with float safety margin
_SAMPLE_METRIC_STR = {
    "battery_pct": ("85", "{value}%"),
    "steps": ("6420", "{value}"),
    "heart_rate": ("72", "{value} BPM"),
    "calories": ("320", "{value} kcal"),
    "weather_temp": ("22", "{value}°C"),
    "body_battery": ("78", "{value}"),
}
_SAMPLE_EXPR_CONTEXT = {
    "battery_pct": 85.0,
    "steps": 6420.0,
    "heart_rate": 72.0,
    "calories": 320.0,
    "weather_temp": 22.0,
    "body_battery": 78.0,
    "hour": 8.0,
    "minute": 8.0,
    "second": 0.0,
    "day": 28.0,
}
_V2_FIELD_BOUNDS = {
    "image": {"size": (0.03, 2.0)},
    "animation": {"size": (0.03, 1.5)},
    "complication": {"size": (0.05, 0.45)},
    "time": {"size": (0.03, 0.4)},
    "date": {"size": (0.03, 0.4)},
    "metric": {"size": (0.03, 0.4)},
    "hand": {"length": (0.05, 0.5), "width": (0.005, 0.1), "pivotRadius": (0.0, 0.08)},
    "arc": {"radius": (0.05, 0.5), "stroke": (0.005, 0.1)},
}


def _clamp(value, lo, hi):
    return max(lo, min(hi, value))


def _format_eval_number(val: float) -> str:
    if abs(val - round(val)) < 1e-9:
        return str(int(round(val)))
    return f"{round(val, 2):g}"


def _text_half_extents(layer):
    ltype = layer["type"]
    if ltype == "time":
        size = layer.get("size", 0.17)
        w_mult = 4.5 if layer.get("format") == "HH:mm:ss" else 3.04
        return size * w_mult / 2.0, size * 1.12 / 2.0
    if ltype == "date":
        size = layer.get("size", 0.07)
        fmt = layer.get("format", "dd")
        w_mult = 1.37 if fmt == "dd" else (2.9 if fmt == "MM-dd" else 3.5)
        return size * w_mult / 2.0, size * 1.12 / 2.0
    if ltype == "complication":
        size = layer.get("size", 0.18)
        return size / 2.0, size / 2.0
    if ltype == "animation":
        size = layer.get("size", 0.3)
        return size / 2.0, size / 2.0
    size = layer.get("size", 0.07)
    raw, default_tpl = _SAMPLE_METRIC_STR[layer["binding"]]
    if "expression" in layer:
        try:
            raw = _format_eval_number(
                eval_expression(layer["expression"], _SAMPLE_EXPR_CONTEXT)
            )
        except ValidationError:
            pass
    tpl = layer.get("template") or default_tpl
    text = tpl.replace("{value}", raw) if "{value}" in tpl else tpl
    w_mult = max(1.37, len(text) * 0.62)
    return size * w_mult / 2.0, size * 1.12 / 2.0


def _clamp_box_to_round(gx, gy, half_w, half_h, layer, bounds, default_size, safe_limit, limit_thresh):
    dx, dy = gx - 0.5, gy - 0.5
    if math.hypot(abs(dx) + half_w, abs(dy) + half_h) <= limit_thresh:
        return gx, gy, False
    if math.hypot(half_w, half_h) > safe_limit:
        factor = safe_limit / math.hypot(half_w, half_h)
        base_size = layer.get("size", default_size)
        if "size" in bounds:
            layer["size"] = round(_clamp(base_size * factor, *bounds["size"]), 6)
        return 0.5, 0.5, True
    lo_t, hi_t = 0.0, 1.0
    for _ in range(40):
        mid = (lo_t + hi_t) / 2.0
        if math.hypot(abs(mid * dx) + half_w, abs(mid * dy) + half_h) <= safe_limit:
            lo_t = mid
        else:
            hi_t = mid
    return 0.5 + lo_t * dx, 0.5 + lo_t * dy, True


def map_cff_to_platform(source_revision, target_platform):
    if target_platform not in ("wearos", "garmin", "huawei", "apple"):
        raise ValidationError(f"Unsupported target platform: {target_platform}")
    src_cff = copy.deepcopy(source_revision.cff)
    source_platform = source_revision.variant.platform
    geom = GEOMETRY[source_platform]
    src_w, src_h = geom["width"], geom["height"]
    max_dim = max(src_w, src_h)
    scale_x = src_w / max_dim
    scale_y = src_h / max_dim
    scale_dim = min(src_w, src_h) / max_dim
    is_v1 = src_cff.get("schemaVersion", 1) == 1
    warnings = []

    if target_platform in ("wearos", "garmin"):
        limit_thresh = 0.485 if target_platform == "garmin" else 0.49
        safe_limit = _GARMIN_SAFE_LIMIT if target_platform == "garmin" else _WEAROS_SAFE_LIMIT
        target_label = "Garmin" if target_platform == "garmin" else "Wear OS"
        target_dim_label = "454x454" if target_platform == "garmin" else "450x450"

        if is_v1 or not isinstance(src_cff.get("aod"), dict):
            aod = {
                "enabled": True,
                "maxOnPixelRatio": 0.10,
                "dimColor": "#8A8A8A",
                "pixelShift": True,
            }
        else:
            aod = copy.deepcopy(src_cff["aod"])
            aod["enabled"] = bool(aod.get("enabled", True))
            if target_platform == "garmin" and aod.get("maxOnPixelRatio", 0.10) > 0.10:
                aod["maxOnPixelRatio"] = 0.10
                warnings.append(
                    "Clamped aod.maxOnPixelRatio to 0.10 for Garmin AMOLED burn-in compliance."
                )
            else:
                aod.setdefault("maxOnPixelRatio", 0.10)
            aod.setdefault("dimColor", "#8A8A8A")
            aod.setdefault("pixelShift", True)

        layers = []
        for raw_layer in src_cff.get("layers", []):
            layer = copy.deepcopy(raw_layer)
            ltype = layer["type"]
            bounds = _V2_FIELD_BOUNDS.get(ltype, {})

            ax, ay = layer["anchor"]
            gx = _clamp(0.5 + (ax - 0.5) * scale_x, 0.0, 1.0)
            gy = _clamp(0.5 + (ay - 0.5) * scale_y, 0.0, 1.0)

            for field, (lo, hi) in bounds.items():
                if field in layer:
                    layer[field] = round(_clamp(layer[field] * scale_dim, lo, hi), 6)

            clamped = False
            dx, dy = gx - 0.5, gy - 0.5
            dist = math.hypot(dx, dy)

            if ltype == "image" or (ltype == "animation" and layer.get("size", 0.3) >= 0.95):
                if dist > limit_thresh:
                    t = safe_limit / dist
                    gx = 0.5 + dx * t
                    gy = 0.5 + dy * t
                    clamped = True
            elif ltype in ("hand", "arc"):
                reach = (
                    layer["length"]
                    if ltype == "hand"
                    else layer["radius"] + layer["stroke"] / 2.0
                )
                if dist + reach > limit_thresh:
                    clamped = True
                    if reach > safe_limit:
                        if ltype == "hand":
                            layer["length"] = round(
                                _clamp(safe_limit, *bounds["length"]), 6
                            )
                            reach = layer["length"]
                        else:
                            layer["radius"] = round(
                                _clamp(
                                    safe_limit - layer["stroke"] / 2.0,
                                    *bounds["radius"],
                                ),
                                6,
                            )
                            if layer["radius"] + layer["stroke"] / 2.0 > safe_limit:
                                layer["stroke"] = round(
                                    _clamp(
                                        (safe_limit - layer["radius"]) * 2.0,
                                        *bounds["stroke"],
                                    ),
                                    6,
                                )
                            reach = layer["radius"] + layer["stroke"] / 2.0
                    if dist > 0 and dist + reach > safe_limit:
                        max_dist = max(0.0, safe_limit - reach)
                        t = max_dist / dist
                        gx = 0.5 + dx * t
                        gy = 0.5 + dy * t
            elif ltype in ("complication", "animation"):
                half_w, half_h = _text_half_extents(layer)
                default_sz = 0.18 if ltype == "complication" else 0.3
                gx, gy, clamped = _clamp_box_to_round(
                    gx, gy, half_w, half_h, layer, bounds, default_sz, safe_limit, limit_thresh
                )
            else:
                half_w, half_h = _text_half_extents(layer)
                default_sz = 0.17 if ltype == "time" else 0.07
                gx, gy, clamped = _clamp_box_to_round(
                    gx, gy, half_w, half_h, layer, bounds, default_sz, safe_limit, limit_thresh
                )

            layer["anchor"] = [
                round(_clamp(gx, 0.0, 1.0), 6),
                round(_clamp(gy, 0.0, 1.0), 6),
            ]
            if clamped:
                warnings.append(
                    f"Layer '{layer['id']}' was clamped to fit the {target_label} round safe area ({target_dim_label})."
                )

            if is_v1:
                if ltype == "image":
                    layer.setdefault("aodVisible", False)
                    layer.setdefault("aodStyle", "hide")
                elif ltype == "time":
                    layer.setdefault("aodVisible", True)
                    layer.setdefault("aodStyle", "outline")
                elif ltype == "date":
                    layer.setdefault("aodVisible", True)
                    layer.setdefault("aodStyle", "keep")

            if source_platform == "apple" and layer.get("locked"):
                layer["locked"] = False
                warnings.append(
                    f"Unlocked Apple system clock layer '{layer['id']}' for {target_label} customization."
                )

            if ltype in ("metric", "arc"):
                binding = layer.get("binding")
                expr = layer.get("expression", "")
                if target_platform == "garmin":
                    if binding == "body_battery":
                        if not layer.get("fallback"):
                            layer["fallback"] = "battery_pct"
                        warnings.append(
                            f"Metric '{layer['id']}' (body_battery) uses SensorHistory.getBodyBatteryHistory() with fallback '{layer['fallback']}'."
                        )
                    elif binding == "weather_temp":
                        warnings.append(
                            f"Metric '{layer['id']}' (weather_temp) uses Toybox.Weather runtime guard and fallback when unavailable."
                        )
                    elif binding == "calories" and source_platform == "wearos":
                        warnings.append(
                            f"Metric '{layer['id']}' (calories) derived from Wear OS maps to Garmin ActivityMonitor.getInfo().calories."
                        )
                elif target_platform == "wearos":
                    if binding == "body_battery" or "body_battery" in expr:
                        if not layer.get("fallback"):
                            layer["fallback"] = "battery_pct"
                        warnings.append(
                            f"Metric '{layer['id']}' (body_battery) is Garmin-specific; Wear OS falls back to '{layer.get('fallback', 'battery_pct')}'."
                        )

            if (
                target_platform == "garmin"
                and ltype == "hand"
                and layer.get("unit") == "second"
                and layer.get("aodVisible") is True
            ):
                layer["aodVisible"] = False
                warnings.append(
                    f"Second hand layer '{layer['id']}' cannot remain visible in Garmin AOD; forced aodVisible=False."
                )

            layers.append(layer)

        derived = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": GEOMETRY[target_platform]["target"],
            "theme": src_cff.get("theme", "tide"),
            "aod": aod,
            "layers": layers,
        }
        if not SCHEMA.is_valid(derived):
            raise ValidationError(f"Derived {target_label} CFF failed schema validation")
        return derived, warnings

    if target_platform == "huawei":
        if "aod" in src_cff:
            warnings.append(
                "Huawei CFF v1 does not support AOD configuration; stripped 'aod' settings."
            )
        layers = []
        for raw_layer in src_cff.get("layers", []):
            ltype = raw_layer["type"]
            if ltype in ("hand", "metric", "arc", "complication", "animation"):
                warnings.append(
                    f"Dropped unsupported '{ltype}' layer '{raw_layer['id']}' when mapping to Huawei CFF v1."
                )
                continue
            layer = {
                "id": raw_layer["id"],
                "type": ltype,
                "anchor": [
                    round(_clamp(0.5 + (raw_layer["anchor"][0] - 0.5) * scale_x, 0.0, 1.0), 6),
                    round(_clamp(0.5 + (raw_layer["anchor"][1] - 0.5) * scale_y, 0.0, 1.0), 6),
                ],
            }
            if "locked" in raw_layer:
                if source_platform == "apple" and raw_layer["locked"]:
                    layer["locked"] = False
                    warnings.append(
                        f"Unlocked Apple system clock layer '{raw_layer['id']}' for Huawei customization."
                    )
                else:
                    layer["locked"] = bool(raw_layer["locked"])
            if {"aodVisible", "aodStyle", "aodColor"} & raw_layer.keys():
                warnings.append(
                    f"Stripped v2 AOD properties from layer '{raw_layer['id']}' for Huawei CFF v1."
                )

            if ltype == "image":
                layer["asset"] = raw_layer["asset"]
                layer["crop"] = copy.deepcopy(raw_layer["crop"])
                if raw_layer.get("fit") != "cover":
                    warnings.append(
                        f"Image layer '{raw_layer['id']}' fit '{raw_layer.get('fit')}' converted to 'cover' for Huawei CFF v1."
                    )
                layer["fit"] = "cover"
                if "size" in raw_layer:
                    layer["size"] = round(_clamp(raw_layer["size"] * scale_dim, 0.03, 2.0), 6)
                dx, dy = layer["anchor"][0] - 0.5, layer["anchor"][1] - 0.5
                dist = math.hypot(dx, dy)
                if dist > 0.485:
                    t = _GARMIN_SAFE_LIMIT / dist
                    layer["anchor"] = [
                        round(_clamp(0.5 + dx * t, 0.0, 1.0), 6),
                        round(_clamp(0.5 + dy * t, 0.0, 1.0), 6),
                    ]
                    warnings.append(
                        f"Layer '{layer['id']}' was clamped to fit the Huawei round safe area (466x466)."
                    )
            elif ltype == "time":
                if raw_layer.get("format") != "HH:mm":
                    warnings.append(
                        f"Time layer '{raw_layer['id']}' format '{raw_layer.get('format')}' converted to 'HH:mm' for Huawei CFF v1."
                    )
                layer["format"] = "HH:mm"
                layer["color"] = raw_layer["color"]
                if "font" in raw_layer:
                    layer["font"] = raw_layer["font"]
                layer["size"] = round(
                    _clamp(raw_layer.get("size", 0.17) * scale_dim, 0.03, 0.4), 6
                )
                hw, hh = _text_half_extents(layer)
                gx, gy, clamped = _clamp_box_to_round(
                    layer["anchor"][0],
                    layer["anchor"][1],
                    hw,
                    hh,
                    layer,
                    {"size": (0.03, 0.4)},
                    0.17,
                    _GARMIN_SAFE_LIMIT,
                    0.485,
                )
                layer["anchor"] = [round(_clamp(gx, 0.0, 1.0), 6), round(_clamp(gy, 0.0, 1.0), 6)]
                if clamped:
                    warnings.append(
                        f"Layer '{layer['id']}' was clamped to fit the Huawei round safe area (466x466)."
                    )
            elif ltype == "date":
                if raw_layer.get("format") != "dd":
                    warnings.append(
                        f"Date layer '{raw_layer['id']}' format '{raw_layer.get('format')}' converted to 'dd' for Huawei CFF v1."
                    )
                layer["format"] = "dd"
                layer["color"] = raw_layer["color"]
                if "font" in raw_layer:
                    layer["font"] = raw_layer["font"]
                layer["size"] = round(
                    _clamp(raw_layer.get("size", 0.07) * scale_dim, 0.03, 0.4), 6
                )
                hw, hh = _text_half_extents(layer)
                gx, gy, clamped = _clamp_box_to_round(
                    layer["anchor"][0],
                    layer["anchor"][1],
                    hw,
                    hh,
                    layer,
                    {"size": (0.03, 0.4)},
                    0.07,
                    _GARMIN_SAFE_LIMIT,
                    0.485,
                )
                layer["anchor"] = [round(_clamp(gx, 0.0, 1.0), 6), round(_clamp(gy, 0.0, 1.0), 6)]
                if clamped:
                    warnings.append(
                        f"Layer '{layer['id']}' was clamped to fit the Huawei round safe area (466x466)."
                    )
            layers.append(layer)

        if len(layers) > 12:
            layers = layers[:12]
            warnings.append("Truncated layers to 12 for Huawei CFF v1 limit.")

        derived = {
            "schemaVersion": 1,
            "profileVersion": 1,
            "target": "huawei-round-pilot",
            "theme": src_cff.get("theme", "tide"),
            "layers": layers,
        }
        if not SCHEMA.is_valid(derived):
            raise ValidationError("Derived Huawei CFF failed schema validation")
        return derived, warnings

    # target_platform == "apple"
    if "aod" in src_cff:
        warnings.append(
            "Apple Photos CFF v1 does not support AOD configuration; stripped 'aod' settings."
        )
    image_layers = []
    apple_clock = copy.deepcopy(GEOMETRY["appleClock"])
    for raw_layer in src_cff.get("layers", []):
        ltype = raw_layer["type"]
        if ltype != "image":
            warnings.append(
                f"Dropped '{ltype}' layer '{raw_layer['id']}' because Apple Photos only supports image layers beneath the system clock."
            )
            continue
        lid = raw_layer["id"]
        if lid == apple_clock["id"]:
            lid = f"{lid}_img"
        layer = {
            "id": lid,
            "type": "image",
            "anchor": [
                round(_clamp(raw_layer["anchor"][0], 0.0, 1.0), 6),
                round(_clamp(raw_layer["anchor"][1], 0.0, 1.0), 6),
            ],
            "asset": raw_layer["asset"],
            "fit": "cover",
            "crop": copy.deepcopy(raw_layer["crop"]),
        }
        if raw_layer.get("fit") != "cover":
            warnings.append(
                f"Image layer '{raw_layer['id']}' fit '{raw_layer.get('fit')}' converted to 'cover' for Apple Photos."
            )
        if "size" in raw_layer:
            layer["size"] = round(_clamp(raw_layer["size"], 0.03, 2.0), 6)
        if "locked" in raw_layer:
            layer["locked"] = bool(raw_layer["locked"])
        image_layers.append(layer)

    if len(image_layers) > 11:
        image_layers = image_layers[:11]
        warnings.append("Truncated image layers to 11 to reserve top slot for Apple system clock.")

    derived = {
        "schemaVersion": 1,
        "profileVersion": 1,
        "target": "apple-photos-pilot",
        "theme": src_cff.get("theme", "tide"),
        "layers": [*image_layers, apple_clock],
    }
    if not SCHEMA.is_valid(derived):
        raise ValidationError("Derived Apple CFF failed schema validation")
    return derived, warnings


def derive_garmin_cff(source_revision):
    return map_cff_to_platform(source_revision, "garmin")
