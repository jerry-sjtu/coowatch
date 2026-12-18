from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO, StringIO
from threading import Barrier

from django.core.management import CommandError, call_command
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import now
from PIL import Image

from apps.catalog.tests import Pilot
from apps.releases.tests import photo
from apps.studio.design import uid

from .models import Allocation, Batch, Posting, Settlement, SettlementEvent
from .operations import proof_bytes
from .refunds import split
from .views import HEADER, digest as batch_digest, period_of


class PhaseFour(Pilot, TestCase):
    def book(self, amount, ref, original=None, fee=True, status=200, sim=False):
        date = self.date if amount > 0 else now()
        batch = self.post(
            self.a,
            "imports",
            dict(
                publisher="Designer",
                period=period_of(date),
                currency="USD",
                simulation=sim,
                csv=HEADER + f"\n{ref},HW001,CN,{date.isoformat()},{amount}",
            ),
        )
        row = batch["lines"][0]
        data = dict(
            line=row["id"],
            snapshot=row["snapshot"],
            accept=True,
            reason="Receipt",
            file_hash=batch["file_hash"],
            digest=batch["digest"],
            category="order",
        )
        if original:
            data.update(original=original, return_fee=fee)
        return self.post(self.c, "imports/" + batch["id"] + "/review", data, status)

    def sale(self):
        self.date = now() - timedelta(days=36)
        self.sub = self.candidate()
        self.post(
            self.c,
            "submissions/" + uid(self.sub) + "/verify",
            dict(
                accept=True,
                reason="Receipt",
                channel_start=(self.date - timedelta(days=1)).isoformat(),
            ),
        )
        return self.book(1000, "sale")["lines"][0]["posting"]

    def test_reversal(self):
        origin = self.sale()
        self.book(-1, "missing", status=409)
        self.book(-1, "sim", origin, status=409, sim=True)
        self.book(-100, "partial", origin)
        self.assertEqual(
            sorted(
                Allocation.objects.filter(original__isnull=False).values_list(
                    "amount", flat=True
                )
            ),
            [-48, -32, -20],
        )
        self.book(-901, "extra", origin, status=409)
        self.book(-900, "no_fee", origin, False, 409)
        self.book(-900, "full", origin)
        self.assertEqual(sum(Allocation.objects.values_list("amount", flat=True)), 0)
        self.assertEqual(Posting.objects.count(), 3)
        groups = self.clients[self.b].get("/api/v1/me/statements").json()["groups"]
        self.assertEqual(sorted(g["total"] for g in groups), [-320, 320])
        self.assertEqual(
            self.clients[self.c]
            .get("/api/v1/metrics", {"period": period_of(self.date)})
            .json()["orders"],
            0,
        )

    def test_dispute_payment(self):
        sale = self.sale()
        row = Allocation.objects.get(party=uid(self.b))
        path = "allocations/" + uid(row) + "/"
        settle = path + "settle"
        self.post(self.a, settle, dict(action="prepare", amount=320))
        self.book(-100, "partial", sale)
        self.assertEqual(Settlement.objects.get().state, "reconcile")
        self.post(self.a, settle, dict(action="prepare", amount=288), 409)
        self.post(
            self.a,
            settle,
            dict(action="confirm_unpaid", amount=320, reason="Bank verified unpaid"),
        )
        self.post(self.a, settle, dict(action="prepare", amount=288))
        payload = dict(action="pay", amount=288, proof=b64encode(photo()).decode())
        case = self.post(
            self.b, "projects/" + self.p + "/disputes", dict(evidence="Ownership")
        )
        self.assertFalse(self.client.get(self.path).json()["profiles"])
        self.post(self.a, settle, payload, 409)
        close = "disputes/" + case["id"] + "/resolve"
        self.post(self.a, close, dict(evidence="Self-resolved"), 403)
        self.post(self.c, close, dict(evidence="Verified"))
        self.post(self.b, settle, payload, 403)
        self.post(self.a, settle, payload)
        self.post(self.a, settle, payload, 409)
        self.assertEqual(
            self.clients[self.b].get("/api/v1/" + path + "proof").status_code, 200
        )
        self.assertEqual(
            self.clients[self.c].get("/api/v1/" + path + "proof").status_code, 404
        )
        self.assertEqual(
            self.clients[self.b].get("/api/v1/operations").json()["entries"][0]["paid"],
            288,
        )
        self.post(self.b, settle, dict(action="receive", amount=288))
        self.book(-900, "rest", sale)
        self.assertEqual(Settlement.objects.get().amount, 288)

    def test_transfer_before_refund_and_retries(self):
        sale = self.sale()
        row = Allocation.objects.get(party=uid(self.b))
        path = f"allocations/{uid(row)}/settle"
        prepare = dict(action="prepare", amount=320)
        self.post(self.a, path, prepare, key="request-1")
        self.book(-100, "partial", sale)
        self.assertEqual(
            self.post(self.a, path, prepare, key="request-1")["state"], "pending"
        )
        self.assertEqual(Settlement.objects.get().state, "reconcile")
        self.post(
            self.a, path, dict(action="prepare", amount=288), 409, key="request-1"
        )
        paid = dict(
            action="confirm_paid", amount=320, proof=b64encode(photo()).decode()
        )
        self.post(self.b, path, paid, 403)
        self.post(self.a, path, dict(paid, action="pay"), 409)
        self.post(self.a, path, paid, key="transfer")
        self.post(self.b, path, dict(action="receive", amount=320), key="receipt")
        self.assertEqual(
            self.post(self.a, path, paid, key="transfer"), {"state": "paid"}
        )
        self.post(self.a, path, dict(paid, amount=288), 409, key="transfer")
        self.assertEqual(SettlementEvent.objects.count(), 3)
        self.assertEqual(Settlement.objects.get().state, "received")
        entry = self.clients[self.b].get("/api/v1/operations").json()["entries"][0]
        self.assertEqual((entry["paid"], entry["due"]), (320, 288))
        self.assertEqual(
            self.post(self.b, path, dict(action="receive", amount=320), key="receipt")[
                "state"
            ],
            "received",
        )
        out = StringIO()
        call_command("verify_restore", stdout=out)
        import json

        original = json.loads(out.getvalue())["sha256"]
        Settlement.objects.update(received=now() + timedelta(hours=2))
        with self.assertRaises(CommandError):
            call_command("verify_restore", expect=original, stdout=StringIO())

    def test_conflict_freezes_only_related_sale(self):
        self.sale()
        self.book(1000, "other")

        def path(ref):
            a = Allocation.objects.get(party=uid(self.b), posting__reference=ref)
            return f"allocations/{uid(a)}/settle"

        args = dict(action="prepare", amount=320)
        pay = dict(action="pay", amount=320, proof=b64encode(photo()).decode())
        self.post(self.a, path("sale"), args)
        batch = self.post(
            self.a,
            "imports",
            dict(
                publisher="Designer",
                period=period_of(self.date),
                currency="USD",
                simulation=False,
                csv=HEADER + f"\nsale,HW001,CN,{self.date.isoformat()},500",
            ),
        )
        self.post(self.a, path("sale"), pay, 409)
        self.post(self.a, path("other"), args)
        self.assertEqual(
            sum(
                e["conflict"]
                for e in self.clients[self.b]
                .get("/api/v1/operations")
                .json()["entries"]
            ),
            1,
        )
        decision = dict(
            line=batch["lines"][0]["id"],
            accept=False,
            dismiss=True,
            snapshot=None,
            reason="Verified channel correction receipt",
            digest=batch["digest"],
            file_hash=batch["file_hash"],
        )
        review = f"imports/{batch['id']}/review"
        self.post(self.a, review, decision, 403)
        result = self.post(self.c, review, decision)
        self.assertEqual(result["lines"][0]["status"], "Dismissed misreport")
        self.post(self.c, review, dict(decision, dismiss=False, accept=True), 409)
        self.post(self.a, path("sale"), pay, key="pay")
        self.assertEqual(
            self.post(self.a, path("sale"), pay, key="pay"), {"state": "paid"}
        )

    def test_conflicting_refund_blocks_prepare(self):
        sale = self.sale()
        self.book(-100, "partial", sale)
        self.book(-200, "partial", sale, status=409)
        a = Allocation.objects.get(party=uid(self.b), original=None)
        self.post(
            self.a,
            f"allocations/{uid(a)}/settle",
            dict(action="prepare", amount=288),
            409,
        )

    def test_restore_payer_change(self):
        self.sale()
        a = Allocation.objects.get(party=uid(self.b))
        path = f"allocations/{uid(a)}/"
        self.post(self.a, path + "settle", dict(action="prepare", amount=320))
        self.post(
            self.a,
            path + "settle",
            dict(action="pay", amount=320, proof=b64encode(photo()).decode()),
        )
        Batch.objects.update(author=self.c)
        self.assertEqual(
            self.clients[self.c].get("/api/v1/" + path + "proof").status_code, 404
        )
        with self.assertRaises(CommandError):
            call_command("verify_restore", stdout=StringIO())

    def test_metrics_query_count(self):
        self.sale()
        self.sub.snapshot.inspection.revision.contributors.add(self.a, self.b)

        def count(n):
            with CaptureQueriesContext(connection) as queries:
                result = (
                    self.clients[self.c]
                    .get("/api/v1/metrics", {"period": period_of(self.date)})
                    .json()
                )
            self.assertEqual(
                (result["orders"], result["live"], result["paid"]), (n, 1, 1)
            )
            return len(queries)

        before = count(1)
        for i in range(9):
            self.book(1000, "order" + str(i))
        after = count(10)
        print("metrics queries (1,10)", before, after)
        self.assertEqual(before, after)

    def test_apple(self):
        sub = self.candidate(apple=True)
        self.verify(sub)
        url = (
            "/api/v1/deliveries/"
            + uid(sub)
            + "/face.watchface?platform=apple&device=pilot&os=1&phone=2&region=CN"
        )
        self.assertEqual(self.client.get(url).status_code, 200)
        self.post(self.b, "projects/" + self.p + "/disputes", dict(evidence="Ownership"))
        self.assertEqual(self.client.get(url).status_code, 410)

    def test_metrics(self):
        self.sale()
        path = "works/" + self.project.slug + "/observe"
        args = dict(submission=uid(self.sub), event="detail")
        args.update(self.post(self.b, path, args))
        self.post(self.b, path, dict(args, event="success"), 400)
        self.post(self.b, path, dict(args, event="start"))
        self.post(self.b, path, dict(args, event="success"))
        self.post(
            self.c,
            "projects/" + self.p + "/interviews",
            dict(
                participant=uid(self.b),
                notes="Rework",
                currency="USD",
                storage=1,
                support=2,
                generation=3,
                adaptation=4,
            ),
        )
        result = self.clients[self.c].get("/api/v1/metrics").json()
        self.assertEqual(result["devices"][0]["success"], 1)
        self.assertEqual(result["notes"][0]["notes"], "Rework")
        self.assertEqual(self.clients[self.b].get("/api/v1/metrics").status_code, 403)

    def test_rounding(self):
        terms = dict(
            fee_bps=0, authors=[dict(id="a", bps=6000), dict(id="b", bps=4000)]
        )
        self.assertEqual(split(2, {"a": 0, "b": 3, "platform": 0}, terms, True)["b"], 2)

    def test_restore(self):
        self.sale()
        out = StringIO()
        call_command("verify_restore", stdout=out)
        self.assertIn("USD", out.getvalue())
        import json

        fingerprint = json.loads(out.getvalue())["sha256"]
        call_command("verify_restore", expect=fingerprint, stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command("verify_restore", expect="bad", stdout=StringIO())
        Allocation.objects.update(amount=0)
        with self.assertRaises(CommandError):
            call_command("verify_restore", stdout=StringIO())

    def test_cross_period_legacy_conflict_dismissal_unblocks_settlement(self):
        # Direction A: legacy posting recorded in adjacent period 2024-11 with sold_at in 2024-12.
        sale_time = datetime(2024, 12, 1, 0, 5, tzinfo=timezone.utc)
        self.date = sale_time
        self.sub = self.candidate()
        self.post(
            self.c,
            "submissions/" + uid(self.sub) + "/verify",
            dict(
                accept=True,
                reason="Receipt",
                channel_start=(sale_time - timedelta(hours=1)).isoformat(),
            ),
        )
        booked = self.book(1000, "sale")
        Batch.objects.filter(public_id=booked["id"]).update(period="2024-11")
        Posting.objects.update(source_key="0" * 64)

        alloc = Allocation.objects.get(party=uid(self.b))
        settle = f"allocations/{uid(alloc)}/settle"
        conflict = self.post(
            self.a,
            "imports",
            dict(
                publisher="Designer",
                period="2024-12",
                currency="USD",
                simulation=False,
                csv=HEADER + f"\nsale,HW001,CN,{sale_time.isoformat()},500",
            ),
        )
        # Author cannot dismiss; independent reviewer sees can_dismiss=True.
        self.assertFalse(conflict["lines"][0]["can_dismiss"])
        as_reviewer = self.clients[self.c].get(
            f"/api/v1/imports/{conflict['id']}"
        ).json()
        self.assertTrue(as_reviewer["lines"][0]["can_dismiss"])
        # Settlement is frozen while conflict exists.
        self.assertTrue(
            self.clients[self.b].get("/api/v1/operations").json()["entries"][0][
                "conflict"
            ]
        )
        self.post(self.a, settle, dict(action="prepare", amount=320), 409)
        decision = dict(
            line=conflict["lines"][0]["id"],
            accept=False,
            dismiss=True,
            snapshot=None,
            reason="Cross-period misreport verified and dismissed",
            digest=conflict["digest"],
            file_hash=conflict["file_hash"],
        )
        review_path = f"imports/{conflict['id']}/review"
        self.post(self.a, review_path, decision, 403)
        dismissed = self.post(self.c, review_path, decision)
        self.assertEqual(dismissed["lines"][0]["status"], "Dismissed misreport")
        self.assertFalse(
            self.clients[self.b].get("/api/v1/operations").json()["entries"][0][
                "conflict"
            ]
        )
        # Direction B: conflicting row in legacy period 2024-11 vs posting in 2024-12.
        Batch.objects.filter(public_id=booked["id"]).update(period="2024-12")
        legacy_conflict = self.post(
            self.a,
            "imports",
            dict(
                publisher="Designer",
                period="2024-11",
                currency="USD",
                simulation=False,
                csv=HEADER
                + f"\nsale,HW001,CN,{(sale_time - timedelta(days=1)).isoformat()},700",
            ),
        )
        # Shift its sold_at into 2024-12 to simulate an old offset-based import.
        legacy_batch = Batch.objects.get(public_id=legacy_conflict["id"])
        legacy_batch.lines.update(sold_at=sale_time)
        legacy_batch.digest = batch_digest(
            legacy_batch, list(legacy_batch.lines.order_by("number"))
        )
        legacy_batch.save(update_fields=["digest"])
        legacy_view = self.clients[self.c].get(
            f"/api/v1/imports/{legacy_conflict['id']}"
        ).json()
        self.assertTrue(legacy_view["lines"][0]["can_dismiss"])
        self.post(self.a, settle, dict(action="prepare", amount=320), 409)
        legacy_dismissed = self.post(
            self.c,
            f"imports/{legacy_conflict['id']}/review",
            dict(
                line=legacy_view["lines"][0]["id"],
                accept=False,
                dismiss=True,
                snapshot=None,
                reason="Legacy misreport dismissed",
                digest=legacy_view["digest"],
                file_hash=legacy_view["file_hash"],
            ),
        )
        self.assertEqual(legacy_dismissed["lines"][0]["status"], "Dismissed misreport")
        # Settlement is unblocked and succeeds.
        self.post(self.a, settle, dict(action="prepare", amount=320))
        self.post(
            self.a,
            settle,
            dict(action="pay", amount=320, proof=b64encode(photo()).decode()),
        )
        self.assertEqual(Settlement.objects.get().state, "paid")

    def test_dismiss_blocked_when_reviewer_authored_existing_posting(self):
        sale_time = datetime(2024, 12, 1, 0, 5, tzinfo=timezone.utc)
        self.date = sale_time
        self.sub = self.candidate()
        self.post(
            self.c,
            "submissions/" + uid(self.sub) + "/verify",
            dict(
                accept=True,
                reason="Receipt",
                channel_start=(sale_time - timedelta(hours=1)).isoformat(),
            ),
        )
        booked = self.book(1000, "sale")
        # Emulate reviewer c being the author of the posted legacy batch.
        Batch.objects.filter(public_id=booked["id"]).update(
            period="2024-11", author=self.c
        )
        Posting.objects.update(source_key="0" * 64)
        conflict = self.post(
            self.a,
            "imports",
            dict(
                publisher="Designer",
                period="2024-12",
                currency="USD",
                simulation=False,
                csv=HEADER + f"\nsale,HW001,CN,{sale_time.isoformat()},500",
            ),
        )
        as_c = self.clients[self.c].get(f"/api/v1/imports/{conflict['id']}").json()
        self.assertFalse(as_c["lines"][0]["can_dismiss"])
        self.post(
            self.c,
            f"imports/{conflict['id']}/review",
            dict(
                line=conflict["lines"][0]["id"],
                accept=False,
                dismiss=True,
                snapshot=None,
                reason="Self-verified",
                digest=conflict["digest"],
                file_hash=conflict["file_hash"],
            ),
            409,
        )

    def test_proof_bytes_exif_transpose(self):
        for fmt in ("JPEG", "PNG"):
            image = Image.new("RGB", (40, 20), (0, 0, 255))
            for x in range(20):
                for y in range(20):
                    image.putpixel((x, y), (255, 0, 0))
            exif = image.getexif()
            exif[274] = 6  # Rotate 90 CW: left(red) becomes top, right(blue) becomes bottom.
            buf = BytesIO()
            image.save(buf, fmt, exif=exif)
            result_bytes = proof_bytes(b64encode(buf.getvalue()).decode())
            with Image.open(BytesIO(result_bytes)) as result:
                self.assertEqual(result.format, "JPEG")
                self.assertEqual(result.size, (20, 40), f"Not transposed for {fmt}")
                top = result.getpixel((10, 5))
                bottom = result.getpixel((10, 35))
                self.assertGreater(top[0], 200)
                self.assertLess(top[2], 50)
                self.assertGreater(bottom[2], 200)
                self.assertLess(bottom[0], 50)
                self.assertIsNone(result.getexif().get(274))


class SettlementRace(Pilot, TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_two_refunds_cannot_consume_same_balance(self):
        sub = self.candidate()
        self.verify(sub)

        def prepare(source, amount):
            date = now()
            batch = self.post(
                self.a,
                "imports",
                dict(
                    publisher="Designer",
                    period=period_of(date),
                    currency="USD",
                    simulation=False,
                    csv=HEADER + f"\n{source},HW001,CN,{date.isoformat()},{amount}",
                ),
            )
            line = batch["lines"][0]
            return "imports/" + batch["id"] + "/review", dict(
                line=line["id"],
                snapshot=line["snapshot"],
                accept=True,
                reason="Receipt",
                file_hash=batch["file_hash"],
                digest=batch["digest"],
            )

        sale = self.post(self.c, *prepare("sale", 1000))["lines"][0]["posting"]
        barrier = Barrier(2)

        def refund(pair):
            path, payload = pair
            try:
                barrier.wait(timeout=8)
                return (
                    self.clients[self.c]
                    .post(
                        "/api/v1/" + path,
                        dict(payload, original=sale, return_fee=True),
                        content_type="application/json",
                    )
                    .status_code
                )
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(
                sorted(pool.map(refund, [prepare("R1", -700), prepare("R2", -700)])),
                [200, 409],
            )
        self.assertEqual(sum(Allocation.objects.values_list("amount", flat=True)), 300)
