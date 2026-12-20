from collections import defaultdict
from datetime import timedelta
import secrets

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404
from django.utils.timezone import now
from rest_framework import serializers as s
from rest_framework.decorators import api_view
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from apps.ai_push.models import AiPushJob
from apps.assets.models import Asset
from apps.billing.models import PlayOrder, Subscription, WatchFaceEntitlement
from apps.compiler.models import Build
from apps.finance.models import Allocation, PlaySplit, Settlement
from apps.projects.models import Member, Project
from apps.releases.models import Release
from apps.studio.models import Link, Revision, Task
from config.api import Conflict, validate

from . import providers
from .management.commands.invite import generate_code, make_prefix
from .models import ApiKey, Audit, InviteCode
from .views import audit, digest, normalize_invite_code

ALLOWED_SCOPES = ("read", "write", "studio", "build", "publish")
ALLOWED_ACTIVITY_KINDS = ("all", "ai", "studio", "compile", "audit")


def _can_manage_invites(user):
    return user.is_staff or Member.objects.filter(user=user, role="owner").exists()


def _user_project_ids(user):
    return list(Member.objects.filter(user=user).values_list("project_id", flat=True))


def _owned_project_ids(user):
    return list(
        Member.objects.filter(user=user, role="owner").values_list(
            "project_id", flat=True
        )
    )


def _plan_summary(user, ts=None):
    ts = ts or now()
    active_sub = (
        Subscription.objects.filter(
            user=user,
            state__in=("active", "trialing", "in_grace_period"),
            expires_at__gt=ts,
        )
        .order_by("-expires_at")
        .first()
    )
    if active_sub:
        interval_label = (
            "Yearly"
            if active_sub.plan_interval == "yearly"
            else "Monthly"
            if active_sub.plan_interval == "monthly"
            else active_sub.plan_interval.title()
        )
        return {
            "name": f"Pro {interval_label}".strip(),
            "status": active_sub.state,
            "interval": active_sub.plan_interval or None,
            "expires_at": active_sub.expires_at.isoformat(),
            "auto_renewing": active_sub.auto_renewing,
            "product_id": active_sub.product_id,
        }
    return {
        "name": "Pilot",
        "status": "active",
        "interval": None,
        "expires_at": None,
        "auto_renewing": False,
        "product_id": None,
    }


def _api_key_active(key, ts=None):
    ts = ts or now()
    if key.revoked:
        return False
    if key.expires_at and key.expires_at <= ts:
        return False
    return True


def _serialize_api_key(key, ts=None):
    ts = ts or now()
    scopes = [item for item in key.scopes.split(",") if item]
    return {
        "id": str(key.public_id),
        "name": key.name,
        "key_prefix": key.key_prefix,
        "scopes": scopes,
        "created": key.created.isoformat(),
        "last_used_at": key.last_used_at.isoformat() if key.last_used_at else None,
        "expires_at": key.expires_at.isoformat() if key.expires_at else None,
        "revoked": key.revoked,
        "active": _api_key_active(key, ts),
    }


def _serialize_invite(inv, ts=None):
    ts = ts or now()
    expired = bool(inv.expires_at and inv.expires_at <= ts)
    remaining = max(inv.max_uses - inv.used_count, 0)
    if not inv.enabled:
        status = "revoked"
    elif expired:
        status = "expired"
    elif remaining == 0:
        status = "exhausted"
    else:
        status = "active"
    return {
        "id": inv.pk,
        "code_prefix": inv.code_prefix,
        "note": inv.note,
        "default_name": inv.default_name,
        "initial_role": inv.initial_role,
        "max_uses": inv.max_uses,
        "used_count": inv.used_count,
        "remaining_uses": remaining,
        "enabled": inv.enabled,
        "expired": expired,
        "status": status,
        "expires_at": inv.expires_at.isoformat() if inv.expires_at else None,
        "created": inv.created.isoformat(),
        "created_by": inv.created_by.first_name if inv.created_by else None,
    }


def _serialize_member(member, self_user):
    identities = list(
        member.user.socialaccount_set.order_by("provider").values_list(
            "provider", flat=True
        )
    )
    return {
        "id": member.pk,
        "user_id": str(member.user.public_id),
        "name": member.user.first_name or "Creator",
        "role": member.role,
        "is_self": member.user_id == self_user.pk,
        "identities": identities,
    }


def _serialize_settings(user):
    memberships = Member.objects.filter(user=user).select_related("project").order_by(
        "project__name", "id"
    )
    return {
        "public_id": str(user.public_id),
        "display_name": user.first_name,
        "staff": user.is_staff,
        "identities": list(
            user.socialaccount_set.order_by("provider").values_list(
                "provider", flat=True
            )
        ),
        "providers": providers.available(),
        "projects": [
            {
                "id": str(m.project.public_id),
                "name": m.project.name,
                "slug": m.project.slug,
                "role": m.role,
            }
            for m in memberships
        ],
    }


def _collect_activity(user, project_ids, kind="all", limit=40):
    items = []
    per_source = max(limit, 20)

    if kind in ("all", "ai"):
        for job in (
            AiPushJob.objects.filter(author=user)
            .select_related("task__project", "author")
            .order_by("-created")[:per_source]
        ):
            project = job.task.project if job.task_id else None
            items.append(
                {
                    "id": f"ai:{job.public_id}",
                    "kind": "ai",
                    "title": f"AI Watch Face · {job.clock_style}",
                    "status": job.status,
                    "detail": job.prompt[:120],
                    "actor": job.author.first_name or "Creator",
                    "project": {
                        "id": str(project.public_id),
                        "name": project.name,
                    }
                    if project
                    else None,
                    "created": job.created,
                }
            )

    if kind in ("all", "compile") and project_ids:
        for build in (
            Build.objects.filter(project_id__in=project_ids)
            .select_related("project", "author", "task")
            .order_by("-created")[:per_source]
        ):
            state = build.task.state if build.task_id else ("ready" if build.finished_at else "queued")
            items.append(
                {
                    "id": f"compile:{build.public_id}",
                    "kind": "compile",
                    "title": f"Build {build.target_format}",
                    "status": state,
                    "detail": build.package_name or build.version_name or build.signing_mode,
                    "actor": build.author.first_name or "Creator",
                    "project": {
                        "id": str(build.project.public_id),
                        "name": build.project.name,
                    },
                    "created": build.created,
                }
            )

    if kind in ("all", "studio") and project_ids:
        for task in (
            Task.objects.filter(
                project_id__in=project_ids,
                build__isnull=True,
                ai_push_job__isnull=True,
            )
            .select_related("project", "author")
            .order_by("-created")[:per_source]
        ):
            items.append(
                {
                    "id": f"task:{task.public_id}",
                    "kind": "studio",
                    "title": f"Studio Task · {task.kind}",
                    "status": task.state,
                    "detail": task.model or task.kind,
                    "actor": task.author.first_name or "Creator",
                    "project": {
                        "id": str(task.project.public_id),
                        "name": task.project.name,
                    },
                    "created": task.created,
                }
            )
        for rev in (
            Revision.objects.filter(variant__project_id__in=project_ids)
            .select_related("variant__project", "author")
            .order_by("-created")[:per_source]
        ):
            project = rev.variant.project
            items.append(
                {
                    "id": f"rev:{rev.public_id}",
                    "kind": "studio",
                    "title": f"Revision v{rev.seq} ({rev.variant.platform})",
                    "status": "main" if rev.main else "proposal",
                    "detail": rev.note[:120],
                    "actor": rev.author.first_name or "Creator",
                    "project": {
                        "id": str(project.public_id),
                        "name": project.name,
                    },
                    "created": rev.created,
                }
            )

    if kind in ("all", "audit"):
        for entry in (
            Audit.objects.filter(actor=user)
            .select_related("actor")
            .order_by("-at")[:per_source]
        ):
            items.append(
                {
                    "id": f"audit:{entry.pk}",
                    "kind": "audit",
                    "title": entry.action,
                    "status": "recorded",
                    "detail": entry.target,
                    "actor": entry.actor.first_name if entry.actor else "System",
                    "project": None,
                    "created": entry.at,
                }
            )

    items.sort(key=lambda row: row["created"], reverse=True)
    total = len(items)
    serialized = [
        {**row, "created": row["created"].isoformat()} for row in items[:limit]
    ]
    return serialized, total


@api_view(["GET"])
def overview(request):
    ts = now()
    user = request.user
    memberships = list(
        Member.objects.filter(user=user)
        .select_related("project")
        .order_by("project__name", "id")
    )
    project_ids = [m.project_id for m in memberships]
    owned_project_ids = [m.project_id for m in memberships if m.role == "owner"]

    asset_agg = (
        Asset.objects.filter(project_id__in=project_ids).aggregate(
            total_bytes=Sum("size")
        )
        if project_ids
        else {"total_bytes": 0}
    )
    asset_count = (
        Asset.objects.filter(project_id__in=project_ids).count() if project_ids else 0
    )
    releases_count = (
        Release.objects.filter(project_id__in=project_ids).count() if project_ids else 0
    )
    members_count = (
        Member.objects.filter(project_id__in=project_ids)
        .values("user_id")
        .distinct()
        .count()
        if project_ids
        else 0
    )

    active_api_keys = (
        ApiKey.objects.filter(user=user, revoked=False)
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=ts))
        .count()
    )

    can_manage = user.is_staff or bool(owned_project_ids)
    invites_total = 0
    invites_available = 0
    project_invites_active = 0
    if can_manage:
        invite_qs = InviteCode.objects.all()
        if not user.is_staff:
            invite_qs = invite_qs.filter(created_by=user)
        for inv in invite_qs:
            invites_total += 1
            if (
                inv.enabled
                and (not inv.expires_at or inv.expires_at > ts)
                and inv.used_count < inv.max_uses
            ):
                invites_available += inv.max_uses - inv.used_count
    if owned_project_ids:
        project_invites_active = Link.objects.filter(
            project_id__in=owned_project_ids,
            recipient__isnull=False,
            revoked=False,
            accepted=False,
            expires__gt=ts,
        ).count()

    recent_items, recent_total = _collect_activity(
        user, project_ids, kind="all", limit=5
    )
    plan = _plan_summary(user, ts)

    return Response(
        {
            "user": {
                "id": str(user.public_id),
                "name": user.first_name,
                "staff": user.is_staff,
                "identities": list(
                    user.socialaccount_set.order_by("provider").values_list(
                        "provider", flat=True
                    )
                ),
            },
            "plan_name": plan["name"],
            "counts": {
                "projects": len(project_ids),
                "owned_projects": len(owned_project_ids),
                "releases": releases_count,
                "asset_count": asset_count,
                "storage_bytes": int(asset_agg["total_bytes"] or 0),
                "active_api_keys": active_api_keys,
                "invites_total": invites_total,
                "invites_available": invites_available,
                "project_invites_active": project_invites_active,
                "recent_activity_count": recent_total,
                "members_count": members_count,
            },
            "projects": [
                {
                    "id": str(m.project.public_id),
                    "name": m.project.name,
                    "slug": m.project.slug,
                    "role": m.role,
                    "frozen": m.project.frozen,
                }
                for m in memberships
            ],
            "recent_activity": recent_items,
        }
    )


class SettingsForm(s.Serializer):
    display_name = s.CharField(max_length=64, trim_whitespace=True, allow_blank=False)


@api_view(["GET", "POST"])
def settings_view(request):
    if request.method == "POST":
        data = validate(SettingsForm, request)
        request.user.first_name = data["display_name"]
        request.user.save(update_fields=["first_name"])
        audit(request, "dashboard.settings.update", str(request.user.public_id))
    return Response(_serialize_settings(request.user))


@api_view(["GET"])
def activity(request):
    kind = (request.GET.get("kind") or "all").strip().lower()
    if kind not in ALLOWED_ACTIVITY_KINDS:
        kind = "all"
    raw_limit = request.GET.get("limit") or "40"
    try:
        limit = int(raw_limit)
    except ValueError:
        limit = 40
    limit = max(1, min(limit, 100))
    project_ids = _user_project_ids(request.user)
    items, total = _collect_activity(
        request.user, project_ids, kind=kind, limit=limit
    )
    return Response({"kind": kind, "limit": limit, "total": total, "items": items})


def _normalize_scopes(raw):
    if raw is None or raw == "":
        return ["read"]
    if isinstance(raw, str):
        tokens = [part.strip().lower() for part in raw.replace(" ", ",").split(",") if part.strip()]
    elif isinstance(raw, list) and all(isinstance(part, str) for part in raw):
        tokens = [part.strip().lower() for part in raw if part.strip()]
    else:
        raise ValidationError({"scopes": "Scopes must be a list or comma-separated string"})
    if not tokens:
        return ["read"]
    invalid = [t for t in tokens if t not in ALLOWED_SCOPES]
    if invalid:
        raise ValidationError(
            {"scopes": f"Unsupported scopes: {', '.join(invalid)}"}
        )
    return list(dict.fromkeys(tokens))


class ApiKeyCreateForm(s.Serializer):
    name = s.CharField(max_length=80, trim_whitespace=True, allow_blank=False)
    scopes = s.JSONField(required=False, default="read")
    days = s.IntegerField(required=False, allow_null=True, min_value=0, max_value=3650)


@api_view(["GET", "POST"])
def api_keys(request):
    ts = now()
    if request.method == "GET":
        keys = ApiKey.objects.filter(user=request.user).order_by("-created")
        return Response({"items": [_serialize_api_key(k, ts) for k in keys]})

    data = validate(ApiKeyCreateForm, request)
    scopes = _normalize_scopes(data.get("scopes", "read"))
    days = data.get("days")
    expires_at = ts + timedelta(days=days) if days else None

    raw_secret = f"cw_live_{secrets.token_urlsafe(24)}"
    key_prefix = f"{raw_secret[:12]}…"
    key_hash = digest(raw_secret)
    key = ApiKey.objects.create(
        user=request.user,
        name=data["name"],
        key_prefix=key_prefix,
        key_hash=key_hash,
        scopes=",".join(scopes),
        expires_at=expires_at,
    )
    audit(request, "dashboard.api_key.create", f"{key.public_id}:{key.key_prefix}")
    payload = _serialize_api_key(key, ts)
    payload["secret"] = raw_secret
    return Response(payload, status=201)


@api_view(["POST"])
@transaction.atomic
def api_key_revoke(request, id):
    key = get_object_or_404(
        ApiKey.objects.select_for_update(), public_id=id, user=request.user
    )
    if not key.revoked:
        key.revoked = True
        key.save(update_fields=["revoked"])
        audit(request, "dashboard.api_key.revoke", f"{key.public_id}:{key.key_prefix}")
    return Response(_serialize_api_key(key))


@api_view(["GET"])
def members_list(request):
    my_memberships = list(
        Member.objects.filter(user=request.user)
        .select_related("project")
        .order_by("project__name", "id")
    )
    project_ids = [m.project_id for m in my_memberships]
    members_by_project = defaultdict(list)
    if project_ids:
        for member in (
            Member.objects.filter(project_id__in=project_ids)
            .select_related("user")
            .prefetch_related("user__socialaccount_set")
            .order_by("role", "id")
        ):
            members_by_project[member.project_id].append(member)

    projects = []
    for my_m in my_memberships:
        proj_members = members_by_project[my_m.project_id]
        owner_count = sum(1 for item in proj_members if item.role == "owner")
        projects.append(
            {
                "id": str(my_m.project.public_id),
                "name": my_m.project.name,
                "slug": my_m.project.slug,
                "my_role": my_m.role,
                "can_manage": my_m.role == "owner",
                "owner_count": owner_count,
                "members": [_serialize_member(item, request.user) for item in proj_members],
            }
        )
    return Response({"projects": projects})


class MemberRoleForm(s.Serializer):
    role = s.ChoiceField(choices=("owner", "creator"))


@api_view(["POST"])
@transaction.atomic
def member_role(request, id):
    target = get_object_or_404(Member.objects.select_related("project", "user"), pk=id)
    project = Project.objects.select_for_update().get(pk=target.project_id)
    caller = Member.objects.filter(project=project, user=request.user).first()
    if not caller or caller.role != "owner":
        raise PermissionDenied("Only a project owner can change member roles")
    target = Member.objects.select_for_update().select_related("user").get(pk=target.pk)
    data = validate(MemberRoleForm, request)
    new_role = data["role"]
    owner_count = Member.objects.filter(project=project, role="owner").count()
    if target.role == "owner" and new_role != "owner" and owner_count <= 1:
        raise Conflict("Cannot demote the last project owner")
    if target.role != new_role:
        target.role = new_role
        target.save(update_fields=["role"])
        audit(
            request,
            "dashboard.member.role",
            f"{project.public_id}:{target.user.public_id}:{new_role}",
        )
        owner_count = Member.objects.filter(project=project, role="owner").count()
    payload = _serialize_member(target, request.user)
    payload["project_id"] = str(project.public_id)
    payload["owner_count"] = owner_count
    return Response(payload)


@api_view(["POST"])
@transaction.atomic
def member_remove(request, id):
    target = get_object_or_404(Member.objects.select_related("project", "user"), pk=id)
    project = Project.objects.select_for_update().get(pk=target.project_id)
    caller = Member.objects.filter(project=project, user=request.user).first()
    if not caller or caller.role != "owner":
        raise PermissionDenied("Only a project owner can remove members")
    target = Member.objects.select_for_update().select_related("user").get(pk=target.pk)
    owner_count = Member.objects.filter(project=project, role="owner").count()
    if target.role == "owner" and owner_count <= 1:
        raise Conflict("Cannot remove the last project owner")
    target_id = target.pk
    target_uid = str(target.user.public_id)
    target.delete()
    remaining_owners = Member.objects.filter(project=project, role="owner").count()
    audit(request, "dashboard.member.remove", f"{project.public_id}:{target_uid}")
    return Response(
        {
            "ok": True,
            "id": target_id,
            "project_id": str(project.public_id),
            "owner_count": remaining_owners,
        }
    )


class InviteCreateForm(s.Serializer):
    code = s.CharField(
        required=False, allow_blank=True, default="", max_length=64, trim_whitespace=True
    )
    max_uses = s.IntegerField(required=False, default=1, min_value=1, max_value=1000)
    days = s.IntegerField(
        required=False, allow_null=True, default=7, min_value=0, max_value=3650
    )
    default_name = s.CharField(
        required=False, allow_blank=True, default="Creator", max_length=64
    )
    initial_role = s.ChoiceField(
        required=False, allow_blank=True, default="", choices=("", "creator", "owner")
    )
    note = s.CharField(required=False, allow_blank=True, default="", max_length=128)


@api_view(["GET", "POST"])
def invites(request):
    ts = now()
    user = request.user
    can_manage = _can_manage_invites(user)

    if request.method == "GET":
        if not can_manage:
            return Response(
                {
                    "can_manage_registration_invites": False,
                    "registration_invites": [],
                    "project_invites": [],
                }
            )
        reg_qs = InviteCode.objects.select_related("created_by").order_by("-created")
        if not user.is_staff:
            reg_qs = reg_qs.filter(created_by=user)
        owned_project_ids = _owned_project_ids(user)
        project_invites = []
        if owned_project_ids:
            links = (
                Link.objects.filter(
                    project_id__in=owned_project_ids, recipient__isnull=False
                )
                .select_related("project", "recipient")
                .order_by("-created")
            )
            for item in links:
                project_invites.append(
                    {
                        "id": str(item.public_id),
                        "project_id": str(item.project.public_id),
                        "project_name": item.project.name,
                        "recipient_name": item.recipient.first_name
                        if item.recipient
                        else "",
                        "expires": item.expires.isoformat(),
                        "revoked": item.revoked,
                        "accepted": item.accepted,
                        "active": not item.revoked
                        and not item.accepted
                        and ts < item.expires,
                        "created": item.created.isoformat(),
                    }
                )
        return Response(
            {
                "can_manage_registration_invites": True,
                "registration_invites": [_serialize_invite(inv, ts) for inv in reg_qs],
                "project_invites": project_invites,
            }
        )

    if not can_manage:
        raise PermissionDenied(
            "Only staff or project owners can create registration invites"
        )
    data = validate(InviteCreateForm, request)
    if data["initial_role"] == "owner" and not user.is_staff:
        raise PermissionDenied("Only staff can create owner-role registration invites")

    raw = normalize_invite_code(data["code"]) if data["code"] else generate_code()
    if len(raw) < 6 or len(raw) > 64:
        raise ValidationError({"code": "Invite code length must be between 6 and 64"})
    code_digest = digest(raw)
    if InviteCode.objects.filter(code_digest=code_digest).exists():
        raise Conflict("Invite code already exists")
    days = data.get("days")
    expires_at = ts + timedelta(days=days) if days else None
    try:
        inv = InviteCode.objects.create(
            code_digest=code_digest,
            code_prefix=make_prefix(raw),
            note=data["note"],
            default_name=data["default_name"].strip() or "Creator",
            initial_role=data["initial_role"],
            max_uses=data["max_uses"],
            expires_at=expires_at,
            created_by=user,
        )
    except IntegrityError:
        raise Conflict("Invite code already exists")
    audit(request, "dashboard.invite.create", f"{inv.pk}:{inv.code_prefix}")
    payload = _serialize_invite(inv, ts)
    payload["code"] = raw
    return Response(payload, status=201)


@api_view(["POST"])
@transaction.atomic
def invite_revoke(request, id):
    user = request.user
    if not _can_manage_invites(user):
        raise PermissionDenied(
            "Only staff or project owners can revoke registration invites"
        )
    inv = get_object_or_404(InviteCode.objects.select_for_update(), pk=id)
    if not user.is_staff and inv.created_by_id != user.pk:
        raise PermissionDenied("You can only revoke invite codes you created")
    if inv.enabled:
        inv.enabled = False
        inv.save(update_fields=["enabled"])
        audit(request, "dashboard.invite.revoke", f"{inv.pk}:{inv.code_prefix}")
    return Response(_serialize_invite(inv))


@api_view(["GET"])
def usage(request):
    ts = now()
    day_start = ts.replace(hour=0, minute=0, second=0, microsecond=0)
    user = request.user
    project_ids = _user_project_ids(user)

    asset_agg = (
        Asset.objects.filter(project_id__in=project_ids).aggregate(
            total_bytes=Sum("size")
        )
        if project_ids
        else {"total_bytes": 0}
    )
    asset_count = (
        Asset.objects.filter(project_id__in=project_ids).count() if project_ids else 0
    )
    releases_count = (
        Release.objects.filter(project_id__in=project_ids).count() if project_ids else 0
    )

    ai_push_qs = AiPushJob.objects.filter(author=user)
    ai_push_total = ai_push_qs.count()
    ai_push_today = ai_push_qs.filter(created__gte=day_start).count()

    image_qs = (
        Task.objects.filter(
            project_id__in=project_ids,
            kind__in=("preview", "upscale"),
            ai_push_job__isnull=True,
        )
        if project_ids
        else Task.objects.none()
    )
    image_total = image_qs.count()
    image_today = image_qs.filter(created__gte=day_start).count()

    build_qs = (
        Build.objects.filter(project_id__in=project_ids)
        if project_ids
        else Build.objects.none()
    )
    builds_total = build_qs.count()
    builds_today = build_qs.filter(created__gte=day_start).count()

    api_keys_qs = ApiKey.objects.filter(user=user)
    api_keys_total = api_keys_qs.count()
    api_keys_active = (
        api_keys_qs.filter(revoked=False)
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=ts))
        .count()
    )

    can_manage = _can_manage_invites(user)
    invites_total = 0
    invites_used = 0
    invites_available_uses = 0
    if can_manage:
        inv_qs = InviteCode.objects.all()
        if not user.is_staff:
            inv_qs = inv_qs.filter(created_by=user)
        for inv in inv_qs:
            invites_total += 1
            invites_used += inv.used_count
            if (
                inv.enabled
                and (not inv.expires_at or inv.expires_at > ts)
                and inv.used_count < inv.max_uses
            ):
                invites_available_uses += inv.max_uses - inv.used_count

    return Response(
        {
            "storage": {
                "bytes": int(asset_agg["total_bytes"] or 0),
                "asset_count": asset_count,
            },
            "releases": {"count": releases_count},
            "jobs": {
                "ai_push_total": ai_push_total,
                "ai_push_today": ai_push_today,
                "ai_push_daily_limit": settings.AI_PUSH_DAILY_LIMIT,
                "image_jobs_total": image_total,
                "image_jobs_today": image_today,
                "image_daily_limit": settings.IMAGE_DAILY_LIMIT,
                "builds_total": builds_total,
                "builds_today": builds_today,
            },
            "api_keys": {"total": api_keys_total, "active": api_keys_active},
            "invites": {
                "total": invites_total,
                "used": invites_used,
                "available_uses": invites_available_uses,
                "can_manage": can_manage,
            },
        }
    )


@api_view(["GET"])
def billing(request):
    ts = now()
    user = request.user
    plan = _plan_summary(user, ts)

    subs = Subscription.objects.filter(user=user).order_by("-expires_at")
    ent_qs = WatchFaceEntitlement.objects.filter(user=user).select_related("listing").order_by("-created")
    active_entitlements = ent_qs.filter(active=True).count()
    orders_qs = PlayOrder.objects.filter(user=user).order_by("-purchased_at")

    party_id = str(user.public_id)
    currency_totals = defaultdict(
        lambda: {"real_total_minor": 0, "play_total_minor": 0, "entry_count": 0}
    )
    alloc_qs = Allocation.objects.filter(
        party=party_id, posting__line__batch__simulation=False
    ).select_related("posting__line__batch")
    for alloc in alloc_qs:
        cur = alloc.posting.line.batch.currency
        currency_totals[cur]["real_total_minor"] += alloc.amount
        currency_totals[cur]["entry_count"] += 1

    split_qs = PlaySplit.objects.filter(party=party_id).select_related("entry")
    for split in split_qs:
        cur = split.entry.currency
        currency_totals[cur]["play_total_minor"] += split.amount
        currency_totals[cur]["entry_count"] += 1

    settlements_qs = Settlement.objects.filter(
        allocation__party=party_id,
        allocation__posting__line__batch__simulation=False,
    )
    pending_settlements = int(
        settlements_qs.filter(state="pending").aggregate(total=Sum("amount"))["total"]
        or 0
    )
    paid_settlements = int(
        settlements_qs.filter(state__in=("paid", "received")).aggregate(
            total=Sum("amount")
        )["total"]
        or 0
    )

    currencies = [
        {
            "currency": cur,
            "real_total_minor": totals["real_total_minor"],
            "play_total_minor": totals["play_total_minor"],
            "combined_total_minor": totals["real_total_minor"]
            + totals["play_total_minor"],
            "entry_count": totals["entry_count"],
        }
        for cur, totals in sorted(currency_totals.items())
    ]

    return Response(
        {
            "plan": plan,
            "subscriptions": [
                {
                    "id": str(sub.public_id),
                    "product_id": sub.product_id,
                    "plan_interval": sub.plan_interval,
                    "state": sub.state,
                    "started_at": sub.started_at.isoformat(),
                    "expires_at": sub.expires_at.isoformat(),
                    "auto_renewing": sub.auto_renewing,
                }
                for sub in subs
            ],
            "entitlements": {
                "active_count": active_entitlements,
                "items": [
                    {
                        "id": str(ent.public_id),
                        "listing_id": str(ent.listing.public_id),
                        "product_id": ent.product_id,
                        "source": ent.source,
                        "active": ent.active,
                        "created": ent.created.isoformat(),
                    }
                    for ent in ent_qs[:20]
                ],
            },
            "orders": {
                "count": orders_qs.count(),
                "recent": [
                    {
                        "id": str(order.public_id),
                        "order_id": order.order_id,
                        "purchase_type": order.purchase_type,
                        "product_id": order.product_id,
                        "currency": order.currency,
                        "gross_minor": order.gross_minor,
                        "net_minor": order.net_minor,
                        "state": order.state,
                        "purchased_at": order.purchased_at.isoformat(),
                    }
                    for order in orders_qs[:10]
                ],
            },
            "payouts": {
                "currencies": currencies,
                "pending_settlements_minor": pending_settlements,
                "paid_settlements_minor": paid_settlements,
            },
        }
    )
