import copy
import hashlib
import json
import math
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
    for layer in layers:
        if layer["type"] == "image":
            if {"color", "font", "format"} & layer.keys():
                raise ValidationError("Image layers cannot have text properties")
            x, y, w, h = layer["crop"]
            if min(w, h) < 0.01 or x + w > 1.000001 or y + h > 1.000001:
                raise ValidationError("Crop bounds exceed source image")
            assets[layer["id"]] = layer["asset"]
        elif {"asset", "crop", "fit"} & layer.keys() or layer.get("size", 0.1) > 0.4:
            raise ValidationError("Unsupported text layer properties")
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
        layer["crop"] != [0, 0, 1, 1]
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
        if layer["type"] != "image":
            continue
        asset = assets[layer["id"]]
        license = getattr(asset, "license", None)
        if license and license.expires and license.expires <= now():
            raise ValidationError("Asset license expired; please remove or replace it")
        if not license or license.remix:
            continue
        unchanged = (
            original.get(layer["id"]) == layer or sourced.get(layer["id"]) == layer
        )
        if not unchanged and user.pk != asset.author_id:
            raise ValidationError("Asset is not licensed for remixing and cannot be inserted or modified")
        if transformed(layer):
            raise ValidationError("Non-remixable assets cannot be cropped, scaled, or moved")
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
    layers = dict(restricted)
    return (
        any(
            transformed(layer)
            for layer in revision.cff["layers"]
            if layer["id"] in layers
        )
        or Reference.objects.filter(asset_id__in=layers.values())
        .exclude(revision__variant_id=revision.variant_id)
        .exists()
    )


_GARMIN_SAFE_LIMIT = 0.4849  # radius 0.5 - margin 0.015 with float safety margin
_SAMPLE_METRIC_STR = {
    "battery_pct": ("85", "{value}%"),
    "steps": ("6420", "{value}"),
    "heart_rate": ("72", "{value} BPM"),
    "calories": ("320", "{value} kcal"),
    "weather_temp": ("22", "{value}°C"),
    "body_battery": ("78", "{value}"),
}
_V2_FIELD_BOUNDS = {
    "image": {"size": (0.03, 2.0)},
    "time": {"size": (0.03, 0.4)},
    "date": {"size": (0.03, 0.4)},
    "metric": {"size": (0.03, 0.4)},
    "hand": {"length": (0.05, 0.5), "width": (0.005, 0.1), "pivotRadius": (0.0, 0.08)},
    "arc": {"radius": (0.05, 0.5), "stroke": (0.005, 0.1)},
}


def _clamp(value, lo, hi):
    return max(lo, min(hi, value))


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
    size = layer.get("size", 0.07)
    raw, default_tpl = _SAMPLE_METRIC_STR[layer["binding"]]
    tpl = layer.get("template") or default_tpl
    text = tpl.replace("{value}", raw) if "{value}" in tpl else tpl
    w_mult = max(1.37, len(text) * 0.62)
    return size * w_mult / 2.0, size * 1.12 / 2.0


def derive_garmin_cff(source_revision):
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
        if aod.get("maxOnPixelRatio", 0.10) > 0.10:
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

        # Aspect-preserving coordinate normalization from source geometry to 454x454 round.
        ax, ay = layer["anchor"]
        gx = _clamp(0.5 + (ax - 0.5) * scale_x, 0.0, 1.0)
        gy = _clamp(0.5 + (ay - 0.5) * scale_y, 0.0, 1.0)

        for field, (lo, hi) in bounds.items():
            if field in layer:
                layer[field] = round(_clamp(layer[field] * scale_dim, lo, hi), 6)

        # Radial safe-area clamping (radius = 0.5, margin = 0.015 -> limit 0.485).
        clamped = False
        dx, dy = gx - 0.5, gy - 0.5
        dist = math.hypot(dx, dy)

        if ltype == "image":
            if dist > 0.485:
                t = _GARMIN_SAFE_LIMIT / dist
                gx = 0.5 + dx * t
                gy = 0.5 + dy * t
                clamped = True
        elif ltype in ("hand", "arc"):
            reach = (
                layer["length"]
                if ltype == "hand"
                else layer["radius"] + layer["stroke"] / 2.0
            )
            if dist + reach > 0.485:
                clamped = True
                if reach > _GARMIN_SAFE_LIMIT:
                    if ltype == "hand":
                        layer["length"] = round(
                            _clamp(_GARMIN_SAFE_LIMIT, *bounds["length"]), 6
                        )
                        reach = layer["length"]
                    else:
                        layer["radius"] = round(
                            _clamp(
                                _GARMIN_SAFE_LIMIT - layer["stroke"] / 2.0,
                                *bounds["radius"],
                            ),
                            6,
                        )
                        if layer["radius"] + layer["stroke"] / 2.0 > _GARMIN_SAFE_LIMIT:
                            layer["stroke"] = round(
                                _clamp(
                                    (_GARMIN_SAFE_LIMIT - layer["radius"]) * 2.0,
                                    *bounds["stroke"],
                                ),
                                6,
                            )
                        reach = layer["radius"] + layer["stroke"] / 2.0
                if dist > 0 and dist + reach > _GARMIN_SAFE_LIMIT:
                    max_dist = max(0.0, _GARMIN_SAFE_LIMIT - reach)
                    t = max_dist / dist
                    gx = 0.5 + dx * t
                    gy = 0.5 + dy * t
        else:
            half_w, half_h = _text_half_extents(layer)
            if math.hypot(abs(dx) + half_w, abs(dy) + half_h) > 0.485:
                clamped = True
                if math.hypot(half_w, half_h) > _GARMIN_SAFE_LIMIT:
                    gx, gy = 0.5, 0.5
                    base_size = layer.get("size", 0.17 if ltype == "time" else 0.07)
                    factor = _GARMIN_SAFE_LIMIT / math.hypot(half_w, half_h)
                    layer["size"] = round(
                        _clamp(base_size * factor, *bounds["size"]), 6
                    )
                else:
                    lo_t, hi_t = 0.0, 1.0
                    for _ in range(40):
                        mid = (lo_t + hi_t) / 2.0
                        if (
                            math.hypot(abs(mid * dx) + half_w, abs(mid * dy) + half_h)
                            <= _GARMIN_SAFE_LIMIT
                        ):
                            lo_t = mid
                        else:
                            hi_t = mid
                    gx = 0.5 + lo_t * dx
                    gy = 0.5 + lo_t * dy

        layer["anchor"] = [round(_clamp(gx, 0.0, 1.0), 6), round(_clamp(gy, 0.0, 1.0), 6)]
        if clamped:
            warnings.append(
                f"Layer '{layer['id']}' was clamped to fit the Garmin round safe area (454x454)."
            )

        # CFF v1 -> v2 AOD defaults and Apple locked clock unlock.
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
                f"Unlocked Apple system clock layer '{layer['id']}' for Garmin customization."
            )

        # Semantic capability fallback & warnings.
        if ltype in ("metric", "arc"):
            binding = layer.get("binding")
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

        if ltype == "hand" and layer.get("unit") == "second" and layer.get("aodVisible") is True:
            layer["aodVisible"] = False
            warnings.append(
                f"Second hand layer '{layer['id']}' cannot remain visible in Garmin AOD; forced aodVisible=False."
            )

        layers.append(layer)

    derived = {
        "schemaVersion": 2,
        "profileVersion": 1,
        "target": "garmin-round-454",
        "theme": src_cff.get("theme", "tide"),
        "aod": aod,
        "layers": layers,
    }
    if not SCHEMA.is_valid(derived):
        raise ValidationError("Derived Garmin CFF failed schema validation")
    return derived, warnings
