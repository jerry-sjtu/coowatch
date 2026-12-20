import base64
import logging
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings

from config.settings import SecretRedactionFilter


def _kms_provider_for_log_test(name):
    return {
        "WEAROS_PUSH_WF_KEYSTORE_PASS": "kms-provider-push-pass-9876",
        "WEAROS_PUSH_WF_KEY_PASS": "kms-provider-key-pass-5432",
    }.get(name, "")


class Phase8SecretRedactionRegressionTests(SimpleTestCase):
    def test_secret_redaction_filter_redacts_kms_provider_secrets_and_ciphertext(self):
        flt = SecretRedactionFilter()
        with override_settings(
            SIGNING_SECRET_BACKEND="kms",
            SIGNING_SECRET_PROVIDER=f"{__name__}._kms_provider_for_log_test",
            WEAROS_PUSH_WF_KEYSTORE_PASS="",
            WEAROS_PUSH_WF_KEY_PASS="",
        ):
            rec = logging.LogRecord(
                "django.request",
                logging.ERROR,
                __file__,
                1,
                "Signing failed with kms-provider-push-pass-9876 and kms-provider-key-pass-5432",
                (),
                None,
            )
            flt.filter(rec)
            msg = rec.getMessage()
            self.assertNotIn("kms-provider-push-pass-9876", msg)
            self.assertNotIn("kms-provider-key-pass-5432", msg)
            self.assertIn("***", msg)

    def test_secret_redaction_filter_redacts_boto3_kms_plaintext_and_ciphertext(self):
        flt = SecretRedactionFilter()
        cipher_pass = base64.b64encode(b"enc:boto3-kms-secret-999").decode()
        fake_kms = MagicMock()
        fake_kms.decrypt.side_effect = lambda CiphertextBlob: {
            "Plaintext": CiphertextBlob.decode().split("enc:", 1)[1].encode()
        }
        with (
            override_settings(
                SIGNING_SECRET_BACKEND="kms",
                SIGNING_SECRET_PROVIDER="",
                WEAROS_PUSH_WF_KEYSTORE_PASS="",
                WEAROS_PUSH_WF_KEYSTORE_PASS_KMS_CIPHERTEXT_B64=cipher_pass,
            ),
            patch("boto3.client", return_value=fake_kms),
        ):
            rec = logging.LogRecord(
                "django.request",
                logging.ERROR,
                __file__,
                1,
                f"KMS failure with boto3-kms-secret-999 and {cipher_pass}",
                (),
                None,
            )
            flt.filter(rec)
            msg = rec.getMessage()
            self.assertNotIn("boto3-kms-secret-999", msg)
            self.assertNotIn(cipher_pass, msg)
            self.assertIn("***", msg)

    def test_kms_backend_fails_closed_without_plaintext_fallback(self):
        from apps.compiler import keys

        with (
            override_settings(
                SIGNING_SECRET_BACKEND="kms",
                SIGNING_SECRET_PROVIDER="",
                WEAROS_PUSH_WF_KEYSTORE_PASS="should-not-leak-plaintext",
                WEAROS_PUSH_WF_KEYSTORE_PASS_KMS_CIPHERTEXT_B64="",
            ),
            patch.dict("os.environ", {"WEAROS_PUSH_WF_KEYSTORE_PASS": "env-plaintext"}, clear=False),
        ):
            self.assertEqual(keys.resolve_signing_secret("WEAROS_PUSH_WF_KEYSTORE_PASS"), "")

    def test_secret_redaction_filter_redacts_os_environ_only_secrets(self):
        flt = SecretRedactionFilter()
        with (
            override_settings(SIGNING_SECRET_BACKEND="env"),
            patch.dict("os.environ", {"WEAROS_PUSH_WF_KEY_PASS": "env-only-secret-4321"}, clear=False),
        ):
            rec = logging.LogRecord(
                "django.request",
                logging.ERROR,
                __file__,
                1,
                "Oops env-only-secret-4321 leaked",
                (),
                None,
            )
            flt.filter(rec)
            self.assertNotIn("env-only-secret-4321", rec.getMessage())
            self.assertIn("***", rec.getMessage())

    def test_push_webhook_rejects_redirect_and_missing_endpoint_fails_closed(self):
        from apps.ai_push.adapters import (
            PushDeliveryError,
            WebhookPushDeliveryAdapter,
            get_push_adapter,
        )

        with override_settings(PUSH_DELIVERY_BACKEND="webhook", PUSH_DELIVERY_ENDPOINT=""):
            adapter = get_push_adapter()
            self.assertIsInstance(adapter, WebhookPushDeliveryAdapter)
            with self.assertRaises(PushDeliveryError) as ctx:
                adapter.dispatch(
                    job_id="j1",
                    user_id="u1",
                    device_id="d1",
                    build_id="b1",
                    package_name="com.coowatch.push.test",
                    validation_token="tok",
                    download_url="/apk",
                )
            self.assertEqual(ctx.exception.code, "push_endpoint_unconfigured")

        fake_resp = MagicMock()
        fake_resp.status_code = 302
        with (
            override_settings(
                PUSH_DELIVERY_BACKEND="webhook",
                PUSH_DELIVERY_ENDPOINT="https://push.example/hook",
            ),
            patch("apps.ai_push.adapters.requests.post", return_value=fake_resp),
        ):
            with self.assertRaises(PushDeliveryError) as ctx:
                get_push_adapter().dispatch(
                    job_id="j1",
                    user_id="u1",
                    device_id="d1",
                    build_id="b1",
                    package_name="com.coowatch.push.test",
                    validation_token="tok",
                    download_url="/apk",
                )
            self.assertEqual(ctx.exception.code, "push_dispatch_error")

    def test_platform_push_min_sdk_enforces_floor_36(self):
        from types import SimpleNamespace
        from apps.compiler.wearos import WearOsWffEmitter

        emitter = WearOsWffEmitter()
        build = SimpleNamespace(
            signing_mode="platform_push",
            version_code=1,
            version_name="1.0.0",
            revision=SimpleNamespace(seq=1),
            project=SimpleNamespace(name="Test Face"),
        )
        with override_settings(ANDROID_PUSH_MIN_SDK=33, ANDROID_MIN_SDK=33):
            root = emitter._build_manifest_xml(build, "com.coowatch.watchface.floor")
        uses_sdk = root.find("uses-sdk")
        self.assertIsNotNone(uses_sdk)
        self.assertEqual(
            uses_sdk.attrib["{http://schemas.android.com/apk/res/android}minSdkVersion"],
            "36",
        )
