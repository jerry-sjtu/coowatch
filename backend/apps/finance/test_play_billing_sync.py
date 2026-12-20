import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from io import StringIO

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils.timezone import now

from apps.accounts.models import User
from apps.billing.entitlements import record_push_download
from apps.billing.models import PlayOrder, Subscription, WatchFacePushDownload
from apps.catalog.tests import Pilot
from apps.finance.models import PlayLedgerEntry, PlaySplit
from apps.finance.play_sync import (
    distribute_subscription_pool,
    reverse_play_order,
    sync_play_order,
)
from apps.finance.views import distribute
from apps.studio.design import uid


@override_settings(
    SECURE_SSL_REDIRECT=False,
    GOOGLE_PLAY_SERVICE_FEE_BPS=1500,
)
class PlayBillingFinanceSyncTests(Pilot, TestCase):
    def setUp(self):
        super().setUp()
        self.sub1 = self.candidate("1.0")
        self.verify(self.sub1)
        self.sub2 = self.candidate("2.0")
        self.verify(self.sub2)
        self.buyer1 = User.objects.create_user(username="play_u1", first_name="Play U1")
        self.buyer2 = User.objects.create_user(username="play_u2", first_name="Play U2")
        self.buyer3 = User.objects.create_user(username="play_u3", first_name="Play U3")

    def _make_order(
        self,
        *,
        order_id: str,
        purchase_type: str = "one_time",
        gross_minor: int = 1000,
        currency: str = "USD",
        submission=None,
        purchased_at=None,
        user=None,
    ):
        purchased_at = purchased_at or now()
        store_fee = (gross_minor * 1500 + 5000) // 10000
        return PlayOrder.objects.create(
            user=user or self.buyer1,
            order_id=order_id,
            purchase_token_hash=hashlib.sha256(order_id.encode()).hexdigest(),
            purchase_type=purchase_type,
            product_id="wf_test_01" if purchase_type == "one_time" else "coowatch_sub_monthly",
            package_name="com.coowatch.push",
            listing=submission.listing if submission else None,
            submission=submission,
            gross_minor=gross_minor,
            store_fee_minor=store_fee,
            net_minor=gross_minor - store_fee,
            currency=currency,
            region="GLOBAL",
            state="confirmed",
            purchased_at=purchased_at,
        )

    def test_single_purchase_sync_splits_match_cocreation_and_reverse(self):
        order = self._make_order(
            order_id="GPA.PLAY.SINGLE.1",
            purchase_type="one_time",
            gross_minor=1000,
            submission=self.sub1,
        )
        entry = sync_play_order(order, submission=self.sub1)
        self.assertEqual(entry.store_fee_minor, 150)
        self.assertEqual(entry.net_minor, 850)
        self.assertTrue(entry.pool_settled)

        # Idempotent call
        entry2 = sync_play_order(order, submission=self.sub1)
        self.assertEqual(entry.pk, entry2.pk)
        self.assertEqual(PlayLedgerEntry.objects.count(), 1)

        # Net = 850, fee_bps = 2000 -> platform = 170, pool = 680 -> a (6000 bps) = 408, b (4000 bps) = 272
        splits = {s.party: s for s in entry.splits.all()}
        self.assertEqual(splits["platform"].amount, 170)
        self.assertEqual(splits["platform"].bps, 2000)
        self.assertEqual(splits[uid(self.a)].amount, 408)
        self.assertEqual(splits[uid(self.a)].bps, 6000)
        self.assertEqual(splits[uid(self.b)].amount, 272)
        self.assertEqual(splits[uid(self.b)].bps, 4000)
        self.assertEqual(
            splits[uid(self.a)].split_key, f"{self.sub1.public_id.hex}:{uid(self.a)}"
        )

        # Statements & Operations surface Play splits
        stmt_b = self.clients[self.b].get("/api/v1/me/statements").json()
        self.assertEqual(stmt_b["groups"], [])
        self.assertEqual(len(stmt_b["play_groups"]), 1)
        self.assertEqual(stmt_b["play_groups"][0]["total"], 408 if self.b == self.a else 272)
        line = stmt_b["play_groups"][0]["lines"][0]
        self.assertEqual(line["name"], "Tides")
        self.assertEqual(line["version"], "1.0")
        self.assertEqual(line["bps"], 4000)
        self.assertEqual(line["snapshot"], uid(self.sub1.snapshot))

        # Simulation=1 excludes real Play groups
        stmt_sim = self.clients[self.b].get("/api/v1/me/statements?simulation=1").json()
        self.assertEqual(stmt_sim["play_groups"], [])

        ops_b = self.clients[self.b].get("/api/v1/operations").json()
        self.assertEqual(len(ops_b["play_entries"]), 1)
        self.assertEqual(ops_b["play_entries"][0]["due"], 272)
        self.assertEqual(ops_b["play_entries"][0]["state"], "confirmed")

        # verify_restore passes on sale
        out = StringIO()
        call_command("verify_restore", stdout=out)
        self.assertIn("play/USD", out.getvalue())

        # Reversal creates exact negative PlayLedgerEntry + PlaySplit idempotently
        rev = reverse_play_order(order)
        rev2 = reverse_play_order(order)
        self.assertEqual(rev.pk, rev2.pk)
        self.assertEqual(rev.net_minor, -850)
        self.assertEqual(
            sum(PlaySplit.objects.values_list("amount", flat=True)), 0
        )

        stmt_b_after = self.clients[self.b].get("/api/v1/me/statements").json()
        self.assertEqual(stmt_b_after["play_groups"][0]["total"], 0)
        ops_b_after = self.clients[self.b].get("/api/v1/operations").json()
        self.assertEqual(ops_b_after["play_entries"][0]["due"], 0)
        self.assertEqual(ops_b_after["play_entries"][0]["state"], "reversed")

        # verify_restore passes after refund
        call_command("verify_restore", stdout=StringIO())

    def test_subscription_pool_distribution_cross_currency_and_restore_tamper_detection(self):
        purchased_at = now()
        period = purchased_at.astimezone(timezone.utc).strftime("%Y-%m")

        # Create non-USD (EUR) subscription order with gross 1000 -> store_fee 150 -> net 850
        eur_sub_order = self._make_order(
            order_id="GPA.PLAY.SUB.EUR.1",
            purchase_type="subscription",
            gross_minor=1000,
            currency="EUR",
            submission=None,
            purchased_at=purchased_at,
            user=self.buyer1,
        )
        pool_entry = sync_play_order(eur_sub_order)
        self.assertFalse(pool_entry.pool_settled)
        self.assertEqual(pool_entry.creator_pool_minor, 850)
        self.assertEqual(pool_entry.platform_fee_minor, 0)

        # Record deduplicated subscription downloads (2 for sub1, 1 for sub2)
        # Repeat download by buyer1 on sub1 must not inflate weight!
        b1 = uuid.uuid4()
        b2 = uuid.uuid4()
        record_push_download(self.buyer1, b1, self.sub1, "subscription")
        record_push_download(self.buyer1, b1, self.sub1, "subscription")  # duplicate ignored
        record_push_download(self.buyer2, b1, self.sub1, "subscription")
        record_push_download(self.buyer3, b2, self.sub2, "subscription")
        # Purchase download must NOT count towards subscription pool weight
        record_push_download(self.buyer2, b2, self.sub2, "purchase")

        self.assertEqual(
            WatchFacePushDownload.objects.filter(
                period=period, entitlement_source="subscription"
            ).count(),
            3,
        )

        # Distribute EUR pool across USD-listed watch faces with pool fee_bps=2000:
        # 850 * 20% = 170 pool:platform; remaining 680 split 2:1 -> sub1=453, sub2=227 (exact largest remainder)
        summary = distribute_subscription_pool(period, "EUR", fee_bps=2000)
        self.assertEqual(summary["settled_entries"], 1)
        self.assertEqual(summary["total_distributed_minor"], 850)

        pool_entry.refresh_from_db()
        self.assertTrue(pool_entry.pool_settled)
        self.assertEqual(pool_entry.platform_fee_minor, 170)

        splits_by_key = {s.split_key: s for s in pool_entry.splits.all()}
        self.assertEqual(splits_by_key["pool:platform"].amount, 170)
        # sub1 gets 453 -> a: 60% = 272 (271.8 -> +1 rem), b: 40% = 181
        sub1_a = splits_by_key[f"{self.sub1.public_id.hex}:{uid(self.a)}"].amount
        sub1_b = splits_by_key[f"{self.sub1.public_id.hex}:{uid(self.b)}"].amount
        sub2_a = splits_by_key[f"{self.sub2.public_id.hex}:{uid(self.a)}"].amount
        sub2_b = splits_by_key[f"{self.sub2.public_id.hex}:{uid(self.b)}"].amount
        self.assertEqual(sub1_a + sub1_b, 453)
        self.assertEqual(sub2_a + sub2_b, 227)
        self.assertEqual(170 + sub1_a + sub1_b + sub2_a + sub2_b, 850)

        # verify_restore passes on settled multi-submission subscription pool
        out = StringIO()
        call_command("verify_restore", stdout=out)
        fingerprint = json.loads(out.getvalue())["sha256"]
        call_command("verify_restore", expect=fingerprint, stdout=StringIO())

        # Post-settlement refund reverses every split accurately
        rev = reverse_play_order(eur_sub_order)
        self.assertEqual(rev.splits.count(), pool_entry.splits.count())
        self.assertEqual(
            sum(PlaySplit.objects.values_list("amount", flat=True)), 0
        )
        call_command("verify_restore", stdout=StringIO())

        # Tampering a PlaySplit causes verify_restore to fail with CommandError
        PlaySplit.objects.filter(entry=pool_entry, split_key="pool:platform").update(
            amount=999
        )
        with self.assertRaises(CommandError):
            call_command("verify_restore", stdout=StringIO())

    def test_pre_settlement_refund_blocks_subsequent_pool_distribution(self):
        purchased_at = now()
        period = purchased_at.astimezone(timezone.utc).strftime("%Y-%m")
        sub_order = self._make_order(
            order_id="GPA.PLAY.SUB.REFUND.EARLY",
            purchase_type="subscription",
            gross_minor=499,
            currency="USD",
            submission=None,
            purchased_at=purchased_at,
        )
        sale_entry = sync_play_order(sub_order)
        reverse_play_order(sub_order)
        record_push_download(self.buyer1, uuid.uuid4(), self.sub1, "subscription")
        summary = distribute_subscription_pool(period, "USD")
        self.assertEqual(summary["settled_entries"], 0)
        sale_entry.refresh_from_db()
        self.assertTrue(sale_entry.pool_settled)
        self.assertEqual(PlaySplit.objects.count(), 0)
        call_command("verify_restore", stdout=StringIO())

    def test_settle_play_subscriptions_management_command(self):
        purchased_at = now()
        period = purchased_at.astimezone(timezone.utc).strftime("%Y-%m")
        sub_order = self._make_order(
            order_id="GPA.PLAY.SUB.CMD.1",
            purchase_type="subscription",
            gross_minor=1000,
            currency="USD",
            submission=None,
            purchased_at=purchased_at,
        )
        sale_entry = sync_play_order(sub_order)
        record_push_download(self.buyer1, uuid.uuid4(), self.sub1, "subscription")

        out = StringIO()
        call_command(
            "settle_play_subscriptions",
            period=period,
            currency="usd",
            fee_bps=2000,
            stdout=out,
        )
        summary = json.loads(out.getvalue())
        self.assertEqual(summary["settled_entries"], 1)
        self.assertEqual(summary["total_distributed_minor"], 850)
        sale_entry.refresh_from_db()
        self.assertTrue(sale_entry.pool_settled)
        self.assertEqual(sale_entry.platform_fee_minor, 170)

        with self.assertRaises(CommandError):
            call_command("settle_play_subscriptions", period="bad", stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command("settle_play_subscriptions", currency="US", stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command("settle_play_subscriptions", fee_bps=20000, stdout=StringIO())
