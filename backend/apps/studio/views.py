import copy
import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.timezone import now
from django.views.decorators.http import require_POST
from PIL import Image, ImageOps
from rest_framework import serializers as s
from rest_framework.decorators import api_view
from rest_framework.response import Response

from apps.projects.models import Project, WriteReceipt
from apps.releases.views import allowed
from config.api import Conflict, membership, validate, write_once
from config.pagination import before, cursor, page

from .collaboration import link_data, owner, shareable
from .design import (
    GEOMETRY,
    _requires_cff_v2,
    artwork,
    canonical,
    check_usage,
    derive_garmin_cff,
    forbidden_remix,
    map_cff_to_platform,
    merge,
    sha,
    template,
    uid,
    validate_design,
)
from .jobs import info, quota
from .models import Draft, Link, Proposal, Reference, Revision, Task, Variant
from .render import backdrop, box, png, read_asset, render, themed
from .signing import snapshot_info
from .versions import compare, draft_info, invalidate, set_draft


def version(r):
    return {
        "id": uid(r),
        "seq": r.seq,
        "author": r.author.first_name,
        "note": r.note,
        "minutes": r.minutes,
        "main": r.main,
        "parent": uid(r.parent),
        "source": uid(r.source),
        "cff": r.cff,
        "digest": r.digest,
        "contributors": [uid(u) for u in r.contributors.all()],
    }


def asset_data(a):
    license = None
    if hasattr(a, "license"):
        l = a.license
        license = {
            "commercial": l.commercial,
            "remix": l.remix,
            "region": l.region,
            "expires": l.expires,
            "proof": l.proof,
        }
    return {
        "id": uid(a),
        "author": a.author.first_name,
        "user": uid(a.author),
        "size": a.size,
        "created": a.created,
        "license": license,
        "digest": a.digest,
    }


def revisions(v, token=None):
    query = (
        Revision.objects.filter(variant=v)
        .select_related("author", "source", "parent")
        .prefetch_related("contributors")
        .order_by("-seq")
    )
    items, more = page(before(query, token, "seq"), 12)
    proposals = []
    for p in Proposal.objects.select_related("revision__parent").filter(
        revision__in=items
    ):
        proposals.append(
            {
                "id": uid(p),
                "revision": uid(p.revision),
                "state": p.state,
                "conflicts": compare(v, p, {})[1] if p.state == "open" else [],
                "base": {"seq": p.revision.parent.seq, "cff": p.revision.parent.cff}
                if p.revision.parent_id
                else None,
            }
        )
    return {
        "history": [version(r) for r in items],
        "proposals": proposals,
        "next_history": more,
    }


def assets(project, token=None):
    query = artwork(project).select_related("author", "license").order_by("-pk")
    items, more = page(before(query, token), 16)
    return {"assets": [asset_data(a) for a in items], "next_assets": more}


@api_view(["GET"])
def more(request, id, platform, section):
    project = membership(request, id).project
    allowed(platform)
    if section == "assets":
        return Response(assets(project, cursor(request)))
    v = get_object_or_404(Variant, project=project, platform=platform)
    return Response({"head": uid(v.head), **revisions(v, cursor(request))})


@api_view(["GET"])
def thread(request, id):
    r = get_object_or_404(Revision, public_id=id)
    membership(request, r.variant.project.public_id)
    allowed(r.variant.platform)
    rows, more = page(
        before(r.comment_set.select_related("author").order_by("-pk"), cursor(request)),
        20,
    )
    return Response(
        {
            "comments": [
                {
                    "id": uid(c),
                    "revision": uid(r),
                    "layer": c.layer,
                    "body": c.body,
                    "position": c.position,
                    "blocking": c.blocking,
                    "resolved": c.resolved,
                    "author": c.author.first_name,
                    "user": uid(c.author),
                }
                for c in rows
            ],
            "next_comments": more,
        }
    )


@api_view(["POST"])
@transaction.atomic
def studio(request, id, platform):
    member = membership(request, id, True)
    allowed(platform)
    project = member.project
    v, _ = Variant.objects.get_or_create(project=project, platform=platform)
    draft, _ = Draft.objects.get_or_create(
        variant=v,
        author=request.user,
        defaults={"cff": v.head.cff if v.head else template(platform), "base": v.head},
    )
    other_variants = list(
        Variant.objects.filter(
            project=project,
            platform__in=settings.PILOT_ENABLED,
            head__isnull=False,
        )
        .exclude(pk=v.pk)
        .select_related("head__author", "head__parent", "head__source")
        .prefetch_related("head__contributors")
        .order_by("pk")
    )
    other = other_variants[0] if other_variants else None
    sources = {ov.platform: version(ov.head) for ov in other_variants}
    if (
        v.current_id
        and v.head.reference_set.filter(asset__license__expires__lte=now()).exists()
    ):
        invalidate(v)
    links = (
        [
            link_data(l)
            for l in project.link_set.select_related("recipient", "revision").order_by(
                "-pk"
            )[:30]
        ]
        if member.role == "owner"
        else []
    )
    used_asset_ids = []
    for doc in [draft.cff, *(ov.head.cff for ov in other_variants)]:
        if doc.get("schemaVersion") == 3:
            from .cff_v3 import collect_v3_asset_uuids

            used_asset_ids.extend(collect_v3_asset_uuids(doc))
            continue
        for l in doc.get("layers", []):
            if "asset" in l:
                used_asset_ids.append(l["asset"])
            if "frames" in l:
                used_asset_ids.extend(l["frames"])
    return Response(
        {
            "id": uid(v),
            "head": uid(v.head),
            "draft": draft_info(draft),
            "template": template(platform),
            "other": version(other.head) if other and other.head else None,
            "sources": sources,
            "current": version(v.head) if v.head else None,
            "minutes": v.revision_set.aggregate(total=Sum("minutes"))["total"] or 0,
            "count": v.seq,
            **revisions(v),
            "members": [
                {"id": uid(m.user), "name": m.user.first_name, "role": m.role}
                for m in project.member_set.select_related("user")
            ],
            "links": links,
            **assets(project),
            "restricted": list(
                artwork(project)
                .filter(
                    license__remix=False,
                    public_id__in=used_asset_ids,
                )
                .values_list("public_id", flat=True)
            ),
            "jobs": [
                info(t)
                for t in Task.objects.filter(project=project, author=request.user)
                .exclude(kind__in=("check", "compile"))
                .order_by("-pk")[:20]
            ],
            "quota": quota(request.user),
            "external": bool(settings.IMAGE_GATEWAY),
            "model": settings.IMAGE_MODEL,
            "snapshot": snapshot_info(v.current) if v.current else None,
        }
    )


@require_POST
def preview(request):
    link = get_object_or_404(
        Link,
        token_hash=sha(request.POST.get("token", "").encode()),
        recipient=None,
        revision__isnull=False,
        revoked=False,
        expires__gt=now(),
        revision__variant__platform__in=settings.PILOT_ENABLED,
    )
    if not shareable(link.revision):
        raise Http404
    image, _, _ = render(link.revision)
    image.thumbnail((320, 320))
    return HttpResponse(png(image), content_type="image/png")


def _cropped_layer_png(asset, layer, canvas_w, canvas_h):
    import math

    x, y, width, height = layer.get("crop", [0, 0, 1, 1])
    with Image.open(io.BytesIO(read_asset(asset))) as raw:
        raw = ImageOps.exif_transpose(raw)
        a, b = raw.size
        cropped = raw.crop(
            (
                math.floor(x * a),
                math.floor(y * b),
                math.ceil((x + width) * a),
                math.ceil((y + height) * b),
            )
        ).convert("RGBA")
    left, top, right, bottom = box(layer, canvas_w, canvas_h)
    target_w = max(1, round(right - left))
    target_h = max(1, round(bottom - top))
    if layer.get("fit") == "contain":
        contained = ImageOps.contain(cropped, (target_w, target_h))
        tile = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
        tile.paste(
            contained,
            ((target_w - contained.width) // 2, (target_h - contained.height) // 2),
            contained,
        )
    else:
        tile = ImageOps.fit(cropped, (target_w, target_h))
    return png(tile)


_XML_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _sanitize_xml_text(value):
    if value is None:
        return ""
    return _XML_CONTROL_RE.sub("", str(value))


def _xml_bytes(root):
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _write_huawei_export(z, r, project, entries, asset_map, preview_img, warnings):
    w, h = GEOMETRY["huawei"]["width"], GEOMETRY["huawei"]["height"]
    theme = _sanitize_xml_text(r.cff.get("theme", "tide"))
    project_name = _sanitize_xml_text(project.name)
    author_name = _sanitize_xml_text(r.author.first_name or "Coowatch Author")
    slug = _sanitize_xml_text(project.slug)

    desc = ET.Element("WatchFace", {"version": f"1.0.{r.seq}", "resolution": f"{w}x{h}"})
    ET.SubElement(desc, "title").text = project_name
    ET.SubElement(desc, "author").text = author_name
    ET.SubElement(desc, "theme").text = theme
    ET.SubElement(desc, "revision").text = _sanitize_xml_text(uid(r))
    ET.SubElement(desc, "digest").text = _sanitize_xml_text(r.digest)
    z.writestr("huawei/description.xml", _xml_bytes(desc))

    info_el = ET.Element("WatchFaceInfo")
    ET.SubElement(info_el, "packageName").text = f"com.coowatch.huawei.{slug}"
    ET.SubElement(info_el, "versionCode").text = str(r.seq)
    ET.SubElement(info_el, "shape").text = "round"
    ET.SubElement(info_el, "width").text = str(w)
    ET.SubElement(info_el, "height").text = str(h)
    z.writestr("huawei/watchface/watch_face_info.xml", _xml_bytes(info_el))

    cfg = ET.Element(
        "WatchFaceConfig",
        {
            "width": str(w),
            "height": str(h),
            "schemaVersion": str(r.cff.get("schemaVersion", 1)),
        },
    )
    aod_cfg = r.cff.get("aod")
    if isinstance(aod_cfg, dict):
        aod_attrs = {"enabled": "true" if aod_cfg.get("enabled") else "false"}
        if "maxOnPixelRatio" in aod_cfg:
            aod_attrs["maxOnPixelRatio"] = str(aod_cfg["maxOnPixelRatio"])
        if "dimColor" in aod_cfg:
            aod_attrs["dimColor"] = _sanitize_xml_text(aod_cfg["dimColor"])
        if "pixelShift" in aod_cfg:
            aod_attrs["pixelShift"] = "true" if aod_cfg["pixelShift"] else "false"
        ET.SubElement(cfg, "AOD", aod_attrs)

    for layer in r.cff.get("layers", []):
        ltype = _sanitize_xml_text(layer["type"])
        lid = _sanitize_xml_text(layer["id"])
        left, top, right, bottom = box(layer, w, h)
        attrs = {
            "id": lid,
            "type": ltype,
            "x": str(round(left)),
            "y": str(round(top)),
            "width": str(max(1, round(right - left))),
            "height": str(max(1, round(bottom - top))),
        }
        if "aodVisible" in layer:
            attrs["aodVisible"] = "true" if layer["aodVisible"] else "false"
        if "aodStyle" in layer:
            attrs["aodStyle"] = _sanitize_xml_text(layer["aodStyle"])
        if "aodColor" in layer:
            attrs["aodColor"] = _sanitize_xml_text(layer["aodColor"])

        if ltype == "image":
            attrs["res"] = f"res/{lid}.png"
            attrs["fit"] = _sanitize_xml_text(layer.get("fit", "cover"))
            z.writestr(
                f"huawei/watchface/res/{lid}.png",
                _cropped_layer_png(asset_map[layer["id"]], layer, w, h),
            )
        elif ltype in ("time", "date"):
            attrs["format"] = _sanitize_xml_text(
                layer.get("format", "HH:mm" if ltype == "time" else "dd")
            )
            attrs["color"] = _sanitize_xml_text(layer.get("color", "#FFFFFF"))
            if "font" in layer:
                attrs["font"] = _sanitize_xml_text(layer["font"])
        elif ltype == "hand":
            attrs["unit"] = _sanitize_xml_text(layer.get("unit", "hour"))
            attrs["length"] = str(layer.get("length", 0.3))
            attrs["widthRatio"] = str(layer.get("width", 0.02))
            attrs["color"] = _sanitize_xml_text(layer.get("color", "#FFFFFF"))
            if "pivotRadius" in layer:
                attrs["pivotRadius"] = str(layer["pivotRadius"])
        elif ltype == "metric":
            attrs["binding"] = _sanitize_xml_text(layer.get("binding", "battery_pct"))
            attrs["color"] = _sanitize_xml_text(layer.get("color", "#FFFFFF"))
            if "font" in layer:
                attrs["font"] = _sanitize_xml_text(layer["font"])
            if "template" in layer:
                attrs["template"] = _sanitize_xml_text(layer["template"])
            if "fallback" in layer:
                attrs["fallback"] = _sanitize_xml_text(layer["fallback"])
            if "expression" in layer:
                attrs["expression"] = _sanitize_xml_text(layer["expression"])
        elif ltype == "arc":
            attrs["binding"] = _sanitize_xml_text(layer.get("binding", "battery_pct"))
            attrs["radius"] = str(layer.get("radius", 0.45))
            attrs["stroke"] = str(layer.get("stroke", 0.025))
            attrs["startAngle"] = str(layer.get("startAngle", -135))
            attrs["sweepAngle"] = str(layer.get("sweepAngle", 270))
            attrs["color"] = _sanitize_xml_text(layer.get("color", "#4ADE80"))
            if "trackColor" in layer:
                attrs["trackColor"] = _sanitize_xml_text(layer["trackColor"])
            if "goal" in layer:
                attrs["goal"] = str(layer["goal"])
            if "fallback" in layer:
                attrs["fallback"] = _sanitize_xml_text(layer["fallback"])
            if "expression" in layer:
                attrs["expression"] = _sanitize_xml_text(layer["expression"])
        elif ltype == "complication":
            attrs["slotType"] = _sanitize_xml_text(layer.get("slotType", "SHORT_TEXT"))
            if "slotId" in layer:
                attrs["slotId"] = str(layer["slotId"])
            if "supportedTypes" in layer:
                attrs["supportedTypes"] = _sanitize_xml_text(
                    ",".join(layer["supportedTypes"])
                )
            if "defaultProvider" in layer:
                attrs["defaultProvider"] = _sanitize_xml_text(layer["defaultProvider"])
            attrs["color"] = _sanitize_xml_text(layer.get("color", "#FFFFFF"))
            if "backgroundColor" in layer:
                attrs["backgroundColor"] = _sanitize_xml_text(layer["backgroundColor"])
            if "label" in layer:
                attrs["label"] = _sanitize_xml_text(layer["label"])
        elif ltype == "animation":
            attrs["fps"] = str(layer.get("fps", 4))
            attrs["loop"] = "true" if layer.get("loop", True) else "false"
            attrs["fit"] = _sanitize_xml_text(layer.get("fit", "contain"))
            frame_paths = []
            for idx in range(len(layer.get("frames", []))):
                ref_key = f"{layer['id']}#{idx}"
                frame_rel = f"res/{lid}_f{idx}.png"
                frame_paths.append(frame_rel)
                z.writestr(
                    f"huawei/watchface/{frame_rel}",
                    _cropped_layer_png(
                        asset_map[ref_key],
                        {**layer, "crop": [0, 0, 1, 1], "fit": layer.get("fit", "contain")},
                        w,
                        h,
                    ),
                )
            attrs["frames"] = ",".join(frame_paths)
        ET.SubElement(cfg, "Layer", attrs)
    z.writestr("huawei/watchface/watch_face_config.xml", _xml_bytes(cfg))

    z.writestr("huawei/watchface/res/theme_backdrop.png", png(backdrop(theme, w, h)))
    preview_resized = preview_img.resize((w, h)) if preview_img.size != (w, h) else preview_img
    z.writestr("huawei/watchface/res/preview.png", png(preview_resized))

    checklist_lines = [
        f"# Huawei Watch Face Submission Checklist — {project.name}",
        "",
        f"- Revision: v{r.seq} (`{uid(r)}`)",
        f"- Digest: `{r.digest}`",
        f"- Target Resolution: `{w}x{h}` (Round)",
        f"- CFF Schema Version: `v{r.cff.get('schemaVersion', 1)}`",
        f"- Commercial Asset Licenses Verified: {len(entries)} asset(s)",
        "",
        "## Steps for Huawei Theme Studio / AppGallery",
        "1. Import `huawei/description.xml` and `huawei/watchface/` into Huawei Theme Studio.",
        "2. Verify `watch_face_config.xml` layer coordinates and `res/` PNGs.",
        "3. Sign `.hwt` package with your Huawei developer certificate and upload for review.",
    ]
    if warnings:
        checklist_lines.extend(["", "## Fallback Warnings", *[f"- {msg}" for msg in warnings]])
    z.writestr("huawei/SUBMISSION_CHECKLIST.md", "\n".join(checklist_lines) + "\n")


def _write_apple_export(z, r, project, entries, asset_map, preview_img, warnings):
    w, h = GEOMETRY["apple"]["width"], GEOMETRY["apple"]["height"]
    theme = r.cff.get("theme", "tide")
    photo_layers = []
    clock_layer = None
    for layer in r.cff.get("layers", []):
        if layer["type"] == "image":
            res_path = f"apple/resources/{layer['id']}.png"
            z.writestr(res_path, _cropped_layer_png(asset_map[layer["id"]], layer, w, h))
            photo_layers.append(
                {
                    "id": layer["id"],
                    "resource": f"resources/{layer['id']}.png",
                    "anchor": layer["anchor"],
                    "size": layer.get("size", 1.0),
                    "fit": layer.get("fit", "cover"),
                    "crop": layer.get("crop", [0, 0, 1, 1]),
                }
            )
        elif layer["type"] == "time":
            clock_layer = layer

    z.writestr("apple/resources/theme_backdrop.png", png(backdrop(theme, w, h)))
    preview_resized = preview_img.resize((w, h)) if preview_img.size != (w, h) else preview_img
    z.writestr("apple/preview.png", png(preview_resized))

    z.writestr(
        "apple/face.json",
        json.dumps(
            {
                "faceType": "photos",
                "resolution": {"width": w, "height": h},
                "theme": theme,
                "clock": clock_layer or GEOMETRY["appleClock"],
                "photos": photo_layers,
            },
            indent=2,
            sort_keys=True,
        ),
    )
    z.writestr(
        "apple/metadata.json",
        json.dumps(
            {
                "project": project.name,
                "platform": "apple",
                "target": GEOMETRY["apple"]["target"],
                "schemaVersion": r.cff.get("schemaVersion", 1),
                "revision": uid(r),
                "seq": r.seq,
                "digest": r.digest,
                "freeOnly": True,
                "resolution": f"{w}x{h}",
                "assetsCount": len(entries),
                "warnings": warnings,
            },
            indent=2,
            sort_keys=True,
        ),
    )
    checklist_lines = [
        f"# Apple Watch Photos Face Submission Checklist — {project.name}",
        "",
        f"- Revision: v{r.seq} (`{uid(r)}`)",
        f"- Digest: `{r.digest}`",
        f"- Target Resolution: `{w}x{h}`",
        "- Distribution Policy: Free watch face only (`price_minor = 0`)",
        "",
        "## Steps for Xcode / App Store Connect",
        "1. Bundle `apple/face.json`, `apple/metadata.json`, and `apple/resources/` in your companion WatchKit/Photos app.",
        "2. Verify system clock readability over `apple/preview.png`.",
        "3. Test on paired Apple Watch hardware and submit via App Store Connect / TestFlight.",
    ]
    if warnings:
        checklist_lines.extend(["", "## Fallback Warnings", *[f"- {msg}" for msg in warnings]])
    z.writestr("apple/SUBMISSION_CHECKLIST.md", "\n".join(checklist_lines) + "\n")


@api_view(["GET"])
def export(request, id):
    r = get_object_or_404(Revision, public_id=id, main=True)
    member = membership(request, r.variant.project.public_id)
    owner(member)
    platform = r.variant.platform
    allowed(platform)
    if not shareable(r):
        raise Conflict("Please verify asset display and remix permissions")
    warnings = []
    if platform in ("huawei", "apple") and (
        r.cff.get("schemaVersion") == 2 or _requires_cff_v2(r.cff)
    ):
        _, warnings = map_cff_to_platform(r, platform)
    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w") as z:
        entries = []
        asset_map = {}
        for ref in r.reference_set.select_related("asset__license", "asset__author"):
            a = ref.asset
            if (
                not hasattr(a, "license")
                or (a.license.expires and a.license.expires <= now())
                or (platform == "huawei" and not a.license.commercial)
            ):
                raise Conflict("Verify asset license first: " + uid(a))
            entries.append(asset_data(a) | {"layer": ref.layer})
            asset_map[ref.layer] = a
            name = uid(a) + ".png"
            if name not in z.namelist():
                z.writestr(name, read_asset(a))
        z.writestr("layout.json", canonical(r.cff))
        z.writestr("theme.png", themed(platform, r.cff.get("theme", "tide")))
        preview_img = render(r)[0]
        z.writestr("preview.png", png(preview_img))
        if platform == "huawei":
            _write_huawei_export(
                z, r, member.project, entries, asset_map, preview_img, warnings
            )
        elif platform == "apple":
            _write_apple_export(
                z, r, member.project, entries, asset_map, preview_img, warnings
            )
        from django.core.serializers.json import DjangoJSONEncoder

        export_files = [*z.namelist(), "manifest.json"]
        z.writestr(
            "manifest.json",
            DjangoJSONEncoder().encode(
                {
                    "project": member.project.name,
                    "revision": uid(r),
                    "digest": r.digest,
                    "platform": platform,
                    "bundle_type": (
                        "closed_os_production_project"
                        if platform in ("huawei", "apple")
                        else "studio_bundle"
                    ),
                    "warnings": warnings,
                    "export_files": export_files,
                    "assets": entries,
                }
            ),
        )
    response = HttpResponse(bundle.getvalue(), content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="coowatch-v{r.seq}.zip"'
    return response


class DeriveGarminForm(s.Serializer):
    source_platform = s.ChoiceField(
        choices=("wearos", "huawei", "apple"), required=False, allow_null=True
    )


@api_view(["POST"])
@transaction.atomic
def derive_garmin(request, id):
    member = membership(request, id, True)
    owner(member)
    allowed("garmin")
    project = Project.objects.select_for_update().get(pk=member.project_id)
    if project.frozen:
        raise Conflict(
            "Project is frozen; derivation is disabled during an active dispute"
        )
    data = validate(DeriveGarminForm, request)
    garmin_variant, _ = Variant.objects.select_for_update().get_or_create(
        project=project, platform="garmin"
    )
    source_platform = data.get("source_platform")

    def create():
        if garmin_variant.head_id is not None or garmin_variant.seq > 0:
            raise Conflict("Garmin variant has already been derived or initialized")
        if source_platform:
            src_variant = Variant.objects.filter(
                project=project, platform=source_platform, head__isnull=False
            ).first()
            if not src_variant:
                raise Conflict(
                    f"No committed {source_platform} version available to derive from"
                )
        else:
            src_variant = None
            for plat in ("wearos", "huawei", "apple"):
                src_variant = Variant.objects.filter(
                    project=project, platform=plat, head__isnull=False
                ).first()
                if src_variant:
                    break
            if not src_variant:
                raise Conflict("No committed variant available to derive from")
        source_revision = Revision.objects.select_related("variant").get(
            pk=src_variant.head_id
        )
        source_assets = validate_design(source_revision.variant, source_revision.cff)
        if forbidden_remix(source_revision):
            raise s.ValidationError("Cross-platform reuse requires a remix license")
        for asset in source_assets.values():
            if asset.state != "ready":
                raise s.ValidationError("Referenced asset is not ready")
            lic = getattr(asset, "license", None)
            if not lic:
                raise s.ValidationError(
                    "Asset license is required for cross-platform derivation"
                )
            if lic.expires and lic.expires <= now():
                raise s.ValidationError(
                    "Asset license expired; please remove or replace it"
                )
            if not lic.remix:
                raise s.ValidationError(
                    "Cross-platform reuse requires a remix license"
                )

        derived_cff, _ = derive_garmin_cff(source_revision)
        garmin_assets = validate_design(garmin_variant, derived_cff)
        garmin_variant.seq += 1
        rev = Revision.objects.create(
            variant=garmin_variant,
            author=request.user,
            seq=garmin_variant.seq,
            parent=None,
            source=source_revision,
            main=True,
            cff=derived_cff,
            digest=sha(canonical(derived_cff)),
            note=f"Derived from {source_revision.variant.platform} v{source_revision.seq}",
            minutes=0,
        )
        contributors = {request.user.pk}
        contributors.update(source_revision.contributors.values_list("pk", flat=True))
        for layer, asset in garmin_assets.items():
            Reference.objects.create(revision=rev, asset=asset, layer=layer)
            contributors.add(asset.author_id)
        rev.contributors.add(*contributors)
        garmin_variant.head = rev
        garmin_variant.save()
        draft, created = Draft.objects.select_for_update().get_or_create(
            variant=garmin_variant,
            author=request.user,
            defaults={"cff": rev.cff, "base": rev, "source": source_revision},
        )
        if not created:
            set_draft(draft, rev.cff, rev, source_revision)
        return rev

    rev = write_once(request, Revision, create)
    draft = Draft.objects.filter(variant=garmin_variant, author=request.user).first()
    _, warnings = derive_garmin_cff(rev.source) if rev.source_id else (rev.cff, [])
    return Response(
        {
            "id": uid(rev),
            "variant": uid(garmin_variant),
            "draft": draft_info(draft) if draft else None,
            "revision": version(rev),
            "warnings": warnings,
        },
        201,
    )


def _validate_cross_platform_source(source_revision):
    source_assets = validate_design(source_revision.variant, source_revision.cff)
    if forbidden_remix(source_revision):
        raise s.ValidationError("Cross-platform reuse requires a remix license")
    for asset in source_assets.values():
        if asset.state != "ready":
            raise s.ValidationError("Referenced asset is not ready")
        lic = getattr(asset, "license", None)
        if not lic:
            raise s.ValidationError(
                "Asset license is required for cross-platform derivation"
            )
        if lic.expires and lic.expires <= now():
            raise s.ValidationError("Asset license expired; please remove or replace it")
        if not lic.remix:
            raise s.ValidationError("Cross-platform reuse requires a remix license")
    return source_assets


def _find_prev_source(target_variant, source_variant_id):
    if not target_variant or not target_variant.head_id:
        return None
    rev = (
        Revision.objects.select_related("parent", "source")
        .filter(pk=target_variant.head_id)
        .first()
    )
    seen = set()
    while rev and rev.pk not in seen:
        seen.add(rev.pk)
        if rev.source_id and rev.source.variant_id == source_variant_id:
            return rev.source
        if not rev.parent_id:
            break
        rev = (
            Revision.objects.select_related("parent", "source")
            .filter(pk=rev.parent_id)
            .first()
        )
    return None


def _compute_sync_diff(base_cff, head_cff, proposed_cff, merged_cff):
    base_map = {l["id"]: l for l in base_cff.get("layers", [])}
    head_map = {l["id"]: l for l in head_cff.get("layers", [])}
    prop_map = {l["id"]: l for l in proposed_cff.get("layers", [])}
    merged_map = {l["id"]: l for l in merged_cff.get("layers", [])}
    changed_layers = [
        lid
        for lid in dict.fromkeys([*merged_map, *head_map])
        if merged_map.get(lid) != head_map.get(lid)
    ]
    preserved_overrides = [
        lid
        for lid in merged_map
        if merged_map[lid] == head_map.get(lid)
        and (
            head_map.get(lid) != base_map.get(lid)
            or (lid in prop_map and merged_map[lid] != prop_map.get(lid))
        )
    ]
    return changed_layers, preserved_overrides


def _prepare_sync(project, target_variant, platform, source_platform, choices, user):
    if source_platform == platform:
        raise s.ValidationError("Source and target platforms must differ")
    allowed(platform)
    allowed(source_platform)
    source_variant = Variant.objects.filter(
        project=project, platform=source_platform, head__isnull=False
    ).first()
    if not source_variant:
        raise Conflict(
            f"No committed {source_platform} version available to sync from"
        )
    source_revision = (
        Revision.objects.select_related("variant", "author", "parent", "source")
        .prefetch_related("contributors")
        .get(pk=source_variant.head_id)
    )
    _validate_cross_platform_source(source_revision)

    prev_source = _find_prev_source(target_variant, source_variant.pk)
    if target_variant and target_variant.head_id:
        head_rev = (
            Revision.objects.select_related("variant")
            .filter(pk=target_variant.head_id)
            .first()
        )
        head_cff = head_rev.cff
        base_cff = (
            map_cff_to_platform(prev_source, platform)[0]
            if prev_source
            else template(platform)
        )
    else:
        head_rev = None
        head_cff = template(platform)
        base_cff = template(platform)

    proposed_cff, warnings = map_cff_to_platform(source_revision, platform)
    merged_cff, conflicts = merge(base_cff, head_cff, proposed_cff, choices)

    if platform == "apple":
        apple_clock = copy.deepcopy(GEOMETRY["appleClock"])
        merged_layers = []
        for l in merged_cff["layers"]:
            if l["id"] == apple_clock["id"] or l["type"] != "image":
                continue
            cleaned = {
                k: v
                for k, v in l.items()
                if k not in ("aodVisible", "aodStyle", "aodColor")
            }
            merged_layers.append(cleaned)
        merged_layers.append(apple_clock)
        merged_cff["layers"] = merged_layers
        if merged_cff.get("schemaVersion") == 2:
            merged_cff["aod"] = {"enabled": False}

    max_layers = 16 if merged_cff["schemaVersion"] == 2 else 12
    if len(merged_cff["layers"]) > max_layers:
        raise s.ValidationError(
            f"Merged design exceeds maximum {max_layers} layers for {platform}"
        )

    validation_variant = target_variant or Variant(project=project, platform=platform)
    target_assets = validate_design(validation_variant, merged_cff)
    if target_variant and target_variant.pk:
        check_usage(
            target_variant,
            merged_cff,
            target_assets,
            user,
            head_rev,
            source_revision,
        )

    changed_layers, preserved_overrides = _compute_sync_diff(
        base_cff, head_cff, proposed_cff, merged_cff
    )
    return {
        "source_revision": source_revision,
        "prev_source": prev_source,
        "head_rev": head_rev,
        "base_cff": base_cff,
        "head_cff": head_cff,
        "proposed_cff": proposed_cff,
        "merged_cff": merged_cff,
        "conflicts": conflicts,
        "changed_layers": changed_layers,
        "preserved_overrides": preserved_overrides,
        "warnings": warnings,
        "target_assets": target_assets,
    }


class SyncPreviewForm(s.Serializer):
    source_platform = s.ChoiceField(choices=("wearos", "garmin", "huawei", "apple"))
    choices = s.DictField(
        child=s.ChoiceField(choices=("main", "proposal")),
        required=False,
        default=dict,
    )


class SyncApplyForm(SyncPreviewForm):
    expected_head = s.UUIDField(required=False, allow_null=True)
    note = s.CharField(max_length=300, required=False, allow_blank=True, default="")


@api_view(["POST"])
def sync_preview(request, id, platform):
    member = membership(request, id)
    project = member.project
    data = validate(SyncPreviewForm, request)
    target_variant = Variant.objects.filter(project=project, platform=platform).first()
    ctx = _prepare_sync(
        project,
        target_variant,
        platform,
        data["source_platform"],
        data["choices"],
        request.user,
    )
    src = ctx["source_revision"]
    prev_src = ctx["prev_source"]
    head_rev = ctx["head_rev"]
    return Response(
        {
            "source": {
                "id": uid(src),
                "seq": src.seq,
                "platform": data["source_platform"],
                "cff": src.cff,
            },
            "base": {
                "id": uid(prev_src),
                "seq": prev_src.seq if prev_src else None,
                "cff": ctx["base_cff"],
            },
            "head": {
                "id": uid(head_rev),
                "seq": head_rev.seq if head_rev else None,
                "cff": ctx["head_cff"],
            },
            "proposed": {"cff": ctx["proposed_cff"]},
            "merged": {"cff": ctx["merged_cff"]},
            "conflicts": ctx["conflicts"],
            "changed_layers": ctx["changed_layers"],
            "preserved_overrides": ctx["preserved_overrides"],
            "warnings": ctx["warnings"],
        }
    )


@api_view(["POST"])
@transaction.atomic
def sync_apply(request, id, platform):
    member = membership(request, id, True)
    owner(member)
    allowed(platform)
    project = Project.objects.select_for_update().get(pk=member.project_id)
    if project.frozen:
        raise Conflict(
            "Project is frozen; master sync is disabled during an active dispute"
        )
    data = validate(SyncApplyForm, request)
    source_platform = data["source_platform"]
    allowed(source_platform)
    target_variant, _ = Variant.objects.select_for_update().get_or_create(
        project=project, platform=platform
    )

    key = request.headers.get("Idempotency-Key", "")
    if not 1 <= len(key) <= 64:
        raise s.ValidationError("Idempotency-Key required")
    existing_receipt = WriteReceipt.objects.filter(
        actor=request.user, operation=request.path, key=key
    ).first()
    if existing_receipt and existing_receipt.result:
        rev = write_once(request, Revision, lambda: None)
        draft = Draft.objects.filter(variant=target_variant, author=request.user).first()
        parent_cff = rev.parent.cff if rev.parent_id else template(platform)
        if rev.source_id:
            proposed_cff, warnings = map_cff_to_platform(rev.source, platform)
            prev_source = None
            cursor_rev = rev.parent
            seen_ids = set()
            while cursor_rev and cursor_rev.pk not in seen_ids:
                seen_ids.add(cursor_rev.pk)
                if cursor_rev.source_id and cursor_rev.source.variant_id == rev.source.variant_id:
                    prev_source = cursor_rev.source
                    break
                cursor_rev = cursor_rev.parent
            base_cff = (
                map_cff_to_platform(prev_source, platform)[0]
                if prev_source
                else template(platform)
            )
        else:
            base_cff, proposed_cff, warnings = parent_cff, rev.cff, []
        changed_layers, preserved_overrides = _compute_sync_diff(
            base_cff, parent_cff, proposed_cff, rev.cff
        )
        return Response(
            {
                "id": uid(rev),
                "variant": uid(target_variant),
                "draft": draft_info(draft) if draft else None,
                "revision": version(rev),
                "warnings": warnings,
                "changed_layers": changed_layers,
                "preserved_overrides": preserved_overrides,
            },
            201,
        )

    ctx = _prepare_sync(
        project,
        target_variant,
        platform,
        source_platform,
        data["choices"],
        request.user,
    )
    has_expected_head = "expected_head" in request.data
    expected_head = str(data["expected_head"]) if data.get("expected_head") else None
    if (has_expected_head and expected_head != uid(target_variant.head)) or ctx[
        "conflicts"
    ]:
        transaction.set_rollback(True)
        return Response(
            {
                "code": "HEAD_CHANGED",
                "message": "Mainline changed or conflicts exist; please preview again",
                "request_id": request.request_id,
                "details": {
                    "current_head": uid(target_variant.head),
                    "conflicting_layer_ids": ctx["conflicts"],
                },
            },
            409,
        )
    if target_variant.head_id and ctx["merged_cff"] == target_variant.head.cff:
        raise Conflict(
            "Target variant is already up to date with selected master changes"
        )

    def create():
        target_assets = validate_design(target_variant, ctx["merged_cff"])
        check_usage(
            target_variant,
            ctx["merged_cff"],
            target_assets,
            request.user,
            ctx["head_rev"],
            ctx["source_revision"],
        )
        target_variant.seq += 1
        note = (data.get("note") or "").strip() or (
            f"Synced from {source_platform} v{ctx['source_revision'].seq}"
        )
        rev = Revision.objects.create(
            variant=target_variant,
            author=request.user,
            seq=target_variant.seq,
            parent=target_variant.head,
            source=ctx["source_revision"],
            main=True,
            cff=ctx["merged_cff"],
            digest=sha(canonical(ctx["merged_cff"])),
            note=note[:300],
            minutes=0,
        )
        contributors = {request.user.pk}
        for prev in (target_variant.head, ctx["source_revision"]):
            if prev:
                contributors.update(prev.contributors.values_list("pk", flat=True))
        for layer_key, asset in target_assets.items():
            Reference.objects.create(revision=rev, asset=asset, layer=layer_key)
            contributors.add(asset.author_id)
        rev.contributors.add(*contributors)
        invalidate(target_variant)
        target_variant.head = rev
        target_variant.save()
        draft, created = Draft.objects.select_for_update().get_or_create(
            variant=target_variant,
            author=request.user,
            defaults={
                "cff": rev.cff,
                "base": rev,
                "source": ctx["source_revision"],
            },
        )
        if not created:
            set_draft(draft, rev.cff, rev, ctx["source_revision"])
        return rev

    rev = write_once(request, Revision, create)
    draft = Draft.objects.filter(variant=target_variant, author=request.user).first()
    return Response(
        {
            "id": uid(rev),
            "variant": uid(target_variant),
            "draft": draft_info(draft) if draft else None,
            "revision": version(rev),
            "warnings": ctx["warnings"],
            "changed_layers": ctx["changed_layers"],
            "preserved_overrides": ctx["preserved_overrides"],
        },
        201,
    )
