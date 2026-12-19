import uuid

from django.conf import settings
from django.db import transaction
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404
from django.utils.timezone import now
from rest_framework import serializers as s
from rest_framework.decorators import api_view
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from apps.assets.models import Asset
from config.api import Conflict, membership, validate, write_once
from config.pagination import before, cursor, page

from .models import DeviceTest, Release, Trial


class Package(s.Serializer):
    revision = s.UUIDField(required=False, allow_null=True)
    project = s.UUIDField()
    artifact = s.UUIDField()
    platform = s.ChoiceField(choices=("huawei", "apple", "wearos", "garmin"))
    name = s.CharField(max_length=100)
    version = s.CharField(max_length=40)
    publisher = s.CharField(max_length=100, required=False, allow_blank=True)
    region = s.CharField(max_length=64, required=False, allow_blank=True)
    base = s.CharField(max_length=100, required=False, allow_blank=True)
    dependencies = s.CharField(max_length=300, required=False, allow_blank=True)

    def validate(self, data):
        if data["platform"] in ("wearos", "garmin"):
            data["publisher"] = data.get("publisher") or "Coowatch"
            data["region"] = data.get("region") or "GLOBAL"
            return data
        fields = (
            ("publisher", "region")
            if data["platform"] == "huawei"
            else ("base", "dependencies")
        )
        if not all(data.get(field) for field in fields):
            raise s.ValidationError("Please complete all required platform fields")
        return data


class TestForm(s.Serializer):
    photo = s.UUIDField()
    device = s.CharField(max_length=100)
    watch_os = s.CharField(max_length=80)
    phone_os = s.CharField(max_length=80, required=False)
    result = s.ChoiceField(choices=("pass", "fail", "blocked"))
    notes = s.CharField(max_length=1500)
    tested_at = s.DateTimeField()

    def validate_tested_at(self, value):
        if value > now():
            raise s.ValidationError("Test time cannot be in the future")
        return value


class BatchDeviceOverride(s.Serializer):
    device = s.CharField(max_length=100)
    watch_os = s.CharField(max_length=80, required=False)
    phone_os = s.CharField(max_length=80, required=False, allow_blank=True)
    result = s.ChoiceField(choices=("pass", "fail", "blocked"), required=False)
    notes = s.CharField(max_length=1500, required=False)
    photo = s.UUIDField(required=False)


class BatchTestForm(s.Serializer):
    photo = s.UUIDField()
    watch_os = s.CharField(max_length=80)
    phone_os = s.CharField(max_length=80, required=False, allow_blank=True, default="")
    result = s.ChoiceField(choices=("pass", "fail", "blocked"))
    notes = s.CharField(max_length=1500)
    tested_at = s.DateTimeField()
    devices = s.ListField(child=s.JSONField(), min_length=1, max_length=20)

    def validate_tested_at(self, value):
        if value > now():
            raise s.ValidationError("Test time cannot be in the future")
        return value

    def validate(self, data):
        default_watch_os = data["watch_os"]
        default_phone_os = data.get("phone_os") or ""
        default_result = data["result"]
        default_notes = data["notes"]
        default_photo = data["photo"]

        resolved = []
        seen = set()
        for item in data["devices"]:
            if isinstance(item, str):
                device = s.CharField(max_length=100).run_validation(item)
                entry = {
                    "device": device,
                    "watch_os": default_watch_os,
                    "phone_os": default_phone_os,
                    "result": default_result,
                    "notes": default_notes,
                    "photo": default_photo,
                }
            elif isinstance(item, dict):
                override = BatchDeviceOverride(data=item)
                override.is_valid(raise_exception=True)
                d = override.validated_data
                entry = {
                    "device": d["device"],
                    "watch_os": d.get("watch_os", default_watch_os),
                    "phone_os": d.get("phone_os", default_phone_os) or "",
                    "result": d.get("result", default_result),
                    "notes": d.get("notes", default_notes),
                    "photo": d.get("photo", default_photo),
                }
            else:
                raise s.ValidationError(
                    {"devices": "Each device must be a device name or override object"}
                )

            pair = (entry["device"], entry["watch_os"])
            if pair in seen:
                raise s.ValidationError(
                    {
                        "devices": f"Duplicate device and watch_os pair: {entry['device']} ({entry['watch_os']})"
                    }
                )
            seen.add(pair)
            resolved.append(entry)
        data["devices"] = resolved
        return data


class TrialForm(s.Serializer):
    status = s.ChoiceField(choices=("submitted", "blocked", "rejected", "accepted"))
    reference = s.CharField(max_length=120, required=False, allow_blank=True)
    qualification = s.CharField(max_length=300)
    report_sample = s.CharField(max_length=300)
    evidence = s.UUIDField()

    def validate(self, data):
        if data["status"] != "blocked" and not data.get("reference"):
            raise s.ValidationError("Please provide the channel receipt reference")
        return data


def allowed(platform):
    if platform not in settings.PILOT_ENABLED:
        raise PermissionDenied("Pilot for this platform is paused")


def ready(project, id, kind):
    asset = get_object_or_404(
        Asset.objects.select_for_update(), project=project, public_id=id
    )
    if asset.kind != kind or asset.state != "ready":
        raise Conflict("Please check file type and verification status", code="asset_unusable")
    return asset


def summary(obj, fields):
    return dict(
        id=obj.public_id,
        author=obj.author.first_name,
        created=obj.created,
        **{k: getattr(obj, k) for k in fields.split()},
    )


def records(release, kind, token=None, prefetched=False):
    if prefetched:
        entries = getattr(release, "recent_" + kind)
    else:
        query = getattr(release, kind).select_related("author")
        if kind == "tests":
            entries = before(
                query.select_related("photo"), token, "tested_at"
            ).order_by("-tested_at", "-pk")
        else:
            entries = before(query.select_related("evidence"), token).order_by("-pk")
    items, more = page(entries, 5)
    if kind == "tests":
        rows = [
            dict(
                **summary(t, "device watch_os phone_os result notes tested_at"),
                photo=t.photo.public_id,
                batch_id=t.batch_id,
            )
            for t in reversed(items)
        ]
    else:
        rows = [
            dict(
                **summary(t, "status reference qualification report_sample"),
                evidence=t.evidence.public_id,
            )
            for t in reversed(items)
        ]
    return {kind: rows, "next_" + kind: more}


@api_view(["GET"])
def older(request, id, kind):
    release = get_object_or_404(Release, public_id=id)
    membership(request, release.project.public_id)
    return Response(records(release, kind, cursor(request)))


@api_view(["GET"])
def workspace(request, id):
    from apps.studio.models import Variant

    member = membership(request, id)
    platforms = ("apple", "huawei", "wearos", "garmin")
    token = cursor(request)
    if token:
        platforms = (
            s.ChoiceField(choices=platforms).run_validation(
                request.query_params.get("platform")
            ),
        )
    rows = []
    more = {}
    for platform in platforms:
        query = member.project.release_set.filter(platform=platform)
        releases = (
            before(query, token)
            .select_related("artifact", "author", "revision")
            .prefetch_related(
                Prefetch(
                    "tests",
                    queryset=DeviceTest.objects.select_related(
                        "author", "photo"
                    ).order_by("-tested_at", "-pk")[:6],
                    to_attr="recent_tests",
                ),
                Prefetch(
                    "trials",
                    queryset=Trial.objects.select_related(
                        "author", "evidence"
                    ).order_by("-pk")[:6],
                    to_attr="recent_trials",
                ),
            )
            .order_by("-pk")
        )
        items, more[platform] = page(releases, 5)
        for r in items:
            rows.append(
                dict(
                    **summary(
                        r, "platform name version publisher region base dependencies"
                    ),
                    revision=r.revision.public_id if r.revision_id else None,
                    seq=r.revision.seq if r.revision_id else None,
                    artifact=r.artifact.public_id,
                    digest=r.artifact.digest,
                    **records(r, "tests", prefetched=True),
                    **records(r, "trials", prefetched=True),
                )
            )
    heads = {
        v.platform: {"id": v.head.public_id, "seq": v.head.seq}
        for v in Variant.objects.filter(
            project=member.project, head__isnull=False
        ).select_related("head")
    }
    return Response(
        {
            "enabled": sorted(settings.PILOT_ENABLED),
            "releases": rows,
            "heads": heads,
            "next_releases": more,
        }
    )


@api_view(["POST"])
@transaction.atomic
def register(request):
    data = validate(Package, request)
    member = membership(request, data.pop("project"), True)
    project = member.project
    allowed(data["platform"])

    def create():
        from apps.studio.models import Variant

        variant = (
            Variant.objects.select_for_update()
            .filter(project=project, platform=data["platform"])
            .first()
        )
        head = variant.head if variant else None
        if data.pop("revision", None) != (head.public_id if head else None):
            raise Conflict("Design head changed; refresh and register for the current version")
        asset = ready(project, data.pop("artifact"), data["platform"])
        if head and (
            asset.created < head.created
            or project.release_set.filter(
                platform=data["platform"], artifact__digest=asset.digest
            )
            .exclude(revision=head)
            .exists()
        ):
            raise Conflict("Please build and upload a new package for the current design")
        if (
            Release.objects.filter(artifact=asset).exists()
            or project.release_set.filter(
                platform=data["platform"], version=data["version"]
            ).exists()
        ):
            raise Conflict("This package or version number is already registered")
        from apps.studio.signing import evidence_changed

        item = Release.objects.create(
            project=project, artifact=asset, revision=head, author=request.user, **data
        )

        evidence_changed(item)
        return item

    release = write_once(request, Release, create)
    return Response({"id": release.public_id, "digest": release.artifact.digest}, 201)


@api_view(["POST"])
@transaction.atomic
def record(request, id, trial=False):
    release = get_object_or_404(Release.objects.select_related("project"), public_id=id)
    member = membership(request, release.project.public_id, True)
    allowed(release.platform)
    if trial and (release.platform != "huawei" or member.role != "owner"):
        raise PermissionDenied("Only the project owner can record Huawei trial submissions")
    data = validate(TrialForm if trial else TestForm, request)
    if release.platform == "apple" and not data.get("phone_os"):
        raise s.ValidationError({"phone_os": "Please record the iPhone OS version"})
    model = Trial if trial else DeviceTest

    def create():
        field = "evidence" if trial else "photo"
        data[field] = ready(release.project, data[field], "photo")
        if (
            not trial
            and release.revision_id
            and (
                data["photo"].created < release.revision.created
                or DeviceTest.objects.filter(photo=data["photo"])
                .exclude(release=release)
                .exists()
            )
        ):
            raise Conflict("Please upload a dedicated device photo for this package")
        item = model.objects.create(release=release, author=request.user, **data)
        if not trial:
            from apps.studio.signing import evidence, evidence_changed

            if evidence(release) == item:
                evidence_changed(release)
        return item

    result = write_once(request, model, create)
    return Response({"id": result.public_id, "digest": release.artifact.digest}, 201)


@api_view(["POST"])
@transaction.atomic
def record_batch(request, id):
    release = get_object_or_404(Release.objects.select_related("project"), public_id=id)
    membership(request, release.project.public_id, True)
    allowed(release.platform)
    data = validate(BatchTestForm, request)
    devices = data["devices"]
    if release.platform == "apple" and any(not item["phone_os"] for item in devices):
        raise s.ValidationError({"phone_os": "Please record the iPhone OS version"})

    def create():
        from apps.studio.signing import evidence, evidence_changed

        photo_ids = {data["photo"]} | {item["photo"] for item in devices}
        photos = {}
        for pid in sorted(photo_ids, key=str):
            photo_obj = ready(release.project, pid, "photo")
            if (
                (release.revision_id and photo_obj.created < release.revision.created)
                or DeviceTest.objects.filter(photo=photo_obj)
                .exclude(release=release)
                .exists()
            ):
                raise Conflict("Please upload a dedicated device photo for this package")
            photos[pid] = photo_obj

        prev_evidence = evidence(release)
        batch_uuid = uuid.uuid4()
        created = [
            DeviceTest.objects.create(
                release=release,
                author=request.user,
                photo=photos[item["photo"]],
                device=item["device"],
                watch_os=item["watch_os"],
                phone_os=item["phone_os"],
                result=item["result"],
                notes=item["notes"],
                tested_at=data["tested_at"],
                batch_id=batch_uuid,
            )
            for item in devices
        ]
        if evidence(release) != prev_evidence:
            evidence_changed(release)
        return created[0]

    first = write_once(request, DeviceTest, create)
    rows = list(
        DeviceTest.objects.filter(release=release, batch_id=first.batch_id)
        .select_related("author", "photo")
        .order_by("id")
    )
    return Response(
        {
            "batch_id": first.batch_id,
            "count": len(rows),
            "tests": [
                dict(
                    **summary(t, "device watch_os phone_os result notes tested_at"),
                    photo=t.photo.public_id,
                    batch_id=t.batch_id,
                )
                for t in rows
            ],
            "digest": release.artifact.digest,
        },
        201,
    )
