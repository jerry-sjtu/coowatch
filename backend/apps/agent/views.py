"""REST & AG-UI 1.0 SSE endpoints for Coowatch AI-Native Watch Face Studio."""

import json

from django.db import transaction
from django.http import JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404
from rest_framework.decorators import api_view
from rest_framework.response import Response

from apps.releases.views import allowed
from apps.studio.cff_v3 import template_v3, upgrade_v2_to_v3
from apps.studio.fonts import list_font_catalog
from apps.studio.models import Draft, Variant
from config.api import membership

from .agui_bridge import _build_initial_state, stream_agui_run
from .graph import engine_metadata
from .models import AgentThread


def _thread_summary(t: AgentThread) -> dict:
    return {
        "id": str(t.public_id),
        "title": t.title,
        "platform": t.variant.platform,
        "hasPendingInterrupt": bool(t.pending_interrupt),
        "created": t.created.isoformat(),
        "updated": t.updated.isoformat(),
    }


def _get_or_create_v3_draft(project, platform: str, user) -> tuple[Variant, Draft]:
    variant, _ = Variant.objects.get_or_create(project=project, platform=platform)
    draft, created = Draft.objects.get_or_create(
        variant=variant,
        author=user,
        defaults={
            "cff": upgrade_v2_to_v3(variant.head.cff) if variant.head_id else template_v3(platform),
            "base": variant.head,
        },
    )
    return variant, draft


@api_view(["GET", "POST"])
@transaction.atomic
def threads(request, project_id, platform):
    member = membership(request, project_id, lock=(request.method == "POST"))
    allowed(platform)
    project = member.project
    variant, draft = _get_or_create_v3_draft(project, platform, request.user)

    if request.method == "GET":
        items = AgentThread.objects.filter(
            project=project, variant=variant, author=request.user
        ).order_by("-updated")[:20]
        return Response({"threads": [_thread_summary(t) for t in items]})

    title = str((request.data or {}).get("title") or "New Watch Face Design")[:120]
    initial_state = _build_initial_state(project, variant, draft)
    thread = AgentThread.objects.create(
        project=project,
        variant=variant,
        author=request.user,
        title=title,
        state_snapshot=initial_state,
    )
    return Response(
        {
            **_thread_summary(thread),
            "state": thread.state_snapshot,
            "messages": thread.messages,
            "activities": thread.activities,
            "pendingInterrupt": thread.pending_interrupt,
        },
        status=201,
    )


@api_view(["GET", "PATCH", "DELETE"])
def thread_detail(request, thread_id):
    thread = get_object_or_404(
        AgentThread.objects.select_related("project", "variant"),
        public_id=thread_id,
        author=request.user,
    )
    membership(request, thread.project.public_id)
    allowed(thread.variant.platform)

    if request.method == "PATCH":
        raw_title = (
            request.data.get("title") if isinstance(request.data, dict) else None
        )
        if not isinstance(raw_title, str):
            return Response({"error": "Title must be a non-empty string"}, status=400)
        title = raw_title.strip()[:120].strip()
        if not title:
            return Response({"error": "Title cannot be empty"}, status=400)
        thread.title = title
        thread.save(update_fields=["title", "updated"])
        return Response(_thread_summary(thread))

    if request.method == "DELETE":
        thread.delete()
        return Response(status=204)

    _, draft = _get_or_create_v3_draft(thread.project, thread.variant.platform, request.user)
    state = thread.state_snapshot or _build_initial_state(thread.project, thread.variant, draft)
    if draft.cff.get("schemaVersion") == 3:
        state["cff"] = draft.cff
    state["draftEtag"] = draft.etag
    state["headSeq"] = thread.variant.head.seq if thread.variant.head_id else None
    state["engine"] = engine_metadata()
    return Response(
        {
            **_thread_summary(thread),
            "state": state,
            "messages": thread.messages,
            "activities": thread.activities,
            "pendingInterrupt": thread.pending_interrupt,
        }
    )


@api_view(["POST"])
def thread_run(request, thread_id):
    """AG-UI 1.0 SSE endpoint: accepts RunAgentInput JSON and streams typed AG-UI events."""
    thread = get_object_or_404(
        AgentThread.objects.select_related("project", "variant"),
        public_id=thread_id,
        author=request.user,
    )
    membership(request, thread.project.public_id)
    allowed(thread.variant.platform)
    variant, draft = _get_or_create_v3_draft(thread.project, thread.variant.platform, request.user)

    body = request.data if isinstance(request.data, dict) else {}
    if not body and request.body:
        try:
            body = json.loads(request.body.decode("utf-8"))
        except ValueError:
            return JsonResponse({"error": "Invalid JSON body"}, status=400)

    gen = stream_agui_run(thread, thread.project, variant, request.user, draft, body)
    response = StreamingHttpResponse(gen, content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response


@api_view(["GET"])
def font_catalog(request):
    return Response({"fonts": list_font_catalog()})
