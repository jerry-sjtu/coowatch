import uuid

from django.conf import settings
from django.db import models


class Record(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True


class Release(Record):
    # NULL preserves standalone pilot records, which cannot authorize signing.
    revision = models.ForeignKey("studio.Revision", null=True, on_delete=models.PROTECT)
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT)
    platform = models.CharField(max_length=12)
    artifact = models.OneToOneField("assets.Asset", on_delete=models.PROTECT)
    name = models.CharField(max_length=100)
    version = models.CharField(max_length=40)
    publisher = models.CharField(max_length=100, blank=True)
    region = models.CharField(max_length=64, blank=True)
    base = models.CharField(max_length=100, blank=True)
    dependencies = models.CharField(max_length=300, blank=True)

    class Meta:
        constraints = (
            models.UniqueConstraint(
                fields=["project", "platform", "version"], name="platform_version"
            ),
        )


class DeviceTest(Record):
    class Meta:
        indexes = (models.Index(fields=["release", "tested_at", "id"]),)

    release = models.ForeignKey(Release, related_name="tests", on_delete=models.PROTECT)
    photo = models.ForeignKey("assets.Asset", on_delete=models.PROTECT)
    device = models.CharField(max_length=100)
    watch_os = models.CharField(max_length=80)
    phone_os = models.CharField(max_length=80, blank=True)
    result = models.CharField(max_length=12)
    notes = models.TextField()
    tested_at = models.DateTimeField()
    batch_id = models.UUIDField(null=True, blank=True, db_index=True)


class Trial(Record):
    release = models.ForeignKey(
        Release, related_name="trials", on_delete=models.PROTECT
    )
    status = models.CharField(max_length=16)
    reference = models.CharField(max_length=120, blank=True)
    qualification = models.CharField(max_length=300)
    report_sample = models.CharField(max_length=300)
    evidence = models.ForeignKey("assets.Asset", on_delete=models.PROTECT)
