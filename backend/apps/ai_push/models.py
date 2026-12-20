from django.conf import settings
from django.db import models

from apps.releases.models import Record


class MemberWorkspace(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ai_workspace",
    )
    project = models.OneToOneField("projects.Project", on_delete=models.PROTECT)
    variant = models.OneToOneField("studio.Variant", on_delete=models.PROTECT)
    created = models.DateTimeField(auto_now_add=True)


class AiPushJob(Record):
    STATUS_CHOICES = [
        ("queued", "Queued"),
        ("running", "Running"),
        ("push_ready", "Push Ready"),
        ("dispatched", "Dispatched"),
        ("failed", "Failed"),
    ]
    CLOCK_STYLE_CHOICES = [
        ("digital", "Digital"),
        ("analog", "Analog"),
        ("hybrid", "Hybrid"),
    ]

    task = models.OneToOneField(
        "studio.Task", on_delete=models.PROTECT, related_name="ai_push_job"
    )
    prompt = models.CharField(max_length=800)
    style = models.CharField(max_length=16, default="tide")
    clock_style = models.CharField(
        max_length=16, choices=CLOCK_STYLE_CHOICES, default="digital"
    )
    accent_color = models.CharField(max_length=7, default="#FFFFFF")
    device_id = models.CharField(max_length=128, blank=True)
    status = models.CharField(
        max_length=24, choices=STATUS_CHOICES, default="queued", db_index=True
    )
    background_asset = models.ForeignKey(
        "assets.Asset",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    revision = models.ForeignKey(
        "studio.Revision",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    build = models.ForeignKey(
        "compiler.Build",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="ai_push_jobs",
    )
    validation_token = models.TextField(blank=True)
    stage_timings_ms = models.JSONField(default=dict)
    total_latency_ms = models.PositiveIntegerField(null=True, blank=True)
    target_latency_ms = models.PositiveIntegerField(default=10000)
    within_budget = models.BooleanField(null=True, blank=True)
    push_receipt = models.JSONField(default=dict)
    error_code = models.CharField(max_length=64, blank=True)
    error_detail = models.TextField(blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = (
            models.Index(
                fields=["author", "created"], name="ai_push_aip_author__a84b7a_idx"
            ),
        )
