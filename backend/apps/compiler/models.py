from django.db import models

from apps.releases.models import Record


class Build(Record):
    FORMAT_CHOICES = [
        ("wearos_wff_apk", "Wear OS WFF APK"),
        ("wearos_wff_aab", "Wear OS WFF AAB"),
        ("garmin_iq", "Garmin Connect IQ"),
        ("garmin_prg", "Garmin PRG"),
    ]
    SIGNING_CHOICES = [
        ("debug", "Debug"),
        ("platform_store", "Platform Store"),
        ("platform_push", "Platform Push"),
    ]
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT)
    variant = models.ForeignKey("studio.Variant", on_delete=models.PROTECT)
    revision = models.ForeignKey("studio.Revision", on_delete=models.PROTECT)
    task = models.OneToOneField(
        "studio.Task",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="build",
    )
    target_format = models.CharField(max_length=24, choices=FORMAT_CHOICES)
    signing_mode = models.CharField(
        max_length=16, choices=SIGNING_CHOICES, default="debug"
    )
    target_devices = models.JSONField(default=list)
    target_region = models.CharField(max_length=64, default="GLOBAL")
    artifact = models.ForeignKey(
        "assets.Asset", null=True, blank=True, on_delete=models.PROTECT
    )
    release = models.ForeignKey(
        "releases.Release", null=True, blank=True, on_delete=models.PROTECT
    )
    package_name = models.CharField(max_length=128, blank=True)
    version_name = models.CharField(max_length=40, blank=True)
    version_code = models.PositiveIntegerField(default=1)
    register_release = models.BooleanField(default=False)
    validation_token = models.TextField(blank=True)
    diagnostics = models.JSONField(default=dict)
    compiler_version = models.CharField(max_length=64, blank=True, db_index=True)
    finished_at = models.DateTimeField(null=True, blank=True)
