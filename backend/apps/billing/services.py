import hashlib

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils.timezone import now
from rest_framework.exceptions import ValidationError

from apps.catalog.models import Listing, Submission
from apps.catalog.publishing import document, eligible
from apps.finance.models import PlayLedgerEntry
from apps.finance.play_sync import reverse_play_order, sync_play_order
from config.api import Conflict

from .adapters import (
    PlayBillingVerificationError,
    get_play_billing_adapter,
)
from .models import (
    BillingWebhookEvent,
    PlayOrder,
    PlayProduct,
    Subscription,
    WatchFaceEntitlement,
)


def _listing_has_metadata_fields() -> bool:
    names = {f.name for f in Listing._meta.fields}
    return "featured" in names and "play_product_id" in names


def serialize_order(order: PlayOrder) -> dict:
    return {
        "id": str(order.public_id),
        "order_id": order.order_id,
        "purchase_type": order.purchase_type,
        "product_id": order.product_id,
        "package_name": order.package_name,
        "listing_id": str(order.listing.public_id) if order.listing_id else None,
        "submission_id": str(order.submission.public_id) if order.submission_id else None,
        "gross_minor": order.gross_minor,
        "store_fee_minor": order.store_fee_minor,
        "net_minor": order.net_minor,
        "currency": order.currency,
        "region": order.region,
        "state": order.state,
        "purchased_at": order.purchased_at.isoformat(),
    }


def serialize_subscription(sub: Subscription | None) -> dict | None:
    if sub is None:
        return None
    current_time = now()
    active = sub.state in ("active", "grace", "canceled") and sub.expires_at > current_time
    return {
        "id": str(sub.public_id),
        "product_id": sub.product_id,
        "plan_interval": sub.plan_interval,
        "latest_order_id": sub.latest_order_id,
        "state": sub.state,
        "started_at": sub.started_at.isoformat(),
        "expires_at": sub.expires_at.isoformat(),
        "auto_renewing": sub.auto_renewing,
        "acknowledged": sub.acknowledged,
        "active": active,
    }


def serialize_entitlement(ent: WatchFaceEntitlement | None) -> dict | None:
    if ent is None:
        return None
    return {
        "id": str(ent.public_id),
        "listing_id": str(ent.listing.public_id),
        "submission_id": str(ent.submission.public_id) if ent.submission_id else None,
        "product_id": ent.product_id,
        "source": ent.source,
        "active": ent.active,
        "revoked_at": ent.revoked_at.isoformat() if ent.revoked_at else None,
    }


def serialize_finance_entry(entry: PlayLedgerEntry | None) -> dict | None:
    if entry is None:
        return None
    return {
        "id": str(entry.public_id),
        "order_id": entry.order_id,
        "entry_type": entry.entry_type,
        "purchase_type": entry.purchase_type,
        "period": entry.period,
        "currency": entry.currency,
        "gross_minor": entry.gross_minor,
        "store_fee_minor": entry.store_fee_minor,
        "net_minor": entry.net_minor,
        "platform_fee_minor": entry.platform_fee_minor,
        "creator_pool_minor": entry.creator_pool_minor,
        "pool_settled": entry.pool_settled,
    }


def list_billing_products() -> dict:
    plan_qs = PlayProduct.objects.filter(
        purchase_type="subscription", active=True
    ).order_by("price_minor", "product_id")
    plans = [
        {
            "product_id": p.product_id,
            "purchase_type": p.purchase_type,
            "plan_interval": p.plan_interval,
            "currency": p.currency,
            "price_minor": p.price_minor,
            "active": p.active,
        }
        for p in plan_qs
    ]
    if not plans:
        plans = [
            {
                "product_id": "coowatch_sub_monthly",
                "purchase_type": "subscription",
                "plan_interval": "monthly",
                "currency": "USD",
                "price_minor": 499,
                "active": True,
            },
            {
                "product_id": "coowatch_sub_yearly",
                "purchase_type": "subscription",
                "plan_interval": "yearly",
                "currency": "USD",
                "price_minor": 3999,
                "active": True,
            },
        ]

    items = []
    seen_products = set()
    item_products = (
        PlayProduct.objects.filter(
            purchase_type="one_time", active=True, listing__isnull=False
        )
        .select_related("listing__live__snapshot", "listing__variant__project")
        .order_by("id")
    )
    for pp in item_products:
        listing = pp.listing
        live = listing.live if listing else None
        if not live or live.state != "live" or live.end is not None:
            continue
        doc = document(live.snapshot)
        seen_products.add(pp.product_id)
        items.append(
            {
                "product_id": pp.product_id,
                "play_product_id": pp.product_id,
                "listing_id": str(listing.public_id),
                "slug": listing.variant.project.slug,
                "name": doc.get("name", listing.variant.project.name),
                "price_minor": pp.price_minor,
                "currency": pp.currency,
                "region": listing.region,
            }
        )

    if _listing_has_metadata_fields():
        featured_listings = (
            Listing.objects.filter(
                featured=True,
                play_product_id__isnull=False,
                live__state="live",
                live__end__isnull=True,
            )
            .exclude(play_product_id="")
            .select_related("live__snapshot", "variant__project")
            .order_by("id")
        )
        for listing in featured_listings:
            pid = getattr(listing, "play_product_id", None)
            if not pid or pid in seen_products:
                continue
            doc = document(listing.live.snapshot)
            seen_products.add(pid)
            items.append(
                {
                    "product_id": pid,
                    "play_product_id": pid,
                    "listing_id": str(listing.public_id),
                    "slug": listing.variant.project.slug,
                    "name": doc.get("name", listing.variant.project.name),
                    "price_minor": int(doc.get("price_minor", 0)),
                    "currency": doc.get("currency", "USD"),
                    "region": listing.region,
                }
            )

    return {"plans": plans, "items": items}


def _resolve_listing_for_one_time(product_id: str, listing_id) -> Listing | None:
    has_play_pid = "play_product_id" in {f.name for f in Listing._meta.fields}
    if listing_id:
        listing = (
            Listing.objects.filter(public_id=listing_id)
            .select_related("live__snapshot")
            .first()
        )
        if listing is None:
            return None
        matches_play_product = PlayProduct.objects.filter(
            product_id=product_id,
            listing=listing,
            purchase_type="one_time",
            active=True,
        ).exists()
        matches_listing_field = (
            has_play_pid and getattr(listing, "play_product_id", None) == product_id
        )
        if not (matches_play_product or matches_listing_field):
            raise ValidationError(
                {"product_id": "Product ID does not match the specified listing"}
            )
        return listing
    pp = (
        PlayProduct.objects.filter(
            product_id=product_id, purchase_type="one_time", active=True
        )
        .select_related("listing__live__snapshot")
        .first()
    )
    if pp and pp.listing_id:
        return pp.listing
    if has_play_pid:
        return (
            Listing.objects.filter(play_product_id=product_id)
            .select_related("live__snapshot")
            .first()
        )
    return None


def verify_and_sync_purchase(
    user,
    *,
    product_id: str,
    purchase_token: str,
    purchase_type: str,
    package_name: str = "",
    listing_id=None,
    attributed_submission_id=None,
) -> tuple[bool, dict]:
    effective_pkg = package_name or settings.GOOGLE_PLAY_PACKAGE_NAME
    if effective_pkg != settings.GOOGLE_PLAY_PACKAGE_NAME:
        raise ValidationError({"package_name": "Invalid Google Play package_name"})

    adapter = get_play_billing_adapter()
    token_hash = hashlib.sha256(purchase_token.encode()).hexdigest()

    if purchase_type == "one_time":
        verified = adapter.verify_product_purchase(
            effective_pkg, product_id, purchase_token
        )
        if verified.state == "canceled":
            raise PlayBillingVerificationError(
                "One-time purchase was canceled", code="purchase_canceled"
            )
    else:
        verified = adapter.verify_subscription_purchase(
            effective_pkg, product_id, purchase_token
        )

    pending_ack = None
    try:
        with transaction.atomic():
            if (
                PlayOrder.objects.select_for_update()
                .filter(purchase_token_hash=token_hash)
                .exclude(user=user)
                .exists()
                or Subscription.objects.select_for_update()
                .filter(purchase_token_hash=token_hash)
                .exclude(user=user)
                .exists()
            ):
                raise Conflict("Purchase token belongs to another account")

        if purchase_type == "one_time":
            existing_order = (
                PlayOrder.objects.select_for_update()
                .filter(order_id=verified.order_id)
                .first()
            )
            if existing_order and existing_order.user_id != user.pk:
                raise Conflict("Order belongs to another account")

            listing = _resolve_listing_for_one_time(product_id, listing_id)
            if (
                not listing
                and existing_order
                and existing_order.listing_id
                and existing_order.product_id == product_id
                and (not listing_id or str(existing_order.listing.public_id) == str(listing_id))
            ):
                listing = existing_order.listing
            if not listing:
                raise ValidationError(
                    {"product_id": "Unknown single-purchase watch face listing"}
                )

            if existing_order and existing_order.listing_id and existing_order.listing_id != listing.pk:
                raise ValidationError(
                    {"listing_id": "Listing does not match existing order"}
                )

            if existing_order and existing_order.state == verified.state:
                entitlement = WatchFaceEntitlement.objects.filter(
                    user=user, listing=listing
                ).first()
                finance_entry = (
                    PlayLedgerEntry.objects.filter(order_id=existing_order.order_id)
                    .order_by("-id")
                    .first()
                )
                return False, {
                    "order": serialize_order(existing_order),
                    "subscription": None,
                    "entitlement": serialize_entitlement(entitlement),
                    "finance_entry": serialize_finance_entry(finance_entry),
                }

            is_reversal_on_existing = bool(
                existing_order and verified.state in ("refunded", "revoked")
            )
            if attributed_submission_id:
                sub = (
                    Submission.objects.select_related("snapshot")
                    .filter(public_id=attributed_submission_id, listing=listing)
                    .first()
                )
            elif is_reversal_on_existing:
                sub = existing_order.submission or listing.live
            else:
                sub = listing.live

            if not is_reversal_on_existing and (
                not sub or sub.state != "live" or sub.end is not None
            ):
                raise Conflict("Watch face listing is not currently live")

            doc = document(sub.snapshot) if sub and sub.snapshot_id else {}
            if not is_reversal_on_existing and int(doc.get("price_minor", 0)) <= 0:
                raise ValidationError("Free watch faces do not require purchase")

            if is_reversal_on_existing:
                gross_minor = existing_order.gross_minor
                store_fee_minor = existing_order.store_fee_minor
                net_minor = existing_order.net_minor
                currency = existing_order.currency
            else:
                pp = PlayProduct.objects.filter(
                    product_id=product_id, purchase_type="one_time"
                ).first()
                if (
                    verified.raw_payload.get("adapter") == "local"
                    and "gross_minor" not in verified.raw_payload
                ):
                    gross_minor = (
                        pp.price_minor
                        if pp
                        else int(doc.get("price_minor", existing_order.gross_minor if existing_order else 0))
                    )
                    currency = pp.currency if pp else doc.get("currency", "USD")
                elif verified.gross_minor > 0:
                    gross_minor = verified.gross_minor
                    currency = verified.currency or doc.get("currency", "USD")
                elif pp:
                    gross_minor = pp.price_minor
                    currency = pp.currency
                else:
                    gross_minor = int(
                        doc.get("price_minor", existing_order.gross_minor if existing_order else 0)
                    )
                    currency = verified.currency or doc.get("currency", "USD")

                store_fee_minor = (
                    verified.store_fee_minor
                    if verified.store_fee_minor is not None
                    else (gross_minor * settings.GOOGLE_PLAY_SERVICE_FEE_BPS + 5000) // 10000
                )
                net_minor = gross_minor - store_fee_minor

            if existing_order:
                order = existing_order
                order.listing = listing
                order.submission = sub
                order.gross_minor = gross_minor
                order.store_fee_minor = store_fee_minor
                order.net_minor = net_minor
                order.currency = currency
                order.region = verified.region or listing.region
                order.state = verified.state
                order.raw_payload = verified.raw_payload
                order.save()
                created = False
            else:
                order = PlayOrder.objects.create(
                    user=user,
                    order_id=verified.order_id,
                    purchase_token_hash=token_hash,
                    purchase_type="one_time",
                    product_id=product_id,
                    package_name=effective_pkg,
                    listing=listing,
                    submission=sub,
                    gross_minor=gross_minor,
                    store_fee_minor=store_fee_minor,
                    net_minor=net_minor,
                    currency=currency,
                    region=verified.region or listing.region,
                    state=verified.state,
                    purchased_at=verified.purchased_at,
                    raw_payload=verified.raw_payload,
                )
                created = True

            if verified.state == "confirmed":
                entitlement, _ = WatchFaceEntitlement.objects.update_or_create(
                    user=user,
                    listing=listing,
                    defaults={
                        "submission": sub,
                        "order": order,
                        "product_id": product_id,
                        "source": "purchase",
                        "active": True,
                        "revoked_at": None,
                    },
                )
                if not verified.acknowledged:
                    pending_ack = ("one_time", effective_pkg, product_id, purchase_token, None)
                finance_entry = sync_play_order(order, submission=sub)
            elif verified.state in ("refunded", "revoked"):
                WatchFaceEntitlement.objects.filter(
                    user=user, listing=listing, order=order
                ).update(active=False, revoked_at=now())
                entitlement = WatchFaceEntitlement.objects.filter(
                    user=user, listing=listing
                ).first()
                finance_entry = reverse_play_order(order)
            else:
                entitlement = WatchFaceEntitlement.objects.filter(
                    user=user, listing=listing
                ).first()
                finance_entry = None

            result_payload = (
                created,
                {
                    "order": serialize_order(order),
                    "subscription": None,
                    "entitlement": serialize_entitlement(entitlement),
                    "finance_entry": serialize_finance_entry(finance_entry),
                },
            )
        else:
            # Subscription verification & sync
            effective_product_id = verified.product_id or product_id
            if verified.product_id and product_id and verified.product_id != product_id:
                raise PlayBillingVerificationError(
                    "Subscription product_id does not match verified Google Play product",
                    code="product_mismatch",
                )
            attributed_sub = None
            if attributed_submission_id:
                attributed_sub = (
                    Submission.objects.select_related("snapshot", "publisher", "listing")
                    .filter(public_id=attributed_submission_id)
                    .first()
                )
                if not attributed_sub:
                    raise ValidationError(
                        {"attributed_submission_id": "Attributed submission not found"}
                    )
                if (
                    attributed_sub.state != "live"
                    or attributed_sub.end is not None
                    or attributed_sub.publisher.platform != "wearos"
                    or not eligible(attributed_sub)
                ):
                    raise ValidationError(
                        {"attributed_submission_id": "Attributed submission is not a live eligible Wear OS listing"}
                    )

            existing_order = (
                PlayOrder.objects.select_for_update()
                .filter(order_id=verified.order_id)
                .first()
            )
            existing_sub = (
                Subscription.objects.select_for_update()
                .filter(purchase_token_hash=token_hash)
                .first()
            )
            if existing_order and existing_order.user_id != user.pk:
                raise Conflict("Order belongs to another account")
            if existing_sub and existing_sub.user_id != user.pk:
                raise Conflict("Purchase token belongs to another account")

            is_sub_reversal_on_existing = bool(
                existing_order and verified.state in ("refunded", "revoked")
            )
            pp = PlayProduct.objects.filter(
                product_id=effective_product_id, purchase_type="subscription"
            ).first()
            if is_sub_reversal_on_existing:
                gross_minor = existing_order.gross_minor
                store_fee_minor = existing_order.store_fee_minor
                net_minor = existing_order.net_minor
                currency = existing_order.currency
            else:
                if (
                    verified.raw_payload.get("adapter") == "local"
                    and "gross_minor" not in verified.raw_payload
                    and pp
                ):
                    gross_minor = pp.price_minor
                    currency = pp.currency
                elif verified.gross_minor > 0:
                    gross_minor = verified.gross_minor
                    currency = verified.currency
                elif pp:
                    gross_minor = pp.price_minor
                    currency = pp.currency
                else:
                    gross_minor = verified.gross_minor
                    currency = verified.currency
                store_fee_minor = (
                    verified.store_fee_minor
                    if verified.store_fee_minor is not None
                    else (gross_minor * settings.GOOGLE_PLAY_SERVICE_FEE_BPS + 5000) // 10000
                )
                net_minor = gross_minor - store_fee_minor

            if verified.state in (
                "active",
                "grace",
                "canceled",
                "on_hold",
                "paused",
                "expired",
            ):
                order_state = "confirmed"
            elif verified.state in ("refunded", "revoked"):
                order_state = verified.state
            else:
                order_state = "pending"

            target_sub_state = (
                "revoked" if verified.state in ("refunded", "revoked") else verified.state
            )
            effective_existing_sub = existing_sub or (
                Subscription.objects.select_for_update()
                .filter(pk=existing_order.subscription_id)
                .first()
                if existing_order and existing_order.subscription_id
                else None
            )
            needs_sub_ack = (
                verified.state in ("active", "grace", "canceled")
                and not verified.acknowledged
                and not (effective_existing_sub and effective_existing_sub.acknowledged)
            )
            if (
                existing_order
                and existing_order.state == order_state
                and effective_existing_sub
                and effective_existing_sub.state == target_sub_state
                and not needs_sub_ack
                and (
                    target_sub_state == "revoked"
                    or (
                        effective_existing_sub.auto_renewing == verified.auto_renewing
                        and effective_existing_sub.expires_at == verified.expires_at
                    )
                )
            ):
                finance_entry = (
                    PlayLedgerEntry.objects.filter(order_id=existing_order.order_id)
                    .order_by("-id")
                    .first()
                )
                return False, {
                    "order": serialize_order(existing_order),
                    "subscription": serialize_subscription(effective_existing_sub),
                    "entitlement": None,
                    "finance_entry": serialize_finance_entry(finance_entry),
                }

            current_time = now()
            sub_state = target_sub_state
            expires_at = (
                min(verified.expires_at, current_time)
                if verified.state in ("refunded", "revoked")
                else verified.expires_at
            )
            auto_renewing = (
                False
                if verified.state in ("refunded", "revoked", "canceled", "expired")
                else verified.auto_renewing
            )
            plan_interval = (
                pp.plan_interval if (pp and pp.plan_interval) else verified.plan_interval
            )

            if verified.state in ("refunded", "revoked"):
                prior_sub_ids = set()
                if existing_order and existing_order.subscription_id:
                    prior_sub_ids.add(existing_order.subscription_id)
                for s_id in Subscription.objects.filter(
                    user=user, latest_order_id=verified.order_id
                ).values_list("id", flat=True):
                    prior_sub_ids.add(s_id)
                if prior_sub_ids:
                    for prior in Subscription.objects.select_for_update().filter(
                        pk__in=prior_sub_ids
                    ):
                        prior.state = "revoked"
                        prior.auto_renewing = False
                        prior.expires_at = min(prior.expires_at, current_time)
                        prior.save(update_fields=["state", "auto_renewing", "expires_at"])
                if existing_sub:
                    existing_sub.state = "revoked"
                    existing_sub.auto_renewing = False
                    existing_sub.expires_at = min(existing_sub.expires_at, current_time)
                    existing_sub.save(
                        update_fields=["state", "auto_renewing", "expires_at"]
                    )
                    sub_obj = existing_sub
                elif existing_order and existing_order.subscription_id:
                    sub_obj = Subscription.objects.get(pk=existing_order.subscription_id)
                else:
                    sub_obj, _ = Subscription.objects.update_or_create(
                        purchase_token_hash=token_hash,
                        defaults={
                            "user": user,
                            "product_id": effective_product_id,
                            "plan_interval": plan_interval,
                            "latest_order_id": verified.order_id,
                            "state": "revoked",
                            "started_at": verified.started_at,
                            "expires_at": expires_at,
                            "auto_renewing": False,
                            "acknowledged": verified.acknowledged,
                        },
                    )
            else:
                sub_obj, _ = Subscription.objects.update_or_create(
                    purchase_token_hash=token_hash,
                    defaults={
                        "user": user,
                        "product_id": effective_product_id,
                        "plan_interval": plan_interval,
                        "latest_order_id": verified.order_id,
                        "state": sub_state,
                        "started_at": verified.started_at,
                        "expires_at": expires_at,
                        "auto_renewing": auto_renewing,
                        "acknowledged": verified.acknowledged
                        or bool(existing_sub and existing_sub.acknowledged),
                    },
                )

            if existing_order:
                order = existing_order
                order.subscription = sub_obj
                order.submission = attributed_sub or order.submission
                order.gross_minor = gross_minor
                order.store_fee_minor = store_fee_minor
                order.net_minor = net_minor
                order.currency = currency
                order.region = verified.region
                order.state = order_state
                order.raw_payload = verified.raw_payload
                order.save()
                created = False
            else:
                order = PlayOrder.objects.create(
                    user=user,
                    order_id=verified.order_id,
                    purchase_token_hash=token_hash,
                    purchase_type="subscription",
                    product_id=effective_product_id,
                    package_name=effective_pkg,
                    submission=attributed_sub,
                    subscription=sub_obj,
                    gross_minor=gross_minor,
                    store_fee_minor=store_fee_minor,
                    net_minor=net_minor,
                    currency=currency,
                    region=verified.region,
                    state=order_state,
                    purchased_at=verified.purchased_at,
                    raw_payload=verified.raw_payload,
                )
                created = True

            if verified.state in ("active", "grace", "canceled"):
                if not verified.acknowledged and not sub_obj.acknowledged:
                    pending_ack = (
                        "subscription",
                        effective_pkg,
                        effective_product_id,
                        purchase_token,
                        sub_obj.pk,
                    )
                finance_entry = sync_play_order(order, submission=attributed_sub)
            elif verified.state in ("refunded", "revoked"):
                finance_entry = reverse_play_order(order)
            else:
                finance_entry = (
                    PlayLedgerEntry.objects.filter(order_id=order.order_id)
                    .order_by("-id")
                    .first()
                )

            result_payload = (
                created,
                {
                    "order": serialize_order(order),
                    "subscription": serialize_subscription(sub_obj),
                    "entitlement": None,
                    "finance_entry": serialize_finance_entry(finance_entry),
                },
            )
    except IntegrityError as exc:
        raise Conflict("Concurrent billing update detected, please retry") from exc

    if pending_ack is not None:
        ack_kind, ack_pkg, ack_pid, ack_tok, ack_sub_pk = pending_ack
        if ack_kind == "one_time":
            adapter.acknowledge_product(ack_pkg, ack_pid, ack_tok)
        else:
            adapter.acknowledge_subscription(ack_pkg, ack_pid, ack_tok)
            if ack_sub_pk is not None:
                Subscription.objects.filter(pk=ack_sub_pk).update(acknowledged=True)
                result_payload[1]["subscription"]["acknowledged"] = True

    return result_payload


def process_rtdn(request) -> dict:
    adapter = get_play_billing_adapter()
    events = adapter.verify_rtdn_message(request)
    statuses = []

    for event in events:
        if (
            event.event_kind != "test"
            and event.package_name
            and settings.GOOGLE_PLAY_PACKAGE_NAME
            and event.package_name != settings.GOOGLE_PLAY_PACKAGE_NAME
        ):
            with transaction.atomic():
                BillingWebhookEvent.objects.update_or_create(
                    message_id=event.message_id,
                    defaults={
                        "event_type": f"{event.event_kind}:{event.notification_type}",
                        "purchase_token_hash": "",
                        "status": "ignored",
                        "payload": event.raw_payload,
                        "processed_at": now(),
                    },
                )
            statuses.append("ignored")
            continue

        # Pre-fetch external Google Play verification outside transaction.atomic()
        prefetched_verified = None
        token_hash_pre = (
            hashlib.sha256(event.purchase_token.encode()).hexdigest()
            if event.purchase_token
            else ""
        )
        if event.event_kind == "one_time":
            ntype_pre = (
                int(event.notification_type)
                if str(event.notification_type).isdigit()
                else event.notification_type
            )
            if ntype_pre == 1 and event.purchase_token:
                ord_pre = (
                    PlayOrder.objects.filter(order_id=event.order_id).first()
                    if event.order_id
                    else None
                ) or (
                    PlayOrder.objects.filter(purchase_token_hash=token_hash_pre)
                    .order_by("-purchased_at", "-id")
                    .first()
                    if token_hash_pre
                    else None
                )
                if ord_pre:
                    prefetched_verified = adapter.verify_product_purchase(
                        event.package_name,
                        event.product_id or ord_pre.product_id,
                        event.purchase_token,
                    )
        elif event.event_kind == "subscription":
            ntype_pre = (
                int(event.notification_type)
                if str(event.notification_type).isdigit()
                else event.notification_type
            )
            if ntype_pre in (1, 2, 4, 7) and event.purchase_token:
                sub_pre = (
                    Subscription.objects.filter(purchase_token_hash=token_hash_pre).first()
                    if token_hash_pre
                    else None
                )
                if sub_pre:
                    prefetched_verified = adapter.verify_subscription_purchase(
                        event.package_name,
                        event.product_id or sub_pre.product_id,
                        event.purchase_token,
                    )

        pending_rtdn_ack = None
        with transaction.atomic():
            existing_evt = (
                BillingWebhookEvent.objects.select_for_update()
                .filter(message_id=event.message_id)
                .first()
            )
            if existing_evt and existing_evt.status == "processed":
                statuses.append("processed")
                continue

            if event.event_kind == "test":
                BillingWebhookEvent.objects.update_or_create(
                    message_id=event.message_id,
                    defaults={
                        "event_type": "test",
                        "purchase_token_hash": "",
                        "status": "processed",
                        "payload": event.raw_payload,
                        "processed_at": now(),
                    },
                )
                statuses.append("processed")
                continue

            token_hash = (
                hashlib.sha256(event.purchase_token.encode()).hexdigest()
                if event.purchase_token
                else ""
            )
            sub_obj = (
                Subscription.objects.select_for_update()
                .filter(purchase_token_hash=token_hash)
                .first()
                if token_hash
                else None
            )
            order = None
            if event.order_id:
                order = (
                    PlayOrder.objects.select_for_update()
                    .filter(order_id=event.order_id)
                    .first()
                )
            if order is None and token_hash:
                order = (
                    PlayOrder.objects.select_for_update()
                    .filter(purchase_token_hash=token_hash)
                    .order_by("-purchased_at", "-id")
                    .first()
                )

            if sub_obj is None and order is None:
                BillingWebhookEvent.objects.update_or_create(
                    message_id=event.message_id,
                    defaults={
                        "event_type": f"{event.event_kind}:{event.notification_type}",
                        "purchase_token_hash": token_hash,
                        "status": "deferred",
                        "payload": event.raw_payload,
                        "processed_at": None,
                    },
                )
                statuses.append("deferred")
                continue

            current_time = now()
            event_status = "processed"
            if event.event_kind == "voided":
                if order and order.listing_id:
                    WatchFaceEntitlement.objects.filter(
                        user=order.user, listing=order.listing, order=order
                    ).update(active=False, revoked_at=current_time)
                elif token_hash:
                    WatchFaceEntitlement.objects.filter(
                        order__purchase_token_hash=token_hash
                    ).update(active=False, revoked_at=current_time)
                if sub_obj:
                    sub_obj.state = "revoked"
                    sub_obj.auto_renewing = False
                    sub_obj.expires_at = min(sub_obj.expires_at, current_time)
                    sub_obj.save(
                        update_fields=["state", "auto_renewing", "expires_at"]
                    )
                if order:
                    if order.state != "revoked":
                        order.state = "refunded"
                        order.save(update_fields=["state"])
                    reverse_play_order(order)
            elif event.event_kind == "one_time":
                ntype = (
                    int(event.notification_type)
                    if str(event.notification_type).isdigit()
                    else event.notification_type
                )
                if ntype == 2:  # ONE_TIME_PRODUCT_CANCELED
                    if order and order.listing_id:
                        WatchFaceEntitlement.objects.filter(
                            user=order.user, listing=order.listing, order=order
                        ).update(active=False, revoked_at=current_time)
                    if order:
                        if order.state != "revoked":
                            order.state = "refunded"
                            order.save(update_fields=["state"])
                        reverse_play_order(order)
                    else:
                        event_status = "ignored"
                elif ntype == 1 and order:  # ONE_TIME_PRODUCT_PURCHASED
                    verified = prefetched_verified or adapter.verify_product_purchase(
                        event.package_name,
                        event.product_id or order.product_id,
                        event.purchase_token,
                    )
                    if verified.state == "confirmed":
                        if verified.gross_minor > 0:
                            store_fee_minor = (
                                verified.store_fee_minor
                                if verified.store_fee_minor is not None
                                else (
                                    verified.gross_minor * settings.GOOGLE_PLAY_SERVICE_FEE_BPS
                                    + 5000
                                )
                                // 10000
                            )
                            order.gross_minor = verified.gross_minor
                            order.store_fee_minor = store_fee_minor
                            order.net_minor = verified.gross_minor - store_fee_minor
                            order.currency = verified.currency or order.currency
                        order.raw_payload = verified.raw_payload
                        order.state = "confirmed"
                        order.save(
                            update_fields=[
                                "gross_minor",
                                "store_fee_minor",
                                "net_minor",
                                "currency",
                                "raw_payload",
                                "state",
                            ]
                        )
                        if order.listing_id:
                            WatchFaceEntitlement.objects.update_or_create(
                                user=order.user,
                                listing=order.listing,
                                defaults={
                                    "submission": order.submission,
                                    "order": order,
                                    "product_id": order.product_id,
                                    "source": "purchase",
                                    "active": True,
                                    "revoked_at": None,
                                },
                            )
                        sync_play_order(order)
                        if not verified.acknowledged:
                            pending_rtdn_ack = (
                                "one_time",
                                event.package_name,
                                verified.product_id or order.product_id,
                                event.purchase_token,
                                None,
                            )
                else:
                    event_status = "ignored"
            elif event.event_kind == "subscription" and sub_obj is not None:
                ntype = (
                    int(event.notification_type)
                    if str(event.notification_type).isdigit()
                    else event.notification_type
                )
                is_terminal = sub_obj.state in ("revoked", "expired")
                if ntype == 3 and not is_terminal:  # SUBSCRIPTION_CANCELED
                    sub_obj.state = "canceled"
                    sub_obj.auto_renewing = False
                    sub_obj.save(update_fields=["state", "auto_renewing"])
                elif ntype == 5 and not is_terminal:  # SUBSCRIPTION_ON_HOLD
                    sub_obj.state = "on_hold"
                    sub_obj.auto_renewing = False
                    sub_obj.save(update_fields=["state", "auto_renewing"])
                elif ntype == 6 and not is_terminal:  # SUBSCRIPTION_IN_GRACE_PERIOD
                    sub_obj.state = "grace"
                    sub_obj.save(update_fields=["state"])
                elif ntype == 10 and not is_terminal:  # SUBSCRIPTION_PAUSED
                    sub_obj.state = "paused"
                    sub_obj.save(update_fields=["state"])
                elif ntype == 13 and sub_obj.state != "revoked":  # SUBSCRIPTION_EXPIRED
                    sub_obj.state = "expired"
                    sub_obj.auto_renewing = False
                    sub_obj.expires_at = min(sub_obj.expires_at, current_time)
                    sub_obj.save(
                        update_fields=["state", "auto_renewing", "expires_at"]
                    )
                elif ntype == 12:  # SUBSCRIPTION_REVOKED
                    sub_obj.state = "revoked"
                    sub_obj.auto_renewing = False
                    sub_obj.expires_at = min(sub_obj.expires_at, current_time)
                    sub_obj.save(
                        update_fields=["state", "auto_renewing", "expires_at"]
                    )
                    if order:
                        order.state = "revoked"
                        order.save(update_fields=["state"])
                        reverse_play_order(order)
                elif ntype in (1, 2, 4, 7):  # RECOVERED | RENEWED | PURCHASED | RESTARTED
                    verified = prefetched_verified or adapter.verify_subscription_purchase(
                        event.package_name,
                        event.product_id or sub_obj.product_id,
                        event.purchase_token,
                    )
                    new_order_id = event.order_id or verified.order_id
                    effective_sub_pid = verified.product_id or sub_obj.product_id
                    if verified.state in ("revoked", "refunded"):
                        sub_obj.state = "revoked"
                        sub_obj.auto_renewing = False
                        sub_obj.expires_at = min(sub_obj.expires_at, current_time)
                        sub_obj.save(
                            update_fields=["state", "auto_renewing", "expires_at"]
                        )
                        if order:
                            order.state = verified.state
                            order.save(update_fields=["state"])
                            reverse_play_order(order)
                    elif sub_obj.state == "revoked":
                        event_status = "ignored"
                    elif verified.state in ("expired", "on_hold", "paused", "pending"):
                        sub_obj.state = verified.state
                        sub_obj.auto_renewing = (
                            False
                            if verified.state == "expired"
                            else verified.auto_renewing
                        )
                        sub_obj.expires_at = (
                            min(sub_obj.expires_at, verified.expires_at, current_time)
                            if verified.state == "expired"
                            else verified.expires_at
                        )
                        sub_obj.save(
                            update_fields=["state", "auto_renewing", "expires_at"]
                        )
                    elif verified.state in ("active", "grace", "canceled"):
                        sub_obj.state = verified.state
                        sub_obj.auto_renewing = verified.auto_renewing
                        sub_obj.product_id = effective_sub_pid
                        if verified.plan_interval:
                            sub_obj.plan_interval = verified.plan_interval
                        sub_obj.expires_at = max(
                            sub_obj.expires_at, verified.expires_at
                        )
                        if new_order_id:
                            sub_obj.latest_order_id = new_order_id
                        sub_obj.save(
                            update_fields=[
                                "state",
                                "auto_renewing",
                                "product_id",
                                "plan_interval",
                                "expires_at",
                                "latest_order_id",
                            ]
                        )
                        if not verified.acknowledged and not sub_obj.acknowledged:
                            pending_rtdn_ack = (
                                "subscription",
                                event.package_name,
                                effective_sub_pid,
                                event.purchase_token,
                                sub_obj.pk,
                            )
                        if (
                            new_order_id
                            and not PlayOrder.objects.filter(
                                order_id=new_order_id
                            ).exists()
                        ):
                            pp = PlayProduct.objects.filter(
                                product_id=effective_sub_pid,
                                purchase_type="subscription",
                            ).first()
                            if (
                                verified.raw_payload.get("adapter") == "local"
                                and "gross_minor" not in verified.raw_payload
                                and pp
                            ):
                                gross_minor = pp.price_minor
                                currency = pp.currency
                            elif verified.gross_minor > 0:
                                gross_minor = verified.gross_minor
                                currency = verified.currency
                            elif pp:
                                gross_minor = pp.price_minor
                                currency = pp.currency
                            elif order and order.gross_minor > 0:
                                gross_minor = order.gross_minor
                                currency = order.currency
                            else:
                                gross_minor = verified.gross_minor
                                currency = verified.currency
                            store_fee = (
                                verified.store_fee_minor
                                if verified.store_fee_minor is not None
                                else (
                                    gross_minor * settings.GOOGLE_PLAY_SERVICE_FEE_BPS
                                    + 5000
                                )
                                // 10000
                            )
                            try:
                                renewal_order = PlayOrder.objects.create(
                                    user=sub_obj.user,
                                    order_id=new_order_id,
                                    purchase_token_hash=token_hash,
                                    purchase_type="subscription",
                                    product_id=effective_sub_pid,
                                    package_name=event.package_name,
                                    submission=order.submission if order else None,
                                    subscription=sub_obj,
                                    gross_minor=gross_minor,
                                    store_fee_minor=store_fee,
                                    net_minor=gross_minor - store_fee,
                                    currency=currency,
                                    region=verified.region,
                                    state="confirmed",
                                    purchased_at=event.event_time,
                                    raw_payload=event.raw_payload,
                                )
                                sync_play_order(
                                    renewal_order, submission=renewal_order.submission
                                )
                            except IntegrityError:
                                pass
            elif event.event_kind == "subscription":
                event_status = "ignored"

            BillingWebhookEvent.objects.update_or_create(
                message_id=event.message_id,
                defaults={
                    "event_type": f"{event.event_kind}:{event.notification_type}",
                    "purchase_token_hash": token_hash,
                    "status": event_status,
                    "payload": event.raw_payload,
                    "processed_at": now(),
                },
            )
            statuses.append(event_status)

        if pending_rtdn_ack is not None:
            ack_kind, ack_pkg, ack_pid, ack_tok, ack_sub_pk = pending_rtdn_ack
            if ack_kind == "one_time":
                adapter.acknowledge_product(ack_pkg, ack_pid, ack_tok)
            else:
                adapter.acknowledge_subscription(ack_pkg, ack_pid, ack_tok)
                if ack_sub_pk is not None:
                    Subscription.objects.filter(pk=ack_sub_pk).update(acknowledged=True)

    overall_status = (
        "deferred" if statuses and all(s == "deferred" for s in statuses) else "processed"
    )
    return {"ok": True, "status": overall_status}
