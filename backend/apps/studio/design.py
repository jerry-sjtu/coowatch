import hashlib
import json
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
    if platform == "wearos":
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
    if cff.get("target") == "wearos-round-450":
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
