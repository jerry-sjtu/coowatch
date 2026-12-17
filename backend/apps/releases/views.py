from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils.timezone import now
from rest_framework import serializers as s
from rest_framework.decorators import api_view
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from apps.assets.models import Asset
from config.api import Conflict, membership, validate, write_once

from .models import DeviceTest, Release, Trial


class Package(s.Serializer):
    project = s.UUIDField()
    artifact = s.UUIDField()
    platform = s.ChoiceField(choices=("huawei", "apple"))
    name = s.CharField(max_length=100)
    version = s.CharField(max_length=40)
    publisher = s.CharField(max_length=100, required=False)
    region = s.CharField(max_length=64, required=False)
    base = s.CharField(max_length=100, required=False)
    dependencies = s.CharField(max_length=300, required=False)

    def validate(self, data):
        fields = (
            ("publisher", "region")
            if data["platform"] == "huawei"
            else ("base", "dependencies")
        )
        if not all(data.get(field) for field in fields):
            raise s.ValidationError("请补全平台登记信息")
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
            raise s.ValidationError("实测时间不能晚于当前时间")
        return value


class TrialForm(s.Serializer):
    status = s.ChoiceField(choices=("submitted", "blocked", "rejected", "accepted"))
    reference = s.CharField(max_length=120, required=False, allow_blank=True)
    qualification = s.CharField(max_length=300)
    report_sample = s.CharField(max_length=300)
    evidence = s.UUIDField()

    def validate(self, data):
        if data["status"] != "blocked" and not data.get("reference"):
            raise s.ValidationError("请提供渠道回执编号")
        return data


def allowed(platform):
    if platform not in settings.PILOT_ENABLED:
        raise PermissionDenied("该平台试点已暂停")


def ready(project, id, kind):
    asset = get_object_or_404(
        Asset.objects.select_for_update(), project=project, public_id=id
    )
    if asset.kind != kind or asset.state != "ready":
        raise Conflict("请检查文件类型及校验状态", code="asset_unusable")
    return asset


def summary(obj, fields):
    return dict(
        id=obj.public_id,
        author=obj.author.first_name,
        created=obj.created,
        **{k: getattr(obj, k) for k in fields.split()},
    )


@api_view(["GET"])
def workspace(request, id):
    member = membership(request, id)
    releases = (
        member.project.release_set.select_related("artifact", "author")
        .prefetch_related(
            "tests__author", "tests__photo", "trials__author", "trials__evidence"
        )
        .order_by("-id")
    )
    rows = []
    for r in releases:
        rows.append(
            dict(
                **summary(
                    r, "platform name version publisher region base dependencies"
                ),
                artifact=r.artifact.public_id,
                author_id=r.author.public_id,
                digest=r.artifact.digest,
                tests=[
                    dict(
                        **summary(t, "device watch_os phone_os result notes tested_at"),
                        photo=t.photo.public_id,
                    )
                    for t in sorted(r.tests.all(), key=lambda test: test.pk)
                ],
                trials=[
                    dict(
                        **summary(t, "status reference qualification report_sample"),
                        evidence=t.evidence.public_id,
                    )
                    for t in r.trials.all()
                ],
            )
        )
    return Response({"enabled": sorted(settings.PILOT_ENABLED), "releases": rows})


@api_view(["POST"])
@transaction.atomic
def register(request):
    data = validate(Package, request)
    member = membership(request, data.pop("project"), True)
    project = member.project
    allowed(data["platform"])

    def create():
        asset = ready(project, data.pop("artifact"), data["platform"])
        if (
            Release.objects.filter(artifact=asset).exists()
            or project.release_set.filter(
                platform=data["platform"], version=data["version"]
            ).exists()
        ):
            raise Conflict("该终包或版本号已登记")
        from apps.studio.signing import evidence_changed

        item = Release.objects.create(
            project=project, artifact=asset, author=request.user, **data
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
        raise PermissionDenied("仅主理人可登记华为试提交")
    data = validate(TrialForm if trial else TestForm, request)
    if release.platform == "apple" and not data.get("phone_os"):
        raise s.ValidationError({"phone_os": "请记录 iPhone 系统"})
    model = Trial if trial else DeviceTest

    def create():
        field = "evidence" if trial else "photo"
        data[field] = ready(release.project, data[field], "photo")
        item = model.objects.create(release=release, author=request.user, **data)
        if not trial:
            from apps.studio.signing import evidence_changed

            evidence_changed(release)
        return item

    result = write_once(request, model, create)
    return Response({"id": result.public_id, "digest": release.artifact.digest}, 201)
