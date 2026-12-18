from collections import defaultdict
from datetime import datetime, timedelta

from django.db.models import Count, F, Prefetch, Sum
from django.utils.timezone import now
from rest_framework.decorators import api_view
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from apps.accounts.models import Audit
from apps.catalog.models import Submission
from apps.catalog.public import active
from apps.catalog.publishing import document, eligible
from apps.projects.models import Project
from apps.releases.models import DeviceTest
from apps.studio.design import uid
from apps.studio.models import Proposal, Reference, Revision, Signer

from .models import Interview, Observation, Posting, Settlement
from .views import SETTLEMENT_ZONE, period_of, reviewer


def collaborative_snapshots(ids):
    return set(
        Signer.objects.filter(
            snapshot_id__in=ids,
            signed_at__isnull=False,
            digest=F("snapshot__digest"),
            user_id=F("snapshot__inspection__revision__contributors"),
        )
        .values("snapshot_id")
        .annotate(n=Count("user_id", distinct=True))
        .filter(n__gte=2)
        .values_list("snapshot_id", flat=True)
    )


def live_submissions():
    return list(
        active()
        .select_related("publisher__project", "snapshot__inspection__revision")
        .prefetch_related(
            Prefetch("publisher__project__dispute_set", to_attr="report_disputes"),
            Prefetch("publisher__project__member_set", to_attr="report_members"),
            Prefetch(
                "snapshot__inspection__release__tests",
                queryset=DeviceTest.objects.select_related("photo").order_by(
                    "-tested_at", "-id"
                ),
                to_attr="report_tests",
            ),
            Prefetch(
                "snapshot__signer_set",
                queryset=Signer.objects.select_related("user"),
                to_attr="report_signers",
            ),
            Prefetch(
                "snapshot__inspection__revision__reference_set",
                queryset=Reference.objects.select_related("asset__license"),
                to_attr="report_refs",
            ),
        )
    )


@api_view(["GET"])
def metrics(request):
    if not reviewer(request.user):
        raise PermissionDenied()
    month = request.GET.get("period", period_of(now()))
    try:
        start = datetime.strptime(month, "%Y-%m").replace(tzinfo=SETTLEMENT_ZONE)
        end = (start + timedelta(days=32)).replace(day=1)
    except (ValueError, OverflowError):
        raise ValidationError("Period must be in YYYY-MM format")
    window = dict(created__gte=start, created__lt=end)
    current = live_submissions()
    paid = set()
    orders = aggregates = unknown = 0
    income = defaultdict(int)
    rows = (
        Posting.objects.filter(line__batch__simulation=False, line__batch__period=month)
        .exclude(category__in=["internal", "self"])
        .select_related("submission__publisher", "line__batch", "original")
        .annotate(delta=Sum("refunds__line__net_minor"))
    )
    joint = collaborative_snapshots(
        {s.snapshot_id for s in current} | {r.submission.snapshot_id for r in rows}
    )
    live = {
        s.publisher.project_id
        for s in current
        if s.snapshot_id in joint and eligible(s.snapshot, s.publisher)
    }
    for row in rows:
        project = row.submission.publisher.project_id
        if row.original_id and row.original.category in ("internal", "self"):
            continue
        income[project, row.line.batch.currency] += row.line.net_minor
        if row.original_id or row.line.net_minor + (row.delta or 0) <= 0:
            continue
        if row.category == "unknown":
            unknown += 1
            continue
        orders += int(row.category == "order")
        aggregates += int(row.category == "aggregate")
        if row.submission.snapshot_id in joint:
            paid.add(project)
    devices = defaultdict(lambda: dict(views=0, starts=0, replies=0, success=0))
    for visit in Observation.objects.filter(**window).select_related(
        "submission__snapshot"
    ):
        d = document(visit.submission.snapshot)
        item = devices[d["platform"], d["device"]]
        item["views"] += 1
        item["starts"] += int(visit.started)
        item["replies"] += int(visit.success is not None)
        item["success"] += int(visit.success is True)
    first = {}
    saved = set()
    for actor, at, target in (
        Audit.objects.filter(action="projects.project.create", at__lt=end)
        .order_by("at", "pk")
        .values_list("actor_id", "at", "target")
    ):
        first.setdefault(actor, (at, target))
    cohort = {actor: info for actor, info in first.items() if info[0] >= start}
    previews = Audit.objects.filter(
        action="preview.saved", at__gte=start, at__lt=end + timedelta(days=1)
    ).values_list("actor_id", "at", "target")
    revisions = Revision.objects.filter(
        created__gte=start, created__lt=end + timedelta(days=1)
    ).values_list("author_id", "created", "variant__project__public_id")
    for events in (previews, revisions):
        for actor, at, target in events:
            if actor in cohort:
                created, project = cohort[actor]
                if project == str(target) and created <= at <= created + timedelta(
                    days=1
                ):
                    saved.add(actor)
    minutes = defaultdict(int)
    contributions = defaultdict(set)
    for revision in (
        Revision.objects.filter(main=True, **window)
        .prefetch_related("contributors")
        .select_related("variant")
    ):
        minutes[revision.variant.project_id] += revision.minutes
        for person in revision.contributors.all():
            if not person.is_staff:
                contributions[person.pk].add(revision.variant.project_id)
    notes = []
    costs = defaultdict(int)
    for i in (
        Interview.objects.filter(**window)
        .select_related("project", "participant")
        .order_by("-id")
    ):
        costs[i.project_id, i.currency] += (
            i.generation + i.storage + i.support + i.adaptation
        )
        notes.append(
            dict(
                project=i.project.name,
                person=i.participant.first_name,
                notes=i.notes,
                date=i.created,
            )
        )
    projects = list(Project.objects.prefetch_related("member_set__user"))
    released = Submission.objects.filter(start__gte=start, start__lt=end)
    return Response(
        dict(
            period=month,
            live=len(live),
            paid=len(paid),
            orders=orders,
            aggregate_rows=aggregates,
            unknown=unknown,
            submitted=Submission.objects.filter(**window)
            .values("publisher__project")
            .distinct()
            .count(),
            released=released.values("publisher__project").distinct().count(),
            received=Settlement.objects.filter(
                received__gte=start, received__lt=end
            ).count(),
            first=len(cohort),
            saved=len(saved),
            merged=Proposal.objects.filter(
                state="merged", decision__created__gte=start, decision__created__lt=end
            ).count(),
            invites=Audit.objects.filter(
                action="link.accept", at__gte=start, at__lt=end
            ).count(),
            contributors=len(contributions),
            repeat=sum(len(ids) > 1 for ids in contributions.values()),
            devices=[
                dict(platform=k, device=v, **stats) for (k, v), stats in devices.items()
            ],
            projects=[
                dict(
                    id=uid(p),
                    name=p.name,
                    people=[
                        dict(id=uid(m.user), name=m.user.first_name)
                        for m in p.member_set.all()
                    ],
                    minutes=minutes[p.pk],
                    money=[
                        dict(currency=c, net=income[p.pk, c], cost=costs[p.pk, c])
                        for pid, c in sorted(set(income) | set(costs))
                        if pid == p.pk
                    ],
                )
                for p in projects
            ],
            notes=notes,
        )
    )
