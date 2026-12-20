import hashlib
import uuid
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils.timezone import now

from apps.accounts.models import MemberToken, User
from apps.finance.models import PlayLedgerEntry

from .adapters import clear_test_purchases
from .entitlements import has_active_subscription
from .models import PlayProduct, Subscription


@override_settings(
    SECURE_SSL_REDIRECT=False,
    GOOGLE_PLAY_BILLING_BACKEND="local",
    GOOGLE_PLAY_PACKAGE_NAME="com.coowatch.push",
    GOOGLE_PLAY_SERVICE_FEE_BPS=1500,
    GOOGLE_PLAY_RTDN_TOKEN="challenger-rtdn-secret",
)
class Phase8BillingRevocationRegressionTests(TestCase):
    def setUp(self):
        super().setUp()
        clear_test_purchases()
        PlayProduct.objects.create(
            product_id="coowatch_sub_monthly",
            purchase_type="subscription",
            plan_interval="monthly",
            currency="USD",
            price_minor=499,
            active=True,
        )
        self.user = User.objects.create_user(
            username="challenger_sub_user", first_name="Sub User"
        )
        self.raw_token = f"tok-{uuid.uuid4().hex}"
        MemberToken.objects.create(
            user=self.user,
            token_hash=hashlib.sha256(self.raw_token.encode()).hexdigest(),
            device_id="pixel-watch-4",
            expires_at=now() + timedelta(days=30),
        )

    def tearDown(self):
        clear_test_purchases()
        super().tearDown()

    def test_subscription_revoked_token_matching_existing_order_revokes_prior_subscription(
        self,
    ):
        hdr = {"HTTP_AUTHORIZATION": f"Bearer {self.raw_token}"}
        r1 = self.client.post(
            "/api/v1/mobile/billing/verify",
            {
                "product_id": "coowatch_sub_monthly",
                "purchase_token": "local-sub-canceled-tok1",
                "purchase_type": "subscription",
            },
            content_type="application/json",
            **hdr,
        )
        self.assertEqual(r1.status_code, 201, r1.content)
        self.assertTrue(has_active_subscription(self.user))

        # Revoke the same order via local-revoked-sub-* (maps to identical order_id)
        r2 = self.client.post(
            "/api/v1/mobile/billing/verify",
            {
                "product_id": "coowatch_sub_monthly",
                "purchase_token": "local-revoked-sub-canceled-tok1",
                "purchase_type": "subscription",
            },
            content_type="application/json",
            **hdr,
        )
        self.assertEqual(r2.status_code, 200, r2.content)
        self.assertEqual(r2.json()["order"]["state"], "revoked")
        self.assertEqual(
            sum(PlayLedgerEntry.objects.values_list("net_minor", flat=True)), 0
        )

        # Once the subscription order is refunded/revoked, the user MUST NOT retain active subscription access
        self.assertFalse(has_active_subscription(self.user))
        self.assertFalse(
            Subscription.objects.filter(
                user=self.user,
                state__in=("active", "grace", "canceled"),
                expires_at__gt=now(),
            ).exists()
        )

    def test_currency_aware_micros_conversion(self):
        from .adapters import _micros_to_minor

        self.assertEqual(_micros_to_minor(4_990_000, "USD"), 499)
        self.assertEqual(_micros_to_minor(500_000_000, "JPY"), 500)
        self.assertEqual(_micros_to_minor(1_500_000, "KWD"), 1500)

    def test_multi_event_rtdn_processes_both_events_and_rejects_foreign_package(self):
        import base64
        import json
        from .models import BillingWebhookEvent

        hdr = {"HTTP_AUTHORIZATION": f"Bearer {self.raw_token}"}
        r1 = self.client.post(
            "/api/v1/mobile/billing/verify",
            {
                "product_id": "coowatch_sub_monthly",
                "purchase_token": "local-sub-monthly-bundle-tok",
                "purchase_type": "subscription",
            },
            content_type="application/json",
            **hdr,
        )
        self.assertEqual(r1.status_code, 201, r1.content)
        order_id = r1.json()["order"]["order_id"]

        # Envelope with BOTH subscriptionNotification (active/renew) AND voidedPurchaseNotification
        inner = {
            "packageName": "com.coowatch.push",
            "eventTimeMillis": str(int(now().timestamp() * 1000)),
            "subscriptionNotification": {
                "notificationType": 3,
                "purchaseToken": "local-sub-monthly-bundle-tok",
                "subscriptionId": "coowatch_sub_monthly",
            },
            "voidedPurchaseNotification": {
                "purchaseToken": "local-sub-monthly-bundle-tok",
                "orderId": order_id,
                "refundType": 1,
            },
        }
        envelope = {
            "message": {
                "messageId": "bundle-msg-1",
                "data": base64.b64encode(json.dumps(inner).encode()).decode(),
            }
        }
        r_rtdn = self.client.post(
            "/api/v1/mobile/billing/rtdn",
            envelope,
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer challenger-rtdn-secret",
        )
        self.assertEqual(r_rtdn.status_code, 200, r_rtdn.content)
        self.assertFalse(has_active_subscription(self.user))
        self.assertTrue(
            BillingWebhookEvent.objects.filter(message_id="bundle-msg-1:subscription").exists()
        )
        self.assertTrue(
            BillingWebhookEvent.objects.filter(message_id="bundle-msg-1:voided").exists()
        )

        # Foreign package event is ignored
        foreign = {
            "message": {
                "messageId": "foreign-pkg-1",
                "data": base64.b64encode(
                    json.dumps(
                        {
                            "packageName": "com.other.app",
                            "eventTimeMillis": str(int(now().timestamp() * 1000)),
                            "voidedPurchaseNotification": {
                                "purchaseToken": "local-sub-bundle-tok",
                                "orderId": order_id,
                            },
                        }
                    ).encode()
                ).decode(),
            }
        }
        r_foreign = self.client.post(
            "/api/v1/mobile/billing/rtdn",
            foreign,
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer challenger-rtdn-secret",
        )
        self.assertEqual(r_foreign.status_code, 200, r_foreign.content)
        self.assertEqual(
            BillingWebhookEvent.objects.get(message_id="foreign-pkg-1").status,
            "ignored",
        )

    def test_subscription_product_mismatch_rejected(self):
        from .adapters import register_test_purchase

        register_test_purchase(
            "tok-mismatch-1",
            {
                "purchase_type": "subscription",
                "order_id": "GPA.MISMATCH.1",
                "product_id": "coowatch_sub_monthly",
                "state": "active",
                "gross_minor": 499,
                "currency": "USD",
            },
        )
        hdr = {"HTTP_AUTHORIZATION": f"Bearer {self.raw_token}"}
        resp = self.client.post(
            "/api/v1/mobile/billing/verify",
            {
                "product_id": "coowatch_sub_yearly",
                "purchase_token": "tok-mismatch-1",
                "purchase_type": "subscription",
            },
            content_type="application/json",
            **hdr,
        )
        self.assertEqual(resp.status_code, 400, resp.content)

    def test_rtdn_non_ascii_token_does_not_500(self):
        resp = self.client.post(
            "/api/v1/mobile/billing/rtdn",
            {"message": {"messageId": "m1"}},
            content_type="application/json",
            HTTP_X_RTDN_TOKEN="非ASCII",
        )
        self.assertIn(resp.status_code, (401, 403))
