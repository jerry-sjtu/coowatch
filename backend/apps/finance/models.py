from django.conf import settings
from django.db import models as m

from apps.catalog.models import Entry


class Batch(Entry):
    author = m.ForeignKey(settings.AUTH_USER_MODEL, on_delete=m.PROTECT)
    publisher = m.CharField(max_length=100)
    period = m.CharField(max_length=7)
    currency = m.CharField(max_length=3)
    simulation = m.BooleanField()
    template = m.CharField(max_length=20, default="huawei-v1")
    file_hash = m.CharField(max_length=64)
    digest = m.CharField(max_length=64)

    class Meta:
        unique_together = (
            ("publisher", "period", "currency", "simulation", "file_hash"),
        )
        permissions = [("review_batch", "Review import batch and post ledger entries")]


class SourceLine(Entry):
    dismissed = m.BooleanField(default=False)
    batch = m.ForeignKey(Batch, on_delete=m.PROTECT, related_name="lines")
    number = m.PositiveIntegerField()
    source = m.CharField(max_length=100, blank=True, db_index=True)
    held = m.BooleanField(default=False)
    external_id = m.CharField(max_length=100)
    region = m.CharField(max_length=64)
    sold_at = m.DateTimeField(null=True)
    gross_minor = m.BigIntegerField(null=True)
    net_minor = m.BigIntegerField()
    reason = m.CharField(max_length=300, blank=True)
    reviewer = m.ForeignKey(settings.AUTH_USER_MODEL, on_delete=m.PROTECT, null=True)

    class Meta:
        unique_together = (("batch", "number"),)


class Posting(Entry):
    original = m.ForeignKey(
        "self", null=True, related_name="refunds", on_delete=m.PROTECT
    )
    return_fee = m.BooleanField(null=True)
    category = m.CharField(max_length=12, default="unknown")
    line = m.OneToOneField(SourceLine, on_delete=m.PROTECT)
    source_key = m.CharField(max_length=64, unique=True)
    submission = m.ForeignKey("catalog.Submission", on_delete=m.PROTECT)
    reference = m.CharField(max_length=100)


class Allocation(Entry):
    original = m.ForeignKey(
        "self", null=True, related_name="refunds", on_delete=m.PROTECT
    )
    posting = m.ForeignKey(Posting, on_delete=m.PROTECT, related_name="allocations")
    party = m.CharField(max_length=36)
    amount = m.BigIntegerField()

    class Meta:
        unique_together = (("posting", "party"),)


class Dispute(Entry):
    project = m.ForeignKey("projects.Project", on_delete=m.PROTECT)
    author = m.ForeignKey(settings.AUTH_USER_MODEL, on_delete=m.PROTECT)
    evidence = m.CharField(max_length=500)
    resolution = m.CharField(max_length=500, blank=True)
    resolver = m.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, related_name="+", on_delete=m.PROTECT
    )
    closed = m.DateTimeField(null=True)


class Settlement(Entry):
    allocation = m.OneToOneField(Allocation, on_delete=m.PROTECT)
    amount = m.PositiveBigIntegerField()
    state = m.CharField(max_length=12, default="pending")
    proof = m.BinaryField(blank=True)
    digest = m.CharField(max_length=64, blank=True)
    paid = m.DateTimeField(null=True)
    received = m.DateTimeField(null=True)

    class Meta:
        permissions = [("confirm_platform", "Confirm platform service fee receipt")]


class Interview(Entry):
    project = m.ForeignKey("projects.Project", on_delete=m.PROTECT)
    author = m.ForeignKey(settings.AUTH_USER_MODEL, on_delete=m.PROTECT)
    participant = m.ForeignKey(
        settings.AUTH_USER_MODEL, related_name="+", on_delete=m.PROTECT
    )
    notes = m.CharField(max_length=500)
    currency = m.CharField(max_length=3)
    generation = m.PositiveIntegerField()
    storage = m.PositiveIntegerField()
    support = m.PositiveIntegerField()
    adaptation = m.PositiveIntegerField()


class Observation(Entry):
    submission = m.ForeignKey("catalog.Submission", on_delete=m.PROTECT)
    started = m.BooleanField(default=False)
    success = m.BooleanField(null=True)


class SettlementEvent(Entry):
    """Immutable response and evidence for one successful settlement transition."""

    settlement = m.ForeignKey(Settlement, on_delete=m.PROTECT)
    actor = m.ForeignKey(settings.AUTH_USER_MODEL, on_delete=m.PROTECT)
    action = m.CharField(max_length=16)
    amount = m.PositiveBigIntegerField()
    state = m.CharField(max_length=12)
    reason = m.CharField(max_length=300, blank=True)


class PlayLedgerEntry(Entry):
    order_id = m.CharField(max_length=128)
    entry_type = m.CharField(max_length=16)  # sale | refund
    purchase_type = m.CharField(max_length=16)  # subscription | one_time
    submission = m.ForeignKey(
        "catalog.Submission", null=True, blank=True, on_delete=m.PROTECT
    )
    period = m.CharField(max_length=7, db_index=True)
    currency = m.CharField(max_length=3)
    gross_minor = m.BigIntegerField()
    store_fee_minor = m.BigIntegerField()
    net_minor = m.BigIntegerField()
    platform_fee_minor = m.BigIntegerField(default=0)
    creator_pool_minor = m.BigIntegerField(default=0)
    pool_settled = m.BooleanField(default=False)
    snapshot_digest = m.CharField(max_length=64, blank=True)
    purchased_at = m.DateTimeField()
    original = m.ForeignKey(
        "self",
        null=True,
        blank=True,
        related_name="reversals",
        on_delete=m.PROTECT,
    )

    class Meta:
        unique_together = (("order_id", "entry_type"),)


class PlaySplit(Entry):
    entry = m.ForeignKey(
        PlayLedgerEntry, on_delete=m.PROTECT, related_name="splits"
    )
    submission = m.ForeignKey(
        "catalog.Submission", null=True, blank=True, on_delete=m.PROTECT
    )
    party = m.CharField(max_length=36, db_index=True)
    split_key = m.CharField(max_length=80)
    bps = m.PositiveIntegerField(default=0)
    amount = m.BigIntegerField()
    original = m.ForeignKey(
        "self",
        null=True,
        blank=True,
        related_name="reversals",
        on_delete=m.PROTECT,
    )

    class Meta:
        unique_together = (("entry", "split_key"),)
