import hashlib
import io
import zipfile
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.timezone import now
from PIL import Image
from rest_framework import serializers as s
from rest_framework.decorators import api_view
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from config.api import Conflict, membership, validate, write_once

from . import storage
from .models import Asset, Verification
from .services import MAX_SIZE


class Upload(s.Serializer):
    project = s.UUIDField()
    kind = s.ChoiceField(
        choices=("apple", "huawei", "wearos", "garmin", "photo", "artwork", "svg", "font")
    )
    size = s.IntegerField(min_value=1, max_value=MAX_SIZE)


def platform_check(kind):
    if (
        kind not in ("photo", "artwork", "preview", "svg", "font")
        and kind not in settings.PILOT_ENABLED
    ):
        raise PermissionDenied("Pilot for this platform is paused")


def owned(request, id, lock=False):
    asset = get_object_or_404(
        Asset.objects.select_related("project"), public_id=id, author=request.user
    )
    membership(request, asset.project.public_id, lock)
    platform_check(asset.kind)
    if lock:
        return Asset.objects.select_for_update().get(pk=asset.pk)
    return asset


def pending(asset):
    if asset.state != "pending" or now() - asset.created > timedelta(minutes=15):
        raise Conflict("Upload has ended or expired")


def info(asset):
    return {
        "id": asset.public_id,
        "state": asset.state,
        "reason": asset.reason,
        "digest": asset.digest,
    }


@api_view(["POST"])
def uploads(request):
    values = validate(Upload, request)
    platform_check(values["kind"])
    with transaction.atomic():
        project = membership(request, values.pop("project"), True).project
        asset = write_once(
            request,
            Asset,
            lambda: Asset.objects.create(
                project=project, author=request.user, **values
            ),
        )
    result = info(asset)
    if asset.state == "pending":
        pending(asset)
        result["url"] = storage.upload_url(asset)
    return Response(result, 201)


@api_view(["PUT"])
def local_put(request, id):
    if settings.S3_BUCKET:
        raise Http404
    asset = owned(request, id)
    pending(asset)
    if request.META.get("CONTENT_LENGTH") != str(asset.size):
        raise s.ValidationError("Upload size mismatch")
    raw = request.read(asset.size + 1)
    if len(raw) != asset.size:
        raise s.ValidationError("Incomplete upload")
    try:
        storage.put(asset.staging_key, raw)
    except FileExistsError:
        raise Conflict("Please request a new upload URL")
    return Response(status=204)


@api_view(["POST"])
@transaction.atomic
def complete(request, id):
    asset = owned(request, id, True)
    if asset.state == "pending":
        pending(asset)
        asset.state = "checking"
        asset.save(update_fields=["state"])
        Verification.objects.create(asset=asset)
    return Response(info(asset), 202 if asset.state == "checking" else 200)


@api_view(["GET"])
def status(request, id):
    return Response(info(owned(request, id)))


@api_view(["GET"])
def download(request, id, proxy=False):
    asset = get_object_or_404(
        Asset, project__member__user=request.user, public_id=id, state="ready"
    )
    platform_check(asset.kind)
    if asset.kind in ("apple", "huawei", "wearos", "garmin") and asset.project.frozen:
        raise Http404
    if proxy:
        if asset.kind not in ("artwork", "svg", "font"):
            raise Http404
    elif (
        asset.kind in ("apple", "huawei", "wearos", "garmin", "artwork")
        and not asset.project.member_set.filter(
            user=request.user, role="owner"
        ).exists()
    ):
        raise Http404
    if asset.kind == "preview" and asset.author_id != request.user.pk:
        raise Http404
    if request.path.endswith(".watchface") and asset.kind != "apple":
        raise Http404
    data = storage.read(asset.object_key, MAX_SIZE)
    if hashlib.sha256(data).hexdigest() != asset.digest:
        raise Conflict("File verification failed")
    if proxy and asset.kind == "artwork":
        with Image.open(io.BytesIO(data)) as image:
            edge = max(1, min(768, max(image.size) // 2))
            image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            result = io.BytesIO()
            image.save(result, "PNG")
            return HttpResponse(result.getvalue(), content_type="image/png")
    if asset.kind == "wearos":
        from apps.compiler.models import Build

        is_aab = Build.objects.filter(
            artifact=asset, target_format="wearos_wff_aab"
        ).exists()
        if not is_aab:
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as zf:
                    is_aab = "base/manifest/androidmanifest.xml" in {
                        n.lower() for n in zf.namelist()
                    }
            except zipfile.BadZipFile:
                is_aab = False
        mime, ext = (
            ("application/octet-stream", "aab")
            if is_aab
            else ("application/vnd.android.package-archive", "apk")
        )
    elif asset.kind == "garmin":
        from apps.compiler.models import Build

        is_iq = (
            Build.objects.filter(
                artifact=asset, target_format="garmin_iq"
            ).exists()
            or data.startswith(b"PK\x03\x04")
        )
        mime, ext = (
            ("application/octet-stream", "iq")
            if is_iq
            else ("application/octet-stream", "prg")
        )
    else:
        mime, ext = {
            "apple": ("application/vnd.apple.watchface", "watchface"),
            "huawei": ("application/octet-stream", "hwt"),
            "photo": ("image/jpeg", "jpg"),
            "artwork": ("image/png", "png"),
            "preview": ("image/png", "png"),
            "svg": ("image/svg+xml", "svg"),
            "font": ("font/ttf", "ttf"),
        }[asset.kind]
    response = HttpResponse(data, content_type=mime)
    if asset.kind not in ("photo", "artwork", "preview", "svg", "font"):
        response["Content-Disposition"] = (
            f'attachment; filename="{asset.public_id}.{ext}"'
        )
    return response
