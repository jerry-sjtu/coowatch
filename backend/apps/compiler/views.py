import re
import uuid

from django.conf import settings
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import serializers as s
from rest_framework.decorators import api_view
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from apps.accounts.views import audit
from apps.assets import storage
from apps.assets.services import MAX_SIZE
from apps.releases.models import Release
from apps.releases.views import allowed
from apps.studio.collaboration import owner
from apps.studio.design import sha, uid
from apps.studio.models import Revision, Task, Variant
from config.api import Conflict, membership, validate, write_once

from .garmin import GARMIN_DEVICES, GARMIN_RESOLUTION_BUCKETS
from .models import Build
from .services import check_build_licenses, enqueue_catalog_recompilation, revalidate_build
from .toolchain import detect_toolchains
from .wearos import sanitize_package_name


class BuildRequest(s.Serializer):
    revision = s.UUIDField()
    target_format = s.ChoiceField(choices=[c[0] for c in Build.FORMAT_CHOICES])
    signing_mode = s.ChoiceField(
        choices=[c[0] for c in Build.SIGNING_CHOICES], default="debug"
    )
    target_devices = s.ListField(
        child=s.CharField(max_length=48), required=False, max_length=32
    )
    target_region = s.CharField(
        max_length=64, required=False, default="GLOBAL", allow_blank=True
    )
    version_name = s.CharField(max_length=40, required=False, allow_blank=False)
    version_code = s.IntegerField(min_value=1, max_value=2147483647, required=False)
    register_release = s.BooleanField(required=False)


class RecompileCatalogRequest(s.Serializer):
    compiler_version = s.CharField(
        max_length=64, required=False, allow_blank=True, allow_null=True
    )
    project = s.UUIDField(required=False, allow_null=True)
    dry_run = s.BooleanField(required=False, default=False)


def build_info(build):
    if build.task_id is not None:
        state = build.task.state
    elif build.artifact_id and build.finished_at:
        state = "done"
    elif build.finished_at or (
        isinstance(build.diagnostics, dict) and build.diagnostics.get("error")
    ):
        state = "failed"
    else:
        state = "queued"
    return {
        "id": uid(build),
        "revision": uid(build.revision),
        "platform": build.variant.platform,
        "state": state,
        "target_format": build.target_format,
        "signing_mode": build.signing_mode,
        "target_devices": build.target_devices,
        "target_region": build.target_region,
        "package_name": build.package_name,
        "version_name": build.version_name,
        "version_code": build.version_code,
        "register_release": build.register_release,
        "validation_token": build.validation_token,
        "diagnostics": build.diagnostics,
        "compiler_version": build.compiler_version,
        "artifact": uid(build.artifact),
        "release": uid(build.release),
        "created": build.created,
        "finished_at": build.finished_at,
    }


@api_view(["GET", "POST"])
def project_builds(request, id):
    if request.method == "GET":
        member = membership(request, id)
        qs = Build.objects.filter(project=member.project).select_related(
            "task", "variant", "revision", "artifact", "release"
        )
        platform = request.query_params.get("platform")
        if platform:
            qs = qs.filter(variant__platform=platform)
        builds = list(qs.order_by("-pk")[:20])
        return Response({"builds": [build_info(b) for b in builds]})

    return _create_build(request, id)


@transaction.atomic
def _create_build(request, id):
    member = membership(request, id, True)
    data = validate(BuildRequest, request)
    revision = get_object_or_404(
        Revision.objects.select_related("variant__project"),
        public_id=data["revision"],
        variant__project=member.project,
    )
    variant = Variant.objects.select_for_update().get(pk=revision.variant_id)
    allowed(variant.platform)

    target_format = data["target_format"]
    signing_mode = data["signing_mode"]
    target_region = (data.get("target_region") or "GLOBAL").strip() or "GLOBAL"
    if variant.platform not in ("wearos", "garmin"):
        raise s.ValidationError("Cloud compilation only supports Wear OS or Garmin")
    if target_format.startswith("garmin") and "garmin" not in settings.PILOT_ENABLED:
        raise s.ValidationError("Garmin target format is not enabled")
    if variant.platform == "wearos" and not target_format.startswith("wearos_"):
        raise s.ValidationError("Wear OS builds require a Wear OS target format")
    if variant.platform == "garmin" and not target_format.startswith("garmin_"):
        raise s.ValidationError("Garmin builds require a Garmin target format")
    if target_format == "wearos_wff_aab" and signing_mode != "platform_store":
        raise s.ValidationError("wearos_wff_aab requires platform_store signing_mode")

    if variant.platform == "garmin":
        if signing_mode == "platform_push":
            raise s.ValidationError("Garmin builds do not support platform_push signing_mode")
        if target_format == "garmin_prg":
            if signing_mode != "debug":
                raise s.ValidationError("garmin_prg requires debug signing_mode")
            if data.get("register_release") is True:
                raise s.ValidationError("garmin_prg cannot register a release")
            if "target_devices" in data:
                target_devices = data["target_devices"]
                if len(target_devices) != 1 or target_devices[0] not in GARMIN_DEVICES:
                    raise s.ValidationError(
                        "garmin_prg requires exactly one valid Garmin target device"
                    )
            else:
                target_devices = ["fenix847mm"]
        else:
            if "target_devices" in data:
                target_devices = list(dict.fromkeys(data["target_devices"]))
                if not target_devices or any(
                    dev not in GARMIN_DEVICES for dev in target_devices
                ):
                    raise s.ValidationError(
                        "garmin_iq requires a non-empty list of valid Garmin target devices"
                    )
            else:
                target_devices = list(GARMIN_DEVICES.keys())
    else:
        target_devices = data.get("target_devices") or ["wearos-round-450"]

    if signing_mode in ("platform_store", "platform_push"):
        owner(member)

    register_release = data.get("register_release")
    if register_release is None:
        register_release = signing_mode in ("platform_store", "platform_push")
    if register_release:
        owner(member)
        if not revision.main:
            raise s.ValidationError("Release registration requires a mainline revision")

    version_name = data.get("version_name") or f"1.0.{revision.seq}"
    version_code = data.get("version_code") or max(1, revision.seq)
    package_name = sanitize_package_name(member.project)

    def create():
        if member.project.frozen:
            raise Conflict("Project is frozen due to an open dispute")
        _, license_errors = check_build_licenses(
            variant,
            revision,
            signing_mode,
            target_region=target_region,
            check_region=True,
        )
        if license_errors:
            raise s.ValidationError(
                license_errors[0] if len(license_errors) == 1 else license_errors
            )
        if register_release and (
            Release.objects.filter(
                project=member.project, platform=variant.platform, version=version_name
            ).exists()
            or Build.objects.filter(
                project=member.project,
                variant=variant,
                register_release=True,
                version_name=version_name,
                task__state__in=("queued", "running"),
            ).exists()
        ):
            raise Conflict("A release or active build with this version already exists")

        task = Task.objects.create(
            project=member.project,
            author=request.user,
            kind="compile",
            payload={
                "revision": uid(revision),
                "target_format": target_format,
                "signing_mode": signing_mode,
                "target_region": target_region,
                "version_name": version_name,
                "version_code": version_code,
            },
        )
        return Build.objects.create(
            project=member.project,
            author=request.user,
            variant=variant,
            revision=revision,
            task=task,
            target_format=target_format,
            signing_mode=signing_mode,
            target_devices=target_devices,
            target_region=target_region,
            package_name=package_name,
            version_name=version_name,
            version_code=version_code,
            register_release=register_release,
            compiler_version=settings.COMPILER_VERSION,
        )

    build = write_once(request, Build, create)
    return Response(build_info(build), 202)


@api_view(["GET"])
def detail(request, id):
    build = get_object_or_404(
        Build.objects.select_related(
            "project", "task", "variant", "revision", "artifact", "release"
        ),
        public_id=id,
    )
    membership(request, build.project.public_id)
    return Response(build_info(build))


@api_view(["GET"])
def download(request, id):
    build = get_object_or_404(
        Build.objects.select_related("project", "variant", "artifact"),
        public_id=id,
    )
    member = membership(request, build.project.public_id)
    allowed(build.variant.platform)
    if build.project.frozen:
        raise Http404
    if build.signing_mode != "debug" and member.role != "owner":
        raise PermissionDenied("Only the project owner can download platform-signed builds")
    if not build.artifact_id or build.artifact.state != "ready":
        raise Http404
    _, license_errors = revalidate_build(build, region=build.target_region or "GLOBAL")
    if license_errors:
        raise Conflict(
            license_errors[0] if len(license_errors) == 1 else "Build license is no longer valid"
        )
    data = storage.read(build.artifact.object_key, MAX_SIZE)
    if sha(data) != build.artifact.digest:
        raise Conflict("File verification failed")
    format_mime = {
        "wearos_wff_aab": ("aab", "application/octet-stream"),
        "wearos_wff_apk": ("apk", "application/vnd.android.package-archive"),
        "garmin_iq": ("iq", "application/octet-stream"),
        "garmin_prg": ("prg", "application/octet-stream"),
    }
    ext, mime = format_mime[build.target_format]
    slug = (
        re.sub(r"[^a-zA-Z0-9._-]+", "-", build.project.slug or "watchface").strip("-")
        or "watchface"
    )
    ver = (
        re.sub(r"[^a-zA-Z0-9._-]+", "-", build.version_name or "1.0.0").strip("-")
        or "1.0.0"
    )
    response = HttpResponse(data, content_type=mime)
    response["Content-Disposition"] = f'attachment; filename="{slug}-v{ver}.{ext}"'
    return response


@api_view(["GET"])
def devices(request):
    return Response(
        {
            "garmin_devices": GARMIN_DEVICES,
            "garmin_buckets": GARMIN_RESOLUTION_BUCKETS,
            "toolchains": detect_toolchains(),
        }
    )


@api_view(["GET", "POST"])
def recompile_catalog(request):
    if not (
        request.user.is_staff
        and request.user.has_perm("catalog.verify_submission")
    ):
        raise PermissionDenied()

    if request.method == "GET":
        compiler_version = request.query_params.get("compiler_version") or None
        if compiler_version is not None:
            compiler_version = compiler_version.strip() or None
            if compiler_version and (
                len(compiler_version) > 64
                or not re.fullmatch(r"[A-Za-z0-9._+-]{1,64}", compiler_version)
            ):
                raise s.ValidationError("Invalid compiler_version")
        raw_project = request.query_params.get("project")
        project_id = None
        if raw_project:
            try:
                project_id = uuid.UUID(raw_project)
            except (ValueError, AttributeError, TypeError):
                raise s.ValidationError("Invalid project UUID")
        summary = enqueue_catalog_recompilation(
            target_version=compiler_version,
            project_id=project_id,
            dry_run=True,
            actor=request.user,
        )
        return Response(summary, 200)

    data = validate(RecompileCatalogRequest, request)
    target_version = (data.get("compiler_version") or "").strip() or None
    if target_version and not re.fullmatch(r"[A-Za-z0-9._+-]{1,64}", target_version):
        raise s.ValidationError("Invalid compiler_version")
    summary = enqueue_catalog_recompilation(
        target_version=target_version,
        project_id=data.get("project"),
        dry_run=bool(data.get("dry_run", False)),
        actor=request.user,
    )
    if not summary["dry_run"]:
        audit(request, "compiler.recompile_catalog", summary["target_version"])
    return Response(summary, 200 if summary["dry_run"] else 202)
