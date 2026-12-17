from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from threading import Barrier

from django.core.management import CommandError, call_command
from django.db import connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.utils.timezone import now

from apps.catalog.tests import Pilot
from apps.releases.tests import photo
from apps.studio.design import uid

from .models import Allocation, Posting, Settlement
from .refunds import split
from .views import HEADER, period_of


class PhaseFour(Pilot, TestCase):
    def book(self, amount, ref, original=None, fee=True, status=200, sim=False):
        date = self.date if amount > 0 else now()
        batch = self.post(
            self.a,
            "imports",
            dict(
                publisher="设计师",
                period=period_of(date),
                currency="CNY",
                simulation=sim,
                csv=HEADER + f"\n{ref},HW001,CN,{date.isoformat()},{amount}",
            ),
        )
        row = batch["lines"][0]
        data = dict(
            line=row["id"],
            snapshot=row["snapshot"],
            accept=True,
            reason="回执",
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
                reason="回执",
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
        self.assertFalse(Settlement.objects.exists())
        self.post(self.a, settle, dict(action="prepare", amount=288))
        payload = dict(action="pay", amount=288, proof=b64encode(photo()).decode())
        case = self.post(
            self.b, "projects/" + self.p + "/disputes", dict(evidence="权属")
        )
        self.assertFalse(self.client.get(self.path).json()["profiles"])
        self.post(self.a, settle, payload, 409)
        close = "disputes/" + case["id"] + "/resolve"
        self.post(self.a, close, dict(evidence="自行处理"), 403)
        self.post(self.c, close, dict(evidence="核验"))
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

    def test_apple(self):
        sub = self.candidate(apple=True)
        self.verify(sub)
        url = (
            "/api/v1/deliveries/"
            + uid(sub)
            + "/face.watchface?platform=apple&device=pilot&os=1&phone=2&region=CN"
        )
        self.assertEqual(self.client.get(url).status_code, 200)
        self.post(self.b, "projects/" + self.p + "/disputes", dict(evidence="权属"))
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
                notes="返工",
                currency="CNY",
                storage=1,
                support=2,
                generation=3,
                adaptation=4,
            ),
        )
        result = self.clients[self.c].get("/api/v1/metrics").json()
        self.assertEqual(result["devices"][0]["success"], 1)
        self.assertEqual(result["notes"][0]["notes"], "返工")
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
        self.assertIn("CNY", out.getvalue())
        import json

        fingerprint = json.loads(out.getvalue())["sha256"]
        call_command("verify_restore", expect=fingerprint, stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command("verify_restore", expect="bad", stdout=StringIO())
        Allocation.objects.update(amount=0)
        with self.assertRaises(CommandError):
            call_command("verify_restore", stdout=StringIO())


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
                    publisher="设计师",
                    period=period_of(date),
                    currency="CNY",
                    simulation=False,
                    csv=HEADER + f"\n{source},HW001,CN,{date.isoformat()},{amount}",
                ),
            )
            line = batch["lines"][0]
            return "imports/" + batch["id"] + "/review", dict(
                line=line["id"],
                snapshot=line["snapshot"],
                accept=True,
                reason="回执",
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
