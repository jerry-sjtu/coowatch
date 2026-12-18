from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import PROVIDERS, Admission


class Command(BaseCommand):
    help = "Manage pilot admission. --role grants initial Tides membership on first sign-in."

    def add_arguments(self, parser):
        parser.add_argument("provider", choices=PROVIDERS)
        parser.add_argument("uid")
        parser.add_argument("--name", default="Creator")
        parser.add_argument("--role", choices=("owner", "creator"), default="")
        parser.add_argument("--revoke", action="store_true")

    def handle(self, provider, uid, name, role, revoke, **kwargs):
        if (
            not 0 < len(uid) <= 191
            or len(name) > 64
            or (provider == "github" and not uid.isdecimal())
        ):
            raise CommandError("Invalid UID or display name")
        grant, _created = Admission.objects.get_or_create(
            provider=provider,
            uid=uid,
            defaults={"display_name": name, "initial_role": role},
        )
        if grant.uid != uid:
            raise CommandError(
                "UID case mismatch. Use case-sensitive database collation."
            )
        if not grant.bound_user_id and not revoke:
            grant.initial_role = role
            grant.display_name = name
        grant.enabled = not revoke
        grant.save()
        self.stdout.write("Admission enabled" if grant.enabled else "Admission revoked")
