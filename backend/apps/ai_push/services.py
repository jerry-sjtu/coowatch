import logging
import re
import time
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils.timezone import now
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.assets import storage
from apps.assets.models import Asset
from apps.assets.services import verify
from apps.billing.entitlements import has_active_subscription
from apps.compiler import services as compiler_services
from apps.compiler.models import Build
from apps.compiler.wearos import BuildError
from apps.projects.models import Project
from apps.studio.design import canonical, sha, uid, validate_design
from apps.studio.models import License, Reference, Revision, Task, Variant
from apps.studio.render import PALETTES
from config.api import Conflict, write_once

from .adapters import (
    AiImageError,
    PushDeliveryError,
    get_image_adapter,
    get_push_adapter,
    scrub_secret,
)
from .models import AiPushJob, MemberWorkspace

log = logging.getLogger(__name__)


def get_or_create_workspace(user) -> MemberWorkspace:
    with transaction.atomic():
        from apps.accounts.models import User

        User.objects.select_for_update().get(pk=user.pk)
        workspace = (
            MemberWorkspace.objects.select_related("project", "variant")
            .filter(user=user)
            .first()
        )
        if workspace is not None:
            return workspace
        slug = f"ai-{user.public_id.hex[:20]}"
        project = Project.objects.create(
            name=(user.first_name or "Member AI")[:100],
            slug=slug,
        )
        variant = Variant.objects.create(project=project, platform="wearos")
        # Intentionally create NO projects.Member row so C-end users stay isolated from Studio APIs.
        return MemberWorkspace.objects.create(
            user=user, project=project, variant=variant
        )


def ai_push_quota(user) -> dict:
    limit = int(getattr(settings, "AI_PUSH_DAILY_LIMIT", 20))
    day = now().replace(hour=0, minute=0, second=0, microsecond=0)
    used = AiPushJob.objects.filter(
        author=user,
        created__gte=day,
        created__lt=day + timedelta(days=1),
    ).count()
    return {
        "limit": limit,
        "used": used,
        "remaining": max(limit - used, 0),
    }


@transaction.atomic
def enqueue_ai_push_job(request, data: dict) -> AiPushJob:
    if getattr(settings, "AI_PUSH_REQUIRE_SUBSCRIPTION", False) and not has_active_subscription(
        request.user
    ):
        raise PermissionDenied(
            detail="Active subscription required for AI Watch Face Push",
            code="subscription_required",
        )

    def create():
        from apps.accounts.models import User

        User.objects.select_for_update().get(pk=request.user.pk)
        if ai_push_quota(request.user)["remaining"] <= 0:
            raise Conflict("Daily AI push quota exhausted", code="quota_exhausted")
        workspace = get_or_create_workspace(request.user)
        task = Task.objects.create(
            project=workspace.project,
            author=request.user,
            kind="ai_push",
            model=getattr(settings, "IMAGE_MODEL", "local-tides-v1"),
            payload={
                "prompt": data["prompt"],
                "style": data["style"],
                "clock_style": data["clock_style"],
                "accent_color": data["accent_color"],
                "device_id": data["device_id"],
            },
        )
        return AiPushJob.objects.create(
            author=request.user,
            task=task,
            prompt=data["prompt"],
            style=data["style"],
            clock_style=data["clock_style"],
            accent_color=data["accent_color"],
            device_id=data["device_id"],
            status="queued",
            target_latency_ms=int(getattr(settings, "AI_PUSH_TARGET_LATENCY_MS", 10000)),
        )

    return write_once(request, AiPushJob, create)


def _compose_ai_cff(
    asset: Asset, *, style: str, clock_style: str, accent_color: str
) -> dict:
    theme = style if style in PALETTES else "tide"
    accent = (
        accent_color
        if re.fullmatch(r"#[0-9a-fA-F]{6}", accent_color or "")
        else "#FFFFFF"
    )
    layers = [
        {
            "id": "bg",
            "type": "image",
            "anchor": [0.5, 0.5],
            "size": 1.0,
            "asset": uid(asset),
            "fit": "cover",
            "crop": [0, 0, 1, 1],
            "aodVisible": False,
            "aodStyle": "hide",
        }
    ]
    if clock_style == "analog":
        layers.extend(
            [
                {
                    "id": "hour_hand",
                    "type": "hand",
                    "anchor": [0.5, 0.5],
                    "unit": "hour",
                    "length": 0.24,
                    "width": 0.025,
                    "color": accent,
                    "pivotRadius": 0.025,
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
                {
                    "id": "minute_hand",
                    "type": "hand",
                    "anchor": [0.5, 0.5],
                    "unit": "minute",
                    "length": 0.34,
                    "width": 0.018,
                    "color": "#FFFFFF",
                    "pivotRadius": 0.02,
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
                {
                    "id": "day",
                    "type": "date",
                    "anchor": [0.5, 0.68],
                    "size": 0.065,
                    "color": "#FFFFFF",
                    "format": "dd",
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
            ]
        )
    elif clock_style == "hybrid":
        layers.extend(
            [
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.32],
                    "size": 0.13,
                    "color": accent,
                    "format": "HH:mm",
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
                {
                    "id": "hour_hand",
                    "type": "hand",
                    "anchor": [0.5, 0.5],
                    "unit": "hour",
                    "length": 0.24,
                    "width": 0.025,
                    "color": accent,
                    "pivotRadius": 0.025,
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
                {
                    "id": "minute_hand",
                    "type": "hand",
                    "anchor": [0.5, 0.5],
                    "unit": "minute",
                    "length": 0.34,
                    "width": 0.018,
                    "color": "#FFFFFF",
                    "pivotRadius": 0.02,
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
                {
                    "id": "day",
                    "type": "date",
                    "anchor": [0.5, 0.68],
                    "size": 0.065,
                    "color": "#FFFFFF",
                    "format": "dd",
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
            ]
        )
    else:
        layers.extend(
            [
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.36],
                    "size": 0.17,
                    "color": accent,
                    "format": "HH:mm",
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
                {
                    "id": "day",
                    "type": "date",
                    "anchor": [0.5, 0.56],
                    "size": 0.07,
                    "color": "#FFFFFF",
                    "format": "dd",
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
            ]
        )

    return {
        "schemaVersion": 2,
        "profileVersion": 1,
        "target": "wearos-round-450",
        "theme": theme,
        "aod": {
            "enabled": True,
            "maxOnPixelRatio": 0.10,
            "dimColor": "#8A8A8A",
            "pixelShift": True,
        },
        "layers": layers,
    }


def _ai_package_name(user, job) -> str:
    prefix = getattr(settings, "WEAROS_PACKAGE_PREFIX", "com.coowatch.watchface").strip(
        "."
    )
    suffix = f"ai_{user.public_id.hex[:8]}_{job.public_id.hex[:8]}"
    max_prefix = max(3, 128 - 1 - len(suffix))
    return f"{prefix[:max_prefix].rstrip('.')}.{suffix}"


def _lock_valid_lease(task: Task):
    if not task.lease:
        return None
    return (
        Task.objects.select_for_update()
        .filter(pk=task.pk, state="running", lease=task.lease, due__gt=now())
        .first()
    )


def _fail_ai_job(
    ai_job: AiPushJob,
    *,
    task: Task,
    error_code: str,
    error_detail: str,
    stage_timings: dict,
    total_t0: float,
):
    total_ms = max(0, round((time.perf_counter() - total_t0) * 1000))
    within_budget = total_ms <= ai_job.target_latency_ms
    resolved_code = (error_code or "ai_push_failed")[:64]
    with transaction.atomic():
        if not _lock_valid_lease(task):
            return "failed", {"error": "ai_push_lease_expired"}
        locked_job = AiPushJob.objects.select_for_update().get(pk=ai_job.pk)
        locked_job.status = "failed"
        locked_job.background_asset = ai_job.background_asset
        locked_job.revision = ai_job.revision
        locked_job.build = ai_job.build
        locked_job.validation_token = ai_job.validation_token
        locked_job.error_code = resolved_code
        locked_job.error_detail = scrub_secret(error_detail or "")[:2000]
        locked_job.stage_timings_ms = stage_timings
        locked_job.total_latency_ms = total_ms
        locked_job.within_budget = within_budget
        locked_job.finished_at = now()
        locked_job.save(
            update_fields=[
                "status",
                "background_asset",
                "revision",
                "build",
                "validation_token",
                "error_code",
                "error_detail",
                "stage_timings_ms",
                "total_latency_ms",
                "within_budget",
                "finished_at",
            ]
        )
    return "failed", {"error": resolved_code}


def execute_ai_push_task(task: Task):
    with transaction.atomic():
        if not _lock_valid_lease(task):
            return "failed", {"error": "ai_push_lease_expired"}
        ai_job = (
            AiPushJob.objects.select_for_update()
            .select_related("author", "task", "task__project")
            .get(task=task)
        )
        ai_job.status = "running"
        ai_job.save(update_fields=["status"])

    total_t0 = time.perf_counter()
    stage_timings = {}

    if "wearos" not in settings.PILOT_ENABLED:
        return _fail_ai_job(
            ai_job,
            task=task,
            error_code="wearos_disabled",
            error_detail="Wear OS platform is not enabled",
            stage_timings=stage_timings,
            total_t0=total_t0,
        )

    try:
        workspace = get_or_create_workspace(ai_job.author)

        # Stage 1: Generate background PNG + create Asset & License
        t0 = time.perf_counter()
        raw_png = get_image_adapter().generate(
            prompt=ai_job.prompt,
            style=ai_job.style,
            idempotency_key=uid(ai_job),
        )
        png_bytes = verify("artwork", raw_png)
        storage_key = f"private/ai_push/{ai_job.public_id.hex}/{uuid.uuid4().hex}"
        storage.put(storage_key, png_bytes)
        try:
            with transaction.atomic():
                asset = Asset.objects.create(
                    project=workspace.project,
                    author=ai_job.author,
                    kind="artwork",
                    state="ready",
                    size=len(png_bytes),
                    object_key=storage_key,
                    digest=sha(png_bytes),
                )
                License.objects.create(
                    asset=asset,
                    author=ai_job.author,
                    region="*",
                    proof=f"ai-generated:{uid(ai_job)}",
                    commercial=True,
                    remix=True,
                    expires=None,
                )
        except Exception:
            storage.remove(storage_key)
            raise
        ai_job.background_asset = asset
        stage_timings["ai_generate_ms"] = max(
            0, round((time.perf_counter() - t0) * 1000)
        )

        # Stage 2: Compose CFF v2 + validate + create Revision & Reference
        t0 = time.perf_counter()
        cff = _compose_ai_cff(
            asset,
            style=ai_job.style,
            clock_style=ai_job.clock_style,
            accent_color=ai_job.accent_color,
        )
        assets_map = validate_design(workspace.variant, cff)
        with transaction.atomic():
            variant = Variant.objects.select_for_update().get(pk=workspace.variant_id)
            variant.seq += 1
            rev = Revision.objects.create(
                variant=variant,
                author=ai_job.author,
                seq=variant.seq,
                parent=variant.head,
                source=None,
                main=True,
                cff=cff,
                digest=sha(canonical(cff)),
                note=f"AI Push: {ai_job.prompt[:200]}",
                minutes=0,
            )
            rev.contributors.add(ai_job.author)
            for layer_id, ref_asset in assets_map.items():
                Reference.objects.create(revision=rev, asset=ref_asset, layer=layer_id)
            variant.head = rev
            variant.save(update_fields=["seq", "head"])
        ai_job.revision = rev
        stage_timings["cff_compose_ms"] = max(
            0, round((time.perf_counter() - t0) * 1000)
        )

        # Stage 3: Compile Wear OS Watch Face Push APK (minSdkVersion=36, platform_push)
        t0 = time.perf_counter()
        with transaction.atomic():
            if not _lock_valid_lease(task):
                return "failed", {"error": "ai_push_lease_expired"}
        build = Build.objects.create(
            project=workspace.project,
            author=ai_job.author,
            variant=workspace.variant,
            revision=rev,
            task=None,
            target_format="wearos_wff_apk",
            signing_mode="platform_push",
            target_devices=["wearos-round-450"],
            package_name=_ai_package_name(ai_job.author, ai_job),
            version_name=f"1.0.{rev.seq}",
            version_code=rev.seq,
            register_release=False,
            target_region="GLOBAL",
            compiler_version=settings.COMPILER_VERSION,
        )
        ai_job.build = build
        AiPushJob.objects.filter(pk=ai_job.pk).update(build=build)
        outcome = compiler_services.compile_wearos_push_build(build)
        if isinstance(outcome, tuple) and len(outcome) == 2 and outcome[0] != "done":
            err_info = outcome[1] if isinstance(outcome[1], dict) else {}
            raise BuildError(err_info.get("error") or "compile_failed", err_info)
        build.refresh_from_db()
        if (
            not build.artifact_id
            or build.artifact.state != "ready"
            or not build.validation_token
        ):
            diag = build.diagnostics if isinstance(build.diagnostics, dict) else {}
            raise BuildError(diag.get("error") or "compile_failed", diag)
        ai_job.validation_token = build.validation_token
        stage_timings["compile_ms"] = max(0, round((time.perf_counter() - t0) * 1000))

        # Stage 4: Push dispatch (or push_ready if no device_id)
        with transaction.atomic():
            if not _lock_valid_lease(task):
                return "failed", {"error": "ai_push_lease_expired"}

        t0 = time.perf_counter()
        download_url = f"/api/v1/mobile/builds/{uid(build)}/apk"
        if ai_job.device_id:
            receipt = get_push_adapter().dispatch(
                job_id=uid(ai_job),
                user_id=uid(ai_job.author),
                device_id=ai_job.device_id,
                build_id=uid(build),
                package_name=build.package_name,
                validation_token=build.validation_token,
                download_url=download_url,
            )
            final_status = "dispatched"
        else:
            receipt = {
                "adapter": "none",
                "status": "push_ready",
                "device_id": "",
                "package_name": build.package_name,
                "build_id": uid(build),
                "download_url": download_url,
                "validation_token_present": bool(build.validation_token),
            }
            final_status = "push_ready"
        stage_timings["push_dispatch_ms"] = max(
            0, round((time.perf_counter() - t0) * 1000)
        )

        total_ms = max(0, round((time.perf_counter() - total_t0) * 1000))
        within_budget = total_ms <= ai_job.target_latency_ms
        with transaction.atomic():
            if not _lock_valid_lease(task):
                return "failed", {"error": "ai_push_lease_expired"}
            locked_job = AiPushJob.objects.select_for_update().get(pk=ai_job.pk)
            locked_job.status = final_status
            locked_job.background_asset = ai_job.background_asset
            locked_job.revision = ai_job.revision
            locked_job.build = ai_job.build
            locked_job.validation_token = ai_job.validation_token
            locked_job.stage_timings_ms = stage_timings
            locked_job.total_latency_ms = total_ms
            locked_job.within_budget = within_budget
            locked_job.push_receipt = receipt
            locked_job.error_code = ""
            locked_job.error_detail = ""
            locked_job.finished_at = now()
            locked_job.save(
                update_fields=[
                    "status",
                    "background_asset",
                    "revision",
                    "build",
                    "validation_token",
                    "stage_timings_ms",
                    "total_latency_ms",
                    "within_budget",
                    "push_receipt",
                    "error_code",
                    "error_detail",
                    "finished_at",
                ]
            )
        return "done", {
            "job": uid(ai_job),
            "build": uid(build),
            "status": final_status,
            "total_latency_ms": total_ms,
            "within_budget": within_budget,
        }

    except AiImageError as exc:
        return _fail_ai_job(
            ai_job,
            task=task,
            error_code=exc.code,
            error_detail=exc.detail,
            stage_timings=stage_timings,
            total_t0=total_t0,
        )
    except PushDeliveryError as exc:
        return _fail_ai_job(
            ai_job,
            task=task,
            error_code=exc.code,
            error_detail=exc.detail,
            stage_timings=stage_timings,
            total_t0=total_t0,
        )
    except BuildError as exc:
        diag = exc.diagnostics if isinstance(exc.diagnostics, dict) else {}
        safe_detail = str(
            diag.get("validator_errors")
            or diag.get("license_errors")
            or diag.get("errors")
            or exc.code
        )
        return _fail_ai_job(
            ai_job,
            task=task,
            error_code=exc.code,
            error_detail=safe_detail,
            stage_timings=stage_timings,
            total_t0=total_t0,
        )
    except ValidationError:
        return _fail_ai_job(
            ai_job,
            task=task,
            error_code="cff_validation_failed",
            error_detail="Generated watch face design failed validation",
            stage_timings=stage_timings,
            total_t0=total_t0,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("AI push job %s failed (%s)", ai_job.public_id, type(exc).__name__)
        return _fail_ai_job(
            ai_job,
            task=task,
            error_code=type(exc).__name__,
            error_detail="Internal error during AI push pipeline",
            stage_timings=stage_timings,
            total_t0=total_t0,
        )


def work_ai_push():
    from apps.studio.jobs import work

    return work(("ai_push",))
