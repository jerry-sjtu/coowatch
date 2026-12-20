import hashlib
import secrets
import uuid
from datetime import timedelta

import jwt
import requests
from allauth.socialaccount.models import SocialAccount
from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.auth.models import Permission
from django.db import IntegrityError, transaction
from django.http import Http404, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect
from django.utils.timezone import now
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from apps.projects.models import Member, Project

from . import providers
from .models import (
    PROVIDERS,
    REGISTRATION_PROVIDERS,
    Admission,
    Audit,
    Authorization,
    InviteCode,
    User,
)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def normalize_invite_code(raw):
    if not isinstance(raw, str):
        return ""
    return raw.strip().upper()


def get_usable_invite(code_digest, lock=False):
    if not code_digest:
        return None
    qs = InviteCode.objects.filter(code_digest=code_digest, enabled=True)
    if lock:
        qs = qs.select_for_update()
    invite = qs.first()
    if not invite:
        return None
    if invite.expires_at and invite.expires_at <= now():
        return None
    if invite.used_count >= invite.max_uses:
        return None
    return invite


def audit(request, action, target):
    Audit.objects.create(
        actor=request.user if request.user.is_authenticated else None,
        action=action,
        target=target,
        request_id=request.request_id,
    )


@require_GET
def me(request):
    u = request.user
    data = {
        "csrf": get_token(request),
        "providers": providers.available(),
        "demo": settings.DEBUG and settings.DEMO_LOGIN,
        "user": None,
    }
    if u.is_authenticated:
        data["user"] = {
            "id": u.public_id,
            "name": u.first_name,
            "staff": u.is_staff,
            "identities": list(u.socialaccount_set.values_list("provider", flat=True)),
            "projects": [
                {"id": m.project.public_id, "name": m.project.name, "role": m.role}
                for m in u.member_set.select_related("project")
            ],
        }
    return JsonResponse(data)


@require_POST
def signout(request):
    logout(request)
    return JsonResponse({"ok": True})


def rejected(request, p, reason="denied"):
    audit(request, "auth." + reason, p)
    return redirect("/?auth=" + reason)


@require_POST
def start(request, p):
    if p not in providers.available():
        raise Http404
    purpose = request.POST.get("purpose", "login")
    u = request.user if request.user.is_authenticated else None
    if (not u and purpose != "login") or (u and purpose not in ("reauth", "bind")):
        return rejected(request, p)
    if purpose == "bind" and request.session.get("reauth_until", 0) < now().timestamp():
        return rejected(request, p, "reauth")
    invite_code = (
        normalize_invite_code(request.POST.get("invite_code", ""))
        if purpose == "login"
        else ""
    )
    invite_code_digest = ""
    if invite_code:
        if p not in REGISTRATION_PROVIDERS:
            return rejected(request, p, "invite_provider")
        invite_code_digest = digest(invite_code)
        if not get_usable_invite(invite_code_digest):
            return rejected(request, p, "invite_invalid")
    state = secrets.token_urlsafe(32)
    browser = request.session.setdefault("oauth_browser", secrets.token_hex(32))
    Authorization.objects.filter(expires__lt=now()).delete()
    entry = Authorization.objects.create(
        digest=digest(state),
        browser=digest(browser),
        provider=p,
        nonce=secrets.token_hex(32),
        purpose=purpose,
        invite_code_digest=invite_code_digest,
        user=u,
        expires=now() + timedelta(minutes=10),
    )
    return redirect(providers.authorize_url(request, p, state, entry.nonce))


@transaction.atomic
def consume(request, p, state, finish=False):
    entry = (
        Authorization.objects.select_for_update()
        .filter(digest=digest(state), provider=p, expires__gt=now())
        .first()
    )
    if not entry or bool(entry.verified_uid) != finish:
        return None
    if (finish or p != "apple") and (
        entry.browser != digest(request.session.get("oauth_browser", ""))
        or entry.user_id != request.user.pk
    ):
        return None
    entry.delete()
    return entry


@transaction.atomic
def establish(request, entry, uid):
    p = entry.provider
    identity = {"provider": p, "uid": uid}
    if entry.purpose == "login":
        grant = Admission.objects.select_for_update().filter(**identity).first()
        account = (
            SocialAccount.objects.select_related("user").filter(**identity).first()
        )
        action = "auth.login"
        audit_target = p
        if grant:
            if not grant.enabled or grant.uid != uid:
                return rejected(request, p)
            if account:
                if account.uid != uid or grant.bound_user_id != account.user_id:
                    return rejected(request, p)
                user = account.user
            else:
                if grant.bound_user_id:
                    return rejected(request, p)
                user = User.objects.create_user(
                    username=uuid.uuid4().hex, first_name=grant.display_name
                )
                account = SocialAccount.objects.create(user=user, **identity)
                if grant.initial_role:
                    project, _ = Project.objects.get_or_create(
                        slug="tides", defaults={"name": "Tides"}
                    )
                    Member.objects.create(
                        user=user, project=project, role=grant.initial_role
                    )
                grant.bound_user = user
                grant.save()
        else:
            if account:
                return rejected(request, p)
            if p not in REGISTRATION_PROVIDERS:
                return rejected(request, p, "invite_provider")
            if not entry.invite_code_digest:
                return rejected(request, p, "invite")
            invite = get_usable_invite(entry.invite_code_digest, lock=True)
            if not invite:
                return rejected(request, p, "invite_invalid")
            display_name = invite.default_name or "Creator"
            user = User.objects.create_user(
                username=uuid.uuid4().hex, first_name=display_name
            )
            grant = Admission.objects.create(
                **identity,
                display_name=display_name,
                enabled=True,
                initial_role=invite.initial_role,
                bound_user=user,
            )
            account = SocialAccount.objects.create(user=user, **identity)
            if invite.initial_role:
                project, _ = Project.objects.get_or_create(
                    slug="tides", defaults={"name": "Tides"}
                )
                Member.objects.create(
                    user=user, project=project, role=invite.initial_role
                )
            invite.used_count += 1
            invite.save(update_fields=["used_count"])
            action = "auth.register"
            audit_target = f"{p}:{invite.code_prefix}"
        if not user.is_active:
            return rejected(request, p)
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        request.session.pop("oauth_browser", None)
        request.session["identity"] = account.pk
        audit(request, action, audit_target)
        return redirect("/")
    else:
        user = User.objects.select_for_update().get(pk=entry.user_id)
        if entry.purpose == "reauth":
            if (
                not user.socialaccount_set.filter(**identity).exists()
                or not Admission.objects.filter(
                    **identity, enabled=True, bound_user=user
                ).exists()
            ):
                return rejected(request, p)
            request.session["reauth_until"] = now().timestamp() + 300
        else:
            if request.session.pop("reauth_until", 0) < now().timestamp():
                return rejected(request, p, "reauth")
            if (
                SocialAccount.objects.filter(**identity).exists()
                or user.socialaccount_set.filter(provider=p).exists()
            ):
                return rejected(request, p)
            grant, created = Admission.objects.select_for_update().get_or_create(
                **identity,
                defaults={"display_name": user.first_name, "bound_user": user},
            )
            if (
                not grant.enabled
                or grant.bound_user_id != user.pk
                or grant.uid != uid
                or SocialAccount.objects.filter(**identity).exists()
            ):
                if created:
                    grant.delete()
                return rejected(request, p)
            SocialAccount.objects.create(user=user, **identity)
    audit(request, "auth." + entry.purpose, p)
    return redirect("/" if entry.purpose == "login" else "/?auth=" + entry.purpose)


def callback(request, p, finish=False):
    if p not in providers.available():
        raise Http404
    data = request.POST if request.method == "POST" else request.GET
    entry = consume(request, p, data.get("state", ""), finish)
    if not entry:
        return rejected(request, p)
    try:
        if finish:
            uid = entry.verified_uid
        else:
            if data.get("error") or not data.get("code"):
                return rejected(request, p, "cancel")
            uid = providers.exchange(request, p, data["code"], entry.nonce)
            if p == "apple":
                # Cross-site form_post has no Lax session. Exchange once, then
                # check the originating browser on a same-site top-level GET.
                ticket = secrets.token_urlsafe(32)
                entry.digest = digest(ticket)
                entry.verified_uid = uid
                entry.expires = now() + timedelta(seconds=60)
                entry.save(force_insert=True)
                response = redirect("/auth/apple/finish?state=" + ticket)
                response.status_code = 303
                return response
        return establish(request, entry, uid)
    except (
        ValueError,
        KeyError,
        TypeError,
        requests.RequestException,
        jwt.PyJWTError,
        IntegrityError,
    ):
        return rejected(request, p)


@csrf_exempt
@require_POST
def apple_post(request):
    return callback(request, "apple")


@require_GET
def get_callback(request, p):
    if p == "apple":
        raise Http404
    return callback(request, p)


@require_POST
@transaction.atomic
def unbind(request, p):
    if not request.user.is_authenticated or p not in PROVIDERS:
        raise Http404
    u = User.objects.select_for_update().get(pk=request.user.pk)
    account = u.socialaccount_set.filter(provider=p).first()
    if (
        not account
        or u.socialaccount_set.count() < 2
        or request.session.pop("reauth_until", 0) < now().timestamp()
    ):
        return rejected(request, p, "reauth")
    account.delete()
    audit(request, "auth.unbind", p)
    logout(request)
    return redirect("/")


DEMO_ACCOUNTS = {
    "owner": {
        "uid": "demo-owner",
        "name": "Demo Owner",
        "role": "owner",
        "staff": False,
        "perms": (),
    },
    "collaborator": {
        "uid": "demo-collaborator",
        "name": "Demo Collaborator",
        "role": "creator",
        "staff": False,
        "perms": (),
    },
    "reviewer": {
        "uid": "demo-reviewer",
        "name": "Demo Reviewer",
        "role": "",
        "staff": True,
        "perms": (
            "verify_submission",
            "review_batch",
            "confirm_platform",
            "view_feedback",
            "view_audit",
        ),
    },
}


@require_POST
@transaction.atomic
def demo_login(request):
    if not (settings.DEBUG and settings.DEMO_LOGIN):
        raise Http404
    role = request.POST.get("role", "owner")
    spec = DEMO_ACCOUNTS.get(role)
    if not spec:
        raise Http404
    provider = "google"
    uid = spec["uid"]
    grant, _ = Admission.objects.select_for_update().get_or_create(
        provider=provider,
        uid=uid,
        defaults={
            "display_name": spec["name"],
            "initial_role": spec["role"],
            "enabled": True,
        },
    )
    grant.enabled = True
    grant.display_name = spec["name"]
    if grant.bound_user_id:
        user = grant.bound_user
        if not user.is_active:
            user.is_active = True
            user.save(update_fields=["is_active"])
    else:
        user = User.objects.create_user(
            username=uuid.uuid4().hex, first_name=spec["name"]
        )
        grant.bound_user = user
    grant.save()
    account, _ = SocialAccount.objects.get_or_create(
        provider=provider, uid=uid, defaults={"user": user}
    )
    if account.user_id != user.pk:
        account.user = user
        account.save(update_fields=["user"])
    if spec["role"]:
        project, _ = Project.objects.get_or_create(
            slug="tides", defaults={"name": "Tides"}
        )
        Member.objects.get_or_create(
            project=project, user=user, defaults={"role": spec["role"]}
        )
    if spec["staff"]:
        if not user.is_staff:
            user.is_staff = True
            user.save(update_fields=["is_staff"])
        user.user_permissions.add(
            *Permission.objects.filter(codename__in=spec["perms"])
        )
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    request.session["identity"] = account.pk
    audit(request, "auth.demo", role)
    return redirect("/")
