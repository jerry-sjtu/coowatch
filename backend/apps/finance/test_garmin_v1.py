from base64 import b64encode
from datetime import datetime, timedelta, timezone
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.utils.timezone import now

from apps.catalog.models import Publisher
from apps.catalog.test_garmin import GarminCatalogSetup
from apps.releases.tests import photo
from apps.studio.design import uid

from .models import Allocation, Batch, Posting, Settlement, SourceLine
from .views import GARMIN_HEADER, HEADER, digest as batch_digest, period_of


class GarminFinanceTests(GarminCatalogSetup, TestCase):
    APP_UUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    def approve_garmin(self, sub, channel_start=None):
        payload = {"accept": True, "reason": "CIQ Live"}
        if channel_start is not None:
            payload["channel_start"] = channel_start.isoformat()
        self.post(self.c, f"submissions/{uid(sub)}/verify", payload)
        sub.refresh_from_db()
        return sub

    def garmin_import(
        self,
        lines,
        period=None,
        simulation=False,
        publisher="Coowatch",
        template="garmin-v1",
        status=None,
    ):
        if period is None:
            period = period_of(now(), "garmin-v1")
        csv_text = GARMIN_HEADER + "\n" + "\n".join(lines)
        return self.post(
            self.a,
            "imports",
            {
                "template": template,
                "publisher": publisher,
                "period": period,
                "currency": "USD",
                "simulation": simulation,
                "csv": csv_text,
            },
            status=status,
        )

    def review_line(
        self,
        batch,
        idx=0,
        status=None,
        accept=True,
        original=None,
        return_fee=None,
        **extra,
    ):
        row = batch["lines"][idx]
        data = {
            "line": row["id"],
            "accept": accept,
            "reason": "Verified",
            "snapshot": row["snapshot"],
            "file_hash": batch["file_hash"],
            "digest": batch["digest"],
            "category": "order",
        }
        if original is not None:
            data["original"] = original
        if return_fee is not None:
            data["return_fee"] = return_fee
        data.update(extra)
        return self.post(self.c, f"imports/{batch['id']}/review", data, status=status)

    def test_imports_metadata_and_publisher_authorization(self):
        Publisher.objects.create(
            user=self.a,
            project=self.project,
            name="HuaweiOnly",
            platform="huawei",
            proof="HW-Proof",
        )
        info = self.clients[self.a].get("/api/v1/imports").json()
        self.assertEqual(info["publishers"], ["HuaweiOnly"])
        self.assertEqual(info["header"], HEADER)
        self.assertEqual(
            info["templates"]["huawei-v1"],
            {"header": HEADER, "publishers": ["HuaweiOnly"]},
        )
        self.assertEqual(
            info["templates"]["garmin-v1"],
            {"header": GARMIN_HEADER, "publishers": ["Coowatch"]},
        )

        sale = now() - timedelta(hours=1)
        # Garmin publisher cannot import huawei-v1; Huawei publisher cannot import garmin-v1.
        self.post(
            self.a,
            "imports",
            {
                "template": "huawei-v1",
                "publisher": "Coowatch",
                "period": period_of(sale, "huawei-v1"),
                "currency": "USD",
                "simulation": True,
                "csv": HEADER + f"\nS1,HW1,CN,{sale.isoformat()},100",
            },
            403,
        )
        self.garmin_import(
            [f"TX1,{self.APP_UUID},GLOBAL,{sale.isoformat()},1000,850"],
            period=period_of(sale, "garmin-v1"),
            publisher="HuaweiOnly",
            status=403,
        )

        # Existing Batch with a different template raises 409 Conflict.
        batch = self.garmin_import(
            [f"TX1,{self.APP_UUID},GLOBAL,{sale.isoformat()},1000,850"],
            period=period_of(sale, "garmin-v1"),
            simulation=True,
        )
        self.assertEqual(batch["template"], "garmin-v1")
        listed = self.clients[self.a].get("/api/v1/imports").json()["batches"]
        self.assertEqual(listed[0]["template"], "garmin-v1")

        # Simulate same file_hash/key imported previously under another template -> 409 Conflict.
        Batch.objects.filter(public_id=batch["id"]).update(template="huawei-v1")
        self.garmin_import(
            [f"TX1,{self.APP_UUID},GLOBAL,{sale.isoformat()},1000,850"],
            period=period_of(sale, "garmin-v1"),
            simulation=True,
            status=409,
        )

    def test_garmin_csv_validation_commission_and_preview(self):
        sale = now() - timedelta(hours=2)
        period = period_of(sale, "garmin-v1")
        sub = self.garmin_candidate(external_id=self.APP_UUID)
        self.approve_garmin(sub, channel_start=sale - timedelta(hours=1))

        bad_rows = [
            "wrong,header,only",  # wrong header handled separately below
            f"TX1,{self.APP_UUID},GLOBAL,,1000,850",  # missing sold_at
            f"TX1,{self.APP_UUID},GLOBAL,{sale.replace(tzinfo=None).isoformat()},1000,850",  # naive sold_at
            f"TX1,{self.APP_UUID},GLOBAL,{(now() + timedelta(hours=1)).isoformat()},1000,850",  # future sold_at
            f"TX1,not-a-uuid,GLOBAL,{sale.isoformat()},1000,850",  # bad UUID
            f"TX1,{self.APP_UUID},GLOBAL,{sale.isoformat()},0,0",  # zero gross
            f"TX1,{self.APP_UUID},GLOBAL,{sale.isoformat()},1000,848",  # outside +-1 of 850
            f"TX1,{self.APP_UUID},GLOBAL,{sale.isoformat()},1000,852",  # outside +-1 of 850
            f"TX1,{self.APP_UUID},GLOBAL,{sale.isoformat()},1,-1",  # sign mismatch
            f"TX1,{self.APP_UUID},GLOBAL,{sale.isoformat()},1,0",  # zero net for positive gross
        ]
        self.post(
            self.a,
            "imports",
            {
                "template": "garmin-v1",
                "publisher": "Coowatch",
                "period": period,
                "currency": "USD",
                "simulation": True,
                "csv": "bad,header\n" + bad_rows[1],
            },
            400,
        )
        for line in bad_rows[1:]:
            self.garmin_import([line], period=period, simulation=True, status=400)

        # Auto-computed net_minor when blank, uppercase UUID normalization, +-1 tolerance.
        batch = self.garmin_import(
            [
                f"TX1,{self.APP_UUID.upper()},GLOBAL,{sale.isoformat()},1000,",
                f"TX2,{self.APP_UUID},GLOBAL,{sale.isoformat()},1000,851",
                f"TX3,{self.APP_UUID},GLOBAL,{sale.isoformat()},105,",
                f"RF1,{self.APP_UUID},GLOBAL,{sale.isoformat()},-1000,",
            ],
            period=period,
            simulation=True,
        )
        self.assertEqual(batch["template"], "garmin-v1")
        l0, l1, l2, l3 = batch["lines"]
        self.assertEqual(l0["external_id"], self.APP_UUID)
        self.assertEqual((l0["gross_minor"], l0["net_minor"], l0["commission_minor"]), (1000, 850, 150))
        self.assertEqual(l0["refund_window_ends"], (sale + timedelta(hours=48)).isoformat())
        self.assertEqual((l1["gross_minor"], l1["net_minor"], l1["commission_minor"]), (1000, 851, 149))
        self.assertEqual((l2["gross_minor"], l2["net_minor"], l2["commission_minor"]), (105, 89, 16))
        self.assertEqual((l3["gross_minor"], l3["net_minor"], l3["commission_minor"]), (-1000, -850, -150))
        self.assertIsNone(l3["refund_window_ends"])

        # Digest for garmin-v1 includes gross_minor and verifies cleanly.
        b_obj = Batch.objects.get(public_id=batch["id"])
        rows = list(b_obj.lines.order_by("number"))
        self.assertEqual(batch_digest(b_obj, rows), b_obj.digest)
        rows[0].gross_minor = 1001
        self.assertNotEqual(batch_digest(b_obj, rows), b_obj.digest)

    def test_utc_vs_utc8_month_boundary(self):
        # 2025-01-31 18:00 UTC is 2025-01 in UTC (garmin-v1), 2025-02 in UTC+8 (huawei-v1).
        boundary = datetime(2025, 1, 31, 18, 0, tzinfo=timezone.utc)
        self.assertEqual(period_of(boundary, "garmin-v1"), "2025-01")
        self.assertEqual(period_of(boundary, "huawei-v1"), "2025-02")

        sub = self.garmin_candidate(external_id=self.APP_UUID)
        self.approve_garmin(sub, channel_start=boundary - timedelta(hours=1))

        # Garmin rejects 2025-02 and accepts 2025-01.
        self.garmin_import(
            [f"TX-BOUND,{self.APP_UUID},GLOBAL,{boundary.isoformat()},1000,850"],
            period="2025-02",
            simulation=True,
            status=400,
        )
        batch = self.garmin_import(
            [f"TX-BOUND,{self.APP_UUID},GLOBAL,{boundary.isoformat()},1000,850"],
            period="2025-01",
            simulation=True,
        )
        self.assertEqual(batch["lines"][0]["status"], "Ready to post")
        res = self.review_line(batch)
        self.assertEqual(res["posted"], 850)

    def test_cross_template_isolation_between_huawei_and_garmin(self):
        # Create a Huawei publisher with the EXACT same name "Coowatch" and same external_id UUID.
        Publisher.objects.create(
            user=self.a,
            project=self.project,
            name="Coowatch",
            platform="huawei",
            proof="HW-Proof",
        )
        sale = now() - timedelta(hours=50)
        period_g = period_of(sale, "garmin-v1")
        period_h = period_of(sale, "huawei-v1")

        # Garmin live submission.
        gsub = self.garmin_candidate(external_id=self.APP_UUID)
        self.approve_garmin(gsub, channel_start=sale - timedelta(hours=1))

        # Huawei batch with same publisher="Coowatch", same source="TX-SHARED", same external_id, different net_minor (and held).
        hw_batch = self.post(
            self.a,
            "imports",
            {
                "template": "huawei-v1",
                "publisher": "Coowatch",
                "period": period_h,
                "currency": "USD",
                "simulation": False,
                "csv": HEADER + f"\nTX-SHARED,{self.APP_UUID},GLOBAL,{sale.isoformat()},999",
            },
        )
        # Put the Huawei row on hold to prove holds do not leak across templates.
        self.review_line(hw_batch, accept=False)

        # Garmin batch with same source="TX-SHARED", same publisher="Coowatch" is completely isolated!
        g_batch = self.garmin_import(
            [f"TX-SHARED,{self.APP_UUID},GLOBAL,{sale.isoformat()},1000,850"],
            period=period_g,
            simulation=False,
        )
        self.assertEqual(g_batch["lines"][0]["status"], "Ready to post")
        self.assertIsNone(g_batch["lines"][0]["hold_batch"])
        posted = self.review_line(g_batch)
        self.assertEqual(posted["posted"], 850)

        # Garmin entry in operations is NOT conflicted by the Huawei held/conflicting row.
        ops = self.clients[self.b].get("/api/v1/operations").json()["entries"]
        self.assertEqual(len(ops), 1)
        self.assertFalse(ops[0]["conflict"])

        # Can also post a Huawei sale under the same publisher & reference namespace ("huawei" vs "garmin-v1").
        from apps.releases.tests import archive
        from apps.studio.jobs import work

        hw_asset = self.upload("huawei", archive("huawei") + b"hw-fin")
        hw_rel = self.post(
            self.a,
            "releases",
            {
                "project": self.p,
                "name": "Tides",
                "platform": "huawei",
                "revision": self.rev,
                "version": "2.0",
                "artifact": hw_asset,
                "publisher": "Coowatch",
                "region": "GLOBAL",
            },
        )
        hw_r = "releases/" + hw_rel["id"]
        self.post(
            self.a,
            hw_r + "/tests",
            {
                "device": "pilot",
                "watch_os": "1",
                "photo": self.upload("photo", photo()),
                "tested_at": now().isoformat(),
                "result": "pass",
                "notes": "Confirmed",
            },
        )
        hw_job = self.post(
            self.a,
            hw_r + "/preflight",
            {
                "revision": self.rev,
                "price_minor": 100,
                "currency": "USD",
                "region": "GLOBAL",
                "publisher": "Coowatch",
            },
        )
        self.assertTrue(work())
        hw_job = self.clients[self.a].get("/api/v1/jobs/" + hw_job["id"]).json()
        hw_snap = self.post(
            self.a,
            hw_r + "/snapshots",
            {
                "job": hw_job["id"],
                "differences": "Matches",
                "shares": {uid(self.a): 6000, uid(self.b): 4000},
                "fee_bps": 2000,
                "agreement": "Agreement",
            },
        )
        for u in [self.a, self.b]:
            self.post(u, "snapshots/" + hw_snap["id"] + "/approve", hw_snap)
        hw_sub = self.post(
            self.a,
            hw_r + "/submit",
            {"snapshot": hw_snap["id"], "external_id": self.APP_UUID, "evidence": "HW-Receipt"},
        )
        self.post(
            self.c,
            f"submissions/{hw_sub['id']}/verify",
            {"accept": True, "reason": "HW Live", "channel_start": (sale - timedelta(hours=1)).isoformat()},
        )
        # Resume the held Huawei row and post it with the exact same source="TX-SHARED"!
        resumed_hw = self.review_line(hw_batch, accept=False, resume=True)
        hw_posted = self.review_line(resumed_hw)
        self.assertEqual(hw_posted["posted"], 999)
        self.assertEqual(Posting.objects.count(), 2)
        g_post, hw_post = sorted(Posting.objects.all(), key=lambda p: p.line.batch.template)
        self.assertNotEqual(g_post.source_key, hw_post.source_key)
        hw_obj = Batch.objects.get(public_id=hw_batch["id"])
        self.assertIsNone(SourceLine.objects.get(batch=hw_obj).gross_minor)
        self.assertEqual(batch_digest(hw_obj, list(hw_obj.lines.all())), hw_obj.digest)
        # Neither sale blocks the other in operations.
        ops_after = self.clients[self.b].get("/api/v1/operations").json()["entries"]
        self.assertEqual(len(ops_after), 2)
        self.assertTrue(all(not e["conflict"] for e in ops_after))

    def test_48_hour_refund_window_blocks_settlement_but_allows_reversals(self):
        recent = now() - timedelta(hours=12)
        sub = self.garmin_candidate(external_id=self.APP_UUID)
        self.approve_garmin(sub, channel_start=recent - timedelta(days=3))

        recent_batch = self.garmin_import(
            [f"TX-RECENT,{self.APP_UUID},GLOBAL,{recent.isoformat()},1000,850"],
            period=period_of(recent, "garmin-v1"),
            simulation=False,
        )
        posted = self.review_line(recent_batch)
        sale_posting = posted["lines"][0]["posting"]

        alloc = Allocation.objects.get(party=uid(self.b), posting__public_id=sale_posting)
        ops = self.clients[self.b].get("/api/v1/operations").json()["entries"]
        self.assertEqual(len(ops), 1)
        self.assertTrue(ops[0]["in_refund_window"])
        self.assertEqual(
            ops[0]["refund_window_ends"],
            (recent + timedelta(hours=48)).isoformat().replace("+00:00", "Z"),
        )

        # Prepare / pay / confirm_paid are all blocked while inside 48h window.
        settle_path = f"allocations/{uid(alloc)}/settle"
        self.post(self.a, settle_path, {"action": "prepare", "amount": alloc.amount}, 409)
        self.post(
            self.a,
            settle_path,
            {"action": "pay", "amount": alloc.amount, "proof": b64encode(photo()).decode()},
            409,
        )
        self.post(
            self.a,
            settle_path,
            {"action": "confirm_paid", "amount": alloc.amount, "proof": b64encode(photo()).decode()},
            409,
        )

        # Refund reversal inside 48h works cleanly (net_minor = -425, 50% reversal).
        refund_at = recent + timedelta(hours=2)
        refund_batch = self.garmin_import(
            [f"RF-RECENT,{self.APP_UUID},GLOBAL,{refund_at.isoformat()},-500,-425"],
            period=period_of(refund_at, "garmin-v1"),
            simulation=False,
        )
        rev_res = self.review_line(
            refund_batch,
            original=sale_posting,
            return_fee=True,
        )
        self.assertEqual(rev_res["posted"], -425)
        self.assertEqual(sum(Allocation.objects.values_list("amount", flat=True)), 425)

        # After 48 hours have elapsed, refund window unlocks settlement.
        old_sale = now() - timedelta(hours=49)
        old_batch = self.garmin_import(
            [f"TX-OLD,{self.APP_UUID},GLOBAL,{old_sale.isoformat()},1000,850"],
            period=period_of(old_sale, "garmin-v1"),
            simulation=False,
        )
        old_res = self.review_line(old_batch)
        old_alloc = Allocation.objects.get(
            party=uid(self.b), posting__public_id=old_res["lines"][0]["posting"]
        )
        old_ops = {
            e["id"]: e
            for e in self.clients[self.b].get("/api/v1/operations").json()["entries"]
        }
        self.assertFalse(old_ops[uid(old_alloc)]["in_refund_window"])
        old_settle = f"allocations/{uid(old_alloc)}/settle"
        self.post(self.a, old_settle, {"action": "prepare", "amount": old_alloc.amount})
        self.post(
            self.a,
            old_settle,
            {
                "action": "pay",
                "amount": old_alloc.amount,
                "proof": b64encode(photo()).decode(),
            },
        )
        self.post(
            self.b,
            old_settle,
            {"action": "receive", "amount": old_alloc.amount},
        )
        self.assertEqual(Settlement.objects.get(allocation=old_alloc).state, "received")

        # verify_restore passes across garmin-v1 batches, reversals, and settlements.
        out = StringIO()
        call_command("verify_restore", stdout=out)
        self.assertIn("USD", out.getvalue())

    def test_cross_template_reversal_rejected(self):
        from apps.releases.tests import archive
        from apps.studio.jobs import work

        Publisher.objects.create(
            user=self.a,
            project=self.project,
            name="Coowatch",
            platform="huawei",
            proof="HW-Proof",
        )
        sale = now() - timedelta(hours=4)

        # Garmin live submission & sale posting
        gsub = self.garmin_candidate(external_id=self.APP_UUID)
        self.approve_garmin(gsub, channel_start=sale - timedelta(hours=2))
        g_batch = self.garmin_import(
            [f"G-SALE,{self.APP_UUID},GLOBAL,{sale.isoformat()},1000,850"],
            period=period_of(sale, "garmin-v1"),
            simulation=False,
        )
        g_sale_posting = self.review_line(g_batch)["lines"][0]["posting"]

        # Huawei live submission & sale posting with same publisher, external_id, region, currency
        hw_asset = self.upload("huawei", archive("huawei") + b"hw-rev")
        hw_rel = self.post(
            self.a,
            "releases",
            {
                "project": self.p,
                "name": "Tides",
                "platform": "huawei",
                "revision": self.rev,
                "version": "3.0",
                "artifact": hw_asset,
                "publisher": "Coowatch",
                "region": "GLOBAL",
            },
        )
        hw_r = "releases/" + hw_rel["id"]
        self.post(
            self.a,
            hw_r + "/tests",
            {
                "device": "pilot",
                "watch_os": "1",
                "photo": self.upload("photo", photo()),
                "tested_at": now().isoformat(),
                "result": "pass",
                "notes": "Confirmed",
            },
        )
        hw_job = self.post(
            self.a,
            hw_r + "/preflight",
            {
                "revision": self.rev,
                "price_minor": 100,
                "currency": "USD",
                "region": "GLOBAL",
                "publisher": "Coowatch",
            },
        )
        self.assertTrue(work())
        hw_job = self.clients[self.a].get("/api/v1/jobs/" + hw_job["id"]).json()
        hw_snap = self.post(
            self.a,
            hw_r + "/snapshots",
            {
                "job": hw_job["id"],
                "differences": "Matches",
                "shares": {uid(self.a): 6000, uid(self.b): 4000},
                "fee_bps": 2000,
                "agreement": "Agreement",
            },
        )
        for u in [self.a, self.b]:
            self.post(u, "snapshots/" + hw_snap["id"] + "/approve", hw_snap)
        hw_sub = self.post(
            self.a,
            hw_r + "/submit",
            {"snapshot": hw_snap["id"], "external_id": self.APP_UUID, "evidence": "HW-Receipt"},
        )
        self.post(
            self.c,
            f"submissions/{hw_sub['id']}/verify",
            {
                "accept": True,
                "reason": "HW Live",
                "channel_start": (sale - timedelta(hours=2)).isoformat(),
            },
        )
        hw_batch = self.post(
            self.a,
            "imports",
            {
                "template": "huawei-v1",
                "publisher": "Coowatch",
                "period": period_of(sale, "huawei-v1"),
                "currency": "USD",
                "simulation": False,
                "csv": HEADER + f"\nHW-SALE,{self.APP_UUID},GLOBAL,{sale.isoformat()},1000",
            },
        )
        hw_sale_posting = self.review_line(hw_batch)["lines"][0]["posting"]

        refund_at = sale + timedelta(hours=1)
        # 1. huawei-v1 refund targeting garmin-v1 sale posting -> 409 Conflict
        hw_refund = self.post(
            self.a,
            "imports",
            {
                "template": "huawei-v1",
                "publisher": "Coowatch",
                "period": period_of(refund_at, "huawei-v1"),
                "currency": "USD",
                "simulation": False,
                "csv": HEADER + f"\nHW-REF,{self.APP_UUID},GLOBAL,{refund_at.isoformat()},-100",
            },
        )
        self.review_line(
            hw_refund,
            status=409,
            original=g_sale_posting,
            return_fee=True,
        )

        # 2. garmin-v1 refund targeting huawei-v1 sale posting -> 409 Conflict
        g_refund = self.garmin_import(
            [f"G-REF,{self.APP_UUID},GLOBAL,{refund_at.isoformat()},-100,-85"],
            period=period_of(refund_at, "garmin-v1"),
            simulation=False,
        )
        self.review_line(
            g_refund,
            status=409,
            original=hw_sale_posting,
            return_fee=True,
        )

        # Neither sale had any reversal posted.
        self.assertEqual(Posting.objects.count(), 2)
