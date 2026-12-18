import uuid

from django.conf import settings
from django.db import models


class Project(models.Model):
    @property
    def frozen(self):
        return self.dispute_set.filter(closed=None).exists()

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    name = models.CharField(max_length=100)
    slug = models.SlugField(unique=True)


class Member(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    role = models.CharField(
        max_length=12, choices=[("owner", "Owner"), ("creator", "Collaborator")]
    )

    class Meta:
        constraints = (
            models.UniqueConstraint(fields=["project", "user"], name="project_member"),
        )


class WriteReceipt(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    operation = models.CharField(max_length=180)
    key = models.CharField(max_length=64)
    digest = models.CharField(max_length=64)
    result = models.UUIDField(null=True)

    class Meta:
        constraints = (
            models.UniqueConstraint(
                fields=["actor", "operation", "key"], name="write_once"
            ),
        )
