"""Huawei pilot CSV. Monetary amounts are integers in the report currency."""

import csv
import io
import re
from collections import defaultdict
from datetime import datetime, timezone

from django.db import IntegrityError, transaction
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

from .models import Allocation, Batch, Posting, SourceLine

HEADER = "source_id,external_id,region,sold_at,net_minor"


def reviewer(user):
    return operator(user, "finance.review_batch")


def identities(user):
    return sorted(
        {
            p.name
            for p in Publisher.objects.filter(
                user=user, platform="huawei", enabled=True
            )
            if authorized(p)
        }
    )


def parse(raw, period):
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
                if sold.tzinfo is None or date[:7] != period or sold > now():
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
            f"CSV 第 {reader.line_num} 行无效，检查表头、账期、时区与整数金额（最多 500 行）"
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
                        r.net_minor,
                    ]
                    for r in rows
                ],
            ]
        )
    )


def key(batch, reference):
    return sha(
        canonical(
            ["huawei", batch.simulation, batch.publisher, batch.period, reference]
        )
    )


def signature(row, currency):
    return row.external_id, row.region, row.sold_at, row.net_minor, currency


class Reconciliation:
    """Read each set once. Include pending lines, even across currencies."""

    def __init__(self, batch, rows, manual=""):
        self.batch = batch
        references = {row.source for row in rows if row.source}
        if manual:
            references.add(manual)
        peers = SourceLine.objects.filter(
            batch__publisher=batch.publisher,
            batch__period=batch.period,
            batch__simulation=batch.simulation,
            source__in=references,
        ).values_list(
            "source", "external_id", "region", "sold_at", "net_minor", "batch__currency"
        )
        self.signatures = defaultdict(set)
        for ref, *fields in peers:
            self.signatures[ref].add(tuple(fields))
        self.posted = {
            p.source_key: signature(p.line, p.line.batch.currency)
            for p in Posting.objects.filter(
                source_key__in=[key(batch, r) for r in references]
            ).select_related("line__batch")
        }
        self.intervals = defaultdict(list)
        self.unverified = set()
        candidates = Submission.objects.filter(
            publisher__name=batch.publisher,
            publisher__platform="huawei",
            external_id__in={r.external_id for r in rows},
            state__in=["live", "withdrawn", "replaced", "reviewing"],
        ).select_related("listing", "snapshot", "publisher")
        for sub in candidates:
            group = (sub.external_id, sub.listing.region)
            if sub.channel_start is None or (
                sub.state != "live" and not sub.channel_end
            ):
                self.unverified.add(group)
            else:
                self.intervals[group].append(sub)

    def match(self, row, reference):
        batch = self.batch
        if reference:
            fields = signature(row, batch.currency)
            old = self.posted.get(key(batch, reference))
            if self.signatures[reference] - {fields} or (old and old != fields):
                return None, "同一来源数据不一致"
            if old:
                return None, "重复"
        if row.net_minor <= 0:
            return None, "退款或零金额待核对"
        if not row.sold_at:
            return None, "缺少销售时间，请提供拆分依据"
        group = (row.external_id, row.region)
        if group in self.unverified:
            return None, "渠道时间待核验"
        matches = [
            sub
            for sub in self.intervals[group]
            if sub.channel_start <= row.sold_at
            and (not sub.channel_end or sub.channel_end > row.sold_at)
        ]
        if len(matches) != 1:
            return None, "无唯一生效版本"
        sub = matches[0]
        d = document(sub.snapshot)
        if (
            sub.publisher.user_id != batch.author_id
            or d["currency"] != batch.currency
            or not d["price_minor"]
            or sha(bytes(sub.snapshot.document)) != sub.snapshot.digest
        ):
            return None, "发行人、币种或快照不符"
        if not reference:
            return sub, "缺少行号，人工查重后指定编号"
        return sub, "可入账"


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
        raise Conflict("分配金额不平")
    return values


def preview(b, user):
    lines = []
    total = posted = duplicates = 0
    rows = list(
        b.lines.select_related("posting__submission__snapshot").order_by("number")
    )
    context = Reconciliation(b, rows)
    seen = set()
    for row in rows:
        total += row.net_minor
        if hasattr(row, "posting"):
            sub, status = row.posting.submission, "已入账"
            posted += row.net_minor
        elif row.held:
            sub, status = None, "已暂缓"
        else:
            sub, status = context.match(row, row.source)
            if row.source and row.source in seen and status == "可入账":
                sub, status = None, "重复"
            if status == "重复":
                duplicates += row.net_minor
        if not row.held:
            seen.add(row.source)
        lines.append(
            {
                "id": uid(row),
                "number": row.number,
                "source": row.source,
                "external_id": row.external_id,
                "region": row.region,
                "sold_at": row.sold_at,
                "net_minor": row.net_minor,
                "status": status,
                "reason": row.reason,
                "snapshot": uid(sub.snapshot) if sub else None,
                "version": document(sub.snapshot)["version"] if sub else "",
                "reference": row.posting.reference if hasattr(row, "posting") else "",
            }
        )
    return {
        "id": uid(b),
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
    publisher = s.CharField(max_length=100)
    period = s.RegexField(r"^[0-9]{4}-(0[1-9]|1[0-2])$")
    currency = s.RegexField(r"^[A-Z]{3}$")
    simulation = s.BooleanField()
    csv = s.CharField(trim_whitespace=False, max_length=400000)

    def to_internal_value(self, data):
        # HTML checkboxes default to false in DRF when omitted.
        if not hasattr(data, "get") or type(data.get("simulation")) is not bool:
            raise s.ValidationError(
                {"simulation": "须明确指定模拟或正式账本（JSON 布尔值）"}
            )
        return super().to_internal_value(data)


@api_view(["GET", "POST"])
@transaction.atomic
def imports(request):
    names = identities(request.user)
    if request.method == "GET":
        qs = Batch.objects.order_by("-id")
        if not reviewer(request.user):
            qs = qs.filter(author=request.user)
        return Response(
            {
                "publishers": names,
                "header": HEADER,
                "batches": [
                    {
                        "id": uid(b),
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
    if data["publisher"] not in names:
        raise PermissionDenied()
    raw = data.pop("csv")
    rows = parse(raw, data["period"])
    PublisherLock.acquire(data["publisher"])
    batch, new = Batch.objects.get_or_create(
        **data,
        file_hash=sha(raw.encode()),
        defaults={"author": request.user, "digest": ""},
    )
    if batch.author != request.user:
        raise Conflict("该文件已由其他发行人导入")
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
            raise s.ValidationError("恢复复核与入账须分开操作")
        return data


@api_view(["POST"])
@transaction.atomic
def review(request, id):
    b = get_object_or_404(Batch.objects.select_for_update(), public_id=id)
    if not reviewer(request.user) or b.author == request.user:
        raise PermissionDenied("需由独立复核员确认")
    data = validate(Decision, request)
    PublisherLock.acquire(b.publisher)
    rows = list(b.lines.order_by("number"))
    if (
        b.file_hash != data["file_hash"]
        or b.digest != data["digest"]
        or digest(b, rows) != b.digest
    ):
        raise Conflict("报表或解析摘要不符")
    row = get_object_or_404(b.lines.select_for_update(), public_id=data["line"])
    if hasattr(row, "posting"):
        return Response(preview(b, request.user))
    if data["resume"]:
        if not row.held:
            raise Conflict("该行未暂缓")
        row.held = False
        audit(request, "finance.resume", uid(row))
    elif row.held:
        raise Conflict("该行已暂缓，请先恢复复核")
    elif data["accept"]:
        reference = row.source or data["reference"]
        sub, status = Reconciliation(b, [row], reference).match(row, reference)
        if status != "可入账" or uid(sub.snapshot) != str(data["snapshot"]):
            raise Conflict("请重新核对来源与生效版本 · " + status)
        try:
            with transaction.atomic():
                post = Posting.objects.create(
                    line=row,
                    reference=reference,
                    source_key=key(b, reference),
                    submission=sub,
                )
        except IntegrityError:
            raise Conflict("来源已入账，请刷新")
        values = distribute(row.net_minor, document(sub.snapshot))
        Allocation.objects.bulk_create(
            [Allocation(posting=post, party=k, amount=v) for k, v in values.items()]
        )
        audit(request, "finance.post", uid(post))
    else:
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
        .select_related("posting__line__batch", "posting__submission__snapshot")
        .order_by("-id")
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
                "fee": (post.line.net_minor * d["fee_bps"] + 5000) // 10000,
                "bps": next(
                    x["bps"] for x in d["authors"] if x["id"] == uid(request.user)
                ),
                "amount": a.amount,
            }
        )
    return Response({"simulation": simulation, "groups": list(groups.values())})
