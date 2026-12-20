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
