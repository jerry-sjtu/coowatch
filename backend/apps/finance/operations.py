import base64
from datetime import timedelta
from io import BytesIO

from django.db import transaction
from django.db.models import Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.timezone import now
from PIL import Image, ImageOps
from rest_framework import serializers as s
from rest_framework.decorators import api_view
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from apps.accounts.views import audit
from apps.catalog.models import PublisherLock
from apps.catalog.publishing import document, operator
from apps.projects.models import Project
from apps.studio.design import sha, uid
from config.api import Conflict, validate, write_once

from .conflicts import blocked_sales
from .models import (
    Allocation,
    Dispute,
    Interview,
    PlayLedgerEntry,
    PlaySplit,
    Posting,
    Settlement,
    SettlementEvent,
)
from .views import reviewer


class Case(s.Serializer):
    evidence = s.CharField(max_length=500)


@api_view(["POST"])
@transaction.atomic
def dispute(request, id):
    project = get_object_or_404(Project.objects.select_for_update(), public_id=id)
    if (
        not operator(request.user)
        and not project.member_set.filter(user=request.user).exists()
    ):
        raise PermissionDenied()
    data = validate(Case, request)
    item = write_once(
        request,
        Dispute,
        lambda: Dispute.objects.create(project=project, author=request.user, **data),
    )
    return Response({"id": uid(item)})


@api_view(["POST"])
@transaction.atomic
def resolve(request, id):
    if not operator(request.user):
        raise PermissionDenied()
    case = get_object_or_404(Dispute, public_id=id)
    Project.objects.select_for_update().get(pk=case.project_id)
    case.refresh_from_db()
    if (
        case.author == request.user
        or case.project.member_set.filter(user=request.user).exists()
    ):
        raise PermissionDenied("Must be handled by a reviewer outside the project")
    if case.closed:
        raise Conflict("Case already closed")
    case.resolution = validate(Case, request)["evidence"]
    case.closed = now()
    case.resolver = request.user
    case.save()
    audit(request, "dispute.resolve", uid(case))
    return Response({"closed": True})


def recipient(user, party):
    return uid(user) == party or (
        party == "platform" and operator(user, "finance.confirm_platform")
    )


def ledger(user):
    parties = [uid(user)]
    if recipient(user, "platform"):
        parties.append("platform")
    return Allocation.objects.filter(
        Q(party__in=parties)
        | Q(
            posting__line__batch__author=user, posting__submission__publisher__user=user
        ),
        posting__line__batch__simulation=False,
        posting__original=None,
        amount__gt=0,
    )


@api_view(["GET"])
def operations(request):
    user = request.user
    projects = (
        Project.objects.all()
        if operator(user) or reviewer(user)
        else Project.objects.filter(member__user=user)
    )
    cases = (
        Dispute.objects.all()
        if operator(user)
        else Dispute.objects.filter(project__member__user=user)
    )
    frozen = set(
        Dispute.objects.filter(closed=None).values_list("project_id", flat=True)
    )
    entries = []
    rows = (
        ledger(user)
        .annotate(delta=Sum("refunds__amount"))
        .select_related(
            "posting__line__batch",
            "posting__submission__snapshot",
            "posting__submission__publisher__project",
            "settlement",
        )
        .defer("settlement__proof")
        .order_by("-id")
    )
    blocked = blocked_sales(a.posting for a in rows)
    for a in rows:
        post = a.posting
        batch = post.line.batch
        project = post.submission.publisher.project
        terms = document(post.submission.snapshot)
        payment = getattr(a, "settlement", None)
        refund_window_ends = (
            post.line.sold_at + timedelta(hours=48)
            if batch.template == "garmin-v1" and post.line.sold_at
            else None
        )
        in_refund_window = bool(refund_window_ends and now() < refund_window_ends)
        entries.append(
            dict(
                id=uid(a),
                project=project.name,
                payer=batch.publisher,
                period=batch.period,
                currency=batch.currency,
                party=a.party,
                name=next(
                    (x["name"] for x in terms["authors"] if x["id"] == a.party), "Platform"
                ),
                due=a.amount + (a.delta or 0),
                paid=payment.amount if payment and payment.paid else 0,
                state=payment.state if payment else "confirmed",
                frozen=project.pk in frozen,
                conflict=post.pk in blocked,
                authorized=payment.amount if payment else None,
                can_pay=batch.author_id == user.pk == post.submission.publisher.user_id,
                can_receive=recipient(user, a.party),
                posting=uid(post),
                source=post.reference,
                batch=uid(batch),
                snapshot=uid(post.submission.snapshot),
                digest=payment.digest if payment else "",
                paid_at=payment.paid if payment else None,
                received_at=payment.received if payment else None,
                refund_window_ends=refund_window_ends,
                in_refund_window=in_refund_window,
            )
        )
    play_parties = [uid(user)]
    if recipient(user, "platform"):
        play_parties.append("platform")
    play_qs = (
        PlaySplit.objects.filter(party__in=play_parties, entry__original=None)
        .annotate(delta=Sum("reversals__amount"))
        .select_related(
            "entry__submission__publisher__project",
            "entry__submission__snapshot",
            "submission__publisher__project",
            "submission__snapshot",
        )
        .order_by("-id")
    )
    play_entries = []
    for ps in play_qs:
        entry = ps.entry
        sub = ps.submission or entry.submission
        project = sub.publisher.project if sub else None
        terms = document(sub.snapshot) if sub else None
        due = ps.amount + (ps.delta or 0)
        play_entries.append(
            dict(
                id=uid(ps),
                entry=uid(entry),
                order_id=entry.order_id,
                purchase_type=entry.purchase_type,
                project=project.name if project else "Subscription Pool",
                payer="Google Play",
                period=entry.period,
                currency=entry.currency,
                party=ps.party,
                name="Platform"
                if ps.party == "platform"
                else (
                    next(
                        (x["name"] for x in terms["authors"] if x["id"] == ps.party),
                        "",
                    )
                    if terms
                    else ""
                ),
                bps=ps.bps,
                gross=entry.gross_minor,
                store_fee=entry.store_fee_minor,
                net=entry.net_minor,
                due=due,
                state="reversed" if due == 0 and ps.delta else "confirmed",
                frozen=bool(project and project.pk in frozen),
                submission=uid(sub),
                snapshot=uid(sub.snapshot) if sub else None,
            )
        )
    unsettled_pool = {}
    if operator(user) or reviewer(user) or recipient(user, "platform"):
        for row in (
            PlayLedgerEntry.objects.filter(
                entry_type="sale",
                purchase_type="subscription",
                pool_settled=False,
                creator_pool_minor__gt=0,
            )
            .values("period", "currency")
            .annotate(total=Sum("creator_pool_minor"))
            .order_by("period", "currency")
        ):
            unsettled_pool[f"{row['period']}/{row['currency']}"] = row["total"]
    return Response(
        dict(
            entries=entries,
            play_entries=play_entries,
            play_summary={"unsettled_pool": unsettled_pool},
            review=reviewer(user),
            projects=[
                dict(id=uid(p), name=p.name, frozen=p.pk in frozen) for p in projects
            ],
            cases=[
                dict(
                    id=uid(c),
                    project=c.project.name,
                    evidence=c.evidence,
                    created=c.created,
                    closed=c.closed,
                    resolution=c.resolution,
                    can_close=operator(user)
                    and c.author_id != user.pk
                    and not c.project.member_set.filter(user=user).exists(),
                )
                for c in cases.select_related("project").order_by("-id")
            ],
        )
    )


class Payment(s.Serializer):
    action = s.ChoiceField(
        choices=["prepare", "pay", "receive", "confirm_paid", "confirm_unpaid"]
    )
    amount = s.IntegerField(min_value=1)
    reason = s.CharField(max_length=300, required=False)
    proof = s.CharField(max_length=1400000, required=False)


def proof_bytes(data):
    try:
        raw = base64.b64decode(data, validate=True)
        with Image.open(BytesIO(raw), formats=["JPEG", "PNG"]) as image:
            if image.width * image.height > 6000000:
                raise ValueError
            image.load()
            with ImageOps.exif_transpose(image) as oriented:
                oriented.info.clear()
                output = BytesIO()
                oriented.convert("RGB").save(output, "JPEG", quality=90)
            if output.tell() > 2000000:
                raise ValueError
            return output.getvalue()
    except (ValueError, OSError, Image.DecompressionBombError):
        raise s.ValidationError("Please upload a clear redacted JPEG or PNG proof (max 6 MP)")


@api_view(["POST"])
@transaction.atomic
def payment(request, id):
    data = validate(Payment, request)
    a = get_object_or_404(ledger(request.user), public_id=id)
    project = Project.objects.select_for_update().get(
        pk=a.posting.submission.publisher.project_id
    )
    # Same issuer lock and ordering as imports and reversals.
    PublisherLock.acquire(a.posting.line.batch.publisher)
    post = Posting.objects.select_for_update().get(pk=a.posting_id)
    a = Allocation.objects.select_for_update().get(pk=a.pk)
    action = data["action"]
    if action == "receive":
        if not recipient(request.user, a.party):
            raise PermissionDenied()
    elif not (
        post.line.batch.author_id
        == request.user.pk
        == post.submission.publisher.user_id
    ):
        raise PermissionDenied()

    def transition():
        if project.frozen:
            raise Conflict("Settlement paused due to active ownership dispute")
        if blocked_sales([post]):
            raise Conflict("Source conflict or hold active; resolve via independent review first")
        if (
            action in ("prepare", "pay", "confirm_paid")
            and post.line.batch.template == "garmin-v1"
            and post.line.sold_at
            and now() < post.line.sold_at + timedelta(hours=48)
        ):
            raise Conflict(
                "Sale is within Garmin's 48-hour refund window; settlement unlocks after 48 hours"
            )
        record = Settlement.objects.select_for_update().filter(allocation=a).first()
        due = a.amount + (a.refunds.aggregate(total=Sum("amount"))["total"] or 0)
        amount = data["amount"]
        if action == "prepare":
            if amount != due or (record and record.state != "void"):
                raise Conflict("Please re-verify amount and settlement state")
            record = record or Settlement(allocation=a)
            record.amount = amount
            record.state = "pending"
        else:
            expected = {
                "pay": "pending",
                "receive": "paid",
                "confirm_paid": "reconcile",
                "confirm_unpaid": "reconcile",
            }
            if (
                not record
                or record.state != expected[action]
                or record.amount != amount
            ):
                raise Conflict("Amount or settlement state changed; please refresh")
            if action == "receive":
                record.state = "received"
                record.received = now()
            elif action == "confirm_unpaid":
                if not data.get("reason"):
                    raise s.ValidationError("Please provide verification evidence confirming no transfer occurred")
                record.state = "void"
            else:
                if action == "pay" and amount != due:
                    raise Conflict("Amount changed; please re-verify")
                record.proof = proof_bytes(data.get("proof", ""))
                record.digest = sha(record.proof)
                record.state = "paid"
                record.paid = now()
        record.save()
        audit(request, "settlement." + action, uid(record))
        return SettlementEvent.objects.create(
            settlement=record,
            actor=request.user,
            action=action,
            amount=amount,
            state=record.state,
            reason=data.get("reason", ""),
        )

    event = write_once(request, SettlementEvent, transition)
    return Response({"state": event.state})


@api_view(["GET"])
def proof(request, id):
    a = get_object_or_404(ledger(request.user), public_id=id)
    record = get_object_or_404(Settlement, allocation=a, paid__isnull=False)
    content = bytes(record.proof)
    if sha(content) != record.digest:
        raise Conflict("Proof digest mismatch")
    return HttpResponse(content, content_type="image/jpeg")


class InterviewForm(s.Serializer):
    participant = s.UUIDField()
    notes = s.CharField(max_length=500)
    currency = s.RegexField(r"^[A-Z]{3}$")
    generation = s.IntegerField(min_value=0, max_value=2147483647)
    storage = s.IntegerField(min_value=0, max_value=2147483647)
    support = s.IntegerField(min_value=0, max_value=2147483647)
    adaptation = s.IntegerField(min_value=0, max_value=2147483647)


@api_view(["POST"])
@transaction.atomic
def interview(request, id):
    if not reviewer(request.user):
        raise PermissionDenied()
    project = get_object_or_404(Project.objects.select_for_update(), public_id=id)
    data = validate(InterviewForm, request)
    person = get_object_or_404(
        project.member_set, user__public_id=data.pop("participant")
    )
    item = write_once(
        request,
        Interview,
        lambda: Interview.objects.create(
            project=project, author=request.user, participant=person.user, **data
        ),
    )
    return Response({"id": uid(item)})
