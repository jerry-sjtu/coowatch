import uuid

from django.apps import apps
from django.conf import settings
from django.db.models import Case, F, IntegerField, Q, Value, When
from django.http import Http404, HttpResponse, HttpResponseGone
from django.shortcuts import get_object_or_404
from rest_framework import serializers as s
from rest_framework.authentication import SessionAuthentication
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.exceptions import APIException, PermissionDenied
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from apps.accounts.auth import MemberTokenAuthentication
from apps.assets import storage
from apps.assets.services import MAX_SIZE
from apps.billing.entitlements import (
    check_catalog_entitlement,
    get_user_entitlements,
    record_push_download,
)
from apps.compiler.models import Build
from apps.compiler.services import revalidate_build
from apps.studio.design import sha, uid
from apps.studio.render import png
from apps.studio.render import render as draw
from config.api import Conflict
from config.pagination import cursor

from .models import Listing, Submission
from .publishing import document, eligible


class Gone(APIException):
    status_code = 410
    default_detail = "Watch face is no longer available"
    default_code = "gone"


def _require_wearos_enabled():
    if "wearos" not in settings.PILOT_ENABLED:
        raise PermissionDenied("Wear OS distribution is disabled")


def _parse_uuid(raw, label="ID"):
    if not raw:
        return None
    try:
        return uuid.UUID(str(raw))
    except (ValueError, TypeError, AttributeError) as exc:
        raise s.ValidationError(f"Invalid {label}") from exc


def _resolve_push_build(sub):
    region = sub.listing.region if getattr(sub, "listing_id", None) else "GLOBAL"
    allowed_regions = (region,) if region == "GLOBAL" else (region, "GLOBAL")
    return (
        Build.objects.filter(
            project=sub.publisher.project,
            variant=sub.listing.variant,
            revision=sub.snapshot.inspection.revision,
            target_format="wearos_wff_apk",
            signing_mode="platform_push",
            target_region__in=allowed_regions,
            artifact__state="ready",
        )
        .filter(Q(task__isnull=True, finished_at__isnull=False) | Q(task__state="done"))
        .exclude(validation_token="")
        .select_related("artifact", "task")
        .order_by(
            Case(
                When(target_region=region, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            ),
            Case(
                When(compiler_version=settings.COMPILER_VERSION, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            ),
            "-finished_at",
            "-id",
        )
        .first()
    )


def _resolve_live_push_entry(slug, *, region="GLOBAL", listing_id=None):
    _require_wearos_enabled()
    listing_uuid = _parse_uuid(listing_id, "listing")
    base_select = (
        "listing__variant__project",
        "publisher__user",
        "snapshot__inspection__release__artifact",
        "snapshot__inspection__revision",
    )
    if listing_uuid is not None:
        listing = get_object_or_404(
            Listing.objects.select_related("variant__project"),
            public_id=listing_uuid,
            variant__project__slug=slug,
            variant__platform="wearos",
        )
        sub = (
            Submission.objects.filter(
                state="live",
                end__isnull=True,
                listing=listing,
                listing__live_id=F("pk"),
                publisher__platform="wearos",
            )
            .select_related(*base_select)
            .first()
        )
        if not sub or not eligible(sub.snapshot, sub.publisher):
            raise Gone("Watch face listing is no longer available")
        build = _resolve_push_build(sub)
        if not build:
            raise Gone("Watch face push build is unavailable")
        return sub, build

    has_history = (
        Submission.objects.filter(
            publisher__project__slug=slug,
            publisher__platform="wearos",
        )
        .filter(Q(start__isnull=False) | Q(state__in=("live", "withdrawn", "replaced")))
        .exists()
    )
    if not has_history:
        raise Http404("Watch face not found")

    regions = {region, "GLOBAL"} if region else {"GLOBAL"}
    candidates = list(
        Submission.objects.filter(
            state="live",
            end__isnull=True,
            listing__live_id=F("pk"),
            publisher__platform="wearos",
            publisher__project__slug=slug,
            listing__region__in=regions,
        )
        .select_related(*base_select)
        .order_by(
            Case(
                When(listing__region=region, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            ),
            "listing__id",
        )
    )
    for sub in candidates:
        if not eligible(sub.snapshot, sub.publisher):
            continue
        build = _resolve_push_build(sub)
        if build:
            return sub, build
    raise Gone("Watch face is no longer available")


def _serialize_item(sub, build, request, *, doc=None, detail=False):
    listing = sub.listing
    project = listing.variant.project
    doc = doc if doc is not None else document(sub.snapshot)
    slug = project.slug
    entitled, entitlement_source = check_catalog_entitlement(
        request.user, sub, listing
    )

    if listing.region == "GLOBAL":
        preview_url = f"/api/v1/mobile/catalog/{slug}/preview.png"
        aod_preview_url = f"/api/v1/mobile/catalog/{slug}/preview.png?aod=1"
    else:
        preview_url = f"/api/v1/mobile/catalog/{slug}/preview.png?region={listing.region}"
        aod_preview_url = (
            f"/api/v1/mobile/catalog/{slug}/preview.png?region={listing.region}&aod=1"
        )

    item = {
        "id": uid(listing),
        "submission_id": uid(sub),
        "slug": slug,
        "name": doc.get("name") or project.name,
        "description": listing.description,
        "category": listing.category,
        "tags": list(listing.tags or []),
        "featured": listing.featured,
        "region": listing.region,
        "version": doc.get("version") or build.version_name,
        "package_name": build.package_name,
        "build_id": uid(build),
        "compiler_version": build.compiler_version,
        "price_minor": doc.get("price_minor", 0),
        "currency": doc.get("currency", "USD"),
        "play_product_id": listing.play_product_id,
        "authors": [a["name"] for a in doc.get("authors", [])],
        "preview_url": preview_url,
        "aod_preview_url": aod_preview_url,
        "entitled": bool(entitled),
        "entitlement_source": entitlement_source,
    }
    if detail:
        item["target_devices"] = list(build.target_devices or [])
        item["aod_on_pixel_ratio"] = (build.diagnostics or {}).get("aod_on_pixel_ratio")
    return item


@api_view(["GET"])
@authentication_classes([MemberTokenAuthentication, SessionAuthentication])
@permission_classes([AllowAny])
def catalog_list(request):
    if "wearos" not in settings.PILOT_ENABLED:
        return Response({"items": [], "next": None})

    category = (request.query_params.get("category") or "").strip()
    q = (request.query_params.get("q") or "").strip()
    featured_raw = request.query_params.get("featured")
    region = (request.query_params.get("region") or "").strip() or "GLOBAL"
    pricing = (request.query_params.get("pricing") or "").strip().lower()
    if pricing and pricing not in ("free", "paid"):
        raise s.ValidationError("pricing must be 'free' or 'paid'")

    raw_limit = request.query_params.get("limit")
    if raw_limit is None or raw_limit == "":
        limit = 20
    else:
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError) as exc:
            raise s.ValidationError("limit must be an integer between 1 and 50") from exc
        if not 1 <= limit <= 50:
            raise s.ValidationError("limit must be between 1 and 50")

    before_id = cursor(request)
    regions = {region, "GLOBAL"} if region else {"GLOBAL"}
    qs = (
        Submission.objects.filter(
            state="live",
            end__isnull=True,
            listing__live_id=F("pk"),
            publisher__platform="wearos",
            listing__region__in=regions,
        )
        .select_related(
            "listing__variant__project",
            "publisher__user",
            "snapshot__inspection__release__artifact",
            "snapshot__inspection__revision",
        )
        .order_by("-listing__featured", "-listing__pk")
    )
    if category:
        qs = qs.filter(listing__category=category)
    if featured_raw is not None and featured_raw != "":
        low = featured_raw.lower()
        if low in ("1", "true"):
            qs = qs.filter(listing__featured=True)
        elif low in ("0", "false"):
            qs = qs.filter(listing__featured=False)

    if before_id:
        anchor = get_object_or_404(qs, listing__public_id=before_id)
        qs = qs.filter(
            Q(listing__featured__lt=anchor.listing.featured)
            | Q(
                listing__featured=anchor.listing.featured,
                listing__pk__lt=anchor.listing_id,
            )
        )

    q_lower = q.lower()
    collected = []
    for sub in qs:
        if not eligible(sub.snapshot, sub.publisher):
            continue
        build = _resolve_push_build(sub)
        if not build:
            continue
        doc = document(sub.snapshot)
        price_minor = doc.get("price_minor", 0)
        if pricing == "free" and price_minor != 0:
            continue
        if pricing == "paid" and price_minor <= 0:
            continue
        if q_lower:
            project = sub.listing.variant.project
            haystacks = [
                project.name or "",
                project.slug or "",
                sub.listing.description or "",
                doc.get("name") or "",
                *(str(t) for t in (sub.listing.tags or [])),
            ]
            if not any(q_lower in h.lower() for h in haystacks):
                continue
        collected.append(_serialize_item(sub, build, request, doc=doc, detail=False))
        if len(collected) > limit:
            break

    has_next = len(collected) > limit
    items = collected[:limit]
    next_cursor = items[-1]["id"] if has_next and items else None
    return Response({"items": items, "next": next_cursor})


@api_view(["GET"])
@authentication_classes([MemberTokenAuthentication, SessionAuthentication])
@permission_classes([AllowAny])
def catalog_detail(request, slug):
    region = (request.query_params.get("region") or "").strip() or "GLOBAL"
    listing_id = (request.query_params.get("listing") or "").strip() or None
    sub, build = _resolve_live_push_entry(slug, region=region, listing_id=listing_id)
    return Response(_serialize_item(sub, build, request, detail=True))


@api_view(["GET"])
@authentication_classes([MemberTokenAuthentication, SessionAuthentication])
@permission_classes([AllowAny])
def catalog_preview(request, slug):
    region = (request.query_params.get("region") or "").strip() or "GLOBAL"
    listing_id = (request.query_params.get("listing") or "").strip() or None
    try:
        sub, _ = _resolve_live_push_entry(slug, region=region, listing_id=listing_id)
    except Gone:
        return HttpResponseGone()
    aod = request.GET.get("aod") == "1"
    try:
        image, _, _ = draw(
            sub.snapshot.inspection.revision,
            clock="08:08",
            date="28",
            inspect=False,
            aod=aod,
        )
        image.thumbnail((450, 450))
        return HttpResponse(png(image), content_type="image/png")
    except (ValueError, FileNotFoundError, s.ValidationError):
        return HttpResponseGone()


@api_view(["GET"])
@authentication_classes([MemberTokenAuthentication, SessionAuthentication])
@permission_classes([IsAuthenticated])
def entitlements_view(request):
    if not request.user.is_active:
        raise PermissionDenied("Account is disabled")
    return Response(get_user_entitlements(request.user))


def _authorize_payload(request, slug):
    if not request.user.is_active:
        raise PermissionDenied("Account is disabled")
    region = (request.query_params.get("region") or "").strip() or None
    listing_id = (request.query_params.get("listing") or "").strip() or None
    if request.method == "POST" and isinstance(request.data, dict):
        raw_region = request.data.get("region")
        raw_listing = request.data.get("listing")
        if raw_region is not None and not isinstance(raw_region, str):
            raise s.ValidationError({"region": "Must be a string"})
        if raw_listing is not None and not isinstance(raw_listing, str):
            raise s.ValidationError({"listing": "Must be a string"})
        region = region or (raw_region.strip() if isinstance(raw_region, str) else None)
        listing_id = listing_id or (raw_listing.strip() if isinstance(raw_listing, str) else None)
    region = (region or "GLOBAL").strip() or "GLOBAL"

    sub, build = _resolve_live_push_entry(slug, region=region, listing_id=listing_id)
    _, errors = revalidate_build(build, region=sub.listing.region)
    if errors:
        raise Gone("Watch face license or build validation is no longer valid")

    entitled, entitlement_source = check_catalog_entitlement(
        request.user, sub, sub.listing
    )
    if not entitled:
        raise PermissionDenied(
            detail="Entitlement required", code="entitlement_required"
        )
    if not build.artifact or build.artifact.state != "ready":
        raise Gone("Build artifact is unavailable")

    download_url = f"/api/v1/mobile/builds/{uid(build)}/apk"
    if sub.listing.region != "GLOBAL" or listing_id:
        download_url = f"{download_url}?listing={uid(sub.listing)}"
    return Response(
        {
            "build_id": uid(build),
            "package_name": build.package_name,
            "version_name": build.version_name,
            "version_code": build.version_code,
            "compiler_version": build.compiler_version,
            "validation_token": build.validation_token,
            "artifact_digest": build.artifact.digest,
            "artifact_size": build.artifact.size,
            "entitlement_source": entitlement_source,
            "download_url": download_url,
        }
    )


@api_view(["POST"])
@authentication_classes([MemberTokenAuthentication, SessionAuthentication])
@permission_classes([IsAuthenticated])
def authorize(request, slug):
    return _authorize_payload(request, slug)


@api_view(["GET"])
@authentication_classes([MemberTokenAuthentication, SessionAuthentication])
@permission_classes([IsAuthenticated])
def push_payload(request, slug):
    return _authorize_payload(request, slug)


def _ai_push_job_queryset(build):
    try:
        model = apps.get_model("ai_push", "AiPushJob")
    except LookupError:
        return None
    return model.objects.filter(build=build)


@api_view(["GET"])
@authentication_classes([MemberTokenAuthentication, SessionAuthentication])
@permission_classes([IsAuthenticated])
def build_apk(request, id):
    if not request.user.is_active:
        raise PermissionDenied("Account is disabled")
    _require_wearos_enabled()

    build = get_object_or_404(
        Build.objects.select_related(
            "project", "variant", "revision", "task", "artifact"
        ),
        public_id=id,
    )
    if (
        build.target_format != "wearos_wff_apk"
        or build.signing_mode != "platform_push"
    ):
        raise Http404("Push APK build not found")
    if build.project.frozen:
        raise Gone("Project is frozen")
    if (
        (build.task_id is not None and build.task.state != "done")
        or build.artifact_id is None
        or build.artifact.state != "ready"
        or not build.validation_token
    ):
        raise Gone("Build artifact is unavailable")

    sub = None
    entitlement_source = None
    ai_qs = _ai_push_job_queryset(build)
    if ai_qs is not None and ai_qs.exists():
        if not ai_qs.filter(author=request.user).exists():
            raise PermissionDenied("Not authorized to download this build")
        _, errors = revalidate_build(build)
        if errors:
            raise Gone("Build license or validation is no longer valid")
    else:
        region = (request.query_params.get("region") or "").strip() or "GLOBAL"
        listing_id = (request.query_params.get("listing") or "").strip() or None
        listing_uuid = _parse_uuid(listing_id, "listing")
        sub_qs = Submission.objects.filter(
            state="live",
            end__isnull=True,
            listing__live_id=F("pk"),
            publisher__platform="wearos",
            publisher__project=build.project,
            listing__variant=build.variant,
            snapshot__inspection__revision=build.revision,
        ).select_related(
            "listing__variant__project",
            "publisher__user",
            "snapshot__inspection__release__artifact",
            "snapshot__inspection__revision",
        )
        if listing_uuid is not None:
            if not Listing.objects.filter(
                public_id=listing_uuid, variant=build.variant
            ).exists():
                raise Http404("Listing not found")
            sub_qs = sub_qs.filter(listing__public_id=listing_uuid)
        else:
            regions = {region, "GLOBAL"} if region else {"GLOBAL"}
            sub_qs = sub_qs.filter(listing__region__in=regions).order_by(
                Case(
                    When(listing__region=region, then=Value(0)),
                    default=Value(1),
                    output_field=IntegerField(),
                ),
                "listing__id",
            )
        candidates = list(sub_qs)
        if not candidates:
            has_any = Submission.objects.filter(
                publisher__platform="wearos",
                publisher__project=build.project,
                listing__variant=build.variant,
                snapshot__inspection__revision=build.revision,
            ).exists()
            if has_any:
                raise Gone("Watch face listing is no longer live")
            raise Http404("No live listing found for this build")
        for candidate in candidates:
            if eligible(candidate.snapshot, candidate.publisher):
                sub = candidate
                break
        if not sub:
            raise Gone("Watch face listing is no longer eligible")
        _, errors = revalidate_build(build, region=sub.listing.region)
        if errors:
            raise Gone("Watch face license or build validation is no longer valid")
        entitled, entitlement_source = check_catalog_entitlement(
            request.user, sub, sub.listing
        )
        if not entitled:
            raise PermissionDenied(
                detail="Entitlement required", code="entitlement_required"
            )

    try:
        data = storage.read(build.artifact.object_key, MAX_SIZE)
    except FileNotFoundError as exc:
        raise Gone("Build artifact file is missing") from exc
    if len(data) > MAX_SIZE or sha(data) != build.artifact.digest:
        raise Conflict("Build artifact digest mismatch", code="digest_mismatch")

    if sub is not None:
        record_push_download(request.user, build, sub, entitlement_source)

    response = HttpResponse(
        data, content_type="application/vnd.android.package-archive"
    )
    response["X-Validation-Token"] = build.validation_token
    response["X-Artifact-Digest"] = build.artifact.digest
    filename = build.package_name or "watchface"
    response["Content-Disposition"] = f'attachment; filename="{filename}.apk"'
    return response
