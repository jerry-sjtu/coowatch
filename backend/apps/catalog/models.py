import uuid

from django.conf import settings
from django.db import models as m


class Entry(m.Model):
    public_id = m.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    created = m.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True


class Publisher(Entry):
    project = m.ForeignKey("projects.Project", on_delete=m.PROTECT)
    user = m.ForeignKey(settings.AUTH_USER_MODEL, on_delete=m.PROTECT)
    platform = m.CharField(max_length=12)
    name = m.CharField(max_length=100)
    enabled = m.BooleanField(default=True)
    proof = m.CharField(max_length=300)

    class Meta:
        unique_together = (("project", "platform", "name", "user"),)


class Listing(Entry):
    variant = m.ForeignKey("studio.Variant", on_delete=m.PROTECT)
    region = m.CharField(max_length=64)
    live = m.OneToOneField(
        "Submission", null=True, on_delete=m.PROTECT, related_name="+"
    )
    generation = m.PositiveIntegerField(default=0)

    class Meta:
        unique_together = (("variant", "region"),)


class Submission(Entry):
    listing = m.ForeignKey(Listing, on_delete=m.PROTECT)
    snapshot = m.OneToOneField("studio.Snapshot", on_delete=m.PROTECT)
    publisher = m.ForeignKey(Publisher, on_delete=m.PROTECT)
    generation = m.PositiveIntegerField()
    external_id = m.CharField(max_length=100)
    evidence = m.CharField(max_length=500)
    state = m.CharField(max_length=16, default="reviewing")
    reviewer = m.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=m.PROTECT)
    decision = m.CharField(max_length=500, blank=True)
    start = m.DateTimeField(null=True)
    end = m.DateTimeField(null=True)
    withdrawal = m.CharField(max_length=500, blank=True)

    class Meta:
        permissions = [("verify_submission", "核验上线证据")]
        indexes = [m.Index(fields=["external_id", "start", "end"])]


class Feedback(Entry):
    project = m.ForeignKey("projects.Project", on_delete=m.PROTECT)
    device = m.CharField(max_length=100)
    message = m.CharField(max_length=500)
