import base64
import hashlib
import io
import json
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils.timezone import now
from PIL import Image

from apps.accounts.models import Admission, User
from apps.assets.models import Asset
from apps.compiler.models import Build
from apps.compiler.wearos import ANDROID_NS, BuildError, WearOsWffEmitter
from apps.projects.models import Member, Project
from apps.studio import jobs
from apps.studio.design import validate_design
from apps.studio.models import License, Reference, Revision, Task, Variant
from apps.studio.render import aod_on_pixel_ratio, render

from .adapters import (
    AiImageError,
    GatewayAiImageAdapter,
    LocalAiImageAdapter,
    LocalPushDeliveryAdapter,
    PushDeliveryError,
    WebhookPushDeliveryAdapter,
)
from .models import AiPushJob, MemberWorkspace
from .services import (
    _compose_ai_cff,
    execute_ai_push_task,
    get_or_create_workspace,
    work_ai_push,
)

PUSH_KS_B64 = base64.b64encode(b"PHASE8_PUSH_WF_KEYSTORE_BYTES").decode()
STORE_KS_B64 = base64.b64encode(b"PHASE8_STORE_KEYSTORE_BYTES").decode()


def _make_png_bytes(size=(512, 512), color=(30, 144, 255, 255)):
    img = Image.new("RGBA", size, color)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


class AdapterUnitTests(SimpleTestCase):
    def test_local_ai_image_adapter_is_deterministic_valid_450x450_and_fast(self):
        adapter = LocalAiImageAdapter()
        t0 = time.perf_counter()
        png1 = adapter.generate(
            prompt="aurora borealis mountain", style="jade", idempotency_key="k1"
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000
        png2 = adapter.generate(
            prompt="aurora borealis mountain", style="jade", idempotency_key="k2"
        )
        png3 = adapter.generate(
            prompt="desert sunset dunes", style="ember", idempotency_key="k3"
        )

        self.assertEqual(png1, png2)
        self.assertNotEqual(png1, png3)
        self.assertLess(elapsed_ms, 500.0)
        with Image.open(io.BytesIO(png1)) as im:
            self.assertEqual(im.format, "PNG")
            self.assertEqual(im.size, (450, 450))
            self.assertEqual(im.mode, "RGBA")

    def test_local_push_delivery_adapter_receipt(self):
        adapter = LocalPushDeliveryAdapter()
        t0 = time.perf_counter()
        receipt = adapter.dispatch(
            job_id="job-1",
            user_id="user-1",
            device_id="pixel-watch-3",
            build_id="build-1",
            package_name="com.coowatch.watchface.ai_12345678_87654321",
            validation_token="tok_mock_123",
            download_url="/api/v1/mobile/builds/build-1/apk",
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000
        self.assertLess(elapsed_ms, 50.0)
        self.assertEqual(receipt["adapter"], "local")
        self.assertEqual(receipt["device_id"], "pixel-watch-3")
        self.assertTrue(receipt["validation_token_present"])
        self.assertTrue(receipt["delivery_id"].startswith("local_"))

    @override_settings(
        IMAGE_GATEWAY="https://ai.example.invalid/v1/images",
        IMAGE_API_KEY="img-secret-9999",
        IMAGE_MODEL="coowatch-pilot",
        AI_PUSH_IMAGE_TIMEOUT_SECONDS=4,
    )
    def test_gateway_ai_image_adapter_contract_and_error_scrubbing(self):
        adapter = GatewayAiImageAdapter()
        resp_ok = MagicMock(status_code=200)
        resp_ok.json.return_value = {
            "images": [base64.b64encode(_make_png_bytes((600, 400))).decode()]
        }
        with patch("apps.ai_push.adapters.requests.post", return_value=resp_ok) as post:
            out = adapter.generate(
                prompt="cyberpunk neon", style="dusk", idempotency_key="idem-1"
            )
        post.assert_called_once()
        _, kwargs = post.call_args
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer img-secret-9999")
        self.assertEqual(kwargs["headers"]["Idempotency-Key"], "idem-1")
        self.assertEqual(kwargs["timeout"], (2, 4))
        self.assertFalse(kwargs["allow_redirects"])
        with Image.open(io.BytesIO(out)) as im:
            self.assertEqual(im.size, (450, 450))

        resp_rej = MagicMock(status_code=422)
        with patch("apps.ai_push.adapters.requests.post", return_value=resp_rej):
            with self.assertRaises(AiImageError) as ctx:
                adapter.generate(
                    prompt="blocked", style="tide", idempotency_key="idem-2"
                )
        self.assertEqual(ctx.exception.code, "ai_image_rejected")
        self.assertNotIn("img-secret-9999", ctx.exception.detail)

        with patch(
            "apps.ai_push.adapters.requests.post",
            side_effect=requests.Timeout("img-secret-9999 timed out"),
        ):
            with self.assertRaises(AiImageError) as ctx_to:
                adapter.generate(prompt="slow", style="tide", idempotency_key="idem-3")
        self.assertEqual(ctx_to.exception.code, "ai_image_timeout")
        self.assertNotIn("img-secret-9999", ctx_to.exception.detail)

    @override_settings(
        PUSH_DELIVERY_BACKEND="webhook",
        PUSH_DELIVERY_ENDPOINT="https://push.example.invalid/dispatch",
        PUSH_DELIVERY_API_KEY="push-secret-8888",
        AI_PUSH_DISPATCH_TIMEOUT_SECONDS=2,
    )
    def test_webhook_push_delivery_adapter_contract_and_error_scrubbing(self):
        adapter = WebhookPushDeliveryAdapter()
        resp_ok = MagicMock(status_code=202)
        resp_ok.json.return_value = {"delivery_id": "fcm_msg_42"}
        with patch("apps.ai_push.adapters.requests.post", return_value=resp_ok) as post:
            receipt = adapter.dispatch(
                job_id="job-9",
                user_id="user-9",
                device_id="watch-9",
                build_id="build-9",
                package_name="com.coowatch.watchface.ai_1",
                validation_token="tok_9",
                download_url="/api/v1/mobile/builds/build-9/apk",
            )
        _, kwargs = post.call_args
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer push-secret-8888")
        self.assertEqual(kwargs["headers"]["Idempotency-Key"], "job-9")
        self.assertEqual(kwargs["timeout"], (1, 2))
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(receipt["adapter"], "webhook")
        self.assertEqual(receipt["delivery_id"], "fcm_msg_42")

        with patch(
            "apps.ai_push.adapters.requests.post",
            side_effect=requests.Timeout("push-secret-8888 timeout"),
        ):
            with self.assertRaises(PushDeliveryError) as ctx:
                adapter.dispatch(
                    job_id="job-9",
                    user_id="user-9",
                    device_id="watch-9",
                    build_id="build-9",
                    package_name="com.coowatch.watchface.ai_1",
                    validation_token="tok_9",
                    download_url="/api/v1/mobile/builds/build-9/apk",
                )
        self.assertEqual(ctx.exception.code, "push_dispatch_timeout")
        self.assertNotIn("push-secret-8888", ctx.exception.detail)


@override_settings(
    SECURE_SSL_REDIRECT=False,
    S3_BUCKET="",
    MOBILE_AUTH_BACKEND="local",
    MOBILE_AUTH_TEST_DOUBLES=False,
    COMPILER_TEST_DOUBLES=True,
    IMAGE_GATEWAY="",
    PUSH_DELIVERY_BACKEND="local",
    WEAROS_PUSH_WF_KEYSTORE_B64=PUSH_KS_B64,
    WEAROS_PUSH_WF_KEYSTORE_PASS="push-ks-pass",
    WEAROS_PUSH_WF_KEY_ALIAS="push-alias",
    WEAROS_PUSH_WF_KEY_PASS="push-key-pass",
    WEAROS_STORE_KEYSTORE_B64=STORE_KS_B64,
    WEAROS_STORE_KEYSTORE_PASS="store-ks-pass",
    WEAROS_STORE_KEY_ALIAS="store-alias",
    WEAROS_STORE_KEY_PASS="store-key-pass",
    AI_PUSH_TARGET_LATENCY_MS=10000,
    AI_PUSH_DAILY_LIMIT=20,
    AI_PUSH_REQUIRE_SUBSCRIPTION=False,
)
class AiPushApiAndPipelineTests(TestCase):
    def setUp(self):
        super().setUp()
        tmp_dir = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(override_settings(PRIVATE_ROOT=Path(tmp_dir)))

    def _login_member(self, sub="member-ai-1", name="AI Member"):
        resp = self.client.post(
            "/api/v1/mobile/auth/google",
            {"id_token": f"local:{sub}:{name}", "device_id": "pixel-watch-3"},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        user = User.objects.get(public_id=body["user"]["id"])
        return user, body["token"]

    def _auth_headers(self, token, idem_key=None):
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        if idem_key is not None:
            headers["HTTP_IDEMPOTENCY_KEY"] = idem_key
        return headers

    def test_auth_workspace_isolation_idempotency_quota_and_subscription_gate(self):
        # Unauthenticated rejected
        self.assertEqual(self.client.get("/api/v1/mobile/ai-push").status_code, 401)
        self.assertEqual(
            self.client.post(
                "/api/v1/mobile/ai-push",
                {"prompt": "test"},
                content_type="application/json",
            ).status_code,
            401,
        )

        user, token = self._login_member()

        # Missing Idempotency-Key rejected
        no_idem = self.client.post(
            "/api/v1/mobile/ai-push",
            {"prompt": "ocean waves"},
            content_type="application/json",
            **self._auth_headers(token),
        )
        self.assertEqual(no_idem.status_code, 400)

        # Valid enqueue returns 202 and isolates MemberWorkspace without Member/Admission
        idem = str(uuid.uuid4())
        payload = {
            "prompt": "ocean waves at dusk",
            "style": "dusk",
            "clock_style": "digital",
            "accent_color": "#FFD489",
            "device_id": "pixel-watch-3",
        }
        r1 = self.client.post(
            "/api/v1/mobile/ai-push",
            payload,
            content_type="application/json",
            **self._auth_headers(token, idem),
        )
        self.assertEqual(r1.status_code, 202, r1.content)
        job_data = r1.json()
        self.assertEqual(job_data["status"], "queued")
        self.assertEqual(job_data["target_latency_ms"], 10000)

        ws = MemberWorkspace.objects.get(user=user)
        self.assertEqual(ws.project.slug, f"ai-{user.public_id.hex[:20]}")
        self.assertEqual(ws.variant.platform, "wearos")
        self.assertFalse(Member.objects.filter(user=user).exists())
        self.assertFalse(Admission.objects.filter(bound_user=user).exists())

        # C-end member remains blocked from Studio endpoints on their own workspace project
        self.assertEqual(
            self.client.post(
                f"/api/v1/projects/{ws.project.public_id}/studio/wearos",
                {},
                content_type="application/json",
                **self._auth_headers(token),
            ).status_code,
            403,
        )

        # Idempotent replay with same key & body returns same job without duplicating
        r1_replay = self.client.post(
            "/api/v1/mobile/ai-push",
            payload,
            content_type="application/json",
            **self._auth_headers(token, idem),
        )
        self.assertEqual(r1_replay.status_code, 202)
        self.assertEqual(r1_replay.json()["id"], job_data["id"])
        self.assertEqual(AiPushJob.objects.filter(author=user).count(), 1)

        # Same Idempotency-Key with different payload -> 409 Conflict
        r_conflict = self.client.post(
            "/api/v1/mobile/ai-push",
            {**payload, "prompt": "different prompt"},
            content_type="application/json",
            **self._auth_headers(token, idem),
        )
        self.assertEqual(r_conflict.status_code, 409)

        # Daily quota enforcement
        with override_settings(AI_PUSH_DAILY_LIMIT=1):
            r_quota = self.client.post(
                "/api/v1/mobile/ai-push",
                {**payload, "prompt": "second prompt"},
                content_type="application/json",
                **self._auth_headers(token, str(uuid.uuid4())),
            )
            self.assertEqual(r_quota.status_code, 409)

        # Invalid payload fields -> 400
        self.assertEqual(
            self.client.post(
                "/api/v1/mobile/ai-push",
                {"prompt": "", "style": "invalid", "accent_color": "red"},
                content_type="application/json",
                **self._auth_headers(token, str(uuid.uuid4())),
            ).status_code,
            400,
        )

        # Deactivated user rejected
        user.is_active = False
        user.save(update_fields=["is_active"])
        self.assertEqual(
            self.client.get(
                "/api/v1/mobile/ai-push", **self._auth_headers(token)
            ).status_code,
            401,
        )
        user.is_active = True
        user.save(update_fields=["is_active"])

        # Subscription gate enforcement when AI_PUSH_REQUIRE_SUBSCRIPTION=True
        with override_settings(AI_PUSH_REQUIRE_SUBSCRIPTION=True):
            with patch(
                "apps.ai_push.services.has_active_subscription", return_value=False
            ):
                r_sub_deny = self.client.post(
                    "/api/v1/mobile/ai-push",
                    {**payload, "prompt": "sub required"},
                    content_type="application/json",
                    **self._auth_headers(token, str(uuid.uuid4())),
                )
                self.assertEqual(r_sub_deny.status_code, 403)

            with patch(
                "apps.ai_push.services.has_active_subscription", return_value=True
            ):
                r_sub_ok = self.client.post(
                    "/api/v1/mobile/ai-push",
                    {**payload, "prompt": "sub allowed"},
                    content_type="application/json",
                    **self._auth_headers(token, str(uuid.uuid4())),
                )
                self.assertEqual(r_sub_ok.status_code, 202)

    def test_compose_cff_styles_pass_validation_and_aod_budget(self):
        user, _ = self._login_member(sub="cff-member")
        ws = get_or_create_workspace(user)
        png_bytes = LocalAiImageAdapter().generate(
            prompt="emerald forest", style="jade", idempotency_key="cff-test"
        )
        asset = Asset.objects.create(
            project=ws.project,
            author=user,
            kind="artwork",
            state="ready",
            size=len(png_bytes),
            object_key=f"private/test/{uuid.uuid4().hex}.png",
            digest=hashlib.sha256(png_bytes).hexdigest(),
        )
        from apps.assets import storage

        storage.put(asset.object_key, png_bytes)
        License.objects.create(
            asset=asset,
            author=user,
            region="*",
            proof="ai-generated:test",
            commercial=True,
            remix=True,
            expires=None,
        )

        for seq, clock_style in enumerate(("digital", "analog", "hybrid"), start=1):
            cff = _compose_ai_cff(
                asset, style="jade", clock_style=clock_style, accent_color="#B1FFE4"
            )
            self.assertEqual(cff["schemaVersion"], 2)
            self.assertEqual(cff["target"], "wearos-round-450")
            assets_map = validate_design(ws.variant, cff)
            self.assertIn("bg", assets_map)
            rev = Revision.objects.create(
                variant=ws.variant,
                author=user,
                seq=seq,
                main=True,
                cff=cff,
                digest=hashlib.sha256(json.dumps(cff, sort_keys=True).encode()).hexdigest(),
                note=clock_style,
            )
            aod_img, blocks, _ = render(rev, inspect=True, aod=True)
            self.assertEqual(blocks, [], f"Blocks for {clock_style}: {blocks}")
            ratio = aod_on_pixel_ratio(aod_img, 450, 450)
            self.assertLessEqual(ratio, 0.10, f"AOD ratio too high for {clock_style}")

            unsaved_build = Build(
                project=ws.project,
                variant=ws.variant,
                revision=rev,
                author=user,
                target_format="wearos_wff_apk",
                signing_mode="platform_push",
                package_name=f"com.coowatch.watchface.ai_test_{seq}",
                version_name=f"1.0.{seq}",
                version_code=seq,
            )
            with tempfile.TemporaryDirectory() as tmp:
                out_dir = Path(tmp)
                diag = WearOsWffEmitter().emit(unsaved_build, rev, assets_map, out_dir)
                self.assertLessEqual(diag["aod_on_pixel_ratio"], 0.10)
                manifest = ET.fromstring((out_dir / "AndroidManifest.xml").read_text())
                uses_sdk = manifest.find("uses-sdk")
                self.assertEqual(uses_sdk.attrib[f"{{{ANDROID_NS}}}minSdkVersion"], "36")
                self.assertTrue((out_dir / "res" / "raw" / "watchface.xml").is_file())

    def test_end_to_end_worker_pipeline_min_sdk_36_token_latency_and_owner_endpoints(self):
        user, token = self._login_member(sub="e2e-member-1", name="Alice")
        other_user, other_token = self._login_member(sub="e2e-member-2", name="Bob")

        # 1. Enqueue job with device_id -> dispatched
        resp = self.client.post(
            "/api/v1/mobile/ai-push",
            {
                "prompt": "northern lights over fjord",
                "style": "jade",
                "clock_style": "hybrid",
                "accent_color": "#B1FFE4",
                "device_id": "pixel-watch-3",
            },
            content_type="application/json",
            **self._auth_headers(token, str(uuid.uuid4())),
        )
        self.assertEqual(resp.status_code, 202, resp.content)
        job_id = resp.json()["id"]

        # Preview before completion returns 404
        self.assertEqual(
            self.client.get(
                f"/api/v1/mobile/ai-push/{job_id}/preview.png",
                **self._auth_headers(token),
            ).status_code,
            404,
        )

        # 2. Run worker --once --queue=ai_push
        call_command("worker", "--once", "--queue=ai_push")

        job = AiPushJob.objects.select_related(
            "task", "background_asset", "revision", "build", "build__artifact"
        ).get(public_id=job_id)
        self.assertEqual(job.status, "dispatched")
        self.assertEqual(job.task.state, "done")
        self.assertIsNotNone(job.finished_at)
        self.assertEqual(job.error_code, "")

        # Asset + License lineage
        self.assertIsNotNone(job.background_asset)
        self.assertEqual(job.background_asset.kind, "artwork")
        self.assertEqual(job.background_asset.state, "ready")
        lic = job.background_asset.license
        self.assertEqual(lic.region, "*")
        self.assertTrue(lic.commercial)
        self.assertTrue(lic.remix)
        self.assertIsNone(lic.expires)
        self.assertEqual(lic.proof, f"ai-generated:{job_id}")

        # CFF v2 Revision + Reference
        self.assertIsNotNone(job.revision)
        self.assertEqual(job.revision.cff["schemaVersion"], 2)
        self.assertEqual(job.revision.cff["target"], "wearos-round-450")
        self.assertTrue(
            Reference.objects.filter(
                revision=job.revision, asset=job.background_asset, layer="bg"
            ).exists()
        )

        # Build (task=None, platform_push, minSdkVersion=36, WEAROS_PUSH_WF_KEYSTORE, validation_token)
        build = job.build
        self.assertIsNotNone(build)
        self.assertIsNone(build.task)
        self.assertEqual(build.target_format, "wearos_wff_apk")
        self.assertEqual(build.signing_mode, "platform_push")
        self.assertEqual(build.target_region, "GLOBAL")
        self.assertFalse(build.register_release)
        self.assertTrue(build.validation_token.startswith("tok_mock_"))
        self.assertEqual(job.validation_token, build.validation_token)
        self.assertIsNotNone(build.artifact)
        self.assertEqual(build.artifact.state, "ready")

        from apps.assets import storage

        apk_bytes = storage.read(build.artifact.object_key, 32 * 1024 * 1024)
        with zipfile.ZipFile(io.BytesIO(apk_bytes), "r") as zf:
            manifest_root = ET.fromstring(zf.read("AndroidManifest.xml"))
            uses_sdk = manifest_root.find("uses-sdk")
            self.assertIsNotNone(uses_sdk)
            self.assertEqual(uses_sdk.attrib[f"{{{ANDROID_NS}}}minSdkVersion"], "36")
            self.assertEqual(
                zf.read("META-INF/MOCK_CERT.RSA"),
                hashlib.sha256(base64.b64decode(PUSH_KS_B64)).digest(),
            )

        # Latency instrumentation within 10-second target budget
        for stage_key in (
            "ai_generate_ms",
            "cff_compose_ms",
            "compile_ms",
            "push_dispatch_ms",
        ):
            self.assertIn(stage_key, job.stage_timings_ms)
            self.assertIsInstance(job.stage_timings_ms[stage_key], int)
        self.assertIsNotNone(job.total_latency_ms)
        self.assertLessEqual(job.total_latency_ms, 10000)
        self.assertTrue(job.within_budget)
        self.assertEqual(job.push_receipt["adapter"], "local")
        self.assertEqual(job.push_receipt["device_id"], "pixel-watch-3")
        self.assertTrue(job.push_receipt["validation_token_present"])

        # 3. Detail, List, Preview, and Owner-only isolation
        detail = self.client.get(
            f"/api/v1/mobile/ai-push/{job_id}",
            **self._auth_headers(token),
        )
        self.assertEqual(detail.status_code, 200)
        djson = detail.json()
        self.assertEqual(djson["status"], "dispatched")
        self.assertEqual(djson["build_id"], str(build.public_id))
        self.assertEqual(djson["validation_token"], build.validation_token)
        self.assertEqual(djson["download_url"], f"/api/v1/mobile/builds/{build.public_id}/apk")
        self.assertTrue(djson["within_budget"])

        listing = self.client.get(
            "/api/v1/mobile/ai-push",
            **self._auth_headers(token),
        )
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(len(listing.json()["items"]), 1)
        self.assertEqual(listing.json()["quota"]["used"], 1)

        preview = self.client.get(
            f"/api/v1/mobile/ai-push/{job_id}/preview.png",
            **self._auth_headers(token),
        )
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview["Content-Type"], "image/png")
        with Image.open(io.BytesIO(preview.content)) as pimg:
            self.assertEqual(pimg.size, (450, 450))

        aod_preview = self.client.get(
            f"/api/v1/mobile/ai-push/{job_id}/preview.png?aod=1",
            **self._auth_headers(token),
        )
        self.assertEqual(aod_preview.status_code, 200)

        # Other user cannot read detail, list, or preview
        self.assertEqual(
            self.client.get(
                f"/api/v1/mobile/ai-push/{job_id}",
                **self._auth_headers(other_token),
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                f"/api/v1/mobile/ai-push/{job_id}/preview.png",
                **self._auth_headers(other_token),
            ).status_code,
            404,
        )
        self.assertEqual(
            len(
                self.client.get(
                    "/api/v1/mobile/ai-push",
                    **self._auth_headers(other_token),
                ).json()["items"]
            ),
            0,
        )

        # Verify personal AI push APK download works for owner and rejects non-owner
        apk_dl = self.client.get(
            f"/api/v1/mobile/builds/{build.public_id}/apk",
            **self._auth_headers(token),
        )
        self.assertEqual(apk_dl.status_code, 200, apk_dl.content)
        self.assertEqual(apk_dl["Content-Type"], "application/vnd.android.package-archive")
        self.assertEqual(apk_dl["X-Validation-Token"], build.validation_token)
        self.assertEqual(apk_dl.content, apk_bytes)

        apk_other = self.client.get(
            f"/api/v1/mobile/builds/{build.public_id}/apk",
            **self._auth_headers(other_token),
        )
        self.assertIn(apk_other.status_code, (403, 404))

        # 4. Job without device_id enters push_ready via worker --queue=ai_push
        resp_ready = self.client.post(
            "/api/v1/mobile/ai-push",
            {"prompt": "minimal ink dial", "style": "ink", "clock_style": "analog"},
            content_type="application/json",
            **self._auth_headers(token, str(uuid.uuid4())),
        )
        self.assertEqual(resp_ready.status_code, 202)
        call_command("worker", "--once", "--queue=ai_push")
        job_ready = AiPushJob.objects.get(public_id=resp_ready.json()["id"])
        self.assertEqual(job_ready.status, "push_ready")
        self.assertEqual(job_ready.push_receipt["adapter"], "none")
        self.assertTrue(job_ready.within_budget)

    def test_failure_and_lease_expiry_mark_job_and_task_failed_never_review(self):
        user, token = self._login_member(sub="fail-member")

        # 1. Image gateway rejection marks job and task failed (even when IMAGE_GATEWAY is set)
        r1 = self.client.post(
            "/api/v1/mobile/ai-push",
            {"prompt": "bad prompt"},
            content_type="application/json",
            **self._auth_headers(token, str(uuid.uuid4())),
        )
        self.assertEqual(r1.status_code, 202)
        j1 = AiPushJob.objects.get(public_id=r1.json()["id"])

        with (
            override_settings(
                IMAGE_GATEWAY="https://ai.example.invalid/v1/images",
                IMAGE_API_KEY="secret-key-12345",
            ),
            patch(
                "apps.ai_push.adapters.requests.post",
                return_value=MagicMock(status_code=400),
            ),
        ):
            self.assertTrue(work_ai_push())

        j1.refresh_from_db()
        j1.task.refresh_from_db()
        self.assertEqual(j1.status, "failed")
        self.assertEqual(j1.task.state, "failed")
        self.assertEqual(j1.error_code, "ai_image_rejected")
        self.assertNotIn("secret-key-12345", j1.error_detail)
        self.assertIsNotNone(j1.finished_at)

        # 2. Compiler BuildError marks job and task failed
        r2 = self.client.post(
            "/api/v1/mobile/ai-push",
            {"prompt": "compile failure test"},
            content_type="application/json",
            **self._auth_headers(token, str(uuid.uuid4())),
        )
        self.assertEqual(r2.status_code, 202)
        j2 = AiPushJob.objects.get(public_id=r2.json()["id"])

        with patch(
            "apps.compiler.services.compile_wearos_push_build",
            side_effect=BuildError("validator_failed", {"validator_errors": ["bad"]}),
        ):
            self.assertTrue(work_ai_push())

        j2.refresh_from_db()
        j2.task.refresh_from_db()
        self.assertEqual(j2.status, "failed")
        self.assertEqual(j2.task.state, "failed")
        self.assertEqual(j2.error_code, "validator_failed")
        self.assertIn("ai_generate_ms", j2.stage_timings_ms)
        self.assertIn("cff_compose_ms", j2.stage_timings_ms)

        # 3. Lease expiry marks both Task and AiPushJob failed
        r3 = self.client.post(
            "/api/v1/mobile/ai-push",
            {"prompt": "lease expiry test"},
            content_type="application/json",
            **self._auth_headers(token, str(uuid.uuid4())),
        )
        self.assertEqual(r3.status_code, 202)
        j3 = AiPushJob.objects.get(public_id=r3.json()["id"])
        Task.objects.filter(pk=j3.task_id).update(
            state="running",
            attempts=3,
            due=now() - timedelta(minutes=1),
        )
        self.assertIsNone(jobs.claim(("ai_push",)))
        j3.refresh_from_db()
        j3.task.refresh_from_db()
        self.assertEqual(j3.task.state, "failed")
        self.assertEqual(j3.status, "failed")
        self.assertEqual(j3.error_code, "ai_push_lease_expired")
        self.assertIsNotNone(j3.finished_at)

    def test_stale_or_reclaimed_lease_never_overwrites_ai_push_job(self):
        _, token = self._login_member(sub="lease-race-member")

        # Case 1: Lease already expired/re-claimed before execute_ai_push_task runs
        r1 = self.client.post(
            "/api/v1/mobile/ai-push",
            {"prompt": "stale entry"},
            content_type="application/json",
            **self._auth_headers(token, str(uuid.uuid4())),
        )
        self.assertEqual(r1.status_code, 202)
        j1 = AiPushJob.objects.select_related("task").get(public_id=r1.json()["id"])
        stale_task = jobs.claim(("ai_push",))
        self.assertIsNotNone(stale_task)
        expired_at = now() - timedelta(seconds=1)
        Task.objects.filter(pk=stale_task.pk).update(
            state="failed", lease=None, due=expired_at
        )
        AiPushJob.objects.filter(pk=j1.pk).update(
            status="failed",
            error_code="ai_push_lease_expired",
            finished_at=expired_at,
        )
        state1, res1 = execute_ai_push_task(stale_task)
        self.assertEqual(state1, "failed")
        self.assertEqual(res1["error"], "ai_push_lease_expired")
        j1.refresh_from_db()
        self.assertEqual(j1.status, "failed")
        self.assertEqual(j1.error_code, "ai_push_lease_expired")

        # Case 2: Lease is valid when worker starts, then expires & gets re-claimed mid-flight
        r2 = self.client.post(
            "/api/v1/mobile/ai-push",
            {"prompt": "midflight lease race", "device_id": "pixel-watch-3"},
            content_type="application/json",
            **self._auth_headers(token, str(uuid.uuid4())),
        )
        self.assertEqual(r2.status_code, 202)
        j2 = AiPushJob.objects.select_related("task").get(public_id=r2.json()["id"])
        worker1_task = jobs.claim(("ai_push",))
        self.assertIsNotNone(worker1_task)

        from apps.compiler.services import compile_wearos_push_build as real_compile

        def stall_then_reclaim(build):
            result = real_compile(build)
            # Simulate worker1 stalling past lease & claim() marking job failed
            Task.objects.filter(pk=worker1_task.pk).update(
                state="failed", lease=None, due=now() - timedelta(seconds=1)
            )
            AiPushJob.objects.filter(pk=j2.pk).update(
                status="failed",
                error_code="ai_push_lease_expired",
                finished_at=now(),
            )
            return result

        with (
            patch(
                "apps.compiler.services.compile_wearos_push_build",
                side_effect=stall_then_reclaim,
            ),
            patch("apps.ai_push.adapters.LocalPushDeliveryAdapter.dispatch") as push_mock,
        ):
            state2, res2 = execute_ai_push_task(worker1_task)

        self.assertEqual(state2, "failed")
        self.assertEqual(res2["error"], "ai_push_lease_expired")
        push_mock.assert_not_called()
        j2.refresh_from_db()
        self.assertEqual(j2.status, "failed")
        self.assertEqual(j2.error_code, "ai_push_lease_expired")
        self.assertEqual(j2.push_receipt, {})

        # Case 3: Failure path (_fail_ai_job) also refuses to overwrite if lease became stale
        r3 = self.client.post(
            "/api/v1/mobile/ai-push",
            {"prompt": "midflight fail lease race"},
            content_type="application/json",
            **self._auth_headers(token, str(uuid.uuid4())),
        )
        self.assertEqual(r3.status_code, 202)
        j3 = AiPushJob.objects.select_related("task").get(public_id=r3.json()["id"])
        worker3_task = jobs.claim(("ai_push",))
        self.assertIsNotNone(worker3_task)

        def stall_and_fail(build):
            # Simulate another worker re-claiming with a brand-new lease before worker3 fails
            Task.objects.filter(pk=worker3_task.pk).update(
                state="running", lease=uuid.uuid4(), due=now() + timedelta(minutes=4)
            )
            AiPushJob.objects.filter(pk=j3.pk).update(status="running", error_code="")
            raise BuildError("validator_failed", {"validator_errors": ["stale"]})

        with patch(
            "apps.compiler.services.compile_wearos_push_build",
            side_effect=stall_and_fail,
        ):
            state3, res3 = execute_ai_push_task(worker3_task)

        self.assertEqual(state3, "failed")
        self.assertEqual(res3["error"], "ai_push_lease_expired")
        j3.refresh_from_db()
        self.assertEqual(j3.status, "running")
        self.assertEqual(j3.error_code, "")
        self.assertIsNone(j3.finished_at)
