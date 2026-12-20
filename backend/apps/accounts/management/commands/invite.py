import secrets
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils.timezone import now

from apps.accounts.models import InviteCode
from apps.accounts.views import digest, normalize_invite_code

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def generate_code():
    groups = ["".join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(3)]
    return "-".join(groups)


def make_prefix(code):
    return f"{code[:4]}…" if len(code) > 6 else "***"


class Command(BaseCommand):
    help = "Create, list, or revoke invite codes for Google/GitHub registration."

    def add_arguments(self, parser):
        parser.add_argument("--code", default="", help="Custom invite code (min 6 chars)")
        parser.add_argument("--count", type=int, default=1, help="Number of random codes to generate")
        parser.add_argument("--max-uses", type=int, default=1, help="Maximum registrations per code")
        parser.add_argument("--days", type=int, default=0, help="Expire after N days (0 = never)")
        parser.add_argument("--name", default="Creator", help="Default display name")
        parser.add_argument("--role", choices=("owner", "creator"), default="", help="Initial Tides project role")
        parser.add_argument("--note", default="", help="Operator note")
        parser.add_argument("--list", action="store_true", help="List existing invite codes")
        parser.add_argument("--revoke", default="", help="Revoke by invite ID or exact invite code")

    def handle(
        self,
        code,
        count,
        max_uses,
        days,
        name,
        role,
        note,
        list,
        revoke,
        **kwargs,
    ):
        if list:
            invites = InviteCode.objects.order_by("-created")
            if not invites:
                self.stdout.write("No invite codes")
                return
            for inv in invites:
                status = "enabled" if inv.enabled else "revoked"
                exp = inv.expires_at.isoformat(timespec="minutes") if inv.expires_at else "never"
                self.stdout.write(
                    f"#{inv.pk} {inv.code_prefix} [{status}] {inv.used_count}/{inv.max_uses} "
                    f"role={inv.initial_role or '-'} exp={exp} note={inv.note}"
                )
            return

        if revoke:
            inv = None
            if revoke.isdecimal():
                inv = InviteCode.objects.filter(pk=int(revoke)).first()
            if not inv:
                normalized = normalize_invite_code(revoke)
                inv = InviteCode.objects.filter(code_digest=digest(normalized)).first()
            if not inv:
                raise CommandError("Invite code not found")
            inv.enabled = False
            inv.save(update_fields=["enabled"])
            self.stdout.write(f"Invite #{inv.pk} ({inv.code_prefix}) revoked")
            return

        if count < 1 or max_uses < 1 or days < 0 or len(name) > 64 or len(note) > 128:
            raise CommandError("Invalid invite parameters")
        if code and count != 1:
            raise CommandError("--code cannot be combined with --count > 1")

        expires_at = now() + timedelta(days=days) if days else None
        created = []
        for _ in range(count):
            raw = normalize_invite_code(code) if code else generate_code()
            if len(raw) < 6 or len(raw) > 64:
                raise CommandError("Invite code length must be between 6 and 64")
            code_digest = digest(raw)
            if InviteCode.objects.filter(code_digest=code_digest).exists():
                raise CommandError("Invite code already exists")
            inv = InviteCode.objects.create(
                code_digest=code_digest,
                code_prefix=make_prefix(raw),
                note=note,
                default_name=name or "Creator",
                initial_role=role,
                max_uses=max_uses,
                expires_at=expires_at,
            )
            created.append((inv.pk, raw))

        for pk, raw in created:
            self.stdout.write(f"#{pk}: {raw}")
