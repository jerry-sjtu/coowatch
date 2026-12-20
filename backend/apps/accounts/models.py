import uuid

from django.contrib.auth.models import AbstractUser
from django.db import models

PROVIDERS = ("google", "apple", "github")


class User(AbstractUser):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    def set_password(self, raw_password):
        self.set_unusable_password()


class Admission(models.Model):
    provider = models.CharField(max_length=12)
    uid = models.CharField(max_length=191)
    display_name = models.CharField(max_length=64)
    enabled = models.BooleanField(default=True)
    # Pilot enrollment is managed by an operator, independent of project invites.
    initial_role = models.CharField(max_length=12, blank=True)
    bound_user = models.ForeignKey(User, null=True, on_delete=models.PROTECT)

    class Meta:
        constraints = (
            models.UniqueConstraint(
                fields=["provider", "uid"], name="admitted_identity"
            ),
        )


class Authorization(models.Model):
    digest = models.CharField(max_length=64, primary_key=True)
    browser = models.CharField(max_length=64)
    provider = models.CharField(max_length=12)
    nonce = models.CharField(max_length=64)
    expires = models.DateTimeField(db_index=True)
    purpose = models.CharField(max_length=12)
    verified_uid = models.CharField(max_length=191, blank=True)
    user = models.ForeignKey(User, null=True, on_delete=models.CASCADE)


class Audit(models.Model):
    at = models.DateTimeField(auto_now_add=True)
    actor = models.ForeignKey(User, null=True, on_delete=models.PROTECT)
    action = models.CharField(max_length=64)
    target = models.CharField(max_length=128)
    request_id = models.UUIDField()


class MemberToken(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="member_tokens"
    )
    token_hash = models.CharField(max_length=64, unique=True)
    device_id = models.CharField(max_length=128, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)
    revoked = models.BooleanField(default=False)
