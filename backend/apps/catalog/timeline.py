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
            raise s.ValidationError("请填写已发生且带时区的渠道时间")
        return super().to_internal_value(value)


def check_interval(sub, start, end):
    if not start or (end and end <= start):
        raise Conflict("请核对渠道生效与结束时间")
    others = Submission.objects.filter(
        publisher__platform="huawei",
        publisher__name=sub.publisher.name,
        external_id=sub.external_id,
        listing__region=sub.listing.region,
        channel_start__isnull=False,
    ).exclude(pk=sub.pk)
    if end:
        others = others.filter(channel_start__lt=end)
    if others.filter(Q(channel_end__isnull=True) | Q(channel_end__gt=start)).exists():
        raise Conflict("渠道生效区间重叠，请核对历史记录")
    posted = sub.posting_set.filter(line__batch__simulation=False)
    if posted.filter(line__sold_at__lt=start).exists() or (
        end and posted.filter(line__sold_at__gte=end).exists()
    ):
        raise Conflict("此区间将改变已入账销售的归属，请先核对原账")


def activate(sub, listing, data):
    """Caller must hold Project -> Variant -> sorted PublisherLock(s)."""
    start = data.get("channel_start")
    if not start:
        raise s.ValidationError("华为上线须提供渠道实际生效时间")
    old = listing.live
    if old:
        if not old.channel_start:
            raise Conflict("请先补录原版本的渠道时间")
        end = data.get("previous_end")
        if not end and (
            old.external_id != sub.external_id
            or old.publisher.name != sub.publisher.name
        ):
            raise s.ValidationError("渠道作品或主体变化，须提供旧版实际结束时间")
        end = end or start
        if end > start:
            raise Conflict("原版本结束时间晚于新版本生效时间")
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
    if ref.publisher.user_id == request.user.pk or ref.publisher.platform != "huawei":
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
    if sub.publisher.user_id == request.user.pk or sub.publisher.platform != "huawei":
        raise PermissionDenied()
    start = data.get("channel_start", sub.channel_start)
    end = data.get("channel_end")
    if (
        sub.channel_end
        or (sub.channel_start and start != sub.channel_start)
        or (sub.state == "live" and sub.channel_start)
    ):
        raise Conflict("已核验的时间不可覆盖")
    if (sub.state == "live") != (end is None):
        raise Conflict("历史版本须填写渠道结束时间，在线版请先撤回")
    check_interval(sub, start, end)
    sub.channel_start = start
    sub.channel_end = end
    sub.channel_proof = data["reason"]
    sub.save(update_fields=["channel_start", "channel_end", "channel_proof"])
    audit(request, "release.channel_confirm", uid(sub))
    return Response({"id": uid(sub)})
