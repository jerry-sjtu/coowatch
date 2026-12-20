import hashlib
import secrets
from datetime import timedelta

import jwt
from django.conf import settings
from django.contrib.auth import logout
from django.db import transaction
from django.http import Http404
from django.utils.timezone import now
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

from apps.billing.entitlements import get_user_entitlements
from config.api import validate

from . import providers
from .auth import MemberTokenAuthentication
from .models import MemberToken, User
from .views import audit


class InvalidGoogleToken(APIException):
    status_code = 401
    default_detail = "Invalid Google ID token"
    default_code = "authentication_failed"


class GoogleAuthSerializer(s.Serializer):
    id_token = s.CharField(max_length=4096, trim_whitespace=True)
    device_id = s.CharField(
        max_length=128, required=False, allow_blank=True, default=""
    )


class DemoAuthSerializer(s.Serializer):
    device_id = s.CharField(
        max_length=128, required=False, allow_blank=True, default=""
    )


def _issue_member_token(user: User, *, device_id: str = ""):
    raw = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw.encode()).hexdigest()
    expires_at = now() + timedelta(days=30)
    MemberToken.objects.create(
        user=user,
        token_hash=token_hash,
        device_id=(device_id or "")[:128],
        expires_at=expires_at,
    )
    return raw, expires_at


def _verify_google_id_token(id_token: str) -> tuple[str, str]:
    backend = settings.MOBILE_AUTH_BACKEND
    if backend == "local" or (
        settings.MOBILE_AUTH_TEST_DOUBLES and backend != "google"
    ):
        token = id_token.strip()
        if not token or token.startswith("invalid") or token == "bad-token":
            raise InvalidGoogleToken("Invalid Google ID token")
        if token.startswith("local:"):
            parts = token.split(":", 2)
            sub = parts[1].strip()
            if not sub or sub.startswith("invalid"):
                raise InvalidGoogleToken("Invalid Google ID token")
            name = parts[2].strip() if len(parts) > 2 else ""
            return sub, name
        return f"local:{token}", ""

    if backend != "google":
        raise InvalidGoogleToken("Unsupported mobile auth backend")

    client_ids = list(getattr(settings, "MOBILE_GOOGLE_CLIENT_IDS", ()) or ())
    if not client_ids:
        oauth_google_id = settings.OAUTH.get("google", {}).get("id")
        if oauth_google_id:
            client_ids = [oauth_google_id]
    if not client_ids:
        raise InvalidGoogleToken("Google mobile authentication is not configured")

    try:
        key = providers.KEYS["google"].get_signing_key_from_jwt(id_token).key
        claims = jwt.decode(
            id_token,
            key,
            algorithms=["RS256"],
            audience=client_ids,
            issuer=["https://accounts.google.com", "accounts.google.com"],
            options={"require": ["exp", "iat", "sub"]},
        )
    except (ValueError, KeyError, TypeError, jwt.PyJWTError) as exc:
        raise InvalidGoogleToken("Invalid Google ID token") from exc

    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        raise InvalidGoogleToken("Invalid Google ID token")
    name = claims.get("name") or claims.get("given_name") or ""
    return sub.strip(), str(name)


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def google_auth(request):
    data = validate(GoogleAuthSerializer, request)
    sub, name = _verify_google_id_token(data["id_token"])
    username = f"mobile_{hashlib.sha256(sub.encode()).hexdigest()[:24]}"
    display_name = (name or "Member")[:150]
    with transaction.atomic():
        user, created = User.objects.get_or_create(
            username=username,
            defaults={"first_name": display_name},
        )
        if not user.is_active:
            raise PermissionDenied("Account is disabled")
        if not created and name and user.first_name != display_name:
            user.first_name = display_name
            user.save(update_fields=["first_name"])
        raw_token, expires_at = _issue_member_token(user, device_id=data["device_id"])
    audit(request, "mobile.auth.google", str(user.public_id))
    return Response(
        {
            "token": raw_token,
            "expires_at": expires_at.isoformat(),
            "user": {"id": str(user.public_id), "name": user.first_name},
        },
        status=200,
    )


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def demo_auth(request):
    if not (settings.DEBUG and settings.DEMO_LOGIN):
        raise Http404
    data = validate(DemoAuthSerializer, request)
    with transaction.atomic():
        user, _ = User.objects.get_or_create(
            username="mobile_demo_member",
            defaults={"first_name": "Demo Member"},
        )
        if not user.is_active:
            raise PermissionDenied("Account is disabled")
        raw_token, expires_at = _issue_member_token(user, device_id=data["device_id"])
    audit(request, "mobile.auth.demo", str(user.public_id))
    return Response(
        {
            "token": raw_token,
            "expires_at": expires_at.isoformat(),
            "user": {"id": str(user.public_id), "name": user.first_name},
        },
        status=200,
    )


@api_view(["POST"])
@authentication_classes([MemberTokenAuthentication, SessionAuthentication])
@permission_classes([IsAuthenticated])
def mobile_logout(request):
    if isinstance(request.auth, MemberToken):
        request.auth.revoked = True
        request.auth.save(update_fields=["revoked"])
    else:
        logout(request)
    audit(request, "mobile.auth.logout", str(request.user.public_id))
    return Response({"ok": True})


@api_view(["GET"])
@authentication_classes([MemberTokenAuthentication, SessionAuthentication])
@permission_classes([IsAuthenticated])
def mobile_me(request):
    if not request.user.is_active:
        raise PermissionDenied("Account is disabled")
    return Response(
        {
            "id": str(request.user.public_id),
            "name": request.user.first_name,
            "entitlements": get_user_entitlements(request.user),
        }
    )
