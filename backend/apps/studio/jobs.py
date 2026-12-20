import base64
import io
import logging
import uuid
from datetime import timedelta

import requests
from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils.timezone import now
from PIL import Image
from rest_framework import serializers as s
from rest_framework.decorators import api_view
from rest_framework.response import Response

from apps.accounts.models import User
from apps.assets import storage
from apps.assets.models import Asset
from apps.assets.services import verify
from config.api import Conflict, membership, validate, write_once

from .design import sha, uid
from .models import Task
from .render import PALETTES, backdrop, png, read_asset

log = logging.getLogger(__name__)


def info(job):
    return {
        "id": uid(job),
        "kind": job.kind,
        "model": job.model,
        "state": job.state,
        "result": job.result,
        "prompt": job.payload.get("prompt", ""),
        "created": job.created,
    }


def quota(user):
    day = now().replace(hour=0, minute=0, second=0, microsecond=0)
    used = (
        Task.objects.filter(
            author=user,
            created__gte=day,
            created__lt=day + timedelta(days=1),
            kind__in=["preview", "upscale"],
        )
        .exclude(state="failed")
        .count()
    )
    return max(settings.IMAGE_DAILY_LIMIT - used, 0)


def reserve(user):
    User.objects.select_for_update().get(pk=user.pk)
    if not quota(user):
        raise Conflict("Daily generation quota exhausted")


class Prompt(s.Serializer):
    project = s.UUIDField()
    prompt = s.CharField(max_length=800)
    consent = s.BooleanField(default=False)


@api_view(["POST"])
@transaction.atomic
def generate(request):
    data = validate(Prompt, request)
    member = membership(request, data.pop("project"), True)
    if settings.IMAGE_GATEWAY and not data["consent"]:
        raise s.ValidationError("Please confirm sending the prompt to the generation service")

    def create():
        reserve(request.user)
        return Task.objects.create(
            project=member.project,
            author=request.user,
            kind="preview",
            payload=data,
            model=settings.IMAGE_MODEL,
        )

    return Response(info(write_once(request, Task, create)), 202)


class Pick(s.Serializer):
    asset = s.UUIDField()


@api_view(["POST"])
@transaction.atomic
def upscale(request, id):
    parent = get_object_or_404(
        Task, public_id=id, kind="preview", author=request.user, state="done"
    )
    membership(request, parent.project.public_id, True)
    selected = str(validate(Pick, request)["asset"])
    if (
        selected not in parent.result["assets"]
        or parent.model != settings.IMAGE_MODEL
        or (settings.IMAGE_GATEWAY and not parent.payload["consent"])
    ):
        raise Conflict("Candidate image or model has changed")

    def create():
        asset = get_object_or_404(
            Asset, public_id=selected, kind="preview", project=parent.project
        )
        existing = Task.objects.filter(selection=asset).first()
        if existing:
            return existing
        reserve(request.user)
        return Task.objects.create(
            project=parent.project,
            author=request.user,
            kind="upscale",
            parent=parent,
            selection=asset,
            payload=parent.payload,
            model=parent.model,
        )

    return Response(info(write_once(request, Task, create)), 202)


@api_view(["GET"])
def status(request, id):
    task = get_object_or_404(Task, public_id=id, author=request.user)
    membership(request, task.project.public_id)
    return Response(info(task))


@api_view(["POST"])
@transaction.atomic
def retry(request, id):
    job = get_object_or_404(
        Task, public_id=id, author=request.user, kind__in=("preview", "upscale")
    )
    membership(request, job.project.public_id, True)
    job = Task.objects.select_for_update().get(pk=job.pk)
    if job.state == "failed":
        if (
            job.model != settings.IMAGE_MODEL
            or job.created.date() != now().date()
            or job.attempts >= 3
        ):
            raise Conflict("Cannot retry further; please generate a new job")
        reserve(request.user)
        job.state = "queued"
        job.due = now()
        job.result = {}
        job.save()
    return Response(info(job), 202)


def images(task):
    count = 2 if task.kind == "preview" else 1
    kind = "preview" if count == 2 else "artwork"
    if task.model != settings.IMAGE_MODEL:
        raise ValueError("model changed")
    if not settings.IMAGE_GATEWAY:
        size = 320 if count == 2 else 1280
        indices = (
            range(2)
            if count == 2
            else [task.parent.result["assets"].index(uid(task.selection))]
        )
        for i in indices:
            seed = sha((task.payload["prompt"] + str(i)).encode())
            theme = list(PALETTES)[
                (int(sha(task.payload["prompt"].encode())[:8], 16) + i) % len(PALETTES)
            ]
            yield kind, png(backdrop(theme, size, size, seed))
        return
    if not task.payload["consent"] or not settings.IMAGE_API_KEY:
        raise Rejected
    body = {
        "model": task.model,
        "stage": task.kind,
        "prompt": task.payload["prompt"],
        "count": count,
    }
    if task.selection_id:
        body["candidate"] = base64.b64encode(read_asset(task.selection)).decode()
    response = requests.post(
        settings.IMAGE_GATEWAY,
        headers={
            "Authorization": "Bearer " + settings.IMAGE_API_KEY,
            "Idempotency-Key": uid(task),
        },
        json=body,
        timeout=(5, 75),
        allow_redirects=False,
    )
    if response.status_code in (400, 401, 403, 422):
        raise Rejected
    response.raise_for_status()
    results = response.json()["images"]
    if len(results) != count:
        raise ValueError("wrong count")
    for encoded in results:
        data = verify(kind, base64.b64decode(encoded, validate=True))
        with Image.open(io.BytesIO(data)) as image:
            if count == 2:
                image.thumbnail((512, 512))
                data = png(image)
            elif min(image.size) < 768:
                raise ValueError("low resolution")
        yield kind, data


class Rejected(Exception):
    """Definite rejection before processing."""


_NO_REVIEW_KINDS = ("check", "compile", "ai_push")


def _mark_ai_push_failed(task, error_code):
    from django.apps import apps

    if not apps.is_installed("apps.ai_push"):
        return
    try:
        ai_push_job = apps.get_model("ai_push", "AiPushJob")
    except LookupError:
        return
    ai_push_job.objects.filter(task=task, finished_at__isnull=True).update(
        status="failed",
        error_code=error_code,
        finished_at=now(),
    )


@transaction.atomic
def claim(kinds=None):
    queue = Task.objects.select_for_update(skip_locked=True)
    if kinds:
        queue = queue.filter(kind__in=kinds)
    job = (
        queue.filter(state__in=["queued", "running"], due__lte=now())
        .order_by("due", "id")
        .first()
    )
    if not job:
        return
    if job.state == "running" and (
        job.kind not in _NO_REVIEW_KINDS or job.attempts >= 3
    ):
        job.state = "review" if job.kind not in _NO_REVIEW_KINDS else "failed"
        job.lease = None
        job.save()
        if job.kind == "compile" and job.state == "failed":
            from apps.compiler.models import Build

            Build.objects.filter(task=job, finished_at__isnull=True).update(
                finished_at=now(), diagnostics={"error": "compile_lease_expired"}
            )
        elif job.kind == "ai_push" and job.state == "failed":
            _mark_ai_push_failed(job, "ai_push_lease_expired")
        return
    job.lease = uuid.uuid4()
    job.attempts += 1
    job.state = "running"
    job.due = now() + timedelta(minutes=4)
    job.save()
    return job


@transaction.atomic
def publish(job, state, result, files):
    current = (
        Task.objects.select_for_update()
        .filter(pk=job.pk, state="running", lease=job.lease, due__gt=now())
        .first()
    )
    if not current:
        return False
    if state == "done" and files:
        result["assets"] = [
            uid(
                Asset.objects.create(
                    project=job.project,
                    author=job.author,
                    kind=kind,
                    state="ready",
                    size=len(data),
                    object_key=key,
                    digest=sha(data),
                )
            )
            for kind, data, key in files
        ]
    current.result = result
    current.state = state
    current.lease = None
    current.save()
    if current.kind == "compile" and state != "done":
        from apps.compiler.models import Build

        Build.objects.filter(task=current, finished_at__isnull=True).update(
            finished_at=now(),
            diagnostics={
                "error": result.get("error", "compile_failed")
                if isinstance(result, dict)
                else "compile_failed"
            },
        )
    elif current.kind == "ai_push" and state != "done":
        _mark_ai_push_failed(
            current,
            result.get("error", "ai_push_failed")
            if isinstance(result, dict)
            else "ai_push_failed",
        )
    return True


def work(kinds=None):
    from .signing import inspect

    job = claim(kinds)
    if not job:
        return False
    files = []
    result = {}
    state = "done"
    try:
        if job.kind == "check":
            result = inspect(job.inspection)
        elif job.kind == "compile":
            from apps.compiler.services import execute_build_task

            outcome = execute_build_task(job)
            if isinstance(outcome, tuple) and len(outcome) == 2:
                state, result = outcome
            elif isinstance(outcome, dict):
                result = outcome
        elif job.kind == "ai_push":
            from apps.ai_push import services as ai_push_services

            outcome = ai_push_services.execute_ai_push_task(job)
            if isinstance(outcome, tuple) and len(outcome) == 2:
                state, result = outcome
            elif isinstance(outcome, dict):
                result = outcome
        else:
            for kind, data in images(job):
                key = f"private/{job.public_id.hex}/{uuid.uuid4().hex}"
                storage.put(key, data)
                files.append((kind, data, key))
    except Rejected:
        state = "failed"
    except Exception as exc:  # noqa: BLE001 - worker boundary, never log payloads
        log.warning("Studio task %s failed (%s)", job.public_id, type(exc).__name__)
        state = (
            "review"
            if settings.IMAGE_GATEWAY and job.kind not in _NO_REVIEW_KINDS
            else "failed"
        )
        if job.kind in ("compile", "ai_push"):
            result = {"error": type(exc).__name__}
    published = publish(job, state, result, files)
    if not published or state != "done":
        for _, _, key in files:
            storage.remove(key)
    return True
