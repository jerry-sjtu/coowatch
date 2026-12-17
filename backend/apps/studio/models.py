import uuid

from django.conf import settings
from django.db import models as m
from django.utils.timezone import now

from apps.releases.models import Record


class Link(Record):
    project = m.ForeignKey("projects.Project", on_delete=m.CASCADE)
    recipient = m.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, related_name="+", on_delete=m.CASCADE
    )
    revision = m.ForeignKey("Revision", null=True, on_delete=m.PROTECT)
    token_hash = m.CharField(max_length=64, unique=True)
    expires = m.DateTimeField()
    revoked = m.BooleanField(default=False)
    accepted = m.BooleanField(default=False)


class Variant(m.Model):
    public_id = m.UUIDField(default=uuid.uuid4, unique=True)
    project = m.ForeignKey("projects.Project", on_delete=m.PROTECT)
    platform = m.CharField(max_length=12)
    head = m.ForeignKey("Revision", null=True, on_delete=m.PROTECT, related_name="+")
    current = m.ForeignKey("Snapshot", null=True, on_delete=m.PROTECT, related_name="+")
    seq = m.PositiveIntegerField(default=0)

    class Meta:
        unique_together = (("project", "platform"),)


class Draft(Record):
    variant = m.ForeignKey(Variant, on_delete=m.CASCADE)
    base = m.ForeignKey("Revision", null=True, on_delete=m.PROTECT)
    source = m.ForeignKey("Revision", null=True, on_delete=m.PROTECT, related_name="+")
    cff = m.JSONField()
    etag = m.PositiveIntegerField(default=1)

    class Meta:
        unique_together = (("variant", "author"),)


class Revision(Record):
    variant = m.ForeignKey(Variant, on_delete=m.PROTECT)
    seq = m.PositiveIntegerField()
    parent = m.ForeignKey("self", null=True, on_delete=m.PROTECT, related_name="+")
    source = m.ForeignKey("self", null=True, on_delete=m.PROTECT, related_name="+")
    cff = m.JSONField()
    digest = m.CharField(max_length=64)
    note = m.CharField(max_length=300)
    minutes = m.PositiveIntegerField(default=0)
    main = m.BooleanField()
    contributors = m.ManyToManyField(settings.AUTH_USER_MODEL, related_name="+")

    class Meta:
        unique_together = (("variant", "seq"),)


class Proposal(Record):
    revision = m.OneToOneField(Revision, on_delete=m.PROTECT)
    state = m.CharField(max_length=12, default="open")
    decision = m.ForeignKey(Revision, null=True, on_delete=m.PROTECT, related_name="+")


class Comment(Record):
    revision = m.ForeignKey(Revision, on_delete=m.PROTECT)
    layer = m.CharField(max_length=50)
    position = m.JSONField()
    body = m.CharField(max_length=1000)
    blocking = m.BooleanField()
    resolved = m.BooleanField(default=False)


class License(Record):
    asset = m.OneToOneField("assets.Asset", on_delete=m.PROTECT)
    region = m.CharField(max_length=64)
    proof = m.CharField(max_length=300)
    commercial = m.BooleanField()
    remix = m.BooleanField()
    expires = m.DateTimeField(null=True)


class Reference(m.Model):
    revision = m.ForeignKey(Revision, on_delete=m.PROTECT)
    asset = m.ForeignKey("assets.Asset", on_delete=m.PROTECT)
    layer = m.CharField(max_length=50)

    class Meta:
        unique_together = (("revision", "layer"),)


class Task(Record):
    project = m.ForeignKey("projects.Project", on_delete=m.PROTECT)
    kind = m.CharField(max_length=12)
    state = m.CharField(max_length=12, default="queued")
    model = m.CharField(max_length=100, blank=True)
    parent = m.ForeignKey("self", null=True, on_delete=m.PROTECT)
    selection = m.OneToOneField("assets.Asset", null=True, on_delete=m.PROTECT)
    payload = m.JSONField()
    result = m.JSONField(default=dict)
    lease = m.UUIDField(null=True)
    due = m.DateTimeField(default=now)
    attempts = m.PositiveSmallIntegerField(default=0)

    class Meta:
        indexes = (m.Index(fields=["state", "due", "id"]),)


class Inspection(m.Model):
    task = m.OneToOneField(Task, on_delete=m.PROTECT)
    release = m.ForeignKey("releases.Release", on_delete=m.PROTECT)
    revision = m.ForeignKey(Revision, on_delete=m.PROTECT)


class Snapshot(Record):
    inspection = m.ForeignKey(Inspection, on_delete=m.PROTECT)
    document = m.BinaryField()
    digest = m.CharField(max_length=64)
    state = m.CharField(max_length=12, default="signing")


class Signer(m.Model):
    snapshot = m.ForeignKey(Snapshot, on_delete=m.PROTECT)
    user = m.ForeignKey(settings.AUTH_USER_MODEL, on_delete=m.PROTECT)
    signed_at = m.DateTimeField(null=True)
    digest = m.CharField(max_length=64, blank=True)

    class Meta:
        unique_together = (("snapshot", "user"),)
