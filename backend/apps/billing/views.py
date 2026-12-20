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

from apps.accounts.auth import MemberTokenAuthentication
from apps.accounts.views import audit
from config.api import validate

from .adapters import (
    PlayBillingAuthError,
    PlayBillingError,
    PlayBillingVerificationError,
)
from .models import PlayOrder, Subscription
from .services import (
    list_billing_products,
    process_rtdn,
    serialize_order,
    serialize_subscription,
    verify_and_sync_purchase,
)


class BillingVerificationFailed(APIException):
    status_code = 400
    default_detail = "Google Play purchase verification failed"
    default_code = "billing_verification_failed"


class RtdnUnauthorized(APIException):
    status_code = 401
    default_detail = "Unauthorized RTDN webhook request"
    default_code = "rtdn_unauthorized"


class VerifyPurchaseSerializer(s.Serializer):
    product_id = s.CharField(max_length=128)
    purchase_token = s.CharField(max_length=512)
    purchase_type = s.ChoiceField(choices=("subscription", "one_time"))
    package_name = s.CharField(
        max_length=128, required=False, allow_blank=True, default=""
    )
    listing_id = s.UUIDField(required=False, allow_null=True)
    attributed_submission_id = s.UUIDField(required=False, allow_null=True)


@api_view(["GET"])
@authentication_classes([MemberTokenAuthentication, SessionAuthentication])
@permission_classes([AllowAny])
def products(request):
    return Response(list_billing_products())


@api_view(["POST"])
@authentication_classes([MemberTokenAuthentication, SessionAuthentication])
@permission_classes([IsAuthenticated])
def verify(request):
    if not request.user.is_active:
        raise PermissionDenied("Account is disabled")
    data = validate(VerifyPurchaseSerializer, request)
    try:
        created, result = verify_and_sync_purchase(
            request.user,
            product_id=data["product_id"],
            purchase_token=data["purchase_token"],
            purchase_type=data["purchase_type"],
            package_name=data.get("package_name", ""),
            listing_id=data.get("listing_id"),
            attributed_submission_id=data.get("attributed_submission_id"),
        )
    except PlayBillingVerificationError as exc:
        raise BillingVerificationFailed(exc.message, code=exc.code) from exc
    except PlayBillingError as exc:
        raise BillingVerificationFailed(exc.message, code=exc.code) from exc

    audit(request, "billing.verify", result["order"]["order_id"])
    return Response(result, status=201 if created else 200)


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def rtdn(request):
    try:
        result = process_rtdn(request)
    except PlayBillingAuthError as exc:
        raise RtdnUnauthorized(exc.message, code=exc.code) from exc
    except PlayBillingVerificationError as exc:
        raise BillingVerificationFailed(exc.message, code=exc.code) from exc
    except PlayBillingError as exc:
        raise BillingVerificationFailed(exc.message, code=exc.code) from exc
    return Response(result, status=200)


@api_view(["GET"])
@authentication_classes([MemberTokenAuthentication, SessionAuthentication])
@permission_classes([IsAuthenticated])
def orders(request):
    if not request.user.is_active:
        raise PermissionDenied("Account is disabled")
    user_orders = (
        PlayOrder.objects.filter(user=request.user)
        .select_related("listing", "submission")
        .order_by("-purchased_at", "-id")
    )
    subs = list(
        Subscription.objects.filter(user=request.user).order_by("-expires_at", "-id")
    )
    current_time = now()
    active_sub = next(
        (
            sub
            for sub in subs
            if sub.state in ("active", "grace", "canceled")
            and sub.expires_at > current_time
        ),
        None,
    )
    return Response(
        {
            "orders": [serialize_order(o) for o in user_orders],
            "subscription": serialize_subscription(active_sub),
            "subscriptions": [serialize_subscription(sub) for sub in subs],
        }
    )
