"""Read-only integrity check on a quiesced backup and its restored copy."""

import json
from collections import Counter
from hashlib import sha256

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from apps.assets.models import Asset
from apps.catalog.models import Listing, Submission
from apps.catalog.publishing import document
from apps.finance.models import Batch, Dispute, Posting, Settlement
from apps.finance.views import digest, distribute, key
from apps.studio.design import canonical, sha, uid
from apps.studio.models import Snapshot
from apps.studio.render import read_asset


class Command(BaseCommand):
    help = "核对隔离恢复副本中的文件、线上指针、签署与账本"

    def add_arguments(self, parser):
        parser.add_argument("--expect", help="备份时的 SHA-256")

    def handle(self, *args, **options):
        manifest = sha256()
        totals = Counter()

        def check(item, ok, *fields):
            if not ok:
                raise CommandError(f"{item._meta.label} {uid(item)} 校验失败")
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
                raise CommandError("文件异常 " + uid(asset)) from exc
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
                sub.state,
                sub.channel_start,
                sub.channel_end,
            )
        for b in Batch.objects.order_by("public_id"):
            check(b, digest(b, b.lines.order_by("number")) == b.digest, b.digest)
        for post in Posting.objects.order_by("public_id"):
            line = post.line
            batch = line.batch
            amounts = {a.party: a.amount for a in post.allocations.all()}
            valid = (
                sum(amounts.values()) == line.net_minor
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
                not payment.paid or sha(bytes(payment.proof)) == payment.digest,
                uid(payment.allocation),
                payment.amount,
                payment.digest,
                payment.state,
            )
        for case in Dispute.objects.order_by("public_id"):
            check(
                case,
                True,
                uid(case.project),
                case.evidence,
                case.resolution,
                case.closed,
            )
        result = manifest.hexdigest()
        if options["expect"] and options["expect"] != result:
            raise CommandError("恢复摘要与备份不一致")
        self.stdout.write(
            json.dumps(dict(sha256=result, net_minor=totals), sort_keys=True)
        )
