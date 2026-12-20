import json

from django.core.management.base import BaseCommand

from apps.compiler.services import enqueue_catalog_recompilation


class Command(BaseCommand):
    help = "Enqueue platform_push WFF APK recompilation for live Wear OS catalog entries"

    def add_arguments(self, parser):
        parser.add_argument(
            "--compiler-version",
            dest="compiler_version",
            default=None,
            help="Target compiler_version (defaults to settings.COMPILER_VERSION)",
        )
        parser.add_argument(
            "--project",
            dest="project_id",
            default=None,
            help="Optional Project UUID to scope recompilation",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=False,
            help="Report stale catalog entries without creating Tasks or Builds",
        )

    def handle(self, compiler_version, project_id, dry_run, **kwargs):
        summary = enqueue_catalog_recompilation(
            target_version=compiler_version,
            project_id=project_id,
            dry_run=dry_run,
        )
        self.stdout.write(json.dumps(summary, indent=2))
