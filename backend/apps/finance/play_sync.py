from collections import defaultdict
from datetime import timezone

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils.timezone import now

from apps.catalog.publishing import document
from apps.studio.design import sha
from config.api import Conflict

from .models import PlayLedgerEntry, PlaySplit
from .views import distribute


def _compute_store_fee(order, gross_minor: int, fee_bps: int | None) -> tuple[int, int]:
    if (
        fee_bps is None
        and order.store_fee_minor is not None
        and order.net_minor is not None
        and int(order.store_fee_minor) >= 0
        and gross_minor - order.store_fee_minor == order.net_minor
        and not (gross_minor > 0 and order.store_fee_minor == 0 and order.net_minor == 0)
    ):
        return int(order.store_fee_minor), int(order.net_minor)
    effective_bps = (
        int(settings.GOOGLE_PLAY_SERVICE_FEE_BPS) if fee_bps is None else int(fee_bps)
    )
    store_fee = (gross_minor * effective_bps + 5000) // 10000
    return store_fee, gross_minor - store_fee


@transaction.atomic
def sync_play_order(order, *, submission=None, fee_bps=None):
    existing = PlayLedgerEntry.objects.filter(
        order_id=order.order_id, entry_type="sale"
    ).first()
    if existing:
        return existing

    sub = submission or order.submission
    if order.purchase_type == "one_time" and sub is None:
        raise Conflict("One-time Play purchase requires a submission")

    gross_minor = int(order.gross_minor)
    if gross_minor < 0:
        raise Conflict("Play sale order gross_minor cannot be negative")

    store_fee_minor, net_minor = _compute_store_fee(order, gross_minor, fee_bps)
    purchased_at = order.purchased_at or now()
    period = purchased_at.astimezone(timezone.utc).strftime("%Y-%m")

    if sub is not None:
        snap = sub.snapshot
        if sha(bytes(snap.document)) != snap.digest:
            raise Conflict("Snapshot digest mismatch")
        doc = document(snap)
        values = distribute(net_minor, doc)
        platform_fee = values.get("platform", 0)
        try:
            with transaction.atomic():
                entry = PlayLedgerEntry.objects.create(
                    order_id=order.order_id,
                    entry_type="sale",
                    purchase_type=order.purchase_type,
                    submission=sub,
                    period=period,
                    currency=order.currency,
                    gross_minor=gross_minor,
                    store_fee_minor=store_fee_minor,
                    net_minor=net_minor,
                    platform_fee_minor=platform_fee,
                    creator_pool_minor=0,
                    pool_settled=True,
                    snapshot_digest=snap.digest,
                    purchased_at=purchased_at,
                )
        except IntegrityError:
            return PlayLedgerEntry.objects.get(
                order_id=order.order_id, entry_type="sale"
            )
        author_bps = {a["id"]: a["bps"] for a in doc["authors"]}
        PlaySplit.objects.bulk_create(
            [
                PlaySplit(
                    entry=entry,
                    submission=sub,
                    party=party,
                    split_key=f"{sub.public_id.hex}:{party}",
                    bps=doc["fee_bps"] if party == "platform" else author_bps.get(party, 0),
                    amount=amount,
                )
                for party, amount in values.items()
            ]
        )
        return entry

    try:
        with transaction.atomic():
            return PlayLedgerEntry.objects.create(
                order_id=order.order_id,
                entry_type="sale",
                purchase_type=order.purchase_type,
                submission=None,
                period=period,
                currency=order.currency,
                gross_minor=gross_minor,
                store_fee_minor=store_fee_minor,
                net_minor=net_minor,
                platform_fee_minor=0,
                creator_pool_minor=net_minor,
                pool_settled=False,
                snapshot_digest="",
                purchased_at=purchased_at,
            )
    except IntegrityError:
        return PlayLedgerEntry.objects.get(
            order_id=order.order_id, entry_type="sale"
        )


@transaction.atomic
def reverse_play_order(order):
    existing = PlayLedgerEntry.objects.filter(
        order_id=order.order_id, entry_type="refund"
    ).first()
    if existing:
        return existing

    sale = (
        PlayLedgerEntry.objects.select_for_update()
        .filter(order_id=order.order_id, entry_type="sale")
        .first()
    )
    if not sale:
        return None

    refund_at = now()
    period = refund_at.astimezone(timezone.utc).strftime("%Y-%m")
    try:
        with transaction.atomic():
            refund_entry = PlayLedgerEntry.objects.create(
                order_id=order.order_id,
                entry_type="refund",
                purchase_type=sale.purchase_type,
                submission=sale.submission,
                period=period,
                currency=sale.currency,
                gross_minor=-sale.gross_minor,
                store_fee_minor=-sale.store_fee_minor,
                net_minor=-sale.net_minor,
                platform_fee_minor=-sale.platform_fee_minor,
                creator_pool_minor=-sale.creator_pool_minor,
                pool_settled=True,
                snapshot_digest=sale.snapshot_digest,
                purchased_at=refund_at,
                original=sale,
            )
    except IntegrityError:
        return PlayLedgerEntry.objects.get(
            order_id=order.order_id, entry_type="refund"
        )
    if not sale.pool_settled:
        sale.pool_settled = True
        sale.save(update_fields=["pool_settled"])

    orig_splits = list(sale.splits.order_by("id"))
    if orig_splits:
        PlaySplit.objects.bulk_create(
            [
                PlaySplit(
                    entry=refund_entry,
                    submission=orig.submission,
                    party=orig.party,
                    split_key=orig.split_key,
                    bps=orig.bps,
                    amount=-orig.amount,
                    original=orig,
                )
                for orig in orig_splits
            ]
        )
    return refund_entry


@transaction.atomic
def distribute_subscription_pool(period: str, currency: str, *, fee_bps: int | None = None):
    from apps.billing.models import WatchFacePushDownload

    if fee_bps is not None and not (0 <= int(fee_bps) <= 10000):
        raise Conflict("Invalid subscription pool fee_bps")

    entries = list(
        PlayLedgerEntry.objects.select_for_update()
        .filter(
            period=period,
            currency=currency,
            entry_type="sale",
            purchase_type="subscription",
            pool_settled=False,
            creator_pool_minor__gt=0,
        )
        .order_by("id")
    )
    if not entries:
        return {"settled_entries": 0, "total_distributed_minor": 0, "splits_created": 0}

    downloads = WatchFacePushDownload.objects.filter(
        period=period, entitlement_source="subscription"
    ).select_related("submission__snapshot")

    weights = defaultdict(int)
    submissions = {}
    docs = {}
    for dl in downloads:
        sub = dl.submission
        snap = sub.snapshot
        if sha(bytes(snap.document)) != snap.digest:
            continue
        doc = document(snap)
        if sum(a["bps"] for a in doc.get("authors", [])) != 10000:
            continue
        weights[sub.pk] += 1
        submissions[sub.pk] = sub
        docs[sub.pk] = doc

    if not weights:
        return {"settled_entries": 0, "total_distributed_minor": 0, "splits_created": 0}

    total_weight = sum(weights.values())
    settled = 0
    total_distributed = 0
    splits_created = 0

    for entry in entries:
        if entry.reversals.exists():
            entry.pool_settled = True
            entry.save(update_fields=["pool_settled"])
            continue

        pool_total = int(entry.creator_pool_minor)
        splits = []
        platform_fee_total = 0

        if fee_bps is not None:
            fee_bps_int = int(fee_bps)
            pool_fee = (pool_total * fee_bps_int + 5000) // 10000
            distributable = pool_total - pool_fee
            platform_fee_total = pool_fee
            if pool_fee > 0 or fee_bps_int > 0:
                splits.append(
                    PlaySplit(
                        entry=entry,
                        submission=None,
                        party="platform",
                        split_key="pool:platform",
                        bps=fee_bps_int,
                        amount=pool_fee,
                    )
                )
        else:
            distributable = pool_total

        parts = {
            sid: divmod(distributable * weight, total_weight)
            for sid, weight in weights.items()
        }
        allocs = {sid: q for sid, (q, _) in parts.items()}
        extra = distributable - sum(allocs.values())
        for sid in sorted(
            parts, key=lambda s: (-parts[s][1], str(submissions[s].public_id))
        )[:extra]:
            allocs[sid] += 1

        for sid in sorted(allocs, key=lambda s: str(submissions[s].public_id)):
            sub_amount = allocs[sid]
            if sub_amount <= 0:
                continue
            sub = submissions[sid]
            doc = docs[sid]
            effective_doc = {**doc, "fee_bps": 0} if fee_bps is not None else doc
            sub_values = distribute(sub_amount, effective_doc)
            author_bps = {a["id"]: a["bps"] for a in doc["authors"]}
            for party, amt in sub_values.items():
                if party == "platform":
                    if fee_bps is not None:
                        continue
                    platform_fee_total += amt
                    bps_val = doc["fee_bps"]
                else:
                    bps_val = author_bps.get(party, 0)
                splits.append(
                    PlaySplit(
                        entry=entry,
                        submission=sub,
                        party=party,
                        split_key=f"{sub.public_id.hex}:{party}",
                        bps=bps_val,
                        amount=amt,
                    )
                )

        if sum(s.amount for s in splits) != pool_total:
            raise Conflict("Subscription pool allocation sum mismatch")

        PlaySplit.objects.bulk_create(splits)
        entry.pool_settled = True
        entry.platform_fee_minor = platform_fee_total
        entry.save(update_fields=["pool_settled", "platform_fee_minor"])
        settled += 1
        total_distributed += pool_total
        splits_created += len(splits)

    return {
        "settled_entries": settled,
        "total_distributed_minor": total_distributed,
        "splits_created": splits_created,
    }
