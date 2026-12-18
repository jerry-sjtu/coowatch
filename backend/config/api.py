import hashlib
import json
import uuid

from allauth.socialaccount.models import SocialAccount
from django.contrib.auth import logout
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.views import exception_handler

from apps.accounts.models import Admission
from apps.accounts.views import audit
from apps.projects.models import Member, WriteReceipt


def request_context(view):
    def middleware(request):
        request.request_id = uuid.uuid4()
        if request.user.is_authenticated:
            identity = SocialAccount.objects.filter(
                pk=request.session.get("identity"), user=request.user
            ).first()
            if (
                not identity
                or not Admission.objects.filter(
                    provider=identity.provider,
                    uid=identity.uid,
                    enabled=True,
                    bound_user=request.user,
                ).exists()
            ):
                logout(request)
        response = view(request)
        response["X-Request-ID"] = str(request.request_id)
        response["Cache-Control"] = "private, no-store"
        return response

    return middleware


class Conflict(APIException):
    status_code = 409
    default_code = "conflict"


def error_response(exc, context):
    response = exception_handler(exc, context)
    if response is None:
        return None
    data = response.data
    raw = data.get("detail") if isinstance(data, dict) else None
    response.data = {
        "code": getattr(raw, "code", "invalid").upper(),
        "message": str(raw or "Please check the submitted content"),
        "details": data if not raw else {},
        "request_id": context["request"].request_id,
    }
    return response


def csrf_failure(request, reason=""):
    return JsonResponse(
        {
            "code": "CSRF",
            "message": "Please refresh the page and try again",
            "details": {},
            "request_id": str(getattr(request, "request_id", uuid.uuid4())),
        },
        status=403,
    )


def validate(serializer, request):
    form = serializer(data=request.data)
    form.is_valid(raise_exception=True)
    return form.validated_data


def membership(request, project_id, lock=False):
    qs = Member.objects.select_related("project")
    if lock:
        qs = qs.select_for_update()
    return get_object_or_404(qs, user=request.user, project__public_id=project_id)


def write_once(request, model, create):
    # Caller holds membership lock and wraps the receipt and mutation in atomic().
    key = request.headers.get("Idempotency-Key", "")
    if not 1 <= len(key) <= 64:
        raise ValidationError("Idempotency-Key required")
    payload = json.dumps(request.data, sort_keys=True, separators=(",", ":")).encode()
    fingerprint = hashlib.sha256(payload).hexdigest()
    receipt, new = WriteReceipt.objects.get_or_create(
        actor=request.user,
        operation=request.path,
        key=key,
        defaults={"digest": fingerprint},
    )
    if receipt.digest != fingerprint:
        raise Conflict("Idempotency-Key already used for different content", code="key_reused")
    if not new:
        return model.objects.get(public_id=receipt.result)
    result = create()
    receipt.result = result.public_id
    receipt.save(update_fields=["result"])
    audit(request, model._meta.label_lower + ".create", str(result.public_id))
    return result
