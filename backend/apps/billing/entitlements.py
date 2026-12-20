from datetime import timezone

from django.apps import apps
from django.conf import settings
from django.db import IntegrityError, OperationalError, ProgrammingError, transaction
from django.utils.timezone import now

from apps.catalog.publishing import document

from .models import (
    PlayProduct,
    Subscription,
    WatchFaceEntitlement,
    WatchFacePushDownload,
)


def has_active_subscription(user) -> bool:
    if not user or not getattr(user, "is_authenticated", False):
        return False
    return Subscription.objects.filter(
        user=user,
        state__in=("active", "grace", "canceled"),
        expires_at__gt=now(),
    ).exists()


def check_catalog_entitlement(user, submission, listing):
    if submission is not None and getattr(submission, "snapshot_id", None):
        doc = document(submission.snapshot)
        if int(doc.get("price_minor", 0)) == 0:
            return True, "free"
    if (
        listing is not None
        and PlayProduct.objects.filter(
            listing=listing, price_minor=0, active=True
        ).exists()
    ):
        return True, "free"
    if not user or not getattr(user, "is_authenticated", False):
        return False, None
    if has_active_subscription(user):
        return True, "subscription"
    if (
        listing is not None
        and WatchFaceEntitlement.objects.filter(
            user=user, listing=listing, active=True
        ).exists()
    ):
        return True, "purchase"
    return False, None


def _today_ai_push_count(user) -> int:
    if not user or not getattr(user, "is_authenticated", False):
        return 0
    try:
        model = apps.get_model("ai_push", "AiPushJob")
    except LookupError:
        return 0
    day_start = now().astimezone(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    try:
        return (
            model.objects.filter(author=user, created__gte=day_start)
            .exclude(status="failed")
            .count()
        )
    except (OperationalError, ProgrammingError):
        return 0


def get_user_entitlements(user) -> dict:
    limit = int(settings.AI_PUSH_DAILY_LIMIT)
    if not user or not getattr(user, "is_authenticated", False):
        return {
            "subscription": None,
            "purchased_listings": [],
            "purchased_products": [],
            "ai_push_quota": {
                "limit": limit,
                "used": 0,
                "remaining": limit,
            },
        }

    active_sub = (
        Subscription.objects.filter(
            user=user,
            state__in=("active", "grace", "canceled"),
            expires_at__gt=now(),
        )
        .order_by("-expires_at", "-id")
        .first()
    )
    subscription_data = (
        {
            "id": str(active_sub.public_id),
            "product_id": active_sub.product_id,
            "plan_interval": active_sub.plan_interval,
            "state": active_sub.state,
            "auto_renewing": active_sub.auto_renewing,
            "started_at": active_sub.started_at.isoformat(),
            "expires_at": active_sub.expires_at.isoformat(),
            "active": True,
        }
        if active_sub
        else None
    )

    entitlements = list(
        WatchFaceEntitlement.objects.filter(user=user, active=True)
        .select_related("listing")
        .order_by("id")
    )
    purchased_listings = [str(e.listing.public_id) for e in entitlements]
    purchased_products = [e.product_id for e in entitlements if e.product_id]
    used = _today_ai_push_count(user)

    return {
        "subscription": subscription_data,
        "purchased_listings": purchased_listings,
        "purchased_products": purchased_products,
        "ai_push_quota": {
            "limit": limit,
            "used": used,
            "remaining": max(0, limit - used),
        },
    }


def record_push_download(user, build, submission, entitlement_source):
    if not user or not getattr(user, "is_authenticated", False):
        return None
    period = now().astimezone(timezone.utc).strftime("%Y-%m")
    currency = (
        document(submission.snapshot).get("currency", "USD")
        if getattr(submission, "snapshot_id", None)
        else "USD"
    )
    build_uuid = getattr(build, "public_id", build)
    try:
        with transaction.atomic():
            obj, created = WatchFacePushDownload.objects.get_or_create(
                user=user,
                submission=submission,
                period=period,
                defaults={
                    "listing": submission.listing,
                    "build_id": build_uuid,
                    "entitlement_source": entitlement_source,
                    "currency": currency,
                },
            )
            if not created and str(obj.build_id) != str(build_uuid):
                obj.build_id = build_uuid
                obj.save(update_fields=["build_id"])
            return obj
    except IntegrityError:
        return WatchFacePushDownload.objects.get(
            user=user, submission=submission, period=period
        )
