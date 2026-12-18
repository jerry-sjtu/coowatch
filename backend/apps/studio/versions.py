from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers as s
from rest_framework.decorators import api_view
from rest_framework.exceptions import APIException, PermissionDenied
from rest_framework.response import Response

from apps.accounts.views import audit
from apps.releases.views import allowed
from config.api import Conflict, membership, validate, write_once

from .collaboration import owner
from .design import canonical, check_usage, merge, sha, template, uid, validate_design
from .models import Comment, Draft, Proposal, Reference, Revision, Snapshot, Variant


class Stale(APIException):
    status_code = 412
    default_code = "stale_draft"
    default_detail = "Draft was updated in another window; compare and restore local changes first"


def lock_variant(request, item):
    member = membership(request, item.project.public_id, True)
    allowed(item.platform)
    return member, Variant.objects.select_for_update().get(pk=item.pk)


def invalidate(variant):
    if variant.current_id:
        Snapshot.objects.filter(pk=variant.current_id).update(state="superseded")
        variant.current = None
        variant.save(update_fields=["current"])


def check_tag(request, draft):
    if request.headers.get("If-Match") != f'"{draft.etag}"':
        raise Stale()


def draft_info(draft):
    return {
        "id": uid(draft),
        "etag": draft.etag,
        "cff": draft.cff,
        "base": uid(draft.base),
        "source": uid(draft.source),
    }


def own_draft(request, id):
    d = get_object_or_404(Draft, public_id=id, author=request.user)
    member, variant = lock_variant(request, d.variant)
    return member, variant, Draft.objects.select_for_update().get(pk=d.pk)


def set_draft(draft, cff, base, source=None):
    draft.base = base
    draft.source = source
    draft.cff = cff
    draft.etag += 1
    draft.save()


class Save(s.Serializer):
    cff = s.JSONField()
    base = s.UUIDField(allow_null=True)
    source = s.UUIDField(allow_null=True, required=False)


@api_view(["PUT"])
@transaction.atomic
def save(request, id):
    _, variant, draft = own_draft(request, id)
    check_tag(request, draft)
    data = validate(Save, request)
    base = (
        get_object_or_404(Revision, variant=variant, public_id=data["base"], main=True)
        if data["base"]
        else None
    )
    source = (
        get_object_or_404(
            Revision,
            variant__project=variant.project,
            public_id=data["source"],
            main=True,
        )
        if data.get("source")
        else None
    )
    assets = validate_design(variant, data["cff"])
    check_usage(variant, data["cff"], assets, request.user, base, source)
    set_draft(draft, data["cff"], base, source)
    audit(request, "preview.saved", uid(variant.project))
    return Response(draft_info(draft), headers={"ETag": f'"{draft.etag}"'})


def revision(variant, user, cff, parent, *, main, note, source=None, minutes=0):
    assets = validate_design(variant, cff)
    check_usage(variant, cff, assets, user, parent, source)
    variant.seq += 1
    item = Revision.objects.create(
        variant=variant,
        author=user,
        seq=variant.seq,
        parent=parent,
        main=main,
        source=source,
        cff=cff,
        digest=sha(canonical(cff)),
        note=note,
        minutes=minutes,
    )
    contributors = {user.pk}
    for previous in (parent, source):
        if previous:
            contributors.update(previous.contributors.values_list("pk", flat=True))
    for layer, asset in assets.items():
        Reference.objects.create(revision=item, asset=asset, layer=layer)
        contributors.add(asset.author_id)
    item.contributors.add(*contributors)
    if main:
        invalidate(variant)
        variant.head = item
    variant.save()
    return item


class Submit(s.Serializer):
    note = s.CharField(max_length=300)
    minutes = s.IntegerField(min_value=0, max_value=100000, default=0)


@api_view(["POST"])
@transaction.atomic
def commit(request, id, propose=False):
    member, variant, draft = own_draft(request, id)
    if not propose:
        owner(member)
    data = validate(Submit, request)

    def create():
        check_tag(request, draft)
        if not propose and draft.base_id != variant.head_id:
            raise Conflict("Mainline changed; submit your draft as a proposal instead", code="head_changed")
        if propose and not variant.head_id:
            raise Conflict("Owner must save the initial version first")
        if draft.base and draft.base.cff == draft.cff:
            raise Conflict("Draft is identical to the base version")
        item = revision(
            variant,
            request.user,
            draft.cff,
            draft.base,
            main=not propose,
            source=draft.source,
            **data,
        )
        if propose:
            return Proposal.objects.create(author=request.user, revision=item)
        set_draft(draft, item.cff, item)
        return item

    item = write_once(request, Proposal if propose else Revision, create)
    return Response({"id": uid(item), "draft": draft_info(draft)}, 201)


class Decision(s.Serializer):
    expected_head = s.UUIDField()
    choices = s.DictField(
        child=s.ChoiceField(choices=("main", "proposal")), default=dict
    )


def compare(variant, proposal, choices):
    proposed = proposal.revision
    base = proposed.parent.cff if proposed.parent_id else template(variant.platform)
    return merge(base, variant.head.cff, proposed.cff, choices)


@api_view(["POST"])
@transaction.atomic
def decide(request, id, reject=False):
    proposal = get_object_or_404(Proposal, public_id=id)
    member, variant = lock_variant(request, proposal.revision.variant)
    owner(member)
    proposal = Proposal.objects.select_for_update().get(pk=proposal.pk)
    if reject:
        if proposal.state == "merged":
            raise Conflict("Proposal has already been merged")
        proposal.state = "rejected"
        proposal.save()
        audit(request, "proposal.reject", uid(proposal))
        return Response({"ok": True})
    data = validate(Decision, request)
    merged, conflicts = compare(variant, proposal, data["choices"])
    if proposal.state == "open" and (
        variant.head.public_id != data["expected_head"] or conflicts
    ):
        return Response(
            {
                "code": "HEAD_CHANGED",
                "message": "Mainline changed or conflicts exist; please compare again",
                "request_id": request.request_id,
                "details": {
                    "current_head": uid(variant.head),
                    "conflicting_layer_ids": conflicts,
                },
            },
            409,
        )

    def create():
        if proposal.state != "open":
            raise Conflict("Proposal has already been handled")
        if merged == variant.head.cff:
            raise Conflict("No changes kept; reject or choose again")
        if proposal.revision.comment_set.filter(blocking=True, resolved=False).exists():
            raise Conflict("Resolve blocking comments on the proposal first")
        item = revision(
            variant,
            request.user,
            merged,
            variant.head,
            main=True,
            source=proposal.revision,
            note="Merged · " + proposal.revision.note[:290],
        )
        proposal.state = "merged"
        proposal.decision = item
        proposal.save()
        return item

    return Response({"id": uid(write_once(request, Revision, create))})


@api_view(["POST"])
@transaction.atomic
def rollback(request, id):
    target = get_object_or_404(Revision, public_id=id, main=True)
    member, variant = lock_variant(request, target.variant)
    owner(member)
    data = validate(Decision, request)

    def create():
        if data["expected_head"] != variant.head.public_id:
            raise Conflict("Mainline changed", code="head_changed")
        return revision(
            variant,
            request.user,
            target.cff,
            variant.head,
            main=True,
            source=target,
            note=f"Rolled back to v{target.seq}",
        )

    return Response({"id": uid(write_once(request, Revision, create))})


class Feedback(s.Serializer):
    layer = s.CharField(max_length=48)
    position = s.ListField(
        child=s.FloatField(min_value=0, max_value=1), min_length=2, max_length=2
    )
    body = s.CharField(max_length=1000)
    blocking = s.BooleanField(default=False)


@api_view(["POST"])
@transaction.atomic
def comment(request, id):
    item = get_object_or_404(Revision, public_id=id)
    _, variant = lock_variant(request, item.variant)
    data = validate(Feedback, request)
    if data["layer"] not in {l["id"] for l in item.cff["layers"]} | {"$canvas"}:
        raise s.ValidationError("Layer does not exist")

    def create():
        if data["blocking"] and item.main:
            invalidate(variant)
        return Comment.objects.create(author=request.user, revision=item, **data)

    return Response({"id": uid(write_once(request, Comment, create))}, 201)


@api_view(["POST"])
@transaction.atomic
def resolve(request, id):
    item = get_object_or_404(Comment, public_id=id)
    member, _ = lock_variant(request, item.revision.variant)
    if member.role != "owner" and item.author != request.user:
        raise PermissionDenied()
    item.resolved = True
    item.save()
    audit(request, "comment.resolve", uid(item))
    return Response({"ok": True})
