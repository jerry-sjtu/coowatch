from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework import serializers


def cursor(request):
    value = request.query_params.get("before")
    return serializers.UUIDField().run_validation(value) if value else None


def before(query, token, field=None):
    """Opaque public IDs resolve only within the caller's scoped collection."""
    if not token:
        return query
    row = get_object_or_404(query, public_id=token)
    if not field:
        return query.filter(pk__lt=row.pk)
    val = getattr(row, field)
    return query.filter(Q(**{field + "__lt": val}) | Q(pk__lt=row.pk, **{field: val}))


def page(rows, limit):
    items = list(rows[: limit + 1])
    return items[:limit], str(items[limit - 1].public_id) if len(
        items
    ) > limit else None
