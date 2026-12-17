import uuid

from django.conf import settings
from django.db import models
from django.utils.timezone import now


class Asset(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    kind = models.CharField(max_length=12)
    size = models.PositiveIntegerField()
    created = models.DateTimeField(auto_now_add=True)
    state = models.CharField(max_length=12, default="pending")
    object_key = models.CharField(max_length=180, blank=True)
    digest = models.CharField(max_length=64, blank=True)
    reason = models.CharField(max_length=64, blank=True)

    @property
    def staging_key(self):
        return f"quarantine/{self.public_id.hex}"


class Verification(models.Model):
    asset = models.OneToOneField(Asset, on_delete=models.CASCADE)
    run_after = models.DateTimeField(default=now, db_index=True)
    lease = models.UUIDField(null=True)
    attempts = models.PositiveSmallIntegerField(default=0)
