import hashlib
import logging
import uuid
from datetime import timedelta
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils.timezone import now

from apps.accounts import providers
from apps.assets.management.commands import worker as worker_cmd
from apps.projects.models import Member, Project
from apps.studio import jobs
from apps.studio.models import Task
from config.settings import SecretRedactionFilter

from .models import Admission, MemberToken, User


class SecretRedactionFilterTests(SimpleTestCase):
    def test_ignores_empty_and_short_secrets_and_redacts_configured_secrets(self):
        flt = SecretRedactionFilter()
        with override_settings(
            WEAROS_PUSH_WF_KEYSTORE_B64="",
            WEAROS_PUSH_WF_KEY_PASS="abc",
            WEAROS_STORE_KEYSTORE_PASS="store-secret-9999",
            IMAGE_API_KEY="img-secret-1234",
            PUSH_DELIVERY_API_KEY="push-secret-5678",
            GOOGLE_PLAY_RTDN_TOKEN="rtdn-secret-4321",
        ):
            record = logging.LogRecord(
                "django.request",
                logging.ERROR,
                __file__,
                1,
                "Failed with abc and store-secret-9999 and %(push)s",
                ({"push": "push-secret-5678"},),
                None,
            )
            record.exc_text = "Trace img-secret-1234 and rtdn-secret-4321"
            self.assertTrue(flt.filter(record))
            msg = record.getMessage()
            self.assertIn("abc", msg)
            self.assertNotIn("***abc", msg)
            self.assertNotIn("store-secret-9999", msg)
            self.assertNotIn("push-secret-5678", msg)
            self.assertNotIn("img-secret-1234", record.exc_text)
            self.assertNotIn("rtdn-secret-4321", record.exc_text)
            self.assertIn("***", msg)
            self.assertIn("***", record.exc_text)

            # Empty strings must never cause replacement everywhere
            plain = logging.LogRecord(
                "django.request", logging.ERROR, __file__, 1, "hello world", (), None
            )
            self.assertTrue(flt.filter(plain))
            self.assertEqual(plain.getMessage(), "hello world")


@override_settings(
    SECURE_SSL_REDIRECT=False,
    MOBILE_AUTH_BACKEND="local",
    MOBILE_AUTH_TEST_DOUBLES=False,
)
class MobileAuthTests(TestCase):
    def test_google_local_login_me_logout_and_studio_isolation(self):
        long_name = "A" * 170
        resp = self.client.post(
            "/api/v1/mobile/auth/google",
            {"id_token": f"local:user-1:{long_name}", "device_id": "watch-1"},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        token = body["token"]
        self.assertTrue(token)
        self.assertEqual(len(body["user"]["name"]), 150)
        self.assertEqual(body["user"]["name"], "A" * 150)

        user = User.objects.get(public_id=body["user"]["id"])
        self.assertFalse(Admission.objects.filter(bound_user=user).exists())
        self.assertFalse(Member.objects.filter(user=user).exists())
        mt = MemberToken.objects.get(token_hash=hashlib.sha256(token.encode()).hexdigest())
        self.assertEqual(mt.device_id, "watch-1")
        self.assertFalse(mt.revoked)

        # Authenticated /api/v1/mobile/me
        me = self.client.get(
            "/api/v1/mobile/me",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )
        self.assertEqual(me.status_code, 200, me.content)
        self.assertEqual(me.json()["id"], str(user.public_id))
        self.assertEqual(me.json()["name"], "A" * 150)
        self.assertIn("ai_push_quota", me.json()["entitlements"])

        # Bearer token cannot access Studio APIs
        studio_projects = self.client.post(
            "/api/v1/projects",
            {"name": "Blocked"},
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
        )
        self.assertEqual(studio_projects.status_code, 403)
        studio_me = self.client.get(
            "/api/v1/me",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )
        self.assertEqual(studio_me.status_code, 200)
        self.assertIsNone(studio_me.json()["user"])

        # Logout revokes MemberToken
        out = self.client.post(
            "/api/v1/mobile/auth/logout",
            {},
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )
        self.assertEqual(out.status_code, 200)
        self.assertEqual(out.json(), {"ok": True})
        mt.refresh_from_db()
        self.assertTrue(mt.revoked)

        after = self.client.get(
            "/api/v1/mobile/me",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )
        self.assertEqual(after.status_code, 401)

    def test_inactive_user_and_expired_or_invalid_tokens_rejected(self):
        resp = self.client.post(
            "/api/v1/mobile/auth/google",
            {"id_token": "local:user-2:Bob"},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        token = resp.json()["token"]
        user = User.objects.get(public_id=resp.json()["user"]["id"])

        # Deactivated user blocked on both /me and re-login
        user.is_active = False
        user.save(update_fields=["is_active"])
        self.assertEqual(
            self.client.get(
                "/api/v1/mobile/me", HTTP_AUTHORIZATION=f"Bearer {token}"
            ).status_code,
            401,
        )
        relogin = self.client.post(
            "/api/v1/mobile/auth/google",
            {"id_token": "local:user-2:Bob"},
            content_type="application/json",
        )
        self.assertEqual(relogin.status_code, 403)

        # Reactivate and expire token
        user.is_active = True
        user.save(update_fields=["is_active"])
        MemberToken.objects.filter(user=user).update(
            expires_at=now() - timedelta(minutes=1)
        )
        self.assertEqual(
            self.client.get(
                "/api/v1/mobile/me", HTTP_AUTHORIZATION=f"Bearer {token}"
            ).status_code,
            401,
        )

        # Invalid local Google token
        self.assertEqual(
            self.client.post(
                "/api/v1/mobile/auth/google",
                {"id_token": "invalid-token"},
                content_type="application/json",
            ).status_code,
            401,
        )
        self.assertEqual(
            self.client.post(
                "/api/v1/mobile/auth/google",
                {},
                content_type="application/json",
            ).status_code,
            400,
        )

    @override_settings(
        MOBILE_AUTH_BACKEND="google",
        MOBILE_GOOGLE_CLIENT_IDS=["mobile-client-id"],
    )
    def test_google_jwks_backend_verifies_rs256_claims(self):
        signer = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        base_claims = {
            "iss": "https://accounts.google.com",
            "sub": "google-sub-99",
            "aud": "mobile-client-id",
            "name": "Google Member",
            "iat": now(),
            "exp": now() + timedelta(minutes=5),
        }
        with patch.object(providers.KEYS["google"], "get_signing_key_from_jwt") as keys:
            keys.return_value.key = signer.public_key()
            good = jwt.encode(base_claims, signer, algorithm="RS256")
            ok = self.client.post(
                "/api/v1/mobile/auth/google",
                {"id_token": good},
                content_type="application/json",
            )
            self.assertEqual(ok.status_code, 200, ok.content)
            self.assertEqual(ok.json()["user"]["name"], "Google Member")

            for bad_patch in (
                {"aud": "wrong-client"},
                {"iss": "https://evil.example"},
                {"exp": now() - timedelta(minutes=1)},
            ):
                bad = jwt.encode({**base_claims, **bad_patch}, signer, algorithm="RS256")
                res = self.client.post(
                    "/api/v1/mobile/auth/google",
                    {"id_token": bad},
                    content_type="application/json",
                )
                self.assertEqual(res.status_code, 401, bad_patch)

    def test_mobile_demo_login_gate(self):
        with override_settings(DEBUG=True, DEMO_LOGIN=False):
            self.assertEqual(
                self.client.post("/api/v1/mobile/auth/demo", {}, content_type="application/json").status_code,
                404,
            )
        with override_settings(DEBUG=False, DEMO_LOGIN=True):
            self.assertEqual(
                self.client.post("/api/v1/mobile/auth/demo", {}, content_type="application/json").status_code,
                404,
            )
        with override_settings(DEBUG=True, DEMO_LOGIN=True):
            resp = self.client.post(
                "/api/v1/mobile/auth/demo",
                {"device_id": "demo-watch"},
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 200, resp.content)
            token = resp.json()["token"]
            me = self.client.get(
                "/api/v1/mobile/me", HTTP_AUTHORIZATION=f"Bearer {token}"
            )
            self.assertEqual(me.status_code, 200)
            self.assertEqual(me.json()["name"], "Demo Member")


class WorkerAndAiPushJobLifecycleTests(TestCase):
    def test_worker_compiler_composite_and_ai_push_all_queue_gating(self):
        self.assertIn("ai_push", worker_cmd.QUEUES)
        self.assertNotIn("compiler", worker_cmd.QUEUES)

        calls = []

        def make_take(name):
            def take():
                calls.append(name)
                return False

            return take

        fake_queues = {
            "uploads": make_take("uploads"),
            "generation": make_take("generation"),
            "checks": make_take("checks"),
            "compile": make_take("compile"),
            "ai_push": make_take("ai_push"),
        }
        with (
            patch.dict(worker_cmd.QUEUES, fake_queues, clear=True),
            patch.object(worker_cmd, "close_old_connections"),
            patch.object(worker_cmd.connections, "close_all"),
        ):
            with override_settings(COMPILER_ENABLED=False):
                call_command("worker", "--once")
                self.assertEqual(set(calls), {"uploads", "generation", "checks"})

                calls.clear()
                call_command("worker", "--once", "--queue=compiler")
                self.assertEqual(set(calls), {"compile", "ai_push"})

                calls.clear()
                call_command("worker", "--once", "--queue=ai_push")
                self.assertEqual(calls, ["ai_push"])

            with override_settings(COMPILER_ENABLED=True):
                calls.clear()
                call_command("worker", "--once")
                self.assertEqual(
                    set(calls),
                    {"uploads", "generation", "checks", "compile", "ai_push"},
                )

    @override_settings(IMAGE_GATEWAY="https://gateway.example.invalid")
    def test_ai_push_task_transitions_to_failed_never_review_on_error_and_lease_expiry(self):
        user = User.objects.create_user(username="ai_member", first_name="AI Member")
        project = Project.objects.create(slug="ai-test-proj", name="AI Test")

        t_err = Task.objects.create(
            project=project, author=user, kind="ai_push", payload={"prompt": "sun"}
        )
        with patch(
            "apps.ai_push.services.execute_ai_push_task",
            side_effect=RuntimeError("boom"),
        ):
            self.assertTrue(jobs.work(("ai_push",)))
        t_err.refresh_from_db()
        self.assertEqual(t_err.state, "failed")
        self.assertEqual(t_err.result.get("error"), "RuntimeError")

        t_exp = Task.objects.create(
            project=project,
            author=user,
            kind="ai_push",
            state="running",
            attempts=3,
            due=now() - timedelta(minutes=1),
            payload={"prompt": "moon"},
        )
        self.assertIsNone(jobs.claim(("ai_push",)))
        t_exp.refresh_from_db()
        self.assertEqual(t_exp.state, "failed")
