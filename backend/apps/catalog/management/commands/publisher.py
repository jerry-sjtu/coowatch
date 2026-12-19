from django.core.management.base import BaseCommand, CommandError

from apps.catalog.models import Publisher
from apps.projects.models import Member


class Command(BaseCommand):
    help = "Verify and designate a project publisher, or revoke authorization"

    def add_arguments(self, parser):
        for key in ("project", "user", "name", "proof"):
            parser.add_argument(key)
        parser.add_argument("platform", choices=["apple", "huawei", "wearos", "garmin"])
        parser.add_argument("--revoke", action="store_true")

    def handle(self, project, user, name, proof, platform, revoke, **kwargs):
        if not name.strip() or len(name) > 100 or not proof.strip() or len(proof) > 300:
            raise CommandError("Please provide both publisher name and verification proof")
        query = {"project__public_id": project, "user__public_id": user}
        if revoke:
            if not Publisher.objects.filter(
                **query, name=name, platform=platform
            ).update(enabled=False):
                raise CommandError("Authorization not found")
            return
        member = Member.objects.filter(**query, user__is_active=True).first()
        if not member:
            raise CommandError("Active project member required")
        Publisher.objects.update_or_create(
            project=member.project,
            user=member.user,
            platform=platform,
            name=name,
            defaults={"proof": proof, "enabled": True},
        )
