"""Detect conflicting evidence for a sale and all of its reversals."""

from collections import defaultdict

from .models import Posting, SourceLine
from .views import period_of, signature


def blocked_sales(sales):
    sales = {sale.pk: sale for sale in sales}
    if not sales:
        return set()
    refunds = Posting.objects.filter(original_id__in=sales).select_related(
        "line__batch"
    )
    expected = defaultdict(list)
    for post in [*sales.values(), *refunds]:
        b = post.line.batch
        expected[b.publisher, b.period, post.reference].append(
            (post.original_id or post.pk, signature(post.line, b.currency))
        )
    # Mirror the reconciliation calendar, including legacy offset-based reports.
    rows = SourceLine.objects.filter(
        batch__simulation=False,
        dismissed=False,
        batch__publisher__in={k[0] for k in expected},
        source__in={k[2] for k in expected},
    ).values_list(
        "batch__publisher",
        "batch__period",
        "source",
        "external_id",
        "region",
        "sold_at",
        "net_minor",
        "batch__currency",
        "held",
    )
    blocked = set()
    for publisher, period, source, external, region, sold, net, currency, held in rows:
        periods = {period, period_of(sold)} if sold else {period}
        for month in periods:
            for sale, fields in expected.get((publisher, month, source), ()):
                if held or fields != (external, region, sold, net, currency):
                    blocked.add(sale)
    return blocked
