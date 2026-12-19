"""Frozen terms are append-only. Only the active pointer accepts signatures."""

import json

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils.timezone import now
from rest_framework import serializers as s
from rest_framework.decorators import api_view
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from apps.accounts.views import audit
from apps.releases.models import Release
from config.api import Conflict, validate, write_once

from .collaboration import owner
from .design import GEOMETRY, canonical, forbidden_remix, sha, uid, validate_design
from .jobs import info
from .models import Comment, Inspection, Signer, Snapshot, Task, Variant
from .render import aod_on_pixel_ratio, read_asset, render
from .versions import invalidate, lock_variant


class Review(s.Serializer):
    revision = s.UUIDField()
    price_minor = s.IntegerField(min_value=0, max_value=100000000)
    currency = s.RegexField(r"^[A-Z]{3}$")
    region = s.CharField(max_length=64)
    publisher = s.CharField(max_length=100)


def latest(release):
    return (
        Release.objects.filter(project=release.project, platform=release.platform)
        .order_by("-id")
        .first()
    )


def evidence(release):
    return release.tests.select_related("photo").order_by("-tested_at", "-id").first()


def blockers(check):
    r, rev = check.release, check.revision
    terms = check.task.payload
    issues = []
    if r.revision_id != rev.pk or r != latest(r) or rev.variant.head_id != rev.pk:
        issues.append("Mainline or package updated; please re-run preflight")
    if r.artifact.state != "ready" or r.artifact.kind != r.platform:
        issues.append("Package not ready or platform mismatch")
    test = evidence(r)
    if (
        not test
        or test.tested_at < rev.created
        or test.result != "pass"
        or test.photo.state != "ready"
    ):
        issues.append("Missing passing device test and photo for the latest package")
    if Comment.objects.filter(
        revision__variant=rev.variant,
        revision__main=True,
        blocking=True,
        resolved=False,
    ).exists():
        issues.append("Resolve blocking comments first")
    if forbidden_remix(rev):
        issues.append("Contains unpermitted remixed asset")
    for ref in rev.reference_set.select_related("asset__license"):
        asset = ref.asset
        why = None
        if asset.state != "ready":
            why = "Asset unavailable"
        elif not hasattr(asset, "license"):
            why = "License not registered"
        elif asset.license.expires and asset.license.expires <= now():
            why = "License expired"
        elif asset.license.region not in ("*", terms["region"]):
            why = "License region mismatch"
        elif terms["price_minor"] and not asset.license.commercial:
            why = "Commercial use not permitted"
        if why:
            issues.append(f"{ref.layer} · {uid(asset)} · {why}")
    return issues


def inspect(check):
    r = check.release
    test = evidence(r)
    issues = blockers(check)
    warnings = set()
    diagnostics = None
    try:
        read_asset(r.artifact)
        if test:
            read_asset(test.photo)
        for clock in ("08:08", "11:11", "23:59"):
            for date in ("28", "31"):
                _, errors, alerts = render(check.revision, clock, date, True)
                issues.extend(errors)
                warnings.update(alerts)
        if r.platform == "garmin":
            from apps.compiler.garmin import (
                GARMIN_CANVAS_REF,
                GARMIN_DEVICES,
                GARMIN_MAX_AOD_ON_PIXEL_RATIO,
                estimate_garmin_memory,
            )
            from apps.compiler.models import Build

            target_devices = (
                Build.objects.filter(artifact=r.artifact)
                .values_list("target_devices", flat=True)
                .first()
            )
            if not target_devices:
                target_devices = (
                    Build.objects.filter(
                        revision=check.revision, variant__platform="garmin"
                    )
                    .order_by("-id")
                    .values_list("target_devices", flat=True)
                    .first()
                )
            if not target_devices:
                target_devices = list(GARMIN_DEVICES.keys())

            has_amoled = any(
                GARMIN_DEVICES.get(d, {}).get("screen_type") == "amoled"
                for d in target_devices
            )
            aod_cfg = check.revision.cff.get("aod") or {"enabled": True}
            if aod_cfg.get("enabled", True):
                aod_img, _, _ = render(
                    check.revision, clock="08:08", date="28", inspect=False, aod=True
                )
                aod_ratio = round(
                    aod_on_pixel_ratio(aod_img, GARMIN_CANVAS_REF, GARMIN_CANVAS_REF),
                    4,
                )
                if has_amoled:
                    if aod_ratio > GARMIN_MAX_AOD_ON_PIXEL_RATIO:
                        issues.append(
                            f"Garmin AOD lit-pixel ratio {aod_ratio:.4f} exceeds 10% limit ({GARMIN_MAX_AOD_ON_PIXEL_RATIO:.2f})"
                        )
                    elif aod_ratio > aod_cfg.get(
                        "maxOnPixelRatio", GARMIN_MAX_AOD_ON_PIXEL_RATIO
                    ):
                        warnings.add(
                            f"Garmin AOD lit-pixel ratio {aod_ratio:.4f} exceeds target maxOnPixelRatio"
                        )
            else:
                aod_ratio = 0.0

            assets = validate_design(check.revision.variant, check.revision.cff)
            devices_diag = estimate_garmin_memory(
                check.revision, assets, target_devices=target_devices
            )
            for dev_id, info_diag in devices_diag.items():
                if info_diag.get("low_memory_mode"):
                    warnings.add(
                        f"Garmin low-memory simplified mode enabled for {dev_id}: {info_diag['palette_colors']} colors"
                    )
                if info_diag["status"] == "error":
                    issues.append(
                        f"Garmin memory budget exceeded for {dev_id}: {info_diag['ratio']:.1%} of {info_diag['limit_bytes']} B"
                    )
                elif info_diag["status"] == "warning":
                    warnings.add(
                        f"Garmin memory usage high for {dev_id}: {info_diag['ratio']:.1%} of {info_diag['limit_bytes']} B"
                    )
            diagnostics = {
                "aod_on_pixel_ratio": aod_ratio,
                "devices": devices_diag,
            }
    except (ValueError, FileNotFoundError, s.ValidationError):
        issues.append("Missing file, digest mismatch, or invalid layer")
    result = {
        "blocks": sorted(set(issues)),
        "warnings": sorted(warnings),
        "test": uid(test),
        "artifact": r.artifact.digest,
        "revision": check.revision.digest,
        "release": uid(r),
    }
    if diagnostics is not None:
        result["diagnostics"] = diagnostics
    return result


@api_view(["POST"])
@transaction.atomic
def preflight(request, id):
    r = get_object_or_404(Release, public_id=id)
    member, v = lock_variant(
        request, get_object_or_404(Variant, project=r.project, platform=r.platform)
    )
    owner(member)
    data = validate(Review, request)
    if uid(v.head) != str(data.pop("revision")) or latest(r) != r:
        raise Conflict("Mainline or package updated")
    if r.platform == "apple" and data["price_minor"]:
        raise s.ValidationError("Apple pilot only supports free watch faces")
    if r.platform == "huawei" and (
        r.publisher != data["publisher"] or r.region != data["region"]
    ):
        raise s.ValidationError("Publisher and region must match the registered package")
    if not r.revision_id or r.revision_id != v.head_id:
        raise Conflict("Package is not bound to the current design version; register and test a new package")

    def create():
        task = Task.objects.create(
            project=r.project, author=request.user, kind="check", payload=data
        )
        Inspection.objects.create(task=task, revision=v.head, release=r)
        return task

    return Response(info(write_once(request, Task, create)), 202)


class Terms(s.Serializer):
    job = s.UUIDField()
    shares = s.DictField(
        child=s.IntegerField(min_value=0, max_value=10000), allow_empty=False
    )
    fee_bps = s.IntegerField(min_value=0, max_value=10000, default=0)
    agreement = s.CharField(max_length=500, allow_blank=True, default="")
    differences = s.CharField(max_length=500)
    warning_reason = s.CharField(max_length=500, allow_blank=True, default="")


def verify(check):
    result = check.task.result
    test = evidence(check.release)
    if (
        check.task.state != "done"
        or result.get("blocks")
        or blockers(check)
        or not test
        or (
            uid(test) != result.get("test")
            or check.release.artifact.digest != result["artifact"]
            or check.revision.digest != result["revision"]
        )
    ):
        raise Conflict("Preflight failed or evidence changed; please re-run preflight", code="preflight_changed")
    return test


def freeze(check, terms, member):
    test = verify(check)
    task = check.task
    r, rev = check.release, check.revision
    if task.result["warnings"] and not terms["warning_reason"]:
        raise s.ValidationError("Please provide a reason for bypassing warnings")
    if terms["fee_bps"] and (not terms["agreement"] or not task.payload["price_minor"]):
        raise s.ValidationError("Paid releases require agreement and payout basis; free releases must have zero fee")
    shares = terms.pop("shares")
    expected = 10000 if task.payload["price_minor"] else 0
    if sum(shares.values()) != expected:
        raise s.ValidationError("Paid shares must total 10000 bps; free releases must all be 0")
    members = {uid(m.user): m.user for m in r.project.member_set.select_related("user")}
    required = {uid(user) for user in rev.contributors.all()} | {
        uid(member.user),
        uid(r.author),
    }
    if not required <= shares.keys() <= members.keys():
        raise s.ValidationError(
            "Signers must include the owner, package uploader, and all merged contributors, including 0% authors"
        )
    signers = [members[k] for k in sorted(shares)]
    resources = []
    for ref in rev.reference_set.select_related(
        "asset__license", "asset__author"
    ).order_by("layer"):
        a = ref.asset
        lic = a.license
        resources.append(
            {
                "layer": ref.layer,
                "id": uid(a),
                "author": uid(a.author),
                "digest": a.digest,
                "license": uid(lic),
                "proof": lic.proof,
                "commercial": lic.commercial,
                "remix": lic.remix,
                "region": lic.region,
                "expires": lic.expires.isoformat() if lic.expires else None,
            }
        )
    body = dict(
        schema=1,
        project=uid(r.project),
        platform=r.platform,
        version=r.version,
        name=r.name,
        release=uid(r),
        revision=uid(rev),
        design=rev.digest,
        artifact=r.artifact.digest,
        profile=GEOMETRY[r.platform],
        profileVersion=1,
        test=uid(test),
        device=test.device,
        watch_os=test.watch_os,
        phone_os=test.phone_os,
        base=r.base,
        dependencies=r.dependencies,
        photo=test.photo.digest,
        tested_at=test.tested_at.isoformat(),
        notes=test.notes,
        assets=resources,
        warnings=task.result["warnings"],
        authors=[
            {"id": uid(u), "name": u.first_name, "bps": shares[uid(u)]} for u in signers
        ],
        **task.payload,
        **terms,
    )
    return canonical(body), signers


@api_view(["POST"])
@transaction.atomic
def snapshot(request, id):
    r = get_object_or_404(Release, public_id=id)
    member, v = lock_variant(
        request, get_object_or_404(Variant, project=r.project, platform=r.platform)
    )
    owner(member)
    data = validate(Terms, request)
    check = get_object_or_404(
        Inspection, task__public_id=data.pop("job"), release=r, revision__variant=v
    )

    def create():
        raw, users = freeze(check, data, member)
        if v.current and v.current.digest == sha(raw):
            last = v.current.submissions.order_by("-id").first()
            if not last or last.state not in ("rejected", "withdrawn"):
                return v.current
        invalidate(v)
        item = Snapshot.objects.create(
            inspection=check, author=request.user, document=raw, digest=sha(raw)
        )
        Signer.objects.bulk_create([Signer(snapshot=item, user=u) for u in users])
        v.current = item
        v.save(update_fields=["current"])
        return item

    return Response(snapshot_info(write_once(request, Snapshot, create)), 201)


def snapshot_info(item):
    return {
        "id": uid(item),
        "state": item.state,
        "digest": item.digest,
        "document": json.loads(bytes(item.document)),
        "signed": [
            str(u)
            for u in item.signer_set.filter(signed_at__isnull=False).values_list(
                "user__public_id", flat=True
            )
        ],
    }


class Confirmation(s.Serializer):
    digest = s.RegexField(r"^[0-9a-f]{64}$")


@api_view(["POST"])
@transaction.atomic
def approve(request, id):
    item = get_object_or_404(Snapshot, public_id=id)
    _, v = lock_variant(request, item.inspection.revision.variant)
    item = Snapshot.objects.select_for_update().get(pk=item.pk)
    digest = validate(Confirmation, request)["digest"]
    if (
        v.current_id != item.pk
        or item.digest != digest
        or sha(bytes(item.document)) != digest
    ):
        raise Conflict("Sign-off snapshot is no longer valid; please refresh", code="snapshot_changed")
    verify(item.inspection)
    signer = item.signer_set.select_for_update().filter(user=request.user).first()
    if not signer:
        raise PermissionDenied("You can only confirm your own signature and share")
    if not signer.signed_at:
        signer.signed_at = now()
        signer.digest = digest
        signer.save()
        audit(request, "snapshot.approve", uid(item))
    if not item.signer_set.filter(signed_at__isnull=True).exists():
        item.state = "ready"
        item.save()
    return Response(snapshot_info(item))


def evidence_changed(release):
    v = (
        Variant.objects.select_for_update()
        .filter(project=release.project, platform=release.platform)
        .first()
    )
    if v and v.current_id and latest(release) == release:
        invalidate(v)
