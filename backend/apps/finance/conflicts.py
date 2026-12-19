"""Detect conflicting evidence for a sale and all of its reversals."""

from collections import defaultdict

from .models import Posting, SourceLine
from .views import row_periods, signature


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
        for month in row_periods(b.period, post.line.sold_at, b.template):
            expected[b.publisher, b.template, month, post.reference].append(
                (post.original_id or post.pk, signature(post.line, b.currency))
            )
    # Mirror the reconciliation calendar, including legacy offset-based reports.
    rows = SourceLine.objects.filter(
        batch__simulation=False,
        dismissed=False,
        batch__publisher__in={k[0] for k in expected},
        batch__template__in={k[1] for k in expected},
        source__in={k[3] for k in expected},
    ).values_list(
        "batch__publisher",
        "batch__template",
        "batch__period",
        "source",
        "external_id",
        "region",
        "sold_at",
        "gross_minor",
        "net_minor",
        "batch__currency",
        "held",
    )
    blocked = set()
    for (
        publisher,
        template,
        period,
        source,
        external,
        region,
        sold,
        gross,
        net,
        currency,
        held,
    ) in rows:
        for month in row_periods(period, sold, template):
            for sale, fields in expected.get((publisher, template, month, source), ()):
                if held or fields != (external, region, sold, gross, net, currency):
                    blocked.add(sale)
    return blocked
