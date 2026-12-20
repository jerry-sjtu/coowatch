"""Read-only integrity check on a quiesced backup and its restored copy."""

import json
from collections import Counter
from hashlib import sha256

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from apps.assets.models import Asset
from apps.catalog.models import Listing, Submission
from apps.catalog.publishing import document
from apps.finance.models import (
    Batch,
    Dispute,
    PlayLedgerEntry,
    Posting,
    Settlement,
    SettlementEvent,
)
from apps.finance.views import digest, distribute, key
from apps.studio.design import canonical, sha, uid
from apps.studio.models import Snapshot
from apps.studio.render import read_asset


class Command(BaseCommand):
    help = "Verify files, live pointers, sign-offs, and ledger in an isolated restore copy"

    def add_arguments(self, parser):
        parser.add_argument("--expect", help="Expected SHA-256 digest from backup")

    def handle(self, *args, **options):
        manifest = sha256()
        totals = Counter()

        def check(item, ok, *fields):
            if not ok:
                raise CommandError(f"{item._meta.label} {uid(item)} verification failed")
            manifest.update(
                json.dumps(
                    [item._meta.label, uid(item), *fields],
                    cls=DjangoJSONEncoder,
                    sort_keys=True,
                ).encode()
            )

        for asset in Asset.objects.filter(state="ready").order_by("public_id"):
            try:
                read_asset(asset)
            except (OSError, ValueError) as exc:
                raise CommandError("Invalid or missing asset file " + uid(asset)) from exc
            check(asset, True, asset.digest)
        for snap in Snapshot.objects.order_by("public_id"):
            signers = list(
                snap.signer_set.order_by("user__public_id").values_list(
                    "user__public_id", "digest", "signed_at"
                )
            )
            valid = sha(bytes(snap.document)) == snap.digest
            if valid:
                d = document(snap)
                revision = snap.inspection.revision
                valid = (
                    sha(canonical(revision.cff)) == revision.digest == d["design"]
                    and d["artifact"] == snap.inspection.release.artifact.digest
                    and {str(person) for person, _, _ in signers}
                    == {a["id"] for a in d["authors"]}
                    and all(
                        digest_value == snap.digest
                        if signed
                        else not snap.submissions.exists()
                        for _, digest_value, signed in signers
                    )
                )
            check(snap, valid, snap.digest, signers)
        for listing in Listing.objects.order_by("public_id"):
            live = listing.live
            check(
                listing,
                (
                    not live
                    or (
                        live.listing_id == listing.pk
                        and live.state == "live"
                        and not live.end
                    )
                ),
                uid(live),
                listing.generation,
            )
        for sub in Submission.objects.order_by("public_id"):
            check(
                sub,
                (sub.state == "live") == (sub.listing.live_id == sub.pk),
                uid(sub.snapshot),
                uid(sub.publisher),
                uid(sub.publisher.user),
                uid(sub.reviewer),
                sub.state,
                sub.channel_start,
                sub.channel_end,
            )
        for b in Batch.objects.order_by("public_id"):
            lines = list(b.lines.select_related("reviewer").order_by("number"))
            check(
                b,
                digest(b, lines) == b.digest,
                b.digest,
                uid(b.author),
                [
                    (uid(row), uid(row.reviewer), row.reason, row.held, row.dismissed)
                    for row in lines
                ],
            )
        for post in Posting.objects.order_by("public_id"):
            line = post.line
            batch = line.batch
            allocations = list(
                post.allocations.select_related("original").order_by("public_id")
            )
            amounts = {a.party: a.amount for a in allocations}
            valid = (
                sum(amounts.values()) == line.net_minor
                and batch.author_id == post.submission.publisher.user_id
                and batch.publisher == post.submission.publisher.name
                and line.reviewer_id is not None
                and line.reviewer_id != batch.author_id
                and not line.held
                and not line.dismissed
                and key(batch, post.reference) == post.source_key
            )
            if post.original_id:
                valid = (
                    valid
                    and post.original.submission_id == post.submission_id
                    and all(
                        a.amount <= 0
                        and a.original_id
                        and a.original.posting_id == post.original_id
                        and a.original.party == a.party
                        for a in post.allocations.all()
                    )
                )
            else:
                valid = (
                    valid
                    and amounts
                    == distribute(line.net_minor, document(post.submission.snapshot))
                    and all(
                        a.amount + sum(a.refunds.values_list("amount", flat=True)) >= 0
                        for a in post.allocations.all()
                    )
                )
            check(
                post,
                valid,
                post.source_key,
                uid(line),
                uid(batch),
                uid(line.reviewer),
                [(uid(a), a.party, a.amount, uid(a.original)) for a in allocations],
                uid(post.submission),
                uid(post.original),
                amounts,
                post.category,
                post.return_fee,
            )
            totals[
                ("simulation/" if batch.simulation else "real/") + batch.currency
            ] += line.net_minor
        for payment in Settlement.objects.order_by("public_id"):
            check(
                payment,
                not payment.allocation.original_id
                and not payment.allocation.posting.line.batch.simulation
                and payment.state
                in ("pending", "reconcile", "void", "paid", "received")
                and bool(payment.received) == (payment.state == "received")
                and bool(payment.paid) == (payment.state in ("paid", "received"))
                and (
                    not payment.paid
                    or (
                        bool(payment.proof)
                        and sha(bytes(payment.proof)) == payment.digest
                    )
                ),
                payment.paid,
                payment.received,
                payment.created,
                uid(payment.allocation.posting.line.batch.author),
                payment.allocation.party,
                uid(payment.allocation),
                payment.amount,
                payment.digest,
                payment.state,
            )
        for event in SettlementEvent.objects.order_by("public_id"):
            check(
                event,
                True,
                uid(event.settlement),
                uid(event.actor),
                event.created,
                event.action,
                event.amount,
                event.state,
                event.reason,
            )
        for case in Dispute.objects.order_by("public_id"):
            check(
                case,
                True,
                uid(case.project),
                uid(case.author),
                uid(case.resolver),
                case.evidence,
                case.resolution,
                case.closed,
            )
        for entry in PlayLedgerEntry.objects.order_by("public_id"):
            splits = list(
                entry.splits.select_related("original", "submission__snapshot").order_by(
                    "public_id"
                )
            )
            valid = (
                entry.entry_type in ("sale", "refund")
                and entry.purchase_type in ("subscription", "one_time")
                and entry.gross_minor - entry.store_fee_minor == entry.net_minor
            )
            if entry.entry_type == "refund":
                valid = (
                    valid
                    and entry.original_id is not None
                    and entry.original.order_id == entry.order_id
                    and entry.original.entry_type == "sale"
                    and entry.net_minor == -entry.original.net_minor
                    and entry.gross_minor == -entry.original.gross_minor
                    and entry.store_fee_minor == -entry.original.store_fee_minor
                    and entry.currency == entry.original.currency
                )
                if splits:
                    valid = (
                        valid
                        and sum(s.amount for s in splits) == entry.net_minor
                        and all(
                            s.amount <= 0
                            and s.original_id is not None
                            and s.original.entry_id == entry.original_id
                            and s.original.party == s.party
                            and s.original.split_key == s.split_key
                            and s.amount == -s.original.amount
                            for s in splits
                        )
                    )
                else:
                    valid = valid and not entry.original.splits.exists()
            else:
                valid = (
                    valid
                    and entry.original_id is None
                    and entry.gross_minor >= 0
                    and entry.store_fee_minor >= 0
                    and entry.net_minor >= 0
                )
                if entry.submission_id is not None:
                    snap = entry.submission.snapshot
                    amounts = {s.party: s.amount for s in splits}
                    valid = (
                        valid
                        and sha(bytes(snap.document)) == snap.digest == entry.snapshot_digest
                        and sum(amounts.values()) == entry.net_minor
                        and amounts == distribute(entry.net_minor, document(snap))
                        and entry.platform_fee_minor == amounts.get("platform", 0)
                        and all(s.submission_id == entry.submission_id for s in splits)
                    )
                else:
                    valid = valid and entry.purchase_type == "subscription"
                    if entry.pool_settled:
                        valid = valid and (
                            (entry.reversals.exists() and not splits)
                            or (
                                sum(s.amount for s in splits) == entry.net_minor
                                and entry.platform_fee_minor
                                == sum(s.amount for s in splits if s.party == "platform")
                            )
                        )
                    else:
                        valid = (
                            valid
                            and entry.creator_pool_minor == entry.net_minor
                            and not splits
                        )
                valid = valid and all(
                    s.amount + sum(s.reversals.values_list("amount", flat=True)) >= 0
                    for s in splits
                )
            check(
                entry,
                valid,
                entry.order_id,
                entry.entry_type,
                entry.purchase_type,
                uid(entry.submission),
                entry.period,
                entry.currency,
                entry.gross_minor,
                entry.store_fee_minor,
                entry.net_minor,
                entry.platform_fee_minor,
                entry.creator_pool_minor,
                entry.pool_settled,
                entry.snapshot_digest,
                uid(entry.original),
                [
                    (
                        uid(s),
                        uid(s.submission),
                        s.party,
                        s.split_key,
                        s.bps,
                        s.amount,
                        uid(s.original),
                    )
                    for s in splits
                ],
            )
            totals["play/" + entry.currency] += entry.net_minor
        result = manifest.hexdigest()
        if options["expect"] and options["expect"] != result:
            raise CommandError("Restore digest does not match backup")
        self.stdout.write(
            json.dumps(dict(sha256=result, net_minor=totals), sort_keys=True)
        )
