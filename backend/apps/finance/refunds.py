"""Reversals keep the original agreement and never rewrite settled amounts."""

from django.db.models import Sum

from apps.catalog.publishing import document
from apps.studio.design import sha
from config.api import Conflict

from .models import Allocation, Posting, Settlement


def split(amount, remaining, terms, return_fee):
    total = sum(remaining.values())
    if amount <= 0 or amount > total or min(remaining.values()) < 0:
        raise Conflict("Exceeds refundable balance on original posting")
    if amount == total:
        if remaining["platform"] and not return_fee:
            raise Conflict("Full reversal requires confirming return of remaining service fee")
        return remaining.copy()
    fee = (
        min(remaining["platform"], (amount * terms["fee_bps"] + 5000) // 10000)
        if return_fee
        else 0
    )
    result = dict.fromkeys(remaining, 0)
    result["platform"] = fee
    pool = amount - fee
    weights = {a["id"]: a["bps"] for a in terms["authors"]}
    while pool:
        active = {k: w for k, w in weights.items() if w and remaining[k] > result[k]}
        if not active:
            if return_fee and fee + pool <= remaining["platform"]:
                result["platform"] += pool
                break
            raise Conflict("Insufficient author balance; manually verify service fee")
        divisor = sum(active.values())
        parts = {k: divmod(pool * w, divisor) for k, w in active.items()}
        extra = pool - sum(q for q, _ in parts.values())
        for i, k in enumerate(sorted(parts, key=lambda k: (-parts[k][1], k))):
            take = min(remaining[k] - result[k], parts[k][0] + int(i < extra))
            result[k] += take
            pool -= take
    return result


def reverse(batch, row, data, source_key):
    if not data.get("original") or type(data.get("return_fee")) is not bool:
        raise Conflict("Specify the original posting and service fee handling")
    sale = (
        Posting.objects.select_for_update()
        .filter(public_id=data["original"], original=None)
        .first()
    )
    if not sale:
        raise Conflict("Original sale posting not found")
    old = sale.line
    snap = sale.submission.snapshot
    if (
        old.net_minor <= 0
        or old.batch.template != batch.template
        or old.batch.author_id != batch.author_id
        or old.batch.publisher != batch.publisher
        or old.batch.currency != batch.currency
        or old.batch.simulation != batch.simulation
        or old.external_id != row.external_id
        or old.region != row.region
        or not row.sold_at
        or not old.sold_at
        or row.sold_at < old.sold_at
        or sha(bytes(snap.document)) != snap.digest
    ):
        raise Conflict("Mismatch in original sale, publisher, timestamp, currency, or snapshot")
    originals = {
        a.party: a for a in sale.allocations.annotate(delta=Sum("refunds__amount"))
    }
    balances = {k: a.amount + (a.delta or 0) for k, a in originals.items()}
    if (
        sum(a.amount for a in originals.values()) != old.net_minor
        or "platform" not in balances
    ):
        raise Conflict("Original allocation sum mismatch")
    amounts = split(-row.net_minor, balances, document(snap), data["return_fee"])
    if sum(amounts.values()) != -row.net_minor:
        raise Conflict("Reversal allocation sum mismatch")
    refund = Posting.objects.create(
        original=sale,
        line=row,
        submission=sale.submission,
        reference=row.source or data["reference"],
        source_key=source_key,
        return_fee=data["return_fee"],
    )
    Allocation.objects.bulk_create(
        [
            Allocation(posting=refund, party=k, amount=-v, original=originals[k])
            for k, v in amounts.items()
        ]
    )
    # A transfer may already have occurred before proof was uploaded.
    Settlement.objects.filter(
        allocation_id__in=[originals[k].pk for k, v in amounts.items() if v],
        state="pending",
    ).update(state="reconcile")
    return refund
