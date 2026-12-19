"""The public listing clock and the channel's settlement clock are independent."""

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_naive, now
from rest_framework import serializers as s
from rest_framework.decorators import api_view
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from apps.accounts.views import audit
from apps.projects.models import Project
from apps.studio.design import uid
from apps.studio.models import Variant
from config.api import Conflict, validate

from .models import PublisherLock, Submission


class ChannelTime(s.DateTimeField):
    def to_internal_value(self, value):
        try:
            date = parse_datetime(value) if isinstance(value, str) else None
        except (ValueError, OverflowError):
            date = None
        if not date or is_naive(date) or date > now():
            raise s.ValidationError("Please provide a past channel timestamp with timezone")
        return super().to_internal_value(value)


def check_interval(sub, start, end):
    if not start or (end and end <= start):
        raise Conflict("Please verify channel start and end timestamps")
    others = Submission.objects.filter(
        publisher__platform=sub.publisher.platform,
        publisher__name=sub.publisher.name,
        external_id=sub.external_id,
        listing__region=sub.listing.region,
        channel_start__isnull=False,
    ).exclude(pk=sub.pk)
    if end:
        others = others.filter(channel_start__lt=end)
    if others.filter(Q(channel_end__isnull=True) | Q(channel_end__gt=start)).exists():
        raise Conflict("Channel active period overlaps with an existing record")
    posted = sub.posting_set.filter(line__batch__simulation=False)
    if posted.filter(line__sold_at__lt=start).exists() or (
        end and posted.filter(line__sold_at__gte=end).exists()
    ):
        raise Conflict("This interval would alter attribution for already posted sales; review the ledger first")


def activate(sub, listing, data):
    """Caller must hold Project -> Variant -> sorted PublisherLock(s)."""
    start = data.get("channel_start")
    if not start:
        raise s.ValidationError("Channel start time is required for Huawei releases")
    old = listing.live
    if old:
        if not old.channel_start:
            raise Conflict("Please backfill the channel period for the previous release first")
        end = data.get("previous_end")
        if not end and (
            old.external_id != sub.external_id
            or old.publisher.name != sub.publisher.name
        ):
            raise s.ValidationError("Channel item ID or publisher changed; provide the previous release end time")
        end = end or start
        if end > start:
            raise Conflict("Previous release end time is later than the new release start time")
        check_interval(old, old.channel_start, end)
        old.channel_end = end
        old.save(update_fields=["channel_end"])
    check_interval(sub, start, None)
    sub.channel_start = start
    sub.channel_proof = data["reason"]


class Confirmation(s.Serializer):
    channel_start = ChannelTime(required=False)
    channel_end = ChannelTime(required=False)
    reason = s.CharField(max_length=500)


@api_view(["POST"])
@transaction.atomic
def confirm(request, id):
    """Backfill legacy evidence or confirm an external takedown after site withdrawal."""
    if not request.user.is_staff or not request.user.has_perm(
        "catalog.verify_submission"
    ):
        raise PermissionDenied()
    data = validate(Confirmation, request)
    ref = get_object_or_404(
        Submission.objects.select_related("listing__variant", "publisher"),
        public_id=id,
        start__isnull=False,
    )
    if ref.publisher.user_id == request.user.pk or ref.publisher.platform not in (
        "huawei",
        "garmin",
    ):
        raise PermissionDenied()
    v = ref.listing.variant
    Project.objects.select_for_update().get(pk=v.project_id)
    Variant.objects.select_for_update().get(pk=v.pk)
    PublisherLock.acquire(ref.publisher.name)
    sub = get_object_or_404(
        Submission.objects.select_for_update().select_related("listing", "publisher"),
        pk=ref.pk,
        start__isnull=False,
    )
    if sub.publisher.user_id == request.user.pk or sub.publisher.platform not in (
        "huawei",
        "garmin",
    ):
        raise PermissionDenied()
    start = data.get("channel_start", sub.channel_start)
    end = data.get("channel_end")
    if (
        sub.channel_end
        or (sub.channel_start and start != sub.channel_start)
        or (sub.state == "live" and sub.channel_start)
    ):
        raise Conflict("Verified timestamps cannot be overwritten")
    if (sub.state == "live") != (end is None):
        raise Conflict("Historical releases require a channel end time; withdraw live releases first")
    check_interval(sub, start, end)
    sub.channel_start = start
    sub.channel_end = end
    sub.channel_proof = data["reason"]
    sub.save(update_fields=["channel_start", "channel_end", "channel_proof"])
    audit(request, "release.channel_confirm", uid(sub))
    return Response({"id": uid(sub)})
