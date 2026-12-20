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
