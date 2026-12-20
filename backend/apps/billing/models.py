from django.conf import settings
from django.db import models as m

from apps.catalog.models import Entry


class PlayProduct(Entry):
    product_id = m.CharField(max_length=128, unique=True)
    purchase_type = m.CharField(max_length=16)  # subscription | one_time
    plan_interval = m.CharField(max_length=16, blank=True, default="")  # monthly | yearly | ""
    listing = m.ForeignKey(
        "catalog.Listing", null=True, blank=True, on_delete=m.PROTECT
    )
    currency = m.CharField(max_length=3, default="USD")
    price_minor = m.PositiveBigIntegerField()
    active = m.BooleanField(default=True)


class Subscription(Entry):
    user = m.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=m.PROTECT,
        related_name="play_subscriptions",
    )
    product_id = m.CharField(max_length=128)
    plan_interval = m.CharField(max_length=16)  # monthly | yearly
    purchase_token_hash = m.CharField(max_length=64, unique=True)
    latest_order_id = m.CharField(max_length=128, db_index=True)
    state = m.CharField(max_length=16, db_index=True)
    started_at = m.DateTimeField()
    expires_at = m.DateTimeField(db_index=True)
    auto_renewing = m.BooleanField(default=True)
    acknowledged = m.BooleanField(default=False)


class PlayOrder(Entry):
    user = m.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=m.PROTECT,
        related_name="play_orders",
    )
    order_id = m.CharField(max_length=128, unique=True)
    purchase_token_hash = m.CharField(max_length=64, db_index=True)
    purchase_type = m.CharField(max_length=16)  # subscription | one_time
    product_id = m.CharField(max_length=128)
    package_name = m.CharField(max_length=128)
    listing = m.ForeignKey(
        "catalog.Listing", null=True, blank=True, on_delete=m.PROTECT
    )
    submission = m.ForeignKey(
        "catalog.Submission", null=True, blank=True, on_delete=m.PROTECT
    )
    subscription = m.ForeignKey(
        Subscription,
        null=True,
        blank=True,
        on_delete=m.PROTECT,
        related_name="orders",
    )
    gross_minor = m.BigIntegerField()
    store_fee_minor = m.BigIntegerField()
    net_minor = m.BigIntegerField()
    currency = m.CharField(max_length=3)
    region = m.CharField(max_length=64, default="GLOBAL")
    state = m.CharField(max_length=16)  # confirmed | pending | canceled | refunded | revoked
    purchased_at = m.DateTimeField()
    raw_payload = m.JSONField(default=dict)


class WatchFaceEntitlement(Entry):
    user = m.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=m.PROTECT,
        related_name="watch_face_entitlements",
    )
    listing = m.ForeignKey("catalog.Listing", on_delete=m.PROTECT)
    submission = m.ForeignKey(
        "catalog.Submission", null=True, blank=True, on_delete=m.PROTECT
    )
    order = m.ForeignKey(
        PlayOrder, null=True, blank=True, on_delete=m.PROTECT
    )
    product_id = m.CharField(max_length=128, blank=True, default="")
    source = m.CharField(max_length=16, default="purchase")
    active = m.BooleanField(default=True)
    revoked_at = m.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = (("user", "listing"),)


class WatchFacePushDownload(Entry):
    user = m.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=m.PROTECT,
        related_name="watch_face_push_downloads",
    )
    listing = m.ForeignKey("catalog.Listing", on_delete=m.PROTECT)
    submission = m.ForeignKey("catalog.Submission", on_delete=m.PROTECT)
    build_id = m.UUIDField()
    entitlement_source = m.CharField(max_length=16)  # free | subscription | purchase
    period = m.CharField(max_length=7, db_index=True)  # YYYY-MM UTC
    currency = m.CharField(max_length=3, default="USD")

    class Meta:
        unique_together = (("user", "submission", "period"),)


class BillingWebhookEvent(Entry):
    message_id = m.CharField(max_length=128, unique=True)
    event_type = m.CharField(max_length=64)
    purchase_token_hash = m.CharField(max_length=64, blank=True, default="", db_index=True)
    status = m.CharField(max_length=16)  # processed | deferred
    payload = m.JSONField(default=dict)
    processed_at = m.DateTimeField(null=True, blank=True)
