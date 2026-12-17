import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from apps.assets.services import process_one
from apps.studio.jobs import work


class Command(BaseCommand):
    help = "Verify uploads and process studio jobs"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, once, **kwargs):
        while True:
            close_old_connections()
            uploaded = process_one()
            worked = work() or uploaded
            if once:
                return
            if not worked:
                time.sleep(1)
