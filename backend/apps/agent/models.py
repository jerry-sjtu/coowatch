import uuid

from django.conf import settings
from django.db import models as m


class AgentThread(m.Model):
    public_id = m.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    project = m.ForeignKey("projects.Project", on_delete=m.CASCADE)
    variant = m.ForeignKey("studio.Variant", on_delete=m.CASCADE)
    author = m.ForeignKey(settings.AUTH_USER_MODEL, on_delete=m.CASCADE)
    title = m.CharField(max_length=120, default="New Watch Face Design")
    messages = m.JSONField(default=list)
    activities = m.JSONField(default=list)
    state_snapshot = m.JSONField(default=dict)
    pending_interrupt = m.JSONField(null=True, blank=True)
    created = m.DateTimeField(auto_now_add=True)
    updated = m.DateTimeField(auto_now=True)

    class Meta:
        indexes = (m.Index(fields=["project", "variant", "-updated"]),)
