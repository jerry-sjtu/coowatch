import uuid

from django.contrib.auth.models import AbstractUser
from django.db import models

PROVIDERS = ("google", "apple", "github")
REGISTRATION_PROVIDERS = ("google", "github")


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
    invite_code_digest = models.CharField(max_length=64, blank=True)
    user = models.ForeignKey(User, null=True, on_delete=models.CASCADE)


class InviteCode(models.Model):
    code_digest = models.CharField(max_length=64, unique=True)
    code_prefix = models.CharField(max_length=16, blank=True)
    note = models.CharField(max_length=128, blank=True)
    default_name = models.CharField(max_length=64, default="Creator")
    initial_role = models.CharField(
        max_length=12,
        blank=True,
        choices=[("", "No project"), ("creator", "Collaborator"), ("owner", "Owner")],
    )
    max_uses = models.PositiveIntegerField(default=1)
    used_count = models.PositiveIntegerField(default=0)
    enabled = models.BooleanField(default=True)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_invites",
    )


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


class ApiKey(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="api_keys")
    name = models.CharField(max_length=80)
    key_prefix = models.CharField(max_length=24)
    key_hash = models.CharField(max_length=64, unique=True)
    scopes = models.CharField(max_length=200, default="read")
    created = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    revoked = models.BooleanField(default=False)
