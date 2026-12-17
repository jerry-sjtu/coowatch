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
from .design import GEOMETRY, canonical, forbidden_remix, sha, uid
from .jobs import info
from .models import Comment, Inspection, Signer, Snapshot, Task, Variant
from .render import read_asset, render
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
        issues.append("主线或终包已更新，请重新预检")
    if r.artifact.state != "ready" or r.artifact.kind != r.platform:
        issues.append("终包未就绪或平台不符")
    test = evidence(r)
    if (
        not test
        or test.tested_at < rev.created
        or test.result != "pass"
        or test.photo.state != "ready"
    ):
        issues.append("缺少最新终包的通过实测及实拍")
    if Comment.objects.filter(
        revision__variant=rev.variant,
        revision__main=True,
        blocking=True,
        resolved=False,
    ).exists():
        issues.append("请先处理未解决的阻断评论")
    if forbidden_remix(rev):
        issues.append("存在未经许可的改编素材")
    for ref in rev.reference_set.select_related("asset__license"):
        asset = ref.asset
        why = None
        if asset.state != "ready":
            why = "素材不可用"
        elif not hasattr(asset, "license"):
            why = "未登记许可"
        elif asset.license.expires and asset.license.expires <= now():
            why = "许可过期"
        elif asset.license.region not in ("*", terms["region"]):
            why = "许可地区不符"
        elif terms["price_minor"] and not asset.license.commercial:
            why = "不允许商用"
        if why:
            issues.append(f"{ref.layer} · {uid(asset)} · {why}")
    return issues


def inspect(check):
    r = check.release
    test = evidence(r)
    issues = blockers(check)
    warnings = set()
    try:
        read_asset(r.artifact)
        if test:
            read_asset(test.photo)
        for clock in ("08:08", "11:11", "23:59"):
            for date in ("28", "31"):
                _, errors, alerts = render(check.revision, clock, date, True)
                issues.extend(errors)
                warnings.update(alerts)
    except (ValueError, FileNotFoundError, s.ValidationError):
        issues.append("文件缺失、摘要不符或图层无效")
    return {
        "blocks": sorted(set(issues)),
        "warnings": sorted(warnings),
        "test": uid(test),
        "artifact": r.artifact.digest,
        "revision": check.revision.digest,
        "release": uid(r),
    }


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
        raise Conflict("主线或终包已更新")
    if r.platform == "apple" and data["price_minor"]:
        raise s.ValidationError("Apple 试点仅支持免费")
    if r.platform == "huawei" and (
        r.publisher != data["publisher"] or r.region != data["region"]
    ):
        raise s.ValidationError("发行主体与地区必须和登记终包一致")
    if not r.revision_id or r.revision_id != v.head_id:
        raise Conflict("该终包未绑定当前设计版本，请登记新终包并实测")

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
        raise Conflict("预检未通过或证据已变化，请重新预检", code="preflight_changed")
    return test


def freeze(check, terms, member):
    test = verify(check)
    task = check.task
    r, rev = check.release, check.revision
    if task.result["warnings"] and not terms["warning_reason"]:
        raise s.ValidationError("请填写警告放行理由")
    if terms["fee_bps"] and (not terms["agreement"] or not task.payload["price_minor"]):
        raise s.ValidationError("收费须填写协议与收款依据，免费版费率为零")
    shares = terms.pop("shares")
    expected = 10000 if task.payload["price_minor"] else 0
    if sum(shares.values()) != expected:
        raise s.ValidationError("付费版份额须合计 10000 基点，免费版须全部为零")
    members = {uid(m.user): m.user for m in r.project.member_set.select_related("user")}
    required = {uid(user) for user in rev.contributors.all()} | {
        uid(member.user),
        uid(r.author),
    }
    if not required <= shares.keys() <= members.keys():
        raise s.ValidationError(
            "签署人须包含主理人、终包登记人和所有已采纳贡献者，含零分成作者"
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
        raise Conflict("签署版本已失效，请刷新", code="snapshot_changed")
    verify(item.inspection)
    signer = item.signer_set.select_for_update().filter(user=request.user).first()
    if not signer:
        raise PermissionDenied("只能确认本人的署名和分配")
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
