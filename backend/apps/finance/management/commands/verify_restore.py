"""Read-only integrity check on a quiesced backup and its restored copy."""

import json
from collections import Counter
from hashlib import sha256

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from apps.assets.models import Asset
from apps.catalog.models import Listing, Submission
from apps.catalog.publishing import document
from apps.finance.models import Batch, Dispute, Posting, Settlement, SettlementEvent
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
        result = manifest.hexdigest()
        if options["expect"] and options["expect"] != result:
            raise CommandError("Restore digest does not match backup")
        self.stdout.write(
            json.dumps(dict(sha256=result, net_minor=totals), sort_keys=True)
        )
