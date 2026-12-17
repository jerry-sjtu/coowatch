from django.core.management.base import BaseCommand, CommandError

from apps.catalog.models import Publisher
from apps.projects.models import Member


class Command(BaseCommand):
    help = "核验并指定项目发行人，或撤销资格"

    def add_arguments(self, parser):
        for key in ("project", "user", "name", "proof"):
            parser.add_argument(key)
        parser.add_argument("platform", choices=["apple", "huawei"])
        parser.add_argument("--revoke", action="store_true")

    def handle(self, project, user, name, proof, platform, revoke, **kwargs):
        if not name.strip() or len(name) > 100 or not proof.strip() or len(proof) > 300:
            raise CommandError("请填写主体名称和核验依据")
        query = {"project__public_id": project, "user__public_id": user}
        if revoke:
            if not Publisher.objects.filter(
                **query, name=name, platform=platform
            ).update(enabled=False):
                raise CommandError("无此授权")
            return
        member = Member.objects.filter(**query, user__is_active=True).first()
        if not member:
            raise CommandError("需要有效项目成员")
        Publisher.objects.update_or_create(
            project=member.project,
            user=member.user,
            platform=platform,
            name=name,
            defaults={"proof": proof, "enabled": True},
        )
