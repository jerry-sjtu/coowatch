import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from apps.assets.services import process_one


class Command(BaseCommand):
    help = "Verify quarantined pilot uploads"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, once, **kwargs):
        while True:
            close_old_connections()
            worked = process_one()
            if once:
                return
            if not worked:
                time.sleep(1)
