import base64
import hashlib
import json
import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.test import TestCase, override_settings
from django.utils.timezone import now

from apps.billing.adapters import VerifiedSubscriptionPurchase
from apps.accounts import providers
from apps.accounts.models import MemberToken, User
from apps.catalog.models import Listing, Publisher, Submission
from apps.catalog.tests import Pilot
from apps.finance.models import PlayLedgerEntry, PlaySplit
from apps.studio.design import uid

from .adapters import (
    GooglePlayApiAdapter,
    LocalPlayBillingAdapter,
    PlayBillingAuthError,
    PlayBillingVerificationError,
    VerifiedSubscriptionPurchase,
    clear_test_purchases,
    register_test_purchase,
)
from .entitlements import (
    check_catalog_entitlement,
    get_user_entitlements,
    has_active_subscription,
    record_push_download,
)
from .models import (
    BillingWebhookEvent,
    PlayOrder,
    PlayProduct,
    Subscription,
    WatchFaceEntitlement,
    WatchFacePushDownload,
)


def _issue_mobile_user(username="mobile_buyer", name="Mobile Buyer"):
    user = User.objects.create_user(username=username, first_name=name)
    raw_token = f"tok-{username}-{uuid.uuid4().hex}"
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    MemberToken.objects.create(
        user=user,
        token_hash=token_hash,
        device_id="pixel-watch-3",
        expires_at=now() + timedelta(days=30),
    )
    return user, raw_token


def _make_pubsub_rtdn(payload: dict, message_id: str | None = None) -> dict:
    encoded = base64.b64encode(json.dumps(payload).encode()).decode()
    return {
        "message": {
            "data": encoded,
            "messageId": message_id or f"msg-{uuid.uuid4().hex[:12]}",
        },
        "subscription": "projects/coowatch/subscriptions/play-rtdn",
    }


@override_settings(
    SECURE_SSL_REDIRECT=False,
    GOOGLE_PLAY_BILLING_BACKEND="local",
    GOOGLE_PLAY_PACKAGE_NAME="com.coowatch.push",
    GOOGLE_PLAY_SERVICE_FEE_BPS=1500,
    GOOGLE_PLAY_RTDN_TOKEN="test-rtdn-secret-token",
)
class BillingAdapterAndFlowTests(Pilot, TestCase):
    def setUp(self):
        super().setUp()
        clear_test_purchases()
        self.sub = self.candidate()
        self.verify(self.sub)
        self.listing = self.sub.listing
        self.product = PlayProduct.objects.create(
            product_id="wf_tide_01",
            purchase_type="one_time",
            plan_interval="",
            listing=self.listing,
            currency="USD",
            price_minor=199,
            active=True,
        )
        self.monthly_plan = PlayProduct.objects.create(
            product_id="coowatch_sub_monthly",
            purchase_type="subscription",
            plan_interval="monthly",
            currency="USD",
            price_minor=499,
            active=True,
        )
        self.yearly_plan = PlayProduct.objects.create(
            product_id="coowatch_sub_yearly",
            purchase_type="subscription",
            plan_interval="yearly",
            currency="USD",
            price_minor=3999,
            active=True,
        )
        self.buyer, self.buyer_token = _issue_mobile_user("buyer1", "Buyer One")
        self.other, self.other_token = _issue_mobile_user("buyer2", "Buyer Two")

    def tearDown(self):
        clear_test_purchases()
        super().tearDown()

    def _auth(self, token):
        return {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    def test_local_adapter_tokens_and_rejections(self):
        adapter = LocalPlayBillingAdapter()
        monthly = adapter.verify_subscription_purchase(
            "com.coowatch.push", "coowatch_sub_monthly", "local-sub-monthly-abc"
        )
        self.assertEqual(monthly.state, "active")
        self.assertEqual(monthly.plan_interval, "monthly")
        self.assertTrue(monthly.auto_renewing)

        yearly = adapter.verify_subscription_purchase(
            "com.coowatch.push", "coowatch_sub_yearly", "local-sub-yearly-xyz"
        )
        self.assertEqual(yearly.state, "active")
        self.assertEqual(yearly.plan_interval, "yearly")
        self.assertEqual(yearly.gross_minor, 3999)

        item = adapter.verify_product_purchase(
            "com.coowatch.push", "wf_tide_01", "local-item-order1"
        )
        self.assertEqual(item.state, "confirmed")

        for bad in (
            "",
            "   ",
            "invalid-token",
            "bad-123",
            "tampered-tok",
            "local-item-tampered",
            "unknown-random-token",
        ):
            with self.assertRaises(PlayBillingVerificationError):
                adapter.verify_product_purchase("com.coowatch.push", "wf_tide_01", bad)
            with self.assertRaises(PlayBillingVerificationError):
                adapter.verify_subscription_purchase(
                    "com.coowatch.push", "coowatch_sub_monthly", bad
                )

        # Canceled one-time token is rejected
        register_test_purchase("local-item-cancelme", {"state": "canceled"})
        with self.assertRaises(PlayBillingVerificationError):
            adapter.verify_product_purchase(
                "com.coowatch.push", "wf_tide_01", "local-item-cancelme"
            )

    def test_google_play_api_adapter_and_oidc_rtdn(self):
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode()
        sa_json = json.dumps(
            {
                "client_email": "play-sync@coowatch.iam.gserviceaccount.com",
                "private_key": pem,
                "token_uri": "https://oauth2.googleapis.com/token",
            }
        )
        sa_b64 = base64.b64encode(sa_json.encode()).decode()

        with override_settings(
            GOOGLE_PLAY_BILLING_BACKEND="google_play",
            GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_B64=sa_b64,
            GOOGLE_PLAY_RTDN_AUDIENCE="https://api.coowatch.example/rtdn",
            GOOGLE_PLAY_RTDN_SERVICE_ACCOUNT="pubsub@coowatch.iam.gserviceaccount.com",
        ):
            adapter = GooglePlayApiAdapter()
            oauth_resp = MagicMock(status_code=200)
            oauth_resp.json.return_value = {"access_token": "ya29.test-access"}
            prod_resp = MagicMock(status_code=200, content=b"{}")
            prod_resp.json.return_value = {
                "orderId": "GPA.1111-2222-3333",
                "purchaseState": 0,
                "acknowledgementState": 1,
                "purchaseTimeMillis": "1735000000000",
                "regionCode": "US",
            }
            sub_resp = MagicMock(status_code=200, content=b"{}")
            sub_resp.json.return_value = {
                "subscriptionState": "SUBSCRIPTION_STATE_ACTIVE",
                "latestOrderId": "GPA.9999-8888-7777",
                "acknowledgementState": "ACKNOWLEDGEMENT_STATE_ACKNOWLEDGED",
                "startTime": (now() - timedelta(hours=1)).isoformat(),
                "regionCode": "US",
                "lineItems": [
                    {
                        "productId": "coowatch_sub_yearly",
                        "expiryTime": (now() + timedelta(days=365)).isoformat(),
                        "autoRenewingPlan": {"autoRenewEnabled": True},
                    }
                ],
            }

            with (
                patch("apps.billing.adapters.requests.post", return_value=oauth_resp) as m_post,
                patch(
                    "apps.billing.adapters.requests.request",
                    side_effect=[prod_resp, sub_resp],
                ) as m_req,
            ):
                p = adapter.verify_product_purchase(
                    "com.coowatch.push", "wf_tide_01", "gp-tok-1"
                )
                self.assertEqual(p.order_id, "GPA.1111-2222-3333")
                self.assertEqual(p.state, "confirmed")
                s = adapter.verify_subscription_purchase(
                    "com.coowatch.push", "coowatch_sub_yearly", "gp-sub-1"
                )
                self.assertEqual(s.order_id, "GPA.9999-8888-7777")
                self.assertEqual(s.plan_interval, "yearly")
                self.assertTrue(s.auto_renewing)

                self.assertFalse(m_post.call_args.kwargs["allow_redirects"])
                self.assertEqual(m_post.call_args.kwargs["timeout"], (3, 5))
                self.assertFalse(m_req.call_args.kwargs["allow_redirects"])
                self.assertEqual(m_req.call_args.kwargs["timeout"], (3, 8))

            # OIDC RTDN check
            oidc_claims = {
                "iss": "https://accounts.google.com",
                "aud": "https://api.coowatch.example/rtdn",
                "email": "pubsub@coowatch.iam.gserviceaccount.com",
                "email_verified": True,
                "iat": now(),
                "exp": now() + timedelta(minutes=5),
            }
            good_jwt = jwt.encode(oidc_claims, private_key, algorithm="RS256")
            bad_jwt = jwt.encode(
                {**oidc_claims, "email": "evil@attacker.example"},
                private_key,
                algorithm="RS256",
            )
            rtdn_body = _make_pubsub_rtdn({"testNotification": {"version": "1.0"}}, "m1")

            with patch.object(providers.KEYS["google"], "get_signing_key_from_jwt") as keys:
                keys.return_value.key = private_key.public_key()
                req_ok = MagicMock(
                    META={"HTTP_AUTHORIZATION": f"Bearer {good_jwt}"},
                    data=rtdn_body,
                )
                events = adapter.verify_rtdn_message(req_ok)
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0].event_kind, "test")

                req_bad = MagicMock(
                    META={"HTTP_AUTHORIZATION": f"Bearer {bad_jwt}"},
                    data=rtdn_body,
                )
                with self.assertRaises(PlayBillingAuthError):
                    adapter.verify_rtdn_message(req_bad)

    def test_products_endpoint_returns_plans_and_items(self):
        resp = self.client.get("/api/v1/mobile/billing/products")
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual(len(body["plans"]), 2)
        self.assertEqual(
            [p["plan_interval"] for p in body["plans"]], ["monthly", "yearly"]
        )
        self.assertEqual(len(body["items"]), 1)
        self.assertEqual(body["items"][0]["play_product_id"], "wf_tide_01")
        self.assertEqual(body["items"][0]["listing_id"], uid(self.listing))

    def test_single_purchase_verify_idempotency_replay_refund_and_repurchase(self):
        # Unauthenticated rejected
        unauth = self.client.post(
            "/api/v1/mobile/billing/verify",
            {
                "product_id": "wf_tide_01",
                "purchase_token": "local-item-u1",
                "purchase_type": "one_time",
            },
            content_type="application/json",
        )
        self.assertEqual(unauth.status_code, 401)

        # Wrong package_name rejected
        bad_pkg = self.client.post(
            "/api/v1/mobile/billing/verify",
            {
                "product_id": "wf_tide_01",
                "purchase_token": "local-item-u1",
                "purchase_type": "one_time",
                "package_name": "com.evil.clone",
            },
            content_type="application/json",
            **self._auth(self.buyer_token),
        )
        self.assertEqual(bad_pkg.status_code, 400)

        # Confirm purchase
        payload = {
            "product_id": "wf_tide_01",
            "purchase_token": "local-item-order-1",
            "purchase_type": "one_time",
            "package_name": "com.coowatch.push",
        }
        r1 = self.client.post(
            "/api/v1/mobile/billing/verify",
            payload,
            content_type="application/json",
            **self._auth(self.buyer_token),
        )
        self.assertEqual(r1.status_code, 201, r1.content)
        b1 = r1.json()
        self.assertEqual(b1["order"]["state"], "confirmed")
        self.assertEqual(b1["order"]["gross_minor"], 199)
        self.assertEqual(b1["order"]["store_fee_minor"], 30)
        self.assertEqual(b1["order"]["net_minor"], 169)
        self.assertTrue(b1["entitlement"]["active"])
        self.assertEqual(b1["finance_entry"]["net_minor"], 169)

        # Entitlement check
        self.assertEqual(
            check_catalog_entitlement(self.buyer, self.sub, self.listing),
            (True, "purchase"),
        )
        self.assertEqual(
            check_catalog_entitlement(self.other, self.sub, self.listing),
            (False, None),
        )

        # Idempotent duplicate verify -> 200, no duplicate ledger entries
        r2 = self.client.post(
            "/api/v1/mobile/billing/verify",
            payload,
            content_type="application/json",
            **self._auth(self.buyer_token),
        )
        self.assertEqual(r2.status_code, 200, r2.content)
        self.assertEqual(PlayOrder.objects.count(), 1)
        self.assertEqual(PlayLedgerEntry.objects.count(), 1)

        # Cross-account replay -> 409 Conflict
        r_conflict = self.client.post(
            "/api/v1/mobile/billing/verify",
            payload,
            content_type="application/json",
            **self._auth(self.other_token),
        )
        self.assertEqual(r_conflict.status_code, 409)

        # Refund via RTDN voidedPurchaseNotification
        void_msg = _make_pubsub_rtdn(
            {
                "packageName": "com.coowatch.push",
                "voidedPurchaseNotification": {
                    "purchaseToken": "local-item-order-1",
                    "orderId": b1["order"]["order_id"],
                    "productType": 2,
                    "refundType": 1,
                },
            },
            message_id="msg-void-1",
        )
        r_void = self.client.post(
            "/api/v1/mobile/billing/rtdn",
            void_msg,
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer test-rtdn-secret-token",
        )
        self.assertEqual(r_void.status_code, 200, r_void.content)
        self.assertEqual(r_void.json()["status"], "processed")

        self.assertEqual(
            check_catalog_entitlement(self.buyer, self.sub, self.listing),
            (False, None),
        )
        self.assertEqual(
            PlayLedgerEntry.objects.filter(
                order_id=b1["order"]["order_id"], entry_type="refund"
            ).count(),
            1,
        )
        self.assertEqual(
            sum(PlaySplit.objects.values_list("amount", flat=True)), 0
        )

        # Re-purchase after refund with a new token works via update_or_create
        r_re = self.client.post(
            "/api/v1/mobile/billing/verify",
            {
                "product_id": "wf_tide_01",
                "purchase_token": "local-item-order-2",
                "purchase_type": "one_time",
            },
            content_type="application/json",
            **self._auth(self.buyer_token),
        )
        self.assertEqual(r_re.status_code, 201, r_re.content)
        self.assertEqual(
            check_catalog_entitlement(self.buyer, self.sub, self.listing),
            (True, "purchase"),
        )
        self.assertEqual(WatchFaceEntitlement.objects.filter(user=self.buyer).count(), 1)

    def test_subscription_cancel_vs_expiry_vs_revocation_and_rtdn(self):
        # 1. Fail-closed RTDN auth
        rtdn_payload = _make_pubsub_rtdn(
            {"testNotification": {"version": "1.0"}}, "msg-test-auth"
        )
        self.assertIn(
            self.client.post(
                "/api/v1/mobile/billing/rtdn",
                rtdn_payload,
                content_type="application/json",
            ).status_code,
            (401, 403),
        )
        self.assertIn(
            self.client.post(
                "/api/v1/mobile/billing/rtdn",
                rtdn_payload,
                content_type="application/json",
                HTTP_AUTHORIZATION="Bearer wrong-token",
            ).status_code,
            (401, 403),
        )
        with override_settings(GOOGLE_PLAY_RTDN_TOKEN=""):
            self.assertIn(
                self.client.post(
                    "/api/v1/mobile/billing/rtdn",
                    rtdn_payload,
                    content_type="application/json",
                    HTTP_AUTHORIZATION="Bearer test-rtdn-secret-token",
                ).status_code,
                (401, 403),
            )

        # 2. Out-of-order RTDN returns 200 deferred
        out_of_order = _make_pubsub_rtdn(
            {
                "packageName": "com.coowatch.push",
                "subscriptionNotification": {
                    "notificationType": 4,
                    "purchaseToken": "local-sub-monthly-not-yet-verified",
                    "subscriptionId": "coowatch_sub_monthly",
                },
            },
            message_id="msg-deferred-1",
        )
        r_def = self.client.post(
            "/api/v1/mobile/billing/rtdn",
            out_of_order,
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer test-rtdn-secret-token",
        )
        self.assertEqual(r_def.status_code, 200)
        self.assertEqual(r_def.json()["status"], "deferred")
        self.assertEqual(
            BillingWebhookEvent.objects.get(message_id="msg-deferred-1").status,
            "deferred",
        )

        # 3. Verify monthly subscription
        r_sub = self.client.post(
            "/api/v1/mobile/billing/verify",
            {
                "product_id": "coowatch_sub_monthly",
                "purchase_token": "local-sub-monthly-user1",
                "purchase_type": "subscription",
            },
            content_type="application/json",
            **self._auth(self.buyer_token),
        )
        self.assertEqual(r_sub.status_code, 201, r_sub.content)
        self.assertTrue(has_active_subscription(self.buyer))
        self.assertEqual(
            check_catalog_entitlement(self.buyer, self.sub, self.listing),
            (True, "subscription"),
        )
        ent_summary = get_user_entitlements(self.buyer)
        self.assertIsNotNone(ent_summary["subscription"])
        self.assertEqual(ent_summary["subscription"]["state"], "active")

        # 4. RTDN SUBSCRIPTION_CANCELED (type 3): keeps entitlement until expires_at, NO reversal
        cancel_msg = _make_pubsub_rtdn(
            {
                "packageName": "com.coowatch.push",
                "subscriptionNotification": {
                    "notificationType": 3,
                    "purchaseToken": "local-sub-monthly-user1",
                    "subscriptionId": "coowatch_sub_monthly",
                },
            },
            message_id="msg-cancel-1",
        )
        r_cancel = self.client.post(
            "/api/v1/mobile/billing/rtdn",
            cancel_msg,
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer test-rtdn-secret-token",
        )
        self.assertEqual(r_cancel.status_code, 200)
        sub_obj = Subscription.objects.get(user=self.buyer)
        self.assertEqual(sub_obj.state, "canceled")
        self.assertFalse(sub_obj.auto_renewing)
        self.assertTrue(has_active_subscription(self.buyer))
        self.assertEqual(
            PlayLedgerEntry.objects.filter(entry_type="refund").count(), 0
        )

        # 5. Natural expiration offline: once expires_at <= now(), entitlement drops immediately
        Subscription.objects.filter(pk=sub_obj.pk).update(
            expires_at=now() - timedelta(minutes=1)
        )
        self.assertFalse(has_active_subscription(self.buyer))
        self.assertEqual(
            check_catalog_entitlement(self.buyer, self.sub, self.listing),
            (False, None),
        )

        # Restore future expiry and test RTDN SUBSCRIPTION_REVOKED (type 12) -> immediate revoke + finance reversal
        Subscription.objects.filter(pk=sub_obj.pk).update(
            state="active",
            auto_renewing=True,
            expires_at=now() + timedelta(days=20),
        )
        revoke_msg = _make_pubsub_rtdn(
            {
                "packageName": "com.coowatch.push",
                "subscriptionNotification": {
                    "notificationType": 12,
                    "purchaseToken": "local-sub-monthly-user1",
                    "subscriptionId": "coowatch_sub_monthly",
                },
            },
            message_id="msg-revoke-1",
        )
        r_rev = self.client.post(
            "/api/v1/mobile/billing/rtdn",
            revoke_msg,
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer test-rtdn-secret-token",
        )
        self.assertEqual(r_rev.status_code, 200)
        sub_obj.refresh_from_db()
        self.assertEqual(sub_obj.state, "revoked")
        self.assertFalse(has_active_subscription(self.buyer))
        self.assertEqual(
            PlayLedgerEntry.objects.filter(entry_type="refund").count(), 1
        )

        # Orders endpoint lists user orders and subscription
        orders_resp = self.client.get(
            "/api/v1/mobile/billing/orders",
            **self._auth(self.buyer_token),
        )
        self.assertEqual(orders_resp.status_code, 200)
        self.assertEqual(len(orders_resp.json()["orders"]), 1)
        self.assertIsNone(orders_resp.json()["subscription"])
        self.assertEqual(len(orders_resp.json()["subscriptions"]), 1)

    def test_free_entitlement_and_download_deduplication(self):
        # Free watch face entitlement
        free_sub = self.candidate(apple=True)
        self.verify(free_sub)
        self.assertEqual(
            check_catalog_entitlement(None, free_sub, free_sub.listing),
            (True, "free"),
        )

        # Download deduplication per (user, submission, period)
        build_id_1 = uuid.uuid4()
        build_id_2 = uuid.uuid4()
        dl1 = record_push_download(self.buyer, build_id_1, self.sub, "subscription")
        dl2 = record_push_download(self.buyer, build_id_2, self.sub, "subscription")
        self.assertEqual(dl1.pk, dl2.pk)
        self.assertEqual(
            WatchFacePushDownload.objects.filter(
                user=self.buyer, submission=self.sub
            ).count(),
            1,
        )
        dl2.refresh_from_db()
        self.assertEqual(str(dl2.build_id), str(build_id_2))

    def test_product_to_listing_substitution_rejected(self):
        from apps.projects.models import Project
        from apps.studio.models import Variant

        proj2 = Project.objects.create(slug="other-watch-face", name="Other Watch Face")
        var2 = Variant.objects.create(project=proj2, platform="huawei")
        listing2 = Listing.objects.create(variant=var2, region="GLOBAL")
        PlayProduct.objects.create(
            product_id="wf_expensive_02",
            purchase_type="one_time",
            plan_interval="",
            listing=listing2,
            currency="USD",
            price_minor=999,
            active=True,
        )
        # Attempt to use cheap product_id wf_tide_01 to unlock listing2
        resp = self.client.post(
            "/api/v1/mobile/billing/verify",
            {
                "product_id": "wf_tide_01",
                "purchase_token": "local-item-subst-1",
                "purchase_type": "one_time",
                "listing_id": uid(listing2),
            },
            content_type="application/json",
            **self._auth(self.buyer_token),
        )
        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertIn("does not match", str(resp.json()["details"]))
        self.assertFalse(
            WatchFaceEntitlement.objects.filter(
                user=self.buyer, listing=listing2, active=True
            ).exists()
        )
        self.assertEqual(PlayOrder.objects.count(), 0)

    def test_one_time_replay_and_refund_succeed_after_listing_withdrawal(self):
        payload = {
            "product_id": "wf_tide_01",
            "purchase_token": "local-item-withdraw-1",
            "purchase_type": "one_time",
        }
        r1 = self.client.post(
            "/api/v1/mobile/billing/verify",
            payload,
            content_type="application/json",
            **self._auth(self.buyer_token),
        )
        self.assertEqual(r1.status_code, 201, r1.content)
        self.withdraw(self.sub)

        # Replay succeeds even after listing withdrawal
        r_replay = self.client.post(
            "/api/v1/mobile/billing/verify",
            payload,
            content_type="application/json",
            **self._auth(self.buyer_token),
        )
        self.assertEqual(r_replay.status_code, 200, r_replay.content)

        # Refund via verify succeeds even after listing withdrawal
        r_refund = self.client.post(
            "/api/v1/mobile/billing/verify",
            {
                "product_id": "wf_tide_01",
                "purchase_token": "local-refund-item-withdraw-1",
                "purchase_type": "one_time",
            },
            content_type="application/json",
            **self._auth(self.buyer_token),
        )
        self.assertEqual(r_refund.status_code, 200, r_refund.content)
        self.assertEqual(r_refund.json()["order"]["state"], "refunded")
        self.assertFalse(
            WatchFaceEntitlement.objects.filter(
                user=self.buyer, listing=self.listing, active=True
            ).exists()
        )
        self.assertEqual(sum(PlaySplit.objects.values_list("amount", flat=True)), 0)

    def test_google_play_subscription_and_rtdn_renewal_use_play_product_pricing(self):
        t0 = now()
        initial_verified = VerifiedSubscriptionPurchase(
            order_id="GPA.GP.SUB.1",
            product_id="coowatch_sub_monthly",
            plan_interval="monthly",
            package_name="com.coowatch.push",
            purchase_token="gp-sub-tok-1",
            state="active",
            started_at=t0,
            expires_at=t0 + timedelta(days=30),
            auto_renewing=True,
            acknowledged=True,
            gross_minor=0,
            currency="USD",
            region="US",
            purchased_at=t0,
            raw_payload={"subscriptionState": "SUBSCRIPTION_STATE_ACTIVE"},
        )
        renewal_verified = VerifiedSubscriptionPurchase(
            order_id="GPA.GP.SUB.2",
            product_id="coowatch_sub_monthly",
            plan_interval="monthly",
            package_name="com.coowatch.push",
            purchase_token="gp-sub-tok-1",
            state="active",
            started_at=t0,
            expires_at=t0 + timedelta(days=60),
            auto_renewing=True,
            acknowledged=True,
            gross_minor=0,
            currency="USD",
            region="US",
            purchased_at=t0 + timedelta(days=30),
            raw_payload={"subscriptionState": "SUBSCRIPTION_STATE_ACTIVE"},
        )
        with (
            override_settings(GOOGLE_PLAY_BILLING_BACKEND="google_play"),
            patch.object(
                GooglePlayApiAdapter,
                "verify_subscription_purchase",
                side_effect=[initial_verified, renewal_verified],
            ),
            patch.object(
                GooglePlayApiAdapter,
                "verify_rtdn_message",
            ) as mock_rtdn,
        ):
            r1 = self.client.post(
                "/api/v1/mobile/billing/verify",
                {
                    "product_id": "coowatch_sub_monthly",
                    "purchase_token": "gp-sub-tok-1",
                    "purchase_type": "subscription",
                },
                content_type="application/json",
                **self._auth(self.buyer_token),
            )
            self.assertEqual(r1.status_code, 201, r1.content)
            self.assertEqual(r1.json()["order"]["gross_minor"], 499)
            self.assertEqual(r1.json()["finance_entry"]["net_minor"], 424)

            from .adapters import RtdnEvent

            mock_rtdn.return_value = [
                RtdnEvent(
                    message_id="msg-gp-renew-1",
                    package_name="com.coowatch.push",
                    event_kind="subscription",
                    notification_type=2,
                    purchase_token="gp-sub-tok-1",
                    product_id="coowatch_sub_monthly",
                    order_id="GPA.GP.SUB.2",
                    event_time=t0 + timedelta(days=30),
                    raw_payload={"subscriptionNotification": {"notificationType": 2}},
                )
            ]
            r_renew = self.client.post(
                "/api/v1/mobile/billing/rtdn",
                {},
                content_type="application/json",
            )
            self.assertEqual(r_renew.status_code, 200, r_renew.content)
            renewed_order = PlayOrder.objects.get(order_id="GPA.GP.SUB.2")
            self.assertEqual(renewed_order.gross_minor, 499)
            self.assertEqual(renewed_order.net_minor, 424)
            self.assertEqual(
                PlayLedgerEntry.objects.get(order_id="GPA.GP.SUB.2").net_minor, 424
            )

    def test_out_of_order_rtdn_renewal_does_not_reactivate_revoked_or_expired_subscription(self):
        r1 = self.client.post(
            "/api/v1/mobile/billing/verify",
            {
                "product_id": "coowatch_sub_monthly",
                "purchase_token": "local-sub-monthly-ooo1",
                "purchase_type": "subscription",
            },
            content_type="application/json",
            **self._auth(self.buyer_token),
        )
        self.assertEqual(r1.status_code, 201, r1.content)
        order_id = r1.json()["order"]["order_id"]

        # Fixture now reports expired when RTDN RECOVERED/RENEWED arrives out of order
        register_test_purchase(
            "local-sub-monthly-ooo1",
            {
                "order_id": order_id,
                "state": "expired",
                "auto_renewing": False,
                "expires_at": (now() - timedelta(hours=2)).isoformat(),
            },
        )
        r_exp = self.client.post(
            "/api/v1/mobile/billing/rtdn",
            _make_pubsub_rtdn(
                {
                    "packageName": "com.coowatch.push",
                    "subscriptionNotification": {
                        "notificationType": 1,
                        "purchaseToken": "local-sub-monthly-ooo1",
                        "subscriptionId": "coowatch_sub_monthly",
                    },
                },
                message_id="msg-ooo-expired",
            ),
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer test-rtdn-secret-token",
        )
        self.assertEqual(r_exp.status_code, 200)
        sub_obj = Subscription.objects.get(user=self.buyer)
        self.assertEqual(sub_obj.state, "expired")
        self.assertFalse(has_active_subscription(self.buyer))

        # Fixture now reports revoked when RTDN RENEWED arrives out of order -> revokes + reverses
        register_test_purchase(
            "local-sub-monthly-ooo1",
            {
                "order_id": order_id,
                "state": "revoked",
                "auto_renewing": False,
            },
        )
        r_rev = self.client.post(
            "/api/v1/mobile/billing/rtdn",
            _make_pubsub_rtdn(
                {
                    "packageName": "com.coowatch.push",
                    "subscriptionNotification": {
                        "notificationType": 2,
                        "purchaseToken": "local-sub-monthly-ooo1",
                        "subscriptionId": "coowatch_sub_monthly",
                    },
                },
                message_id="msg-ooo-revoked",
            ),
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer test-rtdn-secret-token",
        )
        self.assertEqual(r_rev.status_code, 200)
        sub_obj.refresh_from_db()
        self.assertEqual(sub_obj.state, "revoked")
        self.assertFalse(has_active_subscription(self.buyer))
        self.assertEqual(
            sum(PlayLedgerEntry.objects.values_list("net_minor", flat=True)), 0
        )
