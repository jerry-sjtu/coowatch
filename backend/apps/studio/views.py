import io
import zipfile

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.timezone import now
from django.views.decorators.http import require_POST
from rest_framework import serializers as s
from rest_framework.decorators import api_view
from rest_framework.response import Response

from apps.projects.models import Project
from apps.releases.views import allowed
from config.api import Conflict, membership, validate, write_once
from config.pagination import before, cursor, page

from .collaboration import link_data, owner, shareable
from .design import (
    artwork,
    canonical,
    derive_garmin_cff,
    forbidden_remix,
    sha,
    template,
    uid,
    validate_design,
)
from .jobs import info, quota
from .models import Draft, Link, Proposal, Reference, Revision, Task, Variant
from .render import png, read_asset, render, themed
from .signing import snapshot_info
from .versions import compare, draft_info, invalidate, set_draft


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


def revisions(v, token=None):
    query = (
        Revision.objects.filter(variant=v)
        .select_related("author", "source", "parent")
        .prefetch_related("contributors")
        .order_by("-seq")
    )
    items, more = page(before(query, token, "seq"), 12)
    proposals = []
    for p in Proposal.objects.select_related("revision__parent").filter(
        revision__in=items
    ):
        proposals.append(
            {
                "id": uid(p),
                "revision": uid(p.revision),
                "state": p.state,
                "conflicts": compare(v, p, {})[1] if p.state == "open" else [],
                "base": {"seq": p.revision.parent.seq, "cff": p.revision.parent.cff}
                if p.revision.parent_id
                else None,
            }
        )
    return {
        "history": [version(r) for r in items],
        "proposals": proposals,
        "next_history": more,
    }


def assets(project, token=None):
    query = artwork(project).select_related("author", "license").order_by("-pk")
    items, more = page(before(query, token), 16)
    return {"assets": [asset_data(a) for a in items], "next_assets": more}


@api_view(["GET"])
def more(request, id, platform, section):
    project = membership(request, id).project
    allowed(platform)
    if section == "assets":
        return Response(assets(project, cursor(request)))
    v = get_object_or_404(Variant, project=project, platform=platform)
    return Response({"head": uid(v.head), **revisions(v, cursor(request))})


@api_view(["GET"])
def thread(request, id):
    r = get_object_or_404(Revision, public_id=id)
    membership(request, r.variant.project.public_id)
    allowed(r.variant.platform)
    rows, more = page(
        before(r.comment_set.select_related("author").order_by("-pk"), cursor(request)),
        20,
    )
    return Response(
        {
            "comments": [
                {
                    "id": uid(c),
                    "revision": uid(r),
                    "layer": c.layer,
                    "body": c.body,
                    "position": c.position,
                    "blocking": c.blocking,
                    "resolved": c.resolved,
                    "author": c.author.first_name,
                    "user": uid(c.author),
                }
                for c in rows
            ],
            "next_comments": more,
        }
    )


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
        Variant.objects.filter(
            project=project,
            platform__in=settings.PILOT_ENABLED,
            head__isnull=False,
        )
        .exclude(pk=v.pk)
        .first()
    )
    if (
        v.current_id
        and v.head.reference_set.filter(asset__license__expires__lte=now()).exists()
    ):
        invalidate(v)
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
            "current": version(v.head) if v.head else None,
            "minutes": v.revision_set.aggregate(total=Sum("minutes"))["total"] or 0,
            "count": v.seq,
            **revisions(v),
            "members": [
                {"id": uid(m.user), "name": m.user.first_name, "role": m.role}
                for m in project.member_set.select_related("user")
            ],
            "links": links,
            **assets(project),
            "restricted": list(
                artwork(project)
                .filter(
                    license__remix=False,
                    public_id__in=[
                        l["asset"]
                        for doc in [
                            draft.cff,
                            other.head.cff if other and other.head else {},
                        ]
                        for l in doc.get("layers", [])
                        if "asset" in l
                    ],
                )
                .values_list("public_id", flat=True)
            ),
            "jobs": [
                info(t)
                for t in Task.objects.filter(project=project, author=request.user)
                .exclude(kind__in=("check", "compile"))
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
    if not shareable(link.revision):
        raise Http404
    image, _, _ = render(link.revision)
    image.thumbnail((320, 320))
    return HttpResponse(png(image), content_type="image/png")


@api_view(["GET"])
def export(request, id):
    r = get_object_or_404(Revision, public_id=id, main=True)
    member = membership(request, r.variant.project.public_id)
    owner(member)
    allowed(r.variant.platform)
    if not shareable(r):
        raise Conflict("Please verify asset display and remix permissions")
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
                raise Conflict("Verify asset license first: " + uid(a))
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


class DeriveGarminForm(s.Serializer):
    source_platform = s.ChoiceField(
        choices=("wearos", "huawei", "apple"), required=False, allow_null=True
    )


@api_view(["POST"])
@transaction.atomic
def derive_garmin(request, id):
    member = membership(request, id, True)
    owner(member)
    allowed("garmin")
    project = Project.objects.select_for_update().get(pk=member.project_id)
    if project.frozen:
        raise Conflict(
            "Project is frozen; derivation is disabled during an active dispute"
        )
    data = validate(DeriveGarminForm, request)
    garmin_variant, _ = Variant.objects.select_for_update().get_or_create(
        project=project, platform="garmin"
    )
    source_platform = data.get("source_platform")

    def create():
        if garmin_variant.head_id is not None or garmin_variant.seq > 0:
            raise Conflict("Garmin variant has already been derived or initialized")
        if source_platform:
            src_variant = Variant.objects.filter(
                project=project, platform=source_platform, head__isnull=False
            ).first()
            if not src_variant:
                raise Conflict(
                    f"No committed {source_platform} version available to derive from"
                )
        else:
            src_variant = None
            for plat in ("wearos", "huawei", "apple"):
                src_variant = Variant.objects.filter(
                    project=project, platform=plat, head__isnull=False
                ).first()
                if src_variant:
                    break
            if not src_variant:
                raise Conflict("No committed variant available to derive from")
        source_revision = Revision.objects.select_related("variant").get(
            pk=src_variant.head_id
        )
        source_assets = validate_design(source_revision.variant, source_revision.cff)
        if forbidden_remix(source_revision):
            raise s.ValidationError("Cross-platform reuse requires a remix license")
        for asset in source_assets.values():
            if asset.state != "ready":
                raise s.ValidationError("Referenced asset is not ready")
            lic = getattr(asset, "license", None)
            if not lic:
                raise s.ValidationError(
                    "Asset license is required for cross-platform derivation"
                )
            if lic.expires and lic.expires <= now():
                raise s.ValidationError(
                    "Asset license expired; please remove or replace it"
                )
            if not lic.remix:
                raise s.ValidationError(
                    "Cross-platform reuse requires a remix license"
                )

        derived_cff, _ = derive_garmin_cff(source_revision)
        garmin_assets = validate_design(garmin_variant, derived_cff)
        garmin_variant.seq += 1
        rev = Revision.objects.create(
            variant=garmin_variant,
            author=request.user,
            seq=garmin_variant.seq,
            parent=None,
            source=source_revision,
            main=True,
            cff=derived_cff,
            digest=sha(canonical(derived_cff)),
            note=f"Derived from {source_revision.variant.platform} v{source_revision.seq}",
            minutes=0,
        )
        contributors = {request.user.pk}
        contributors.update(source_revision.contributors.values_list("pk", flat=True))
        for layer, asset in garmin_assets.items():
            Reference.objects.create(revision=rev, asset=asset, layer=layer)
            contributors.add(asset.author_id)
        rev.contributors.add(*contributors)
        garmin_variant.head = rev
        garmin_variant.save()
        draft, created = Draft.objects.select_for_update().get_or_create(
            variant=garmin_variant,
            author=request.user,
            defaults={"cff": rev.cff, "base": rev, "source": source_revision},
        )
        if not created:
            set_draft(draft, rev.cff, rev, source_revision)
        return rev

    rev = write_once(request, Revision, create)
    draft = Draft.objects.filter(variant=garmin_variant, author=request.user).first()
    _, warnings = derive_garmin_cff(rev.source) if rev.source_id else (rev.cff, [])
    return Response(
        {
            "id": uid(rev),
            "variant": uid(garmin_variant),
            "draft": draft_info(draft) if draft else None,
            "revision": version(rev),
            "warnings": warnings,
        },
        201,
    )
