import io
import zipfile

from django.conf import settings
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.timezone import now
from django.views.decorators.http import require_POST
from rest_framework.decorators import api_view
from rest_framework.response import Response

from apps.releases.views import allowed
from config.api import Conflict, membership

from .collaboration import link_data, owner
from .design import artwork, canonical, sha, template, uid
from .jobs import info, quota
from .models import Comment, Draft, Link, Proposal, Revision, Task, Variant
from .render import png, read_asset, render, themed
from .signing import snapshot_info
from .versions import compare, draft_info, invalidate


def version(r):
    return {
        "id": uid(r),
        "seq": r.seq,
        "author": r.author.first_name,
        "note": r.note,
        "minutes": r.minutes,
        "main": r.main,
        "parent": uid(r.parent),
        "source": uid(r.source),
        "cff": r.cff,
        "digest": r.digest,
        "contributors": [uid(u) for u in r.contributors.all()],
    }


def asset_data(a):
    license = None
    if hasattr(a, "license"):
        l = a.license
        license = {
            "commercial": l.commercial,
            "remix": l.remix,
            "region": l.region,
            "expires": l.expires,
            "proof": l.proof,
        }
    return {
        "id": uid(a),
        "author": a.author.first_name,
        "user": uid(a.author),
        "license": license,
        "digest": a.digest,
    }


@api_view(["POST"])
@transaction.atomic
def studio(request, id, platform):
    member = membership(request, id, True)
    allowed(platform)
    project = member.project
    v, _ = Variant.objects.get_or_create(project=project, platform=platform)
    draft, _ = Draft.objects.get_or_create(
        variant=v,
        author=request.user,
        defaults={"cff": v.head.cff if v.head else template(platform), "base": v.head},
    )
    other = (
        Variant.objects.filter(project=project, platform__in=settings.PILOT_ENABLED)
        .exclude(pk=v.pk)
        .first()
    )
    history = (
        Revision.objects.filter(variant=v)
        .select_related("author", "source", "parent")
        .prefetch_related("contributors")
        .order_by("-seq")
    )
    if (
        v.current_id
        and v.head.reference_set.filter(asset__license__expires__lte=now()).exists()
    ):
        invalidate(v)
    proposals = []
    for p in (
        Proposal.objects.select_related("revision__parent")
        .filter(revision__variant=v)
        .order_by("-pk")
    ):
        conflicts = compare(v, p, {})[1] if p.state == "open" else []
        proposals.append(
            {
                "id": uid(p),
                "revision": uid(p.revision),
                "state": p.state,
                "conflicts": conflicts,
            }
        )
    comments = [
        {
            "id": uid(c),
            "revision": uid(c.revision),
            "layer": c.layer,
            "body": c.body,
            "position": c.position,
            "blocking": c.blocking,
            "resolved": c.resolved,
            "author": c.author.first_name,
            "user": uid(c.author),
        }
        for c in Comment.objects.filter(revision__variant=v)
        .select_related("revision", "author")
        .order_by("-pk")
    ]
    links = (
        [
            link_data(l)
            for l in project.link_set.select_related("recipient", "revision").order_by(
                "-pk"
            )[:30]
        ]
        if member.role == "owner"
        else []
    )
    return Response(
        {
            "id": uid(v),
            "head": uid(v.head),
            "draft": draft_info(draft),
            "template": template(platform),
            "other": version(other.head) if other and other.head else None,
            "history": [version(r) for r in history],
            "members": [
                {"id": uid(m.user), "name": m.user.first_name, "role": m.role}
                for m in project.member_set.select_related("user")
            ],
            "links": links,
            "proposals": proposals,
            "comments": comments,
            "assets": [
                asset_data(a)
                for a in artwork(project)
                .select_related("author", "license")
                .order_by("-pk")
            ],
            "jobs": [
                info(t)
                for t in Task.objects.filter(project=project, author=request.user)
                .exclude(kind="check")
                .order_by("-pk")[:20]
            ],
            "quota": quota(request.user),
            "external": bool(settings.IMAGE_GATEWAY),
            "model": settings.IMAGE_MODEL,
            "snapshot": snapshot_info(v.current) if v.current else None,
        }
    )


@require_POST
def preview(request):
    link = get_object_or_404(
        Link,
        token_hash=sha(request.POST.get("token", "").encode()),
        recipient=None,
        revision__isnull=False,
        revoked=False,
        expires__gt=now(),
        revision__variant__platform__in=settings.PILOT_ENABLED,
    )
    image, _, _ = render(link.revision)
    image.thumbnail((320, 320))
    return HttpResponse(png(image), content_type="image/png")


@api_view(["GET"])
def export(request, id):
    r = get_object_or_404(Revision, public_id=id, main=True)
    member = membership(request, r.variant.project.public_id)
    owner(member)
    allowed(r.variant.platform)
    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w") as z:
        entries = []
        for ref in r.reference_set.select_related("asset__license", "asset__author"):
            a = ref.asset
            if (
                not hasattr(a, "license")
                or (a.license.expires and a.license.expires <= now())
                or (r.variant.platform == "huawei" and not a.license.commercial)
            ):
                raise Conflict("请先核对素材许可 " + uid(a))
            entries.append(asset_data(a) | {"layer": ref.layer})
            name = uid(a) + ".png"
            if name not in z.namelist():
                z.writestr(name, read_asset(a))
        z.writestr("layout.json", canonical(r.cff))
        from django.core.serializers.json import DjangoJSONEncoder

        z.writestr(
            "manifest.json",
            DjangoJSONEncoder().encode(
                {
                    "project": member.project.name,
                    "revision": uid(r),
                    "digest": r.digest,
                    "assets": entries,
                }
            ),
        )
        z.writestr("theme.png", themed(r.variant.platform, r.cff.get("theme", "tide")))
        z.writestr("preview.png", png(render(r)[0]))
    response = HttpResponse(bundle.getvalue(), content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="coowatch-v{r.seq}.zip"'
    return response
