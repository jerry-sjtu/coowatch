import json
from uuid import UUID

from django.core.management.base import BaseCommand
from django.db.models import Count, Sum

from apps.studio.models import Revision


class Command(BaseCommand):
    help = "Report self-reported adaptation minutes by project and platform (JSON)."

    def add_arguments(self, parser):
        parser.add_argument("project", type=UUID, nargs="*")

    def handle(self, project, **kwargs):
        rows = Revision.objects.all()
        if project:
            rows = rows.filter(variant__project__public_id__in=project)
        rows = (
            rows.values(
                "variant__project__public_id",
                "variant__project__name",
                "variant__platform",
            )
            .annotate(versions=Count("pk"), total=Sum("minutes"))
            .order_by("variant__project__public_id", "variant__platform")
        )
        result = [
            {
                "project": str(row["variant__project__public_id"]),
                "name": row["variant__project__name"],
                "platform": row["variant__platform"],
                "versions": row["versions"],
                "minutes": row["total"],
            }
            for row in rows
        ]
        self.stdout.write(json.dumps(result, ensure_ascii=False, indent=2))
