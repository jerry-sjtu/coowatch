import base64
import hashlib
import io
import json
import os
import stat
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import timedelta, timezone
from io import StringIO
from pathlib import Path

from allauth.socialaccount.models import SocialAccount
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils.timezone import now
from PIL import Image

from apps.accounts.models import Admission, User
from apps.ai_push.models import AiPushJob
from apps.assets import storage
from apps.assets.models import Asset
from apps.assets.services import process_one
from apps.billing.adapters import clear_test_purchases, register_test_purchase
from apps.billing.models import (
    PlayOrder,
    Subscription,
    WatchFaceEntitlement,
    WatchFacePushDownload,
)
from apps.compiler.keys import resolve_signing_secret
from apps.compiler.models import Build
from apps.compiler.wearos import ANDROID_NS
from apps.finance.models import PlayLedgerEntry, PlaySplit
from apps.finance.play_sync import distribute_subscription_pool
from apps.projects.models import Member, Project
from apps.releases.tests import photo
from apps.studio.design import canonical, sha, uid
from apps.studio.jobs import work as studio_work
from apps.studio.models import License, Revision, Variant

from .models import Listing, Publisher, Submission

PUSH_KS_B64 = base64.b64encode(b"PHASE8_E2E_PUSH_WF_KEYSTORE_BYTES").decode()
STORE_KS_B64 = base64.b64encode(b"PHASE8_E2E_STORE_KEYSTORE_BYTES").decode()
GARMIN_DER_B64 = base64.b64encode(b"PHASE8_E2E_GARMIN_DER_BYTES").decode()
RTDN_SECRET = "phase8-e2e-rtdn-secret"


def _make_png(color=(20, 90, 180, 255), size=(256, 256)):
    img = Image.new("RGBA", size, color)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _make_rtdn_envelope(payload: dict, message_id: str | None = None) -> dict:
    encoded = base64.b64encode(json.dumps(payload).encode()).decode()
    return {
        "message": {
            "data": encoded,
            "messageId": message_id or f"e2e-rtdn-{uuid.uuid4().hex[:12]}",
        },
        "subscription": "projects/coowatch/subscriptions/play-rtdn",
    }


@override_settings(
    SECURE_SSL_REDIRECT=False,
    S3_BUCKET="",
    DEBUG=True,
    PILOT_ENABLED={"huawei", "apple", "wearos", "garmin"},
    MOBILE_AUTH_BACKEND="local",
    MOBILE_AUTH_TEST_DOUBLES=False,
    GOOGLE_PLAY_BILLING_BACKEND="local",
    GOOGLE_PLAY_PACKAGE_NAME="com.coowatch.push",
    GOOGLE_PLAY_SERVICE_FEE_BPS=1500,
    GOOGLE_PLAY_RTDN_TOKEN=RTDN_SECRET,
    COMPILER_ENABLED=True,
    COMPILER_TEST_DOUBLES=True,
    COMPILER_VERSION="wff-ciq-phase8-v1",
    ANDROID_JARSIGNER_BIN="/nonexistent/jarsigner",
    ANDROID_KEYTOOL_BIN="/nonexistent/keytool",
    IMAGE_GATEWAY="",
    PUSH_DELIVERY_BACKEND="local",
    AI_PUSH_TARGET_LATENCY_MS=10000,
    AI_PUSH_DAILY_LIMIT=20,
    AI_PUSH_REQUIRE_SUBSCRIPTION=False,
    WEAROS_PUSH_WF_KEYSTORE_B64=PUSH_KS_B64,
    WEAROS_PUSH_WF_KEYSTORE_PASS="e2e-push-ks-pass",
    WEAROS_PUSH_WF_KEY_ALIAS="e2e-push-alias",
    WEAROS_PUSH_WF_KEY_PASS="e2e-push-key-pass",
    WEAROS_STORE_KEYSTORE_B64=STORE_KS_B64,
    WEAROS_STORE_KEYSTORE_PASS="e2e-store-ks-pass",
    WEAROS_STORE_KEY_ALIAS="e2e-store-alias",
    WEAROS_STORE_KEY_PASS="e2e-store-key-pass",
    GARMIN_DEVELOPER_KEY_DER_B64=GARMIN_DER_B64,
)
class Phase8EndToEndTests(TestCase):
    def setUp(self):
        super().setUp()
        clear_test_purchases()
        tmp_dir = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(override_settings(PRIVATE_ROOT=Path(tmp_dir)))

        self.owner, self.collab, self.operator = [
            User.objects.create_user(username=name, first_name=name)
            for name in ("E2EOwner", "E2ECollab", "E2EOperator")
        ]
        self.operator.is_staff = True
        self.operator.save(update_fields=["is_staff"])
        self.operator.user_permissions.add(
            *Permission.objects.filter(
                codename__in=["verify_submission", "review_batch"]
            )
        )

        self.studio_clients = {}
        for user in (self.owner, self.collab, self.operator):
            identity = SocialAccount.objects.create(
                user=user, provider="github", uid=f"gh-{user.username}"
            )
            Admission.objects.create(
                provider="github",
                uid=f"gh-{user.username}",
                bound_user=user,
                display_name=user.first_name,
                enabled=True,
            )
            client = Client()
            client.force_login(user)
            session = client.session
            session["identity"] = identity.pk
            session.save()
            self.studio_clients[user] = client

    def tearDown(self):
        clear_test_purchases()
        super().tearDown()

    def _studio_post(
        self, user, path, data=None, *, expected=None, key=None, put=False, etag=None
    ):
        headers = {"HTTP_IDEMPOTENCY_KEY": key or str(uuid.uuid4())}
        if etag is not None:
            headers["HTTP_IF_MATCH"] = f'"{etag}"'
        client = self.studio_clients[user]
        fn = client.put if put else client.post
        resp = fn(
            f"/api/v1/{path}",
            data if data is not None else {},
            content_type="application/json",
            **headers,
        )
        if expected is not None:
            self.assertEqual(resp.status_code, expected, resp.content)
        else:
            self.assertTrue(200 <= resp.status_code < 300, resp.content)
        return resp.json()

    def _mobile_login(self, sub: str, name: str, device_id: str = "pixel-watch-3"):
        resp = self.client.post(
            "/api/v1/mobile/auth/google",
            {"id_token": f"local:{sub}:{name}", "device_id": device_id},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        user = User.objects.get(public_id=body["user"]["id"])
        return user, body["token"], body

    def _auth_headers(self, token: str, idem_key: str | None = None) -> dict:
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        if idem_key is not None:
            headers["HTTP_IDEMPOTENCY_KEY"] = idem_key
        return headers

    def _create_published_wearos_watchface(
        self,
        *,
        name: str,
        version: str = "1.0.0",
        price_minor: int = 199,
        region: str = "GLOBAL",
        category: str = "digital",
        tags: list[str] | None = None,
        description: str = "Phase 8 E2E Wear OS face",
        license_region: str = "*",
        art_color: tuple[int, int, int, int] = (20, 90, 180, 255),
    ):
        # 1. Create Studio project
        proj_data = self._studio_post(self.owner, "projects", {"name": name})
        project = Project.objects.get(public_id=proj_data["id"])
        proj_base = f"projects/{project.public_id}"

        # 2. Upload artwork + register License via Studio API
        art_raw = _make_png(color=art_color)
        upload = self._studio_post(
            self.owner,
            "assets/uploads",
            {"kind": "artwork", "project": str(project.public_id), "size": len(art_raw)},
        )
        put_resp = self.studio_clients[self.owner].put(
            upload["url"], art_raw, content_type="application/octet-stream"
        )
        self.assertEqual(put_resp.status_code, 204)
        self._studio_post(
            self.owner, f"assets/{upload['id']}/complete", {}, expected=202
        )
        self.assertTrue(process_one())
        self._studio_post(
            self.owner,
            f"{proj_base}/assets/{upload['id']}/license",
            {
                "commercial": True,
                "remix": True,
                "proof": f"E2E artwork license ({name})",
                "region": license_region,
                "expires": None,
            },
        )
        art_asset = Asset.objects.get(public_id=upload["id"])

        # 3. Compose CFF v2 Wear OS mainline revision, then invite co-creator
        studio = self._studio_post(self.owner, f"{proj_base}/studio/wearos")
        draft = studio["draft"]
        cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "wearos-round-450",
            "theme": "tide",
            "aod": {
                "enabled": True,
                "maxOnPixelRatio": 0.10,
                "dimColor": "#8A8A8A",
                "pixelShift": True,
            },
            "layers": [
                {
                    "id": "bg",
                    "type": "image",
                    "asset": str(art_asset.public_id),
                    "anchor": [0.5, 0.5],
                    "size": 0.65,
                    "fit": "contain",
                    "crop": [0, 0, 1, 1],
                    "aodVisible": False,
                },
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.34],
                    "size": 0.17,
                    "color": "#FFFFFF",
                    "format": "HH:mm",
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
                {
                    "id": "day",
                    "type": "date",
                    "anchor": [0.5, 0.56],
                    "size": 0.07,
                    "color": "#FFFFFF",
                    "format": "dd",
                    "aodVisible": True,
                },
            ],
        }
        saved_draft = self._studio_post(
            self.owner,
            f"drafts/{draft['id']}",
            {"cff": cff, "base": draft["base"], "source": draft["source"]},
            put=True,
            etag=draft["etag"],
        )
        rev_data = self._studio_post(
            self.owner,
            f"drafts/{draft['id']}/revisions",
            {"note": f"Wear OS {version}", "minutes": 15},
            expected=201,
            etag=saved_draft["etag"],
        )
        rev = Revision.objects.get(public_id=rev_data["id"])

        invite = self._studio_post(
            self.owner,
            f"{proj_base}/invites",
            {"recipient": str(self.collab.public_id)},
        )
        self._studio_post(self.collab, "invites/accept", invite)

        # 4. Build platform_store AAB (registers Release) + platform_push APK (Watch Face Push)
        aab_req = self._studio_post(
            self.owner,
            f"{proj_base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_aab",
                "signing_mode": "platform_store",
                "target_region": region,
                "version_name": version,
                "version_code": 1,
                "register_release": True,
            },
            expected=202,
        )
        push_req = self._studio_post(
            self.owner,
            f"{proj_base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
                "target_region": region,
                "version_name": version,
                "version_code": 1,
                "register_release": False,
            },
            expected=202,
        )
        call_command("worker", "--once", "--queue=compile")
        call_command("worker", "--once", "--queue=compile")

        aab_build = Build.objects.get(public_id=aab_req["id"])
        push_build = Build.objects.get(public_id=push_req["id"])
        self.assertEqual(aab_build.task.state, "done", aab_build.diagnostics)
        self.assertEqual(push_build.task.state, "done", push_build.diagnostics)
        self.assertIsNotNone(aab_build.release)
        self.assertTrue(push_build.validation_token.startswith("tok_mock_"))

        # Verify key separation & minSdkVersion=36 in generated APK artifact
        push_apk_bytes = storage.read(push_build.artifact.object_key, 32 * 1024 * 1024)
        with zipfile.ZipFile(io.BytesIO(push_apk_bytes), "r") as zf:
            manifest = ET.fromstring(zf.read("AndroidManifest.xml"))
            self.assertEqual(
                manifest.find("uses-sdk").attrib[f"{{{ANDROID_NS}}}minSdkVersion"],
                "36",
            )
            self.assertEqual(
                zf.read("META-INF/MOCK_CERT.RSA"),
                hashlib.sha256(base64.b64decode(PUSH_KS_B64)).digest(),
            )
            self.assertNotEqual(
                zf.read("META-INF/MOCK_CERT.RSA"),
                hashlib.sha256(base64.b64decode(STORE_KS_B64)).digest(),
            )

        # 5. Register DeviceTest -> preflight -> Snapshot -> dual Signer approval -> Publish -> Verify
        rel_id = uid(aab_build.release)
        photo_up = self._studio_post(
            self.owner,
            "assets/uploads",
            {"kind": "photo", "project": str(project.public_id), "size": len(photo())},
        )
        self.assertEqual(
            self.studio_clients[self.owner]
            .put(photo_up["url"], photo(), content_type="application/octet-stream")
            .status_code,
            204,
        )
        self._studio_post(
            self.owner, f"assets/{photo_up['id']}/complete", {}, expected=202
        )
        self.assertTrue(process_one())

        self._studio_post(
            self.owner,
            f"releases/{rel_id}/tests",
            {
                "photo": photo_up["id"],
                "device": "Pixel Watch 4",
                "watch_os": "Wear OS 6",
                "phone_os": "Android 16",
                "result": "pass",
                "notes": "Verified on Pixel Watch 4",
                "tested_at": now().isoformat(),
            },
        )
        job = self._studio_post(
            self.owner,
            f"releases/{rel_id}/preflight",
            {
                "revision": str(rev.public_id),
                "price_minor": price_minor,
                "currency": "USD",
                "region": region,
                "publisher": "Coowatch",
            },
        )
        self.assertTrue(studio_work(("check",)))

        shares = (
            {uid(self.owner): 0, uid(self.collab): 0}
            if price_minor == 0
            else {uid(self.owner): 6000, uid(self.collab): 4000}
        )
        snap = self._studio_post(
            self.owner,
            f"releases/{rel_id}/snapshots",
            {
                "job": job["id"],
                "differences": "Matches simulated preview",
                "shares": shares,
                "fee_bps": 0 if price_minor == 0 else 2000,
                "agreement": "Co-creation distribution agreement",
            },
        )
        for signer in (self.owner, self.collab):
            self._studio_post(signer, f"snapshots/{snap['id']}/approve", snap)

        Publisher.objects.create(
            project=project,
            user=self.owner,
            platform="wearos",
            name="Coowatch",
            enabled=True,
            proof="Play Console Verified",
        )
        sub_data = self._studio_post(
            self.owner,
            f"releases/{rel_id}/submit",
            {
                "snapshot": snap["id"],
                "external_id": f"com.coowatch.{project.slug}",
                "evidence": "Play review receipt #1",
            },
        )
        self._studio_post(
            self.operator,
            f"submissions/{sub_data['id']}/verify",
            {
                "accept": True,
                "reason": "Verified for Wear OS distribution",
                "channel_start": now().isoformat(),
            },
        )
        sub = Submission.objects.get(public_id=sub_data["id"])
        listing = sub.listing

        # Owner updates non-privileged metadata (category, tags, description)
        self._studio_post(
            self.owner,
            f"listings/{uid(listing)}/metadata",
            {
                "category": category,
                "tags": tags or ["wearos6", "amoled"],
                "description": description,
            },
        )
        listing.refresh_from_db()
        return {
            "project": project,
            "variant": Variant.objects.get(project=project, platform="wearos"),
            "revision": rev,
            "art_asset": art_asset,
            "push_build": push_build,
            "listing": listing,
            "submission": sub,
        }

    def test_01_e2e_distribution_single_purchase_cocreation_split_and_refund_reversal(self):
        entry = self._create_published_wearos_watchface(
            name="Tides Orbit",
            price_minor=199,
            category="hybrid",
            tags=["ocean", "wff2"],
            description="Coastal tides watch face for Wear OS 6",
        )
        project = entry["project"]
        listing = entry["listing"]
        push_build = entry["push_build"]

        # Mobile Google auth
        buyer, buyer_token, auth_body = self._mobile_login(
            "e2e-buyer-1", "Mobile Buyer"
        )
        self.assertFalse(Member.objects.filter(user=buyer).exists())
        self.assertFalse(Admission.objects.filter(bound_user=buyer).exists())
        buyer_hdr = self._auth_headers(buyer_token)

        # Browse catalog, category search, preview (active & AOD), and check token hiding
        cat_resp = self.client.get(
            "/api/v1/mobile/catalog?category=hybrid&q=coastal", **buyer_hdr
        )
        self.assertEqual(cat_resp.status_code, 200, cat_resp.content)
        items = cat_resp.json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["slug"], project.slug)
        self.assertFalse(items[0]["entitled"])
        self.assertNotIn("validation_token", items[0])

        for preview_url in (
            items[0]["preview_url"],
            items[0]["aod_preview_url"],
        ):
            p_resp = self.client.get(preview_url)
            self.assertEqual(p_resp.status_code, 200)
            self.assertEqual(p_resp["Content-Type"], "image/png")
            with Image.open(io.BytesIO(p_resp.content)) as im:
                self.assertEqual(im.size, (450, 450))

        # Unentitled authorize / push-payload / APK download rejected with 403 ENTITLEMENT_REQUIRED
        for method, url in (
            ("post", f"/api/v1/mobile/catalog/{project.slug}/authorize"),
            ("get", f"/api/v1/mobile/catalog/{project.slug}/push-payload"),
            ("get", f"/api/v1/mobile/builds/{uid(push_build)}/apk"),
        ):
            denied = getattr(self.client, method)(url, **buyer_hdr)
            self.assertEqual(denied.status_code, 403, denied.content)
            self.assertEqual(denied.json()["code"], "ENTITLEMENT_REQUIRED")

        # Operator sets play_product_id & featured via /api/v1/listings/<id>/metadata
        meta_resp = self._studio_post(
            self.operator,
            f"listings/{uid(listing)}/metadata",
            {"featured": True, "play_product_id": "wf_tides_orbit"},
        )
        self.assertTrue(meta_resp["featured"])
        self.assertEqual(meta_resp["play_product_id"], "wf_tides_orbit")

        products_resp = self.client.get("/api/v1/mobile/billing/products")
        self.assertEqual(products_resp.status_code, 200)
        self.assertIn(
            "wf_tides_orbit",
            [i["play_product_id"] for i in products_resp.json()["items"]],
        )

        # Single purchase via /api/v1/mobile/billing/verify
        buy_resp = self.client.post(
            "/api/v1/mobile/billing/verify",
            {
                "product_id": "wf_tides_orbit",
                "purchase_token": "local-item-e2e-orbit-1",
                "purchase_type": "one_time",
                "package_name": "com.coowatch.push",
            },
            content_type="application/json",
            **buyer_hdr,
        )
        self.assertEqual(buy_resp.status_code, 201, buy_resp.content)
        buy_body = buy_resp.json()
        order_id = buy_body["order"]["order_id"]
        # gross=199, store_fee (15%)=30, net=169 -> fee_bps=2000: platform=34, pool=135 -> owner(60%)=81, collab(40%)=54
        self.assertEqual(buy_body["order"]["gross_minor"], 199)
        self.assertEqual(buy_body["order"]["store_fee_minor"], 30)
        self.assertEqual(buy_body["order"]["net_minor"], 169)
        self.assertTrue(buy_body["entitlement"]["active"])

        sale_entry = PlayLedgerEntry.objects.get(order_id=order_id, entry_type="sale")
        splits = {s.party: s for s in sale_entry.splits.all()}
        self.assertEqual(splits["platform"].amount, 34)
        self.assertEqual(splits["platform"].bps, 2000)
        self.assertEqual(splits[uid(self.owner)].amount, 81)
        self.assertEqual(splits[uid(self.owner)].bps, 6000)
        self.assertEqual(splits[uid(self.collab)].amount, 54)
        self.assertEqual(splits[uid(self.collab)].bps, 4000)

        # Surfaced in /api/v1/me/statements & verified by verify_restore
        stmt_owner = self.studio_clients[self.owner].get("/api/v1/me/statements").json()
        stmt_collab = self.studio_clients[self.collab].get("/api/v1/me/statements").json()
        self.assertEqual(stmt_owner["play_groups"][0]["total"], 81)
        self.assertEqual(stmt_collab["play_groups"][0]["total"], 54)
        self.assertEqual(stmt_collab["play_groups"][0]["lines"][0]["bps"], 4000)

        restore_out = StringIO()
        call_command("verify_restore", stdout=restore_out)
        self.assertIn("play/USD", restore_out.getvalue())

        # Authorized push-payload & signed APK download with X-Validation-Token & X-Artifact-Digest
        pp_resp = self.client.get(
            f"/api/v1/mobile/catalog/{project.slug}/push-payload", **buyer_hdr
        )
        self.assertEqual(pp_resp.status_code, 200, pp_resp.content)
        pp_body = pp_resp.json()
        self.assertEqual(pp_body["validation_token"], push_build.validation_token)
        self.assertEqual(pp_body["entitlement_source"], "purchase")

        apk_resp = self.client.get(pp_body["download_url"], **buyer_hdr)
        self.assertEqual(apk_resp.status_code, 200, apk_resp.content)
        self.assertEqual(
            apk_resp["Content-Type"], "application/vnd.android.package-archive"
        )
        self.assertEqual(apk_resp["X-Validation-Token"], push_build.validation_token)
        self.assertEqual(apk_resp["X-Artifact-Digest"], push_build.artifact.digest)
        self.assertEqual(sha(apk_resp.content), push_build.artifact.digest)

        # RTDN voidedPurchaseNotification revokes entitlement and reverses finance splits
        rtdn_void = _make_rtdn_envelope(
            {
                "packageName": "com.coowatch.push",
                "voidedPurchaseNotification": {
                    "purchaseToken": "local-item-e2e-orbit-1",
                    "orderId": order_id,
                    "productType": 2,
                    "refundType": 1,
                },
            }
        )
        void_resp = self.client.post(
            "/api/v1/mobile/billing/rtdn",
            rtdn_void,
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {RTDN_SECRET}",
        )
        self.assertEqual(void_resp.status_code, 200, void_resp.content)
        self.assertEqual(void_resp.json()["status"], "processed")

        self.assertEqual(
            self.client.post(
                f"/api/v1/mobile/catalog/{project.slug}/authorize", **buyer_hdr
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(pp_body["download_url"], **buyer_hdr).status_code, 403
        )
        self.assertEqual(sum(PlaySplit.objects.values_list("amount", flat=True)), 0)
        self.assertEqual(
            self.studio_clients[self.collab]
            .get("/api/v1/me/statements")
            .json()["play_groups"][0]["total"],
            0,
        )
        call_command("verify_restore", stdout=StringIO())

        # Re-purchase with a new token reactivates entitlement cleanly
        rebuy_resp = self.client.post(
            "/api/v1/mobile/billing/verify",
            {
                "product_id": "wf_tides_orbit",
                "purchase_token": "local-item-e2e-orbit-2",
                "purchase_type": "one_time",
                "package_name": "com.coowatch.push",
            },
            content_type="application/json",
            **buyer_hdr,
        )
        self.assertEqual(rebuy_resp.status_code, 201, rebuy_resp.content)
        self.assertEqual(
            WatchFaceEntitlement.objects.filter(user=buyer, listing=listing).count(), 1
        )
        reauth = self.client.post(
            f"/api/v1/mobile/catalog/{project.slug}/authorize", **buyer_hdr
        )
        self.assertEqual(reauth.status_code, 200)
        self.assertEqual(reauth.json()["entitlement_source"], "purchase")

    def test_02_e2e_subscription_pool_settlement_multicurrency_and_dedup(self):
        face_a = self._create_published_wearos_watchface(
            name="Aurora Chrono",
            price_minor=299,
            category="analog",
            art_color=(40, 140, 90, 255),
        )
        face_b = self._create_published_wearos_watchface(
            name="Solstice Pulse",
            price_minor=399,
            category="digital",
            art_color=(180, 90, 30, 255),
        )

        # Register a non-USD (EUR) monthly subscription token for buyer 1
        purchased_at = now()
        period = purchased_at.astimezone(timezone.utc).strftime("%Y-%m")
        register_test_purchase(
            "local-sub-monthly-eur-e2e",
            {
                "order_id": "GPA.E2E.SUB.EUR.1",
                "product_id": "coowatch_sub_monthly",
                "plan_interval": "monthly",
                "state": "active",
                "gross_minor": 1000,
                "currency": "EUR",
                "started_at": purchased_at.isoformat(),
                "expires_at": (purchased_at + timedelta(days=30)).isoformat(),
                "purchased_at": purchased_at.isoformat(),
                "auto_renewing": True,
            },
        )
        sub1_user, sub1_tok, _ = self._mobile_login("sub-user-1", "EUR Subscriber")
        sub2_user, sub2_tok, _ = self._mobile_login("sub-user-2", "Yearly Subscriber")
        hdr1 = self._auth_headers(sub1_tok)
        hdr2 = self._auth_headers(sub2_tok)

        # User 1 activates EUR monthly subscription; User 2 activates USD yearly subscription
        r_m = self.client.post(
            "/api/v1/mobile/billing/verify",
            {
                "product_id": "coowatch_sub_monthly",
                "purchase_token": "local-sub-monthly-eur-e2e",
                "purchase_type": "subscription",
            },
            content_type="application/json",
            **hdr1,
        )
        self.assertEqual(r_m.status_code, 201, r_m.content)

        r_y = self.client.post(
            "/api/v1/mobile/billing/verify",
            {
                "product_id": "coowatch_sub_yearly",
                "purchase_token": "local-sub-yearly-e2e-2",
                "purchase_type": "subscription",
            },
            content_type="application/json",
            **hdr2,
        )
        self.assertEqual(r_y.status_code, 201, r_y.content)
        self.assertEqual(r_y.json()["subscription"]["plan_interval"], "yearly")

        # Catalog shows entitled=True via subscription
        cat_items = self.client.get("/api/v1/mobile/catalog", **hdr1).json()["items"]
        self.assertEqual(len(cat_items), 2)
        self.assertTrue(all(item["entitled"] for item in cat_items))
        self.assertTrue(
            all(item["entitlement_source"] == "subscription" for item in cat_items)
        )

        # Multiple APK downloads: User 1 downloads face_a twice (deduped to 1) & face_b once; User 2 downloads face_a once
        url_a = f"/api/v1/mobile/builds/{uid(face_a['push_build'])}/apk"
        url_b = f"/api/v1/mobile/builds/{uid(face_b['push_build'])}/apk"
        self.assertEqual(self.client.get(url_a, **hdr1).status_code, 200)
        self.assertEqual(self.client.get(url_a, **hdr1).status_code, 200)
        self.assertEqual(self.client.get(url_b, **hdr1).status_code, 200)
        self.assertEqual(self.client.get(url_a, **hdr2).status_code, 200)

        self.assertEqual(
            WatchFacePushDownload.objects.filter(
                period=period, entitlement_source="subscription"
            ).count(),
            3,
        )

        # Cancel user 1 subscription via RTDN (auto_renewing=False) -> keeps access until expires_at
        cancel_rtdn = _make_rtdn_envelope(
            {
                "packageName": "com.coowatch.push",
                "subscriptionNotification": {
                    "notificationType": 3,
                    "purchaseToken": "local-sub-monthly-eur-e2e",
                    "subscriptionId": "coowatch_sub_monthly",
                },
            }
        )
        self.assertEqual(
            self.client.post(
                "/api/v1/mobile/billing/rtdn",
                cancel_rtdn,
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {RTDN_SECRET}",
            ).status_code,
            200,
        )
        sub1_obj = Subscription.objects.get(user=sub1_user)
        self.assertEqual(sub1_obj.state, "canceled")
        self.assertFalse(sub1_obj.auto_renewing)
        self.assertEqual(
            self.client.post(
                f"/api/v1/mobile/catalog/{face_a['project'].slug}/authorize", **hdr1
            ).status_code,
            200,
        )

        # Once expires_at passes, user 1 loses access immediately offline
        Subscription.objects.filter(pk=sub1_obj.pk).update(
            expires_at=now() - timedelta(minutes=2)
        )
        self.assertEqual(
            self.client.post(
                f"/api/v1/mobile/catalog/{face_a['project'].slug}/authorize", **hdr1
            ).status_code,
            403,
        )
        self.assertEqual(self.client.get(url_a, **hdr1).status_code, 403)

        # Distribute EUR subscription pool (gross=1000, store_fee=150, net=850, fee_bps=2000 -> pool:platform=170, remaining=680 split 2:1 -> face_a=453, face_b=227)
        eur_summary = distribute_subscription_pool(period, "EUR", fee_bps=2000)
        self.assertEqual(eur_summary["settled_entries"], 1)
        self.assertEqual(eur_summary["total_distributed_minor"], 850)

        eur_entry = PlayLedgerEntry.objects.get(order_id="GPA.E2E.SUB.EUR.1")
        eur_splits = {s.split_key: s.amount for s in eur_entry.splits.all()}
        self.assertEqual(eur_splits["pool:platform"], 170)
        fa_id = face_a["submission"].public_id.hex
        fb_id = face_b["submission"].public_id.hex
        self.assertEqual(
            eur_splits[f"{fa_id}:{uid(self.owner)}"]
            + eur_splits[f"{fa_id}:{uid(self.collab)}"],
            453,
        )
        self.assertEqual(
            eur_splits[f"{fb_id}:{uid(self.owner)}"]
            + eur_splits[f"{fb_id}:{uid(self.collab)}"],
            227,
        )

        # Also settle USD yearly subscription pool and verify restore integrity across all currencies
        usd_summary = distribute_subscription_pool(period, "USD", fee_bps=2000)
        self.assertEqual(usd_summary["settled_entries"], 1)

        stmts = self.studio_clients[self.owner].get("/api/v1/me/statements").json()
        currencies = {g["currency"] for g in stmts["play_groups"]}
        self.assertEqual(currencies, {"EUR", "USD"})

        restore_out = StringIO()
        call_command("verify_restore", stdout=restore_out)
        parsed = json.loads(restore_out.getvalue())
        self.assertIn("play/EUR", parsed["net_minor"])
        self.assertIn("play/USD", parsed["net_minor"])

    def test_03_e2e_ai_custom_direct_push_pipeline(self):
        # Also verify runtime key resolver reads configured push keystore cleanly
        self.assertEqual(
            resolve_signing_secret("WEAROS_PUSH_WF_KEYSTORE_B64"), PUSH_KS_B64
        )

        member, member_tok, _ = self._mobile_login("ai-member-1", "AI Member")
        other, other_tok, _ = self._mobile_login("ai-member-2", "Other Member")

        # Enqueue AI Custom Direct Push job
        enq_resp = self.client.post(
            "/api/v1/mobile/ai-push",
            {
                "prompt": "emerald aurora over snow peaks",
                "style": "jade",
                "clock_style": "digital",
                "accent_color": "#B1FFE4",
                "device_id": "pixel-watch-3",
            },
            content_type="application/json",
            **self._auth_headers(member_tok, str(uuid.uuid4())),
        )
        self.assertEqual(enq_resp.status_code, 202, enq_resp.content)
        job_id = enq_resp.json()["id"]

        # Run worker --once --queue=ai_push (real LocalAiImageAdapter + CFF v2 + compile_wearos_push_build + LocalPushDeliveryAdapter)
        call_command("worker", "--once", "--queue=ai_push")

        job = AiPushJob.objects.select_related(
            "build", "build__artifact", "background_asset__license", "revision"
        ).get(public_id=job_id)
        self.assertEqual(job.status, "dispatched")
        self.assertTrue(job.within_budget)
        self.assertLessEqual(job.total_latency_ms, 10000)
        self.assertEqual(job.background_asset.state, "ready")
        self.assertTrue(job.background_asset.license.commercial)
        self.assertTrue(job.background_asset.license.remix)
        self.assertEqual(job.revision.cff["schemaVersion"], 2)
        self.assertIsNone(job.build.task)
        self.assertEqual(job.build.signing_mode, "platform_push")
        self.assertTrue(job.build.validation_token.startswith("tok_mock_"))
        self.assertEqual(job.push_receipt["adapter"], "local")
        self.assertEqual(job.push_receipt["device_id"], "pixel-watch-3")
        self.assertTrue(job.push_receipt["validation_token_present"])

        # Verify generated APK has minSdkVersion=36 & WEAROS_PUSH_WF_KEYSTORE cert digest
        apk_bytes = storage.read(job.build.artifact.object_key, 32 * 1024 * 1024)
        with zipfile.ZipFile(io.BytesIO(apk_bytes), "r") as zf:
            manifest = ET.fromstring(zf.read("AndroidManifest.xml"))
            self.assertEqual(
                manifest.find("uses-sdk").attrib[f"{{{ANDROID_NS}}}minSdkVersion"],
                "36",
            )
            self.assertEqual(
                zf.read("META-INF/MOCK_CERT.RSA"),
                hashlib.sha256(base64.b64decode(PUSH_KS_B64)).digest(),
            )

        # Verify GET /api/v1/mobile/ai-push/<id>, preview.png, and owner APK download
        detail_resp = self.client.get(
            f"/api/v1/mobile/ai-push/{job_id}", **self._auth_headers(member_tok)
        )
        self.assertEqual(detail_resp.status_code, 200)
        detail = detail_resp.json()
        self.assertTrue(detail["within_budget"])
        self.assertEqual(detail["validation_token"], job.build.validation_token)

        prev_resp = self.client.get(
            f"/api/v1/mobile/ai-push/{job_id}/preview.png",
            **self._auth_headers(member_tok),
        )
        self.assertEqual(prev_resp.status_code, 200)
        self.assertEqual(prev_resp["Content-Type"], "image/png")
        with Image.open(io.BytesIO(prev_resp.content)) as im:
            self.assertEqual(im.size, (450, 450))

        apk_dl = self.client.get(
            detail["download_url"], **self._auth_headers(member_tok)
        )
        self.assertEqual(apk_dl.status_code, 200, apk_dl.content)
        self.assertEqual(apk_dl["X-Validation-Token"], job.build.validation_token)
        self.assertEqual(apk_dl["X-Artifact-Digest"], job.build.artifact.digest)
        self.assertEqual(apk_dl.content, apk_bytes)

        # Other user is denied access to job, preview, and APK download
        self.assertEqual(
            self.client.get(
                f"/api/v1/mobile/ai-push/{job_id}", **self._auth_headers(other_tok)
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                f"/api/v1/mobile/ai-push/{job_id}/preview.png",
                **self._auth_headers(other_tok),
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                detail["download_url"], **self._auth_headers(other_tok)
            ).status_code,
            403,
        )

    def test_04_e2e_compiler_upgrade_batch_recompilation_and_license_hard_gates(self):
        entry = self._create_published_wearos_watchface(
            name="Glacier Dial",
            price_minor=0,
            category="minimal",
        )
        project = entry["project"]
        old_build = entry["push_build"]
        art_asset = entry["art_asset"]
        self.assertEqual(old_build.compiler_version, "wff-ciq-phase8-v1")

        member, member_tok, _ = self._mobile_login("recomp-user-1", "Catalog User")
        hdr = self._auth_headers(member_tok)

        # Bump COMPILER_VERSION -> preview via staff API & run recompile_catalog + worker
        with override_settings(COMPILER_VERSION="wff-ciq-phase8-v2"):
            dry_api = self.studio_clients[self.operator].get(
                "/api/v1/compiler/recompile-catalog"
            )
            self.assertEqual(dry_api.status_code, 200, dry_api.content)
            self.assertEqual(dry_api.json()["enqueued"], 1)

            cmd_out = StringIO()
            call_command(
                "recompile_catalog",
                "--compiler-version",
                "wff-ciq-phase8-v2",
                stdout=cmd_out,
            )
            cmd_summary = json.loads(cmd_out.getvalue())
            self.assertEqual(cmd_summary["enqueued"], 1)

            call_command("worker", "--once", "--queue=compile")

            new_build = Build.objects.get(
                project=project,
                compiler_version="wff-ciq-phase8-v2",
                signing_mode="platform_push",
            )
            self.assertEqual(new_build.task.state, "done", new_build.diagnostics)
            self.assertEqual(new_build.version_code, old_build.version_code + 1)
            self.assertTrue(new_build.validation_token.startswith("tok_mock_"))
            self.assertIsNone(new_build.release)

            # Mobile catalog & push-payload & apk download seamlessly serve upgraded build
            detail = self.client.get(
                f"/api/v1/mobile/catalog/{project.slug}", **hdr
            ).json()
            self.assertEqual(detail["build_id"], uid(new_build))
            self.assertEqual(detail["compiler_version"], "wff-ciq-phase8-v2")

            pp = self.client.get(
                f"/api/v1/mobile/catalog/{project.slug}/push-payload", **hdr
            )
            self.assertEqual(pp.status_code, 200, pp.content)
            self.assertEqual(pp.json()["build_id"], uid(new_build))
            self.assertEqual(pp.json()["compiler_version"], "wff-ciq-phase8-v2")
            self.assertEqual(pp.json()["validation_token"], new_build.validation_token)

            apk_resp = self.client.get(pp.json()["download_url"], **hdr)
            self.assertEqual(apk_resp.status_code, 200)
            self.assertEqual(
                apk_resp["X-Validation-Token"], new_build.validation_token
            )
            self.assertEqual(apk_resp["X-Artifact-Digest"], new_build.artifact.digest)

        # License hard gate 1: Expired license blocks both recompilation and mobile authorize/apk
        License.objects.filter(asset=art_asset).update(
            expires=now() - timedelta(minutes=5)
        )
        with override_settings(COMPILER_VERSION="wff-ciq-phase8-v3"):
            expired_out = StringIO()
            call_command(
                "recompile_catalog",
                "--compiler-version",
                "wff-ciq-phase8-v3",
                stdout=expired_out,
            )
            expired_summary = json.loads(expired_out.getvalue())
            self.assertEqual(expired_summary["enqueued"], 0)
            self.assertEqual(expired_summary["skipped"], 1)
            self.assertIn(
                expired_summary["skipped_items"][0]["reason"],
                ("ineligible", "license_validation_failed"),
            )

        self.assertEqual(
            self.client.post(
                f"/api/v1/mobile/catalog/{project.slug}/authorize", **hdr
            ).status_code,
            410,
        )
        self.assertEqual(
            self.client.get(
                f"/api/v1/mobile/builds/{uid(new_build)}/apk", **hdr
            ).status_code,
            410,
        )

        # License hard gate 2: Unexpired but region-mismatched license ("CN" on "GLOBAL") also blocks both
        License.objects.filter(asset=art_asset).update(expires=None, region="CN")
        with override_settings(COMPILER_VERSION="wff-ciq-phase8-v3"):
            region_out = StringIO()
            call_command(
                "recompile_catalog",
                "--compiler-version",
                "wff-ciq-phase8-v3",
                stdout=region_out,
            )
            region_summary = json.loads(region_out.getvalue())
            self.assertEqual(region_summary["enqueued"], 0)
            self.assertEqual(region_summary["skipped"], 1)

        self.assertEqual(
            self.client.post(
                f"/api/v1/mobile/catalog/{project.slug}/authorize", **hdr
            ).status_code,
            410,
        )
        self.assertEqual(
            self.client.get(
                f"/api/v1/mobile/builds/{uid(new_build)}/apk", **hdr
            ).status_code,
            410,
        )
