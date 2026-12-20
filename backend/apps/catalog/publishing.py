import json
import uuid

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils.timezone import now
from rest_framework import serializers as s
from rest_framework.decorators import api_view
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from apps.accounts.views import audit
from apps.projects.models import Member, Project
from apps.releases.models import Release
from apps.studio.design import sha, uid
from apps.studio.models import Snapshot, Variant
from apps.studio.render import read_asset
from apps.studio.signing import evidence, verify
from config.api import Conflict, validate

from .models import Listing, Publisher, PublisherLock, Submission
from .timeline import ChannelTime, activate, check_interval


def operator(user, perm="catalog.verify_submission"):
    return user.is_staff and user.has_perm(perm)


def authorized(p):
    return (
        p.enabled
        and p.user.is_active
        and Member.objects.filter(project=p.project, user=p.user).exists()
    )


def document(snapshot):
    return json.loads(bytes(snapshot.document))


def eligible(snapshot, publisher):
    check = snapshot.inspection
    r = check.release
    d = document(snapshot)
    if hasattr(snapshot, "report_signers"):
        project = publisher.project
        frozen = any(case.closed is None for case in project.report_disputes)
        allowed = (
            publisher.enabled
            and publisher.user.is_active
            and any(m.user_id == publisher.user_id for m in project.report_members)
        )
        test = next(iter(r.report_tests), None)
        signed = {
            uid(x.user)
            for x in snapshot.report_signers
            if x.signed_at and x.digest == snapshot.digest
        }
        refs = check.revision.report_refs
    else:
        frozen = publisher.project.frozen
        allowed = authorized(publisher)
        test = evidence(r)
        signed = {
            str(u)
            for u in snapshot.signer_set.filter(
                signed_at__isnull=False, digest=snapshot.digest
            ).values_list("user__public_id", flat=True)
        }
        refs = check.revision.reference_set.select_related("asset__license")
    if (
        frozen
        or not allowed
        or publisher.name != d["publisher"]
        or publisher.project_id != r.project_id
        or publisher.platform != r.platform
        or r.platform not in settings.PILOT_ENABLED
        or r.artifact.state != "ready"
        or r.artifact.digest != d["artifact"]
        or sha(bytes(snapshot.document)) != snapshot.digest
        or not test
        or test.result != "pass"
        or uid(test) != d["test"]
        or test.photo.state != "ready"
        or test.photo.digest != d["photo"]
        or (r.platform == "apple" and (d["price_minor"] or not test.phone_os))
        or signed != {a["id"] for a in d["authors"]}
    ):
        return False
    # An existing listing stays live during new drafts and re-signing.
    for ref in refs:
        a = ref.asset
        if a.state != "ready" or not hasattr(a, "license"):
            return False
        lic = a.license
        if (
            (lic.expires and lic.expires <= now())
            or lic.region not in ("*", d["region"])
            or (d["price_minor"] and not lic.commercial)
        ):
            return False
    return True


def check_ready(v, snap, p):
    if v.current_id != snap.pk or snap.state != "ready" or not eligible(snap, p):
        raise Conflict("Sign-off, authorization, license, or test evidence has changed")
    verify(snap.inspection)
    try:
        read_asset(snap.inspection.release.artifact)
        read_asset(evidence(snap.inspection.release).photo)
    except (ValueError, FileNotFoundError):
        raise Conflict("Package or test photo digest mismatch")


def lock(v):
    Project.objects.select_for_update().get(pk=v.project_id)
    return Variant.objects.select_for_update().get(pk=v.pk)


class Submit(s.Serializer):
    snapshot = s.UUIDField()
    relist_of = s.UUIDField(required=False, allow_null=True)
    external_id = s.CharField(max_length=100)
    evidence = s.CharField(max_length=500)


@api_view(["POST"])
@transaction.atomic
def submit(request, id):
    data = validate(Submit, request)
    r = get_object_or_404(Release, public_id=id)
    if r.platform == "garmin":
        try:
            data["external_id"] = str(uuid.UUID(data["external_id"]))
        except (ValueError, AttributeError, TypeError):
            raise s.ValidationError("Enter a valid Garmin Connect IQ App UUID")
        if not data.get("evidence") or not data["evidence"].strip():
            raise s.ValidationError("Please provide store receipt evidence")
    snap_id = data.pop("snapshot")
    snap_ref = get_object_or_404(Snapshot, public_id=snap_id, inspection__release=r)
    d = document(snap_ref)
    get_object_or_404(
        Publisher,
        project=r.project,
        platform=r.platform,
        user=request.user,
        name=d["publisher"],
        enabled=True,
    )
    v = lock(get_object_or_404(Variant, project=r.project, platform=r.platform))
    if r.platform in ("huawei", "garmin"):
        PublisherLock.acquire(d["publisher"])
    snap = get_object_or_404(
        Snapshot.objects.select_for_update(),
        pk=snap_ref.pk,
        inspection__release=r,
    )
    d = document(snap)
    p = get_object_or_404(
        Publisher.objects.select_for_update(),
        project=r.project,
        platform=r.platform,
        user=request.user,
        name=d["publisher"],
        enabled=True,
    )
    if not authorized(p) or not snap.signer_set.filter(user=request.user).exists():
        raise PermissionDenied("Must be submitted by a designated publisher who has signed off")
    prior = data.pop("relist_of", None)
    old = Submission.objects.filter(snapshot=snap).order_by("-id").first()
    if prior and (not old or (old.state == "withdrawn" and prior != old.public_id)):
        raise Conflict("Withdrawal record has changed; please refresh")
    if old and not (old.state == "withdrawn" and prior == old.public_id):
        if (
            old.publisher != p
            or old.external_id != data["external_id"]
            or old.evidence != data["evidence"]
        ):
            raise Conflict("This snapshot has already been submitted; please re-initiate sign-off")
        return Response({"id": uid(old), "state": old.state})
    check_ready(v, snap, p)
    listing, _ = Listing.objects.select_for_update().get_or_create(
        variant=v, region=d["region"]
    )
    sub = Submission.objects.create(
        snapshot=snap,
        listing=listing,
        generation=listing.generation,
        publisher=p,
        **data,
    )
    audit(request, "release.submit", uid(sub))
    return Response({"id": uid(sub), "state": sub.state}, 201)


class Decision(s.Serializer):
    accept = s.BooleanField()
    channel_start = ChannelTime(required=False)
    previous_end = ChannelTime(required=False)
    reason = s.CharField(max_length=500)


@api_view(["POST"])
@transaction.atomic
def decide(request, id):
    if not operator(request.user):
        raise PermissionDenied()
    data = validate(Decision, request)
    ref = get_object_or_404(
        Submission.objects.select_related("listing__variant", "publisher"),
        public_id=id,
    )
    if ref.publisher.user_id == request.user.pk:
        raise PermissionDenied("Verification must be performed by another reviewer")
    v = lock(ref.listing.variant)
    if ref.publisher.platform in ("huawei", "garmin"):
        names = {ref.publisher.name}
        if data["accept"]:
            listing_ref = Listing.objects.select_related("live__publisher").get(
                pk=ref.listing_id
            )
            if listing_ref.live_id:
                names.add(listing_ref.live.publisher.name)
        for name in sorted(names):
            PublisherLock.acquire(name)
    p = Publisher.objects.select_for_update().get(pk=ref.publisher_id)
    listing = Listing.objects.select_for_update().get(pk=ref.listing_id)
    sub = Submission.objects.select_for_update().get(pk=ref.pk)
    if sub.publisher.user_id == request.user.pk:
        raise PermissionDenied("Verification must be performed by another reviewer")
    target = "live" if data["accept"] else "rejected"
    if sub.state == target:
        return Response({"state": target})
    if sub.state != "reviewing":
        raise Conflict("Review has already completed")
    if data["accept"]:
        check_ready(v, sub.snapshot, p)
        if listing.generation != sub.generation:
            raise Conflict("The live release was replaced or withdrawn")
        sub.start = now()
        if p.platform == "huawei":
            activate(sub, listing, data)
        elif p.platform == "garmin":
            sub.channel_start = data.get("channel_start") or sub.start
            sub.channel_proof = data["reason"]
            if listing.live_id:
                old = Submission.objects.select_for_update().get(pk=listing.live_id)
                old.channel_start = old.channel_start or old.start
                old.channel_end = data.get("previous_end") or sub.channel_start
                if old.channel_end > sub.channel_start:
                    raise Conflict(
                        "Previous release end time is later than the new release start time"
                    )
                check_interval(old, old.channel_start, old.channel_end)
                old.save(update_fields=["channel_start", "channel_end"])
            check_interval(sub, sub.channel_start, None)
        if listing.live_id:
            Submission.objects.filter(pk=listing.live_id).update(
                end=sub.start, state="replaced"
            )
        listing.live = sub
        listing.generation += 1
        listing.save()
    sub.state = target
    sub.reviewer = request.user
    sub.decision = data["reason"]
    sub.save()
    audit(request, "release." + target, uid(sub))
    return Response({"state": target})


class Withdraw(s.Serializer):
    submission = s.UUIDField()
    reason = s.CharField(max_length=500)


@api_view(["POST"])
@transaction.atomic
def withdraw(request, id):
    data = validate(Withdraw, request)
    listing_ref = get_object_or_404(
        Listing.objects.select_related("variant"), public_id=id
    )
    sub_ref = get_object_or_404(
        Submission.objects.select_related("publisher"),
        listing=listing_ref,
        public_id=data["submission"],
    )
    if sub_ref.publisher.user_id != request.user.pk and not operator(request.user):
        raise PermissionDenied()
    lock(listing_ref.variant)
    if sub_ref.publisher.platform in ("huawei", "garmin"):
        PublisherLock.acquire(sub_ref.publisher.name)
    listing = Listing.objects.select_for_update().get(pk=listing_ref.pk)
    sub = get_object_or_404(
        Submission.objects.select_for_update().select_related("publisher"),
        listing=listing,
        pk=sub_ref.pk,
    )
    if sub.publisher.user_id != request.user.pk and not operator(request.user):
        raise PermissionDenied()
    if sub.state == "withdrawn":
        return Response({"state": sub.state})
    if listing.live_id != sub.pk:
        raise Conflict("The live release has changed")
    sub.end = now()
    if (
        sub.publisher.platform == "garmin"
        and sub.channel_start
        and sub.channel_end is None
    ):
        sub.channel_end = sub.end
    sub.state = "withdrawn"
    sub.withdrawal = data["reason"]
    sub.save()
    listing.live = None
    listing.generation += 1
    listing.save()
    audit(request, "release.withdraw", uid(sub))
    return Response({"state": sub.state})


class Metadata(s.Serializer):
    category = s.CharField(
        max_length=32, required=False, allow_blank=False, trim_whitespace=True
    )
    tags = s.ListField(
        child=s.CharField(max_length=32, allow_blank=False, trim_whitespace=True),
        max_length=20,
        required=False,
    )
    description = s.CharField(max_length=500, required=False, allow_blank=True)
    featured = s.BooleanField(required=False)
    play_product_id = s.CharField(
        max_length=128, required=False, allow_blank=True, allow_null=True
    )


@api_view(["POST"])
@transaction.atomic
def metadata(request, id):
    listing_ref = get_object_or_404(
        Listing.objects.select_related("variant__project"),
        public_id=id,
    )
    is_op = operator(request.user)
    is_owner = Member.objects.filter(
        project=listing_ref.variant.project, user=request.user, role="owner"
    ).exists()
    if not is_op and not is_owner:
        raise PermissionDenied()
    if not is_op and isinstance(request.data, dict) and (
        "featured" in request.data or "play_product_id" in request.data
    ):
        raise PermissionDenied("Only staff operators may set featured or play_product_id")
    data = validate(Metadata, request)
    if not is_op and ("featured" in data or "play_product_id" in data):
        raise PermissionDenied("Only staff operators may set featured or play_product_id")
    listing = Listing.objects.select_for_update().get(pk=listing_ref.pk)
    if "category" in data:
        listing.category = data["category"]
    if "tags" in data:
        listing.tags = list(dict.fromkeys(data["tags"]))
    if "description" in data:
        listing.description = data["description"]
    if "featured" in data:
        listing.featured = data["featured"]
    if "play_product_id" in data:
        raw_pid = data["play_product_id"]
        pid = raw_pid.strip() if isinstance(raw_pid, str) else ""
        pid = pid or None
        if (
            pid is not None
            and Listing.objects.filter(play_product_id=pid)
            .exclude(pk=listing.pk)
            .exists()
        ):
            raise Conflict(
                "play_product_id is already assigned to another listing",
                code="play_product_id_conflict",
            )
        listing.play_product_id = pid
    try:
        listing.save()
    except IntegrityError as exc:
        raise Conflict(
            "play_product_id is already assigned to another listing",
            code="play_product_id_conflict",
        ) from exc
    audit(request, "listing.metadata", uid(listing))
    return Response(
        {
            "id": uid(listing),
            "region": listing.region,
            "category": listing.category,
            "tags": list(listing.tags or []),
            "description": listing.description,
            "featured": listing.featured,
            "play_product_id": listing.play_product_id,
        }
    )


@api_view(["GET"])
def desk(request):
    user = request.user
    staff = operator(user)
    candidates = []
    for p in Publisher.objects.filter(user=user, enabled=True).select_related(
        "project"
    ):
        v = Variant.objects.filter(
            project=p.project, platform=p.platform, current__state="ready"
        ).first()
        if (
            not v
            or p.project.frozen
            or not authorized(p)
            or not v.current.signer_set.filter(user=user).exists()
        ):
            continue
        snap = v.current
        d = document(snap)
        last = snap.submissions.order_by("-id").first()
        if d["publisher"] == p.name and (last is None or last.state == "withdrawn"):
            candidates.append(
                {
                    "release": d["release"],
                    "relist_of": uid(last),
                    "snapshot": uid(snap),
                    "name": d["name"],
                    "platform": p.platform,
                    "version": d["version"],
                    "publisher": p.name,
                    "region": d["region"],
                }
            )
    rows = Submission.objects.select_related(
        "snapshot", "publisher__project", "listing"
    ).order_by("-id")
    if not staff:
        rows = rows.filter(
            Q(publisher__user=user)
            | Q(
                publisher__project__member__user=user,
                publisher__project__member__role="owner",
            )
        ).distinct()
    return Response(
        {
            "candidates": candidates,
            "submissions": [
                {
                    "id": uid(x),
                    "listing": uid(x.listing),
                    "slug": x.publisher.project.slug,
                    "state": x.state,
                    "name": document(x.snapshot)["name"],
                    "platform": x.publisher.platform,
                    "version": document(x.snapshot)["version"],
                    "region": x.listing.region,
                    "publisher": x.publisher.name,
                    "evidence": x.evidence,
                    "external_id": x.external_id,
                    "decision": x.decision,
                    "channel_start": x.channel_start,
                    "channel_end": x.channel_end,
                    "channel_proof": x.channel_proof,
                    "withdrawal": x.withdrawal,
                    "digest": x.snapshot.digest,
                    "artifact": document(x.snapshot)["artifact"],
                    "review": staff and user != x.publisher.user,
                    "withdraw": staff or user == x.publisher.user,
                }
                for x in rows
            ],
        }
    )
