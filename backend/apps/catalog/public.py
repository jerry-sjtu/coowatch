from urllib.parse import urlencode

from django.db.models import F
from django.http import HttpResponse, HttpResponseGone
from django.shortcuts import get_object_or_404, render
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET
from PIL import Image, ImageDraw
from reportlab.graphics.barcode.qrencoder import QRCode
from rest_framework import serializers as s
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from apps.projects.models import Project
from apps.studio.design import uid
from apps.studio.render import png, read_asset
from apps.studio.render import render as draw
from config.api import validate

from .models import Feedback, Submission
from .publishing import document, eligible


def published(slug):
    return get_object_or_404(
        Project.objects.filter(
            variant__listing__submission__start__isnull=False
        ).distinct(),
        slug=slug,
    )


def active():
    return Submission.objects.filter(
        state="live", end=None, listing__live_id=F("pk")
    ).select_related("snapshot__inspection__release__artifact", "publisher__user")


def options(project):
    return [
        x
        for x in active().filter(publisher__project=project)
        if eligible(x.snapshot, x.publisher)
    ]


@require_GET
def share(request, slug):
    project = published(slug)
    rows = options(project)
    cover = (
        request.build_absolute_uri(f"/api/v1/works/{slug}/cover.png") if rows else ""
    )
    return render(request, "index.html", {"title": project.name, "cover": cover})


@require_GET
def qr(request, slug):
    published(slug)
    code = QRCode(None, 1)
    code.addData(request.build_absolute_uri("/w/" + slug))
    code.make()
    size = code.getModuleCount()
    img = Image.new("1", (size + 8, size + 8), 1)
    pen = ImageDraw.Draw(img)
    for y in range(size):
        for x in range(size):
            if code.isDark(y, x):
                pen.point((x + 4, y + 4), fill=0)
    return HttpResponse(
        png(img.resize(((size + 8) * 6,) * 2, Image.Resampling.NEAREST)),
        content_type="image/png",
    )


@require_GET
def cover(request, slug):
    for row in options(published(slug)):
        if request.GET.get("id", uid(row)) == uid(row):
            try:
                image, _, _ = draw(row.snapshot.inspection.revision)
                image.thumbnail((440, 440))
                return HttpResponse(png(image), content_type="image/png")
            except (ValueError, FileNotFoundError, s.ValidationError):
                break
    return HttpResponseGone()


def profile(d):
    return {
        "device": d["device"],
        "os": d["watch_os"],
        "phone": d["phone_os"],
        "region": d["region"],
        "platform": d["platform"],
    }


def matches(query, d):
    return all(query.get(k, "") == v for k, v in profile(d).items())


@api_view(["GET"])
@permission_classes([AllowAny])
def work(request, slug):
    project = published(slug)
    rows = options(project)
    result = {
        "name": project.name,
        "profiles": [],
        "action": None,
        "reason_code": "UNAVAILABLE"
        if not rows
        else "SELECT_DEVICE"
        if not request.GET.get("device")
        else "UNTESTED",
    }
    for row in rows:
        d = document(row.snapshot)
        result["profiles"].append(
            dict(
                id=uid(row),
                **profile(d),
                name=d["name"],
                version=d["version"],
                authors=[a["name"] for a in d["authors"]],
                base=d["base"],
                dependencies=d["dependencies"],
                price_minor=d["price_minor"],
                currency=d["currency"],
            )
        )
        if matches(request.GET, d):
            result.update(reason_code="OK", selected=uid(row))
            if d["platform"] == "apple":
                result.update(
                    action="ADD_APPLE",
                    url=f"/api/v1/deliveries/{uid(row)}/face.watchface?"
                    + urlencode(profile(d)),
                )
            elif d["platform"] == "garmin":
                result.update(
                    action="OPEN_GARMIN",
                    search=d["name"],
                    app_uuid=row.external_id,
                    url=f"https://apps.garmin.com/apps/{row.external_id}",
                )
            else:
                result.update(action="SEARCH_HUAWEI", search=d["name"])
    return Response(result)


@require_GET
def deliver(request, id):
    sub = active().filter(public_id=id, publisher__platform="apple").first()
    if (
        not sub
        or not matches(request.GET, document(sub.snapshot))
        or not eligible(sub.snapshot, sub.publisher)
    ):
        return HttpResponseGone()
    try:
        content = read_asset(sub.snapshot.inspection.release.artifact)
    except (FileNotFoundError, ValueError):
        return HttpResponseGone()
    response = HttpResponse(content, content_type="application/vnd.apple.watchface")
    response["Content-Disposition"] = 'inline; filename="face.watchface"'
    return response


class Note(s.Serializer):
    device = s.CharField(max_length=100)
    message = s.CharField(max_length=500)


@api_view(["POST"])
@permission_classes([AllowAny])
@csrf_protect
def feedback(request, slug):
    Feedback.objects.create(project=published(slug), **validate(Note, request))
    return Response({"ok": True}, 201)


class Observe(s.Serializer):
    submission = s.UUIDField()
    event = s.ChoiceField(choices=["detail", "start", "success", "failure"])
    visit = s.UUIDField(required=False)


@api_view(["POST"])
@permission_classes([AllowAny])
@csrf_protect
def observe(request, slug):
    from apps.finance.models import Observation

    data = validate(Observe, request)
    sub = get_object_or_404(
        active(), public_id=data["submission"], publisher__project__slug=slug
    )
    if not eligible(sub.snapshot, sub.publisher):
        return HttpResponseGone()
    if data["event"] == "detail":
        return Response({"visit": uid(Observation.objects.create(submission=sub))})
    visit = Observation.objects.filter(public_id=data.get("visit"), submission=sub)
    if data["event"] == "start":
        changed = visit.update(started=True)
    else:
        changed = visit.filter(started=True, success=None).update(
            success=data["event"] == "success"
        )
    if not changed:
        raise s.ValidationError("Please select your device again")
    return Response({"ok": True})
