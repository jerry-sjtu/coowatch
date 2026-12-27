import hmac
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils.timezone import now
from rest_framework import serializers as s
from rest_framework.decorators import api_view
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from apps.accounts.models import User
from apps.accounts.views import audit
from apps.projects.models import Member, Project
from apps.releases.views import allowed
from config.api import Conflict, membership, validate, write_once

from .design import artwork, forbidden_remix, sha, transformed, uid
from .models import License, Link, Revision


def owner(member):
    if member.role != "owner":
        raise PermissionDenied("Only the project owner can perform this action")


def token(link):
    return hmac.new(
        settings.SECRET_KEY.encode(), b"studio-link:" + link.public_id.bytes, "sha256"
    ).hexdigest()


def shareable(revision):
    from django.db.models import Q

    return (
        not revision.variant.project.frozen
        and not forbidden_remix(revision)
        and not revision.reference_set.filter(
            Q(asset__license__isnull=True)
            | Q(asset__license__expires__lte=now())
            | ~Q(asset__state="ready")
        ).exists()
    )


def link_data(item):
    return {
        "id": uid(item),
        "name": item.recipient.first_name
        if item.recipient
        else f"Preview v{item.revision.seq}",
        "expires": item.expires,
        "active": not item.revoked and not item.accepted and now() < item.expires,
    }


class ProjectForm(s.Serializer):
    name = s.CharField(max_length=100)


@api_view(["POST"])
@transaction.atomic
def projects(request):
    data = validate(ProjectForm, request)
    User.objects.select_for_update().get(pk=request.user.pk)

    def create():
        project = Project.objects.create(name=data["name"], slug=uuid.uuid4().hex)
        Member.objects.create(project=project, user=request.user, role="owner")
        return project

    project = write_once(request, Project, create)
    membership(request, project.public_id)
    return Response({"id": uid(project)}, 201)


class LinkForm(s.Serializer):
    recipient = s.UUIDField(required=False)
    revision = s.UUIDField(required=False)

    def validate(self, data):
        if len(data) != 1:
            raise s.ValidationError("Specify an invited user or a read-only preview version")
        return data


@api_view(["POST"])
@transaction.atomic
def issue(request, id):
    member = membership(request, id, True)
    owner(member)
    project = member.project
    data = validate(LinkForm, request)

    def create():
        link = Link(
            project=project, author=request.user, expires=now() + timedelta(days=7)
        )
        if "recipient" in data:
            link.recipient = get_object_or_404(
                User, public_id=data["recipient"], is_active=True
            )
            if project.member_set.filter(user=link.recipient).exists():
                raise Conflict("User is already a project member")
            if not Revision.objects.filter(
                variant__project=project, main=True
            ).exists():
                raise Conflict("Please save the first version first")
        else:
            link.revision = get_object_or_404(
                Revision,
                public_id=data["revision"],
                variant__project=project,
                main=True,
            )
            allowed(link.revision.variant.platform)
            if not shareable(link.revision):
                raise Conflict("Cannot generate guest link with unlicensed or expired assets")
        link.token_hash = sha(token(link).encode())
        link.save()
        return link

    item = write_once(request, Link, create)
    return Response({**link_data(item), "token": token(item)}, 201)


@api_view(["POST"])
@transaction.atomic
def revoke(request, id):
    item = get_object_or_404(Link, public_id=id)
    owner(membership(request, item.project.public_id, True))
    item = Link.objects.select_for_update().get(pk=item.pk)
    if item.accepted:
        raise Conflict("Invitation has already been accepted")
    item.revoked = True
    item.save()
    audit(request, "link.revoke", uid(item))
    return Response({"ok": True})


class Accept(s.Serializer):
    token = s.RegexField(r"^[a-f0-9]{64}$")


@api_view(["POST"])
@transaction.atomic
def accept(request):
    data = validate(Accept, request)
    found = get_object_or_404(
        Link, recipient=request.user, token_hash=sha(data["token"].encode())
    )
    project = Project.objects.select_for_update().get(pk=found.project_id)
    item = Link.objects.select_for_update().get(pk=found.pk)
    if item.revoked or item.expires <= now() or item.accepted:
        raise Conflict("Invitation has already been used, revoked, or expired")
    Member.objects.get_or_create(
        project=project, user=request.user, defaults={"role": "creator"}
    )
    item.accepted = True
    item.save()
    audit(request, "link.accept", uid(item))
    return Response({"id": uid(project)})


class Rights(s.Serializer):
    commercial = s.BooleanField()
    remix = s.BooleanField()
    proof = s.CharField(max_length=300)
    region = s.CharField(max_length=64)
    expires = s.DateTimeField(required=False, allow_null=True)


@api_view(["POST"])
@transaction.atomic
def license_asset(request, id, asset_id):
    project = membership(request, id, True).project
    asset = get_object_or_404(artwork(project), public_id=asset_id, author=request.user)
    data = validate(Rights, request)

    def create():
        if License.objects.filter(asset=asset).exists():
            raise Conflict("License already registered; re-upload the asset to apply new terms")
        if not data["remix"]:
            refs = asset.reference_set.select_related("revision")
            if refs.values("revision__variant").distinct().count() > 1 or any(
                transformed(layer)
                for ref in refs
                for layer in ref.revision.cff["layers"]
                if layer["id"] == ref.layer.split("#", 1)[0]
            ):
                raise Conflict("An existing version already remixed this asset; re-upload and register license before use")
        return License.objects.create(asset=asset, author=request.user, **data)

    return Response({"id": uid(write_once(request, License, create))}, 201)


@api_view(["POST"])
@transaction.atomic
def delete_asset(request, id, asset_id):
    from apps.assets import storage

    from .models import Draft, Reference, Task

    member = membership(request, id, True)
    project = member.project
    if project.frozen:
        raise Conflict("Project is frozen; assets cannot be deleted during an active dispute")
    asset = get_object_or_404(
        artwork(project).select_for_update(), public_id=asset_id
    )
    if member.role != "owner" and asset.author_id != request.user.pk:
        raise PermissionDenied("Only the project owner or asset uploader can delete this asset")
    asset_uid = uid(asset)
    if Reference.objects.filter(asset=asset).exists() or Task.objects.filter(
        selection=asset
    ).exists():
        raise Conflict("Asset is referenced by a saved version and cannot be deleted")
    for draft in Draft.objects.filter(variant__project=project).only("cff"):
        for layer in (draft.cff or {}).get("layers", []):
            if layer.get("asset") == asset_uid or asset_uid in (
                layer.get("frames") or []
            ):
                raise Conflict(
                    "Asset is used in an active draft; remove it from layers first"
                )
    object_key = asset.object_key
    License.objects.filter(asset=asset).delete()
    asset.delete()
    if object_key:
        def _cleanup_object(key=object_key):
            try:
                storage.remove(key)
            except Exception:
                pass

        transaction.on_commit(_cleanup_object)
    audit(request, "asset.deleted", asset_uid)
    return Response({"ok": True})
