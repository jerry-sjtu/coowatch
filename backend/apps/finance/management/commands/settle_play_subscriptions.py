import json
import re
from datetime import timezone

from django.core.management.base import BaseCommand, CommandError
from django.utils.timezone import now

from apps.finance.play_sync import distribute_subscription_pool


class Command(BaseCommand):
    help = "Settle unsettled Google Play subscription pool ledger entries for a period and currency"

    def add_arguments(self, parser):
        parser.add_argument(
            "--period",
            default=now().astimezone(timezone.utc).strftime("%Y-%m"),
            help="UTC settlement period YYYY-MM (defaults to current UTC month)",
        )
        parser.add_argument(
            "--currency",
            default="USD",
            help="3-letter ISO currency code (default: USD)",
        )
        parser.add_argument(
            "--fee-bps",
            type=int,
            default=None,
            help="Optional platform service fee in basis points (0..10000)",
        )

    def handle(self, *args, **options):
        period = str(options["period"]).strip()
        if not re.fullmatch(r"^[0-9]{4}-(0[1-9]|1[0-2])$", period):
            raise CommandError("Invalid --period; expected YYYY-MM")

        currency = str(options["currency"]).strip().upper()
        if not re.fullmatch(r"^[A-Z]{3}$", currency):
            raise CommandError("Invalid --currency; expected 3-letter ISO code")

        fee_bps = options["fee_bps"]
        if fee_bps is not None and not (0 <= fee_bps <= 10000):
            raise CommandError("Invalid --fee-bps; expected integer 0..10000")

        summary = distribute_subscription_pool(period, currency, fee_bps=fee_bps)
        self.stdout.write(json.dumps(summary, sort_keys=True))
