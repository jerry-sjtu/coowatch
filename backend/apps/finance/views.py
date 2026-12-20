"""Huawei pilot CSV. Monetary amounts are integers in the report currency."""

import csv
import io
import re
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils.timezone import now
from rest_framework import serializers as s
from rest_framework.decorators import api_view
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from apps.accounts.views import audit
from apps.catalog.models import Publisher, PublisherLock, Submission
from apps.catalog.publishing import authorized, document, operator
from apps.studio.design import canonical, sha, uid
from config.api import Conflict, validate

from .models import Allocation, Batch, PlaySplit, Posting, SourceLine
from .refunds import reverse

HEADER = "source_id,external_id,region,sold_at,net_minor"
GARMIN_HEADER = "transaction_id,app_uuid,region,sold_at,gross_minor,net_minor"


# The Huawei pilot uses UTC+8; Garmin Connect IQ uses UTC.
SETTLEMENT_ZONE = timezone(timedelta(hours=8))


def settlement_zone(template="huawei-v1"):
    return timezone.utc if template == "garmin-v1" else SETTLEMENT_ZONE


def period_of(sold_at, template="huawei-v1"):
    return sold_at.astimezone(settlement_zone(template)).strftime("%Y-%m")


def period_window(period, template="huawei-v1"):
    start = datetime.strptime(period, "%Y-%m").replace(tzinfo=settlement_zone(template))
    end = (start + timedelta(days=32)).replace(day=1)
    return start, end


def row_periods(period, sold_at, template="huawei-v1"):
    return {period, period_of(sold_at, template)} if sold_at else {period}


def period_filter(periods, prefix="", template="huawei-v1"):
    query = Q()
    for period in sorted(periods):
        start, end = period_window(period, template)
        query |= Q(**{f"{prefix}batch__period": period}) | Q(
            **{f"{prefix}sold_at__gte": start, f"{prefix}sold_at__lt": end}
        )
    return query


def reviewer(user):
    return operator(user, "finance.review_batch")


def identities(user, platform="huawei"):
    return sorted(
        {
            p.name
            for p in Publisher.objects.filter(
                user=user, platform=platform, enabled=True
            )
            if authorized(p)
        }
    )


def parse_garmin(raw, period):
    reader = csv.reader(io.StringIO(raw.lstrip("\ufeff"), newline=""), strict=True)
    rows = []
    try:
        if next(reader) != GARMIN_HEADER.split(","):
            raise ValueError
        for i, row in enumerate(reader, 1):
            tx_id, app_uuid, region, date, gross_raw, net_raw = [
                field.strip() for field in row
            ]
            if (
                i > 500
                or not app_uuid
                or not region
                or not date
                or len(region) > 64
                or max(len(tx_id), len(app_uuid)) > 100
                or not re.fullmatch(r"-?[0-9]{1,12}", gross_raw)
                or any("\x00" in f for f in row)
            ):
                raise ValueError
            normalized_uuid = str(uuid.UUID(app_uuid))
            gross = int(gross_raw)
            if gross == 0:
                raise ValueError
            sign = 1 if gross > 0 else -1
            expected = sign * ((abs(gross) * 85 + 50) // 100)
            if net_raw == "":
                net = expected
            else:
                if not re.fullmatch(r"-?[0-9]{1,12}", net_raw):
                    raise ValueError
                net = int(net_raw)
                if abs(net - expected) > 1 or (net > 0) - (net < 0) != sign:
                    raise ValueError
            sold = datetime.fromisoformat(date)
            if (
                sold.tzinfo is None
                or period_of(sold, "garmin-v1") != period
                or sold > now()
            ):
                raise ValueError
            sold = sold.astimezone(timezone.utc)
            rows.append(
                {
                    "number": i,
                    "source": tx_id,
                    "external_id": normalized_uuid,
                    "region": region,
                    "sold_at": sold,
                    "gross_minor": gross,
                    "net_minor": net,
                }
            )
        if not rows:
            raise ValueError
    except (StopIteration, ValueError, OverflowError, csv.Error):
        raise s.ValidationError(
            f"Invalid Garmin CSV row {reader.line_num}; check header, UUID, UTC period, timezone, non-zero gross_minor, and 15% commission net_minor (max 500 rows)"
        )
    return rows


def parse(raw, period, template="huawei-v1"):
    if template == "garmin-v1":
        return parse_garmin(raw, period)
    reader = csv.reader(io.StringIO(raw.lstrip("\ufeff"), newline=""), strict=True)
    rows = []
    try:
        if next(reader) != HEADER.split(","):
            raise ValueError
        for i, row in enumerate(reader, 1):
            source, external, region, date, amount = [field.strip() for field in row]
            if (
                i > 500
                or not external
                or not region
                or len(region) > 64
                or max(len(source), len(external)) > 100
                or not re.fullmatch(r"-?[0-9]{1,12}", amount)
                or any("\x00" in f for f in row)
            ):
                raise ValueError
            sold = datetime.fromisoformat(date) if date else None
            if sold:
                if sold.tzinfo is None or period_of(sold) != period or sold > now():
                    raise ValueError
                sold = sold.astimezone(timezone.utc)
            rows.append(
                {
                    "number": i,
                    "source": source,
                    "external_id": external,
                    "region": region,
                    "sold_at": sold,
                    "net_minor": int(amount),
                }
            )
        if not rows:
            raise ValueError
    except (StopIteration, ValueError, OverflowError, csv.Error):
        raise s.ValidationError(
            f"Invalid CSV row {reader.line_num}; check header, Beijing Time (UTC+8) period, timezone, and integer amount (max 500 rows)"
        )
    return rows


def digest(batch, rows):
    return sha(
        canonical(
            [
                batch.template,
                batch.publisher,
                batch.period,
                batch.currency,
                batch.simulation,
                batch.file_hash,
                [
                    [
                        r.number,
                        r.source,
                        r.external_id,
                        r.region,
                        r.sold_at.isoformat() if r.sold_at else "",
                        *(
                            [r.gross_minor]
                            if batch.template != "huawei-v1"
                            else []
                        ),
                        r.net_minor,
                    ]
                    for r in rows
                ],
            ]
        )
    )


def key(batch, reference):
    ns = "garmin-v1" if batch.template == "garmin-v1" else "huawei"
    return sha(
        canonical(
            [ns, batch.simulation, batch.publisher, batch.period, reference]
        )
    )


def signature(row, currency):
    return (
        row.external_id,
        row.region,
        row.sold_at,
        row.gross_minor,
        row.net_minor,
        currency,
    )


class Reconciliation:
    """Read each set once. Include pending lines, even across currencies."""

    def __init__(self, batch, rows, manual=""):
        self.batch = batch
        template = batch.template
        references = {row.source for row in rows if row.source}
        if manual:
            references.add(manual)
        # Old imports used the offset printed on the CSV. Include those rows
        # when their actual sale instant falls inside this settlement month.
        # Boundaries are UTC instants, including at a year rollover.
        periods = {batch.period} | {
            period_of(row.sold_at, template) for row in rows if row.sold_at
        }
        peers = SourceLine.objects.filter(
            period_filter(periods, template=template),
            batch__publisher=batch.publisher,
            batch__simulation=batch.simulation,
            batch__template=template,
            dismissed=False,
        )
        fields = (
            "external_id",
            "region",
            "sold_at",
            "gross_minor",
            "net_minor",
            "batch__currency",
        )
        self.signatures = defaultdict(set)
        self.holds = {}
        self.anonymous_holds = {}
        self.unidentified = {}
        for ref, held, origin, peer_period, *values in peers.filter(
            Q(source__in=references) | Q(held=True)
        ).values_list("source", "held", "batch__public_id", "batch__period", *fields):
            item = tuple(values)
            for month in row_periods(peer_period, values[2], template):
                if ref:
                    self.signatures[month, ref].add(item)
                if held:
                    if ref:
                        self.holds[month, ref] = str(origin)
                    else:
                        self.unidentified[month, item] = str(origin)
                    # An unidentified copy must not bypass a hold by omitting
                    # the source ID or by assigning a manual reference.
                    self.anonymous_holds[month, item] = str(origin)
        self.posted = defaultdict(set)
        self.posted_authors = defaultdict(set)
        for ref, peer_period, author_id, *values in peers.filter(
            posting__reference__in=references
        ).values_list("posting__reference", "batch__period", "batch__author_id", *fields):
            item = tuple(values)
            for month in row_periods(peer_period, values[2], template):
                self.posted[month, ref].add(item)
                self.posted_authors[month, ref].add(author_id)
        self.intervals = defaultdict(list)
        self.unverified = set()
        platform = "garmin" if template == "garmin-v1" else "huawei"
        candidates = Submission.objects.filter(
            publisher__name=batch.publisher,
            publisher__platform=platform,
            external_id__in={r.external_id for r in rows},
            state__in=["live", "withdrawn", "replaced"],
        ).select_related("listing", "snapshot", "publisher")
        for sub in candidates:
            group = (sub.external_id, sub.listing.region)
            if sub.channel_start is None or (
                sub.state != "live" and not sub.channel_end
            ):
                self.unverified.add(group)
            else:
                self.intervals[group].append(sub)

    def posted_for(self, row, reference):
        return set().union(
            *(
                self.posted[month, reference]
                for month in row_periods(
                    self.batch.period, row.sold_at, self.batch.template
                )
            )
        )

    def posted_authors_for(self, row, reference):
        return set().union(
            *(
                self.posted_authors[month, reference]
                for month in row_periods(
                    self.batch.period, row.sold_at, self.batch.template
                )
            )
        )

    def signatures_for(self, row, reference):
        return set().union(
            *(
                self.signatures[month, reference]
                for month in row_periods(
                    self.batch.period, row.sold_at, self.batch.template
                )
            )
        )

    def dismissible(self, row, user):
        if (
            not row.source
            or row.dismissed
            or row.held
            or hasattr(row, "posting")
            or not reviewer(user)
            or self.batch.author_id == user.pk
        ):
            return False
        posted = self.posted_for(row, row.source)
        if not (posted - {signature(row, self.batch.currency)}):
            return False
        return user.pk not in self.posted_authors_for(row, row.source)

    def hold_origin(self, row, reference):
        months = sorted(
            row_periods(self.batch.period, row.sold_at, self.batch.template)
        )
        for month in months:
            origin = self.holds.get((month, reference))
            if origin:
                return origin
        candidates = self.unidentified if row.source else self.anonymous_holds
        sig = signature(row, self.batch.currency)
        for month in months:
            origin = candidates.get((month, sig))
            if origin:
                return origin
        return None

    def match(self, row, reference):
        batch = self.batch
        if self.hold_origin(row, reference):
            return None, "Source on hold"
        if row.sold_at and period_of(row.sold_at, batch.template) != batch.period:
            cal = "UTC" if batch.template == "garmin-v1" else "Beijing Time (UTC+8)"
            return None, f"Period mismatch; re-import using {cal}"
        if reference:
            fields = signature(row, batch.currency)
            old = self.posted_for(row, reference)
            if (self.signatures_for(row, reference) | old) - {fields}:
                return None, "Conflicting data for source"
            if old:
                return None, "Duplicate"
        if row.net_minor < 0 and reference:
            return None, "Pending original sale link"
        if row.net_minor <= 0:
            return None, "Refund or zero amount needs review"
        if not row.sold_at:
            return None, "Missing sale timestamp; provide breakdown evidence"
        group = (row.external_id, row.region)
        if group in self.unverified:
            return None, "Channel period pending verification"
        matches = [
            sub
            for sub in self.intervals[group]
            if sub.channel_start <= row.sold_at
            and (not sub.channel_end or sub.channel_end > row.sold_at)
        ]
        if len(matches) != 1:
            return None, "No unique active release"
        sub = matches[0]
        d = document(sub.snapshot)
        if (
            sub.publisher.user_id != batch.author_id
            or d["currency"] != batch.currency
            or not d["price_minor"]
            or sha(bytes(sub.snapshot.document)) != sub.snapshot.digest
        ):
            return None, "Publisher, currency, or snapshot mismatch"
        if not reference:
            return sub, "Missing source ID; verify manually and assign one"
        return sub, "Ready to post"


def distribute(net, d):
    fee = (net * d["fee_bps"] + 5000) // 10000
    pool = net - fee
    parts = {a["id"]: divmod(pool * a["bps"], 10000) for a in d["authors"]}
    values = {k: q for k, (q, _) in parts.items()}
    extra = pool - sum(values.values())
    for k in sorted(parts, key=lambda k: (-parts[k][1], k))[:extra]:
        values[k] += 1
    values["platform"] = fee
    if sum(values.values()) != net:
        raise Conflict("Allocation sum mismatch")
    return values


def preview(b, user):
    lines = []
    total = posted = duplicates = 0
    rows = list(
        b.lines.select_related(
            "posting__submission__snapshot", "posting__original"
        ).order_by("number")
    )
    context = Reconciliation(b, rows)
    seen = set()
    for row in rows:
        total += row.net_minor
        if hasattr(row, "posting"):
            sub, status = row.posting.submission, "Posted"
            posted += row.net_minor
        elif row.dismissed:
            sub, status = None, "Dismissed misreport"
            duplicates += row.net_minor
        elif row.held:
            sub, status = None, "On hold"
        else:
            sub, status = context.match(row, row.source)
            if row.source and row.source in seen and status == "Ready to post":
                sub, status = None, "Duplicate"
            if status == "Duplicate":
                duplicates += row.net_minor
        if not row.held and not row.dismissed:
            seen.add(row.source)
        lines.append(
            {
                "id": uid(row),
                "number": row.number,
                "posting": uid(row.posting) if hasattr(row, "posting") else None,
                "original": uid(row.posting.original)
                if hasattr(row, "posting") and row.posting.original_id
                else None,
                "source": row.source,
                "external_id": row.external_id,
                "region": row.region,
                "sold_at": row.sold_at,
                "gross_minor": row.gross_minor,
                "net_minor": row.net_minor,
                "commission_minor": (row.gross_minor - row.net_minor)
                if row.gross_minor is not None
                else None,
                "refund_window_ends": (row.sold_at + timedelta(hours=48)).isoformat()
                if (b.template == "garmin-v1" and row.sold_at and row.net_minor > 0)
                else None,
                "status": status,
                "can_dismiss": context.dismissible(row, user),
                "hold_batch": context.hold_origin(row, row.source),
                "reason": row.reason,
                "snapshot": uid(sub.snapshot) if sub else None,
                "version": document(sub.snapshot)["version"] if sub else "",
                "reference": row.posting.reference if hasattr(row, "posting") else "",
            }
        )
    return {
        "id": uid(b),
        "template": b.template,
        "publisher": b.publisher,
        "period": b.period,
        "currency": b.currency,
        "simulation": b.simulation,
        "file_hash": b.file_hash,
        "digest": b.digest,
        "lines": lines,
        "total": total,
        "posted": posted,
        "duplicates": duplicates,
        "pending": total - posted - duplicates,
        "review": reviewer(user) and b.author != user,
    }


class Import(s.Serializer):
    template = s.ChoiceField(choices=("huawei-v1", "garmin-v1"), default="huawei-v1")
    publisher = s.CharField(max_length=100)
    period = s.RegexField(r"^[0-9]{4}-(0[1-9]|1[0-2])$")
    currency = s.RegexField(r"^[A-Z]{3}$")
    simulation = s.BooleanField()
    csv = s.CharField(trim_whitespace=False, max_length=400000)

    def validate(self, data):
        template = data.get("template", "huawei-v1")
        value = data["period"]
        if value < "0002-01" or value > period_of(now(), template):
            raise s.ValidationError(
                {"period": "Enter a valid period no later than the current month"}
            )
        return data

    def to_internal_value(self, data):
        # HTML checkboxes default to false in DRF when omitted.
        if not hasattr(data, "get") or type(data.get("simulation")) is not bool:
            raise s.ValidationError(
                {"simulation": "Explicitly specify simulation or real ledger (JSON boolean)"}
            )
        return super().to_internal_value(data)


@api_view(["GET", "POST"])
@transaction.atomic
def imports(request):
    huawei_names = identities(request.user, "huawei")
    garmin_names = identities(request.user, "garmin")
    if request.method == "GET":
        qs = Batch.objects.order_by("-id")
        if not reviewer(request.user):
            qs = qs.filter(author=request.user)
        return Response(
            {
                "publishers": huawei_names,
                "header": HEADER,
                "templates": {
                    "huawei-v1": {"header": HEADER, "publishers": huawei_names},
                    "garmin-v1": {"header": GARMIN_HEADER, "publishers": garmin_names},
                },
                "batches": [
                    {
                        "id": uid(b),
                        "template": b.template,
                        "publisher": b.publisher,
                        "period": b.period,
                        "currency": b.currency,
                        "simulation": b.simulation,
                        "created": b.created,
                    }
                    for b in qs
                ],
            }
        )
    data = validate(Import, request)
    template = data.pop("template")
    allowed_names = garmin_names if template == "garmin-v1" else huawei_names
    if data["publisher"] not in allowed_names:
        raise PermissionDenied()
    raw = data.pop("csv")
    rows = parse(raw, data["period"], template)
    PublisherLock.acquire(data["publisher"])
    batch, new = Batch.objects.get_or_create(
        **data,
        file_hash=sha(raw.encode()),
        defaults={"author": request.user, "digest": "", "template": template},
    )
    if batch.template != template:
        raise Conflict("This file was already imported under a different template")
    if batch.author != request.user:
        raise Conflict("This file was already imported by another publisher")
    if new:
        items = [SourceLine(batch=batch, **values) for values in rows]
        SourceLine.objects.bulk_create(items)
        batch.digest = digest(batch, items)
        batch.save(update_fields=["digest"])
        audit(request, "finance.import", uid(batch))
    return Response(preview(batch, request.user), 201 if new else 200)


@api_view(["GET"])
def detail(request, id):
    rows = Batch.objects.all()
    if not reviewer(request.user):
        rows = rows.filter(author=request.user)
    return Response(preview(get_object_or_404(rows, public_id=id), request.user))


class Decision(s.Serializer):
    dismiss = s.BooleanField(default=False)
    original = s.UUIDField(required=False)
    return_fee = s.JSONField(required=False)
    category = s.ChoiceField(
        choices=["unknown", "order", "aggregate", "internal", "self"], default="unknown"
    )
    digest = s.CharField(max_length=64)
    file_hash = s.CharField(max_length=64)
    line = s.UUIDField()
    accept = s.BooleanField()
    resume = s.BooleanField(default=False)
    snapshot = s.UUIDField(allow_null=True)
    reason = s.CharField(max_length=300)
    reference = s.CharField(max_length=100, allow_blank=True, default="")

    def validate(self, data):
        if data["resume"] and data["accept"]:
            raise s.ValidationError("Resume review and posting must be separate actions")
        return data


@api_view(["POST"])
@transaction.atomic
def review(request, id):
    batch = get_object_or_404(Batch, public_id=id)
    if not reviewer(request.user) or batch.author_id == request.user.pk:
        raise PermissionDenied("Must be confirmed by an independent reviewer")
    data = validate(Decision, request)
    PublisherLock.acquire(batch.publisher)
    b = get_object_or_404(Batch.objects.select_for_update(), pk=batch.pk)
    if b.author_id == request.user.pk:
        raise PermissionDenied("Must be confirmed by an independent reviewer")
    rows = list(b.lines.order_by("number"))
    if (
        b.file_hash != data["file_hash"]
        or b.digest != data["digest"]
        or digest(b, rows) != b.digest
    ):
        raise Conflict("Report or parsed digest mismatch")
    row = get_object_or_404(b.lines.select_for_update(), public_id=data["line"])
    if hasattr(row, "posting"):
        return Response(preview(b, request.user))
    if row.dismissed:
        raise Conflict("Dismissed misreports cannot be processed again")
    if data["dismiss"]:
        if data["accept"] or data["resume"] or row.held or not row.source:
            raise Conflict("Only non-held conflicting sources can be dismissed individually")
        existing = list(
            Posting.objects.select_related("line__batch").filter(
                period_filter(
                    row_periods(b.period, row.sold_at, b.template),
                    prefix="line__",
                    template=b.template,
                ),
                line__batch__publisher=b.publisher,
                line__batch__simulation=b.simulation,
                line__batch__template=b.template,
                reference=row.source,
            )
        )
        row_sig = signature(row, b.currency)
        if (
            not existing
            or any(p.line.batch.author_id == request.user.pk for p in existing)
            or not any(
                signature(p.line, p.line.batch.currency) != row_sig for p in existing
            )
        ):
            raise Conflict("Posted source must be verified by an independent reviewer")
        row.dismissed = True
        audit(request, "finance.dismiss", uid(row))
    elif data["resume"]:
        if not row.held:
            raise Conflict("This row is not on hold")
        row.held = False
        audit(request, "finance.resume", uid(row))
    elif row.held:
        raise Conflict("This row is on hold; resume review first")
    elif data["accept"]:
        reference = row.source or data["reference"]
        sub, status = Reconciliation(b, [row], reference).match(row, reference)
        if row.net_minor < 0:
            if status != "Pending original sale link":
                raise Conflict(status)
            refund = reverse(b, row, data, key(b, reference))
            row.reason = data["reason"]
            row.reviewer = request.user
            row.save()
            audit(request, "finance.reverse", uid(refund))
            return Response(preview(b, request.user))
        if status != "Ready to post" or uid(sub.snapshot) != str(data["snapshot"]):
            raise Conflict("Re-verify source and active snapshot · " + status)
        try:
            with transaction.atomic():
                post = Posting.objects.create(
                    line=row,
                    category=data["category"],
                    reference=reference,
                    source_key=key(b, reference),
                    submission=sub,
                )
        except IntegrityError:
            raise Conflict("Source already posted; please refresh")
        values = distribute(row.net_minor, document(sub.snapshot))
        Allocation.objects.bulk_create(
            [Allocation(posting=post, party=k, amount=v) for k, v in values.items()]
        )
        audit(request, "finance.post", uid(post))
    else:
        context = Reconciliation(b, [row], data["reference"])
        if context.hold_origin(row, row.source or data["reference"]):
            raise Conflict("Source is on hold; resume review in the original batch")
        row.held = True
        audit(request, "finance.hold", uid(row))
    row.reason = data["reason"]
    row.reviewer = request.user
    row.save()
    return Response(preview(b, request.user))


@api_view(["GET"])
def statements(request):
    simulation = request.GET.get("simulation") == "1"
    rows = (
        Allocation.objects.filter(
            party=uid(request.user), posting__line__batch__simulation=simulation
        )
        .select_related(
            "posting__line__batch", "posting__submission__snapshot", "posting__original"
        )
        .order_by("-id")
    )
    fees = dict(
        Allocation.objects.filter(
            party="platform", posting__in=rows.values("posting")
        ).values_list("posting_id", "amount")
    )
    groups = {}
    for a in rows:
        post = a.posting
        b = post.line.batch
        snap = post.submission.snapshot
        d = document(snap)
        group = groups.setdefault(
            (b.publisher, b.period, b.currency),
            {
                "publisher": b.publisher,
                "period": b.period,
                "currency": b.currency,
                "total": 0,
                "lines": [],
            },
        )
        group["total"] += a.amount
        group["lines"].append(
            {
                "posting": uid(post),
                "source": post.reference,
                "batch": uid(b),
                "snapshot": uid(snap),
                "digest": snap.digest,
                "name": d["name"],
                "version": d["version"],
                "net": post.line.net_minor,
                "fee": fees[post.pk],
                "original": uid(post.original) if post.original_id else None,
                "bps": next(
                    x["bps"] for x in d["authors"] if x["id"] == uid(request.user)
                ),
                "amount": a.amount,
            }
        )
    play_groups = {}
    if not simulation:
        play_rows = (
            PlaySplit.objects.filter(party=uid(request.user))
            .select_related(
                "entry__submission__snapshot",
                "entry__original",
                "submission__snapshot",
            )
            .order_by("-id")
        )
        for ps in play_rows:
            entry = ps.entry
            sub = ps.submission or entry.submission
            snap = sub.snapshot if sub else None
            d = document(snap) if snap else None
            group = play_groups.setdefault(
                ("Google Play", entry.period, entry.currency),
                {
                    "publisher": "Google Play",
                    "period": entry.period,
                    "currency": entry.currency,
                    "total": 0,
                    "lines": [],
                },
            )
            group["total"] += ps.amount
            group["lines"].append(
                {
                    "entry": uid(entry),
                    "order_id": entry.order_id,
                    "entry_type": entry.entry_type,
                    "purchase_type": entry.purchase_type,
                    "submission": uid(sub),
                    "snapshot": uid(snap),
                    "digest": snap.digest if snap else entry.snapshot_digest,
                    "name": d["name"] if d else "",
                    "version": d["version"] if d else "",
                    "gross": entry.gross_minor,
                    "store_fee": entry.store_fee_minor,
                    "net": entry.net_minor,
                    "fee": entry.platform_fee_minor,
                    "original": uid(entry.original) if entry.original_id else None,
                    "bps": ps.bps,
                    "amount": ps.amount,
                }
            )
    return Response(
        {
            "simulation": simulation,
            "groups": list(groups.values()),
            "play_groups": list(play_groups.values()),
        }
    )
