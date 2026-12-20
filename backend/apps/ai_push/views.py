from django.conf import settings
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import serializers as s
from rest_framework.authentication import SessionAuthentication
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.accounts.auth import MemberTokenAuthentication
from apps.assets import storage
from apps.assets.services import MAX_SIZE
from apps.studio.design import uid
from apps.studio.render import PALETTES, png, render
from config.api import validate
from config.pagination import before, cursor, page

from .models import AiPushJob
from .services import ai_push_quota, enqueue_ai_push_job


class AiPushRequestSerializer(s.Serializer):
    prompt = s.CharField(max_length=800, min_length=1, trim_whitespace=True)
    style = s.ChoiceField(
        choices=tuple(PALETTES.keys()), required=False, default="tide"
    )
    clock_style = s.ChoiceField(
        choices=("digital", "analog", "hybrid"), required=False, default="digital"
    )
    accent_color = s.RegexField(
        r"^#[0-9a-fA-F]{6}$", required=False, default="#FFFFFF"
    )
    device_id = s.CharField(
        max_length=128, required=False, allow_blank=True, default=""
    )


def _job_info(job: AiPushJob) -> dict:
    job_id = uid(job)
    build_id = uid(job.build) if job.build_id else None
    return {
        "id": job_id,
        "task_id": uid(job.task),
        "status": job.status,
        "task_state": job.task.state,
        "prompt": job.prompt,
        "style": job.style,
        "clock_style": job.clock_style,
        "accent_color": job.accent_color,
        "device_id": job.device_id,
        "build_id": build_id,
        "package_name": job.build.package_name if job.build_id else "",
        "compiler_version": job.build.compiler_version if job.build_id else "",
        "validation_token": job.validation_token,
        "download_url": (
            f"/api/v1/mobile/builds/{build_id}/apk"
            if (job.build_id and job.build.artifact_id and job.validation_token)
            else None
        ),
        "preview_url": f"/api/v1/mobile/ai-push/{job_id}/preview.png",
        "aod_preview_url": f"/api/v1/mobile/ai-push/{job_id}/preview.png?aod=1",
        "stage_timings_ms": job.stage_timings_ms,
        "total_latency_ms": job.total_latency_ms,
        "target_latency_ms": job.target_latency_ms,
        "within_budget": job.within_budget,
        "push_receipt": job.push_receipt,
        "error_code": job.error_code,
        "error_detail": job.error_detail,
        "created": job.created,
        "finished_at": job.finished_at,
    }


def _require_active_member(request):
    if not request.user.is_active:
        raise PermissionDenied("Account is disabled")


@api_view(["GET", "POST"])
@authentication_classes([MemberTokenAuthentication, SessionAuthentication])
@permission_classes([IsAuthenticated])
def ai_push_collection(request):
    _require_active_member(request)
    if request.method == "GET":
        try:
            limit = min(max(int(request.query_params.get("limit", 20)), 1), 50)
        except (TypeError, ValueError):
            limit = 20
        qs = (
            AiPushJob.objects.filter(author=request.user)
            .select_related("task", "build")
            .order_by("-pk")
        )
        items, nxt = page(before(qs, cursor(request)), limit)
        return Response(
            {
                "items": [_job_info(j) for j in items],
                "next": nxt,
                "quota": ai_push_quota(request.user),
            }
        )

    if "wearos" not in settings.PILOT_ENABLED:
        raise PermissionDenied("Wear OS distribution is disabled")
    data = validate(AiPushRequestSerializer, request)
    job = enqueue_ai_push_job(request, data)
    job = AiPushJob.objects.select_related("task", "build").get(pk=job.pk)
    return Response(_job_info(job), status=202)


@api_view(["GET"])
@authentication_classes([MemberTokenAuthentication, SessionAuthentication])
@permission_classes([IsAuthenticated])
def ai_push_detail(request, id):
    _require_active_member(request)
    job = get_object_or_404(
        AiPushJob.objects.select_related("task", "build"),
        public_id=id,
        author=request.user,
    )
    return Response(_job_info(job))


@api_view(["GET"])
@authentication_classes([MemberTokenAuthentication, SessionAuthentication])
@permission_classes([IsAuthenticated])
def ai_push_preview(request, id):
    _require_active_member(request)
    job = get_object_or_404(
        AiPushJob.objects.select_related("revision__variant", "background_asset"),
        public_id=id,
        author=request.user,
    )
    if job.revision_id:
        img, _, _ = render(
            job.revision,
            clock="08:08",
            date="28",
            inspect=False,
            aod=(request.GET.get("aod") == "1"),
        )
        img.thumbnail((450, 450))
        return HttpResponse(png(img), content_type="image/png")
    if job.background_asset_id and job.background_asset.state == "ready":
        data = storage.read(job.background_asset.object_key, MAX_SIZE)
        return HttpResponse(data, content_type="image/png")
    raise Http404("Preview not ready")
