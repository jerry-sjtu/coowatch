from datetime import datetime, timedelta, timezone

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import now

from apps.catalog.tests import Pilot
from apps.studio.design import uid

from .models import Batch, Posting
from .views import HEADER, period_of


class ReconciliationTests(Pilot, TestCase):
    def report(self, dates, amount=101, prefix="A"):
        return {
            "publisher": "设计师",
            "period": period_of(dates[0]),
            "currency": "CNY",
            "simulation": True,
            "csv": HEADER
            + "".join(
                f"\n{prefix}{i},HW001,CN,{date.isoformat()},{amount}"
                for i, date in enumerate(dates)
            ),
        }

    def review(self, batch, status=200, **options):
        row = batch["lines"][0]
        data = {
            "line": row["id"],
            "accept": True,
            "reason": "核验",
            "snapshot": row["snapshot"],
            "file_hash": batch["file_hash"],
            "digest": batch["digest"],
        }
        data.update(options)
        return self.post(self.c, "imports/" + batch["id"] + "/review", data, status)

    def approve_at(self, sub, start, status=200):
        return self.post(
            self.c,
            "submissions/" + uid(sub) + "/verify",
            {"accept": True, "reason": "回执", "channel_start": start},
            status,
        )

    def test_actual_boundary(self):
        old = self.candidate()
        boundary = now() - timedelta(days=2)
        boundary = boundary.replace(hour=12, minute=0, second=0, microsecond=0)
        self.approve_at(old, "2026-01-01T02:00", 400)
        self.approve_at(old, (now() + timedelta(days=2)).isoformat(), 400)
        self.approve_at(old, (boundary - timedelta(hours=1)).isoformat())
        new = self.candidate("2")
        self.approve_at(new, (boundary - timedelta(hours=2)).isoformat(), 409)
        self.approve_at(new, boundary.isoformat())
        result = self.post(
            self.a, "imports", self.report([boundary - timedelta(seconds=1), boundary])
        )
        self.assertEqual([l["version"] for l in result["lines"]], ["1", "2"])
        self.assertEqual(self.review(result)["posted"], 101)

    def test_conflict_before_either_batch_posts(self):
        sub = self.candidate()
        self.verify(sub)
        dates = [now()]
        one = self.post(self.a, "imports", self.report(dates))
        two = self.post(self.a, "imports", self.report(dates, 202))
        self.assertEqual(two["lines"][0]["status"], "同一来源数据不一致")
        self.review(one, 409)
        self.review(two, 409, snapshot=uid(sub.snapshot))
        self.assertFalse(Posting.objects.exists())
        live = self.post(self.a, "imports", dict(self.report(dates), simulation=False))
        self.assertEqual(self.review(live)["posted"], 101)

    def test_explicit_ledger(self):
        args = self.report([now()])
        del args["simulation"]
        self.post(self.a, "imports", args, 400)
        self.assertEqual(
            self.clients[self.a].post("/api/v1/imports", args).status_code, 400
        )
        for value in (None, 0, "false", ""):
            self.post(self.a, "imports", dict(args, simulation=value), 400)
        self.assertFalse(Batch.objects.exists())

    def test_hold_survives_refresh_and_blocks_stale_approval(self):
        self.verify(self.candidate())
        batch = self.post(self.a, "imports", self.report([now()]))
        self.review(batch, accept=False)
        held = self.clients[self.c].get("/api/v1/imports/" + batch["id"]).json()
        self.assertEqual(held["lines"][0]["status"], "已暂缓")
        self.assertEqual(held["pending"], 101)
        self.review(batch, 409)
        self.review(held, 400, resume=True)
        resumed = self.review(held, resume=True, accept=False)
        self.assertEqual(resumed["lines"][0]["status"], "可入账")
        self.assertEqual(self.review(resumed)["posted"], 101)

    def test_relist_with_new_evidence_and_preserve_history(self):
        old = self.candidate()
        self.verify(old)
        self.withdraw(old)
        desk = self.clients[self.a].get("/api/v1/publishing").json()
        candidate = desk["candidates"][0]
        self.assertEqual(candidate["relist_of"], uid(old))
        end = now()
        self.post(
            self.c,
            "submissions/" + uid(old) + "/channel",
            {"channel_end": end.isoformat(), "reason": "渠道下架"},
        )
        payload = {
            "external_id": "HW001",
            "evidence": "重新上架",
            "snapshot": candidate["snapshot"],
            "relist_of": uid(old),
        }
        path = "releases/" + candidate["release"] + "/submit"
        response = self.post(self.a, path, payload)
        self.assertEqual(response, self.post(self.a, path, payload))
        sub = old.snapshot.submissions.get(public_id=response["id"])
        self.assertNotEqual(sub.pk, old.pk)
        self.verify(sub)
        old.refresh_from_db()
        self.assertEqual(old.state, "withdrawn")
        self.assertEqual(old.channel_end, end)
        self.assertEqual(sub.state, "live")
        gap = self.post(self.a, "imports", self.report([end]))
        self.assertIsNone(gap["lines"][0]["snapshot"])

    def test_query_count_does_not_grow_per_line(self):
        self.verify(self.candidate())
        counts = []
        for n in (1, 500):
            batch = self.post(
                self.a, "imports", self.report([now()] * n, prefix=f"batch{n}-")
            )
            with CaptureQueriesContext(connection) as read:
                self.clients[self.c].get("/api/v1/imports/" + batch["id"])
            with CaptureQueriesContext(connection) as write:
                result = self.review(batch)
            self.assertEqual(result["posted"], 101)
            counts.append((len(read), len(write)))
        self.assertEqual(counts[0], counts[1])
        self.assertLess(counts[1][1], 45)
        print("query counts", counts)

    def test_unverified_legacy_dates_block_until_backfilled(self):
        sub = self.candidate()
        self.verify(sub)
        start = sub.channel_start
        sub.channel_start = None
        sub.save(update_fields=["channel_start"])
        batch = self.post(self.a, "imports", self.report([now()]))
        self.assertEqual(batch["lines"][0]["status"], "渠道时间待核验")
        self.review(batch, 409, snapshot=uid(sub.snapshot))
        path = "submissions/" + uid(sub) + "/channel"
        dates = {"channel_start": start.isoformat(), "reason": "渠道回执"}
        self.post(self.a, path, dates, 403)
        self.post(self.c, path, dates)
        self.post(self.c, path, dates, 409)
        self.assertEqual(self.review(batch, snapshot=uid(sub.snapshot))["posted"], 101)

    def test_backdating_cannot_move_posted_sale(self):
        old = self.candidate()
        self.verify(old)
        sale = now()
        batch = self.post(
            self.a, "imports", dict(self.report([sale]), simulation=False)
        )
        self.review(batch)
        new = self.candidate("2")
        self.approve_at(new, sale.isoformat(), 409)
        old.refresh_from_db()
        self.assertIsNone(old.channel_end)
        self.assertEqual(old.listing.live, old)

    def test_settlement_month_uses_one_clock(self):
        sub = self.candidate()
        sale = datetime(2024, 12, 31, 16, 5, tzinfo=timezone.utc)
        self.approve_at(sub, (sale - timedelta(hours=1)).isoformat())
        self.assertEqual(period_of(sale), "2025-01")
        self.assertEqual(period_of(sale - timedelta(minutes=6)), "2024-12")
        payload = dict(self.report([sale]), simulation=False)
        first = self.post(self.a, "imports", payload)
        self.assertEqual(self.review(first)["posted"], 101)
        offset = sale.astimezone(timezone(-timedelta(hours=5)))
        duplicate = dict(self.report([offset]), simulation=False)
        self.post(self.a, "imports", dict(duplicate, period="2024-12"), 400)
        other = self.post(self.a, "imports", duplicate)
        self.assertEqual(other["duplicates"], 101)
        self.review(other, 409, snapshot=uid(sub.snapshot))
        self.assertEqual(Posting.objects.count(), 1)

    def test_legacy_posting_in_adjacent_period_blocks_reimport(self):
        sub = self.candidate()
        sale = datetime(2024, 12, 1, 0, 5, tzinfo=timezone.utc)
        self.approve_at(sub, (sale - timedelta(hours=1)).isoformat())
        payload = self.report([sale])
        first = self.post(self.a, "imports", payload)
        self.review(first)
        # Emulate a legacy batch whose month and key used the CSV offset.
        Batch.objects.filter(public_id=first["id"]).update(period="2024-11")
        Posting.objects.update(source_key="0" * 64)
        other = self.post(self.a, "imports", payload)
        self.assertEqual(other["duplicates"], 101)
        self.review(other, 409, snapshot=uid(sub.snapshot))
        self.assertEqual(Posting.objects.count(), 1)

    def test_hold_follows_source_and_blocks_stale_review(self):
        sub = self.candidate()
        self.verify(sub)
        payload = dict(self.report([now()]), simulation=False)
        a = self.post(self.a, "imports", payload)
        stale = self.post(self.a, "imports", dict(payload, csv=payload["csv"] + "\n"))
        held = self.review(a, accept=False)
        self.review(stale, 409)
        other = self.post(self.a, "imports", dict(payload, csv=payload["csv"] + "\r\n"))
        row = other["lines"][0]
        self.assertEqual(row["status"], "来源已暂缓")
        self.assertEqual(row["hold_batch"], a["id"])
        self.review(other, 409, resume=True, accept=False)
        self.review(other, 409, snapshot=uid(sub.snapshot))
        self.assertFalse(Posting.objects.exists())
        trial = self.post(self.a, "imports", dict(payload, simulation=True))
        self.assertEqual(trial["lines"][0]["status"], "可入账")
        self.review(held, resume=True, accept=False)
        self.assertEqual(self.review(stale)["posted"], 101)
        self.review(a, 409)

    def test_hold_survives_missing_source_and_manual_reference(self):
        sub = self.candidate()
        self.verify(sub)
        payload = self.report([now()])
        a = self.post(self.a, "imports", payload)
        self.review(a, accept=False)
        other = self.post(
            self.a, "imports", dict(payload, csv=payload["csv"].replace("A0,", ","))
        )
        self.assertEqual(other["lines"][0]["status"], "来源已暂缓")
        self.review(other, 409, snapshot=uid(sub.snapshot), reference="manual")
