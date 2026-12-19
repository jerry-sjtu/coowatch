import logging
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import jwt
from allauth.socialaccount.models import SocialAccount
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from django.conf import settings
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.utils.timezone import now

from config.settings import StripQueryStringFilter

from . import providers
from .models import Admission, User


class ProviderTests(SimpleTestCase):
    def setUp(self):
        self.request = RequestFactory().get("/")
        self.signer = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def test_verified_oidc_claims(self):
        for p in ("apple", "google"):
            config = {
                "id": "client",
                "secret": ec.generate_private_key(ec.SECP256R1())
                if p == "apple"
                else "secret",
                "team": "team",
                "kid": "kid",
            }
            claims = {
                "iss": providers.ISSUER[p],
                "sub": "subject",
                "aud": "client",
                "nonce": "n",
                "iat": now(),
                "exp": now() + timedelta(minutes=3),
            }
            with (
                override_settings(OAUTH={p: config}),
                patch("apps.accounts.providers.requests.post") as post,
                patch.object(providers.KEYS[p], "get_signing_key_from_jwt") as keys,
            ):
                keys.return_value.key = self.signer.public_key()
                for change in (
                    {},
                    {"aud": "different"},
                    {"nonce": "wrong"},
                    {"iss": "wrong"},
                    {"exp": now() - timedelta(minutes=1)},
                ):
                    token = jwt.encode(
                        {**claims, **change}, self.signer, algorithm="RS256"
                    )
                    post.return_value.json.return_value = {"id_token": token}
                    if change:
                        with self.assertRaises((ValueError, jwt.InvalidTokenError)):
                            providers.exchange(self.request, p, "code", "n")
                    else:
                        self.assertEqual(
                            providers.exchange(self.request, p, "code", "n"), "subject"
                        )

    @override_settings(OAUTH={"github": {"id": "client", "secret": "secret"}})
    def test_github_uses_numeric_id_without_email(self):
        with (
            patch("apps.accounts.providers.requests.post") as post,
            patch("apps.accounts.providers.requests.get") as get,
        ):
            post.return_value.json.return_value = {"access_token": "token"}
            get.return_value.json.return_value = {
                "id": 123,
                "login": "nickname",
                "email": None,
            }
            self.assertEqual(
                providers.exchange(self.request, "github", "code", "n"), "123"
            )


@override_settings(
    SECURE_SSL_REDIRECT=False,
    OAUTH={p: {"id": "test", "secret": "test"} for p in ("github", "google", "apple")},
)
class BindAdmissionTests(TestCase):
    def _oauth(self, provider, uid, purpose="login"):
        start = self.client.post(f"/auth/{provider}/start", {"purpose": purpose})
        self.assertEqual(start.status_code, 302)
        state = parse_qs(urlsplit(start.url).query)["state"][0]
        with patch("apps.accounts.providers.exchange", return_value=uid):
            return self.client.get(
                f"/auth/{provider}/callback", {"state": state, "code": "test-code"}
            )

    def test_failed_bind_duplicate_provider_leaves_no_orphan_admission(self):
        Admission.objects.create(
            provider="github", uid="123", display_name="Lin", initial_role="owner"
        )
        self.assertEqual(self._oauth("github", "123", "login").url, "/")
        self.assertEqual(self._oauth("github", "123", "reauth").url, "/?auth=reauth")

        # User already has github bound; trying to bind another github uid must fail
        # without leaving an orphan Admission row for ("github", "456").
        response = self._oauth("github", "456", "bind")
        self.assertEqual(response.url, "/?auth=denied")
        self.assertFalse(
            Admission.objects.filter(provider="github", uid="456").exists()
        )
        self.assertEqual(Admission.objects.count(), 1)
        self.assertEqual(SocialAccount.objects.count(), 1)

    def test_failed_bind_identity_owned_by_other_user_leaves_no_orphan_admission(self):
        Admission.objects.create(
            provider="github", uid="123", display_name="Lin", initial_role="owner"
        )
        other = User.objects.create_user(username="other", first_name="Other")
        SocialAccount.objects.create(user=other, provider="google", uid="taken-uid")

        self.assertEqual(self._oauth("github", "123", "login").url, "/")
        self.assertEqual(self._oauth("github", "123", "reauth").url, "/?auth=reauth")

        response = self._oauth("google", "taken-uid", "bind")
        self.assertEqual(response.url, "/?auth=denied")
        self.assertFalse(
            Admission.objects.filter(provider="google", uid="taken-uid").exists()
        )
        self.assertEqual(Admission.objects.count(), 1)


class SecurityAndLoggingTests(SimpleTestCase):
    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_healthz_exempt_from_ssl_redirect(self):
        health = self.client.get("/healthz")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json(), {"ok": True})
        other = self.client.get("/api/v1/me")
        self.assertEqual(other.status_code, 301)

    def test_strip_query_string_filter_sanitizes_records(self):
        flt = StripQueryStringFilter()

        record_msg = logging.LogRecord(
            "django.request",
            logging.ERROR,
            __file__,
            1,
            "Internal Server Error: /auth/google/callback?code=secret&state=xyz",
            (),
            None,
        )
        self.assertTrue(flt.filter(record_msg))
        self.assertEqual(
            record_msg.getMessage(), "Internal Server Error: /auth/google/callback"
        )

        record_args = logging.LogRecord(
            "django.server",
            logging.WARNING,
            __file__,
            1,
            '"%s" %d %d',
            ("GET /auth/github/callback?code=secret&state=xyz HTTP/1.1", 500, 128),
            None,
        )
        self.assertTrue(flt.filter(record_args))
        self.assertEqual(
            record_args.getMessage(),
            '"GET /auth/github/callback HTTP/1.1" 500 128',
        )

        record_dict = logging.LogRecord(
            "django.request",
            logging.ERROR,
            __file__,
            1,
            "Error on %(path)s (status %(code)d)",
            {"path": "/auth/google/callback?code=secret&state=xyz", "code": 500},
            None,
        )
        self.assertTrue(flt.filter(record_dict))
        self.assertEqual(
            record_dict.getMessage(),
            "Error on /auth/google/callback (status 500)",
        )

    def test_django_request_logger_logs_500_without_oauth_query_params(self):
        self.assertTrue(settings.LOGGING["loggers"]["django.request"]["handlers"])
        logger = logging.getLogger("django.request")
        with self.assertLogs("django.request", level="ERROR") as captured:
            try:
                raise RuntimeError(
                    "database boom at /auth/google/callback?code=excsecret&state=excstate"
                )
            except RuntimeError:
                logger.error(
                    "Internal Server Error: %s",
                    "/auth/google/callback?code=secret&state=xyz",
                    exc_info=True,
                )
        joined = "\n".join(captured.output)
        self.assertIn("Internal Server Error: /auth/google/callback", joined)
        self.assertIn("RuntimeError: database boom at /auth/google/callback", joined)
        self.assertNotIn("secret", joined)
        self.assertNotIn("state=xyz", joined)
        self.assertNotIn("excsecret", joined)
        self.assertNotIn("excstate", joined)


class DemoLoginTests(TestCase):
    @override_settings(DEBUG=True, DEMO_LOGIN=False)
    def test_demo_login_disabled_when_flag_off(self):
        self.assertFalse(self.client.get("/api/v1/me").json()["demo"])
        self.assertEqual(
            self.client.post("/auth/demo", {"role": "owner"}).status_code, 404
        )

    @override_settings(DEBUG=False, DEMO_LOGIN=True)
    def test_demo_login_disabled_when_debug_off(self):
        self.assertFalse(self.client.get("/api/v1/me").json()["demo"])
        self.assertEqual(
            self.client.post("/auth/demo", {"role": "owner"}).status_code, 404
        )

    @override_settings(DEBUG=True, DEMO_LOGIN=True)
    def test_demo_login_roles(self):
        self.assertTrue(self.client.get("/api/v1/me").json()["demo"])
        self.assertEqual(
            self.client.post("/auth/demo", {"role": "unknown"}).status_code, 404
        )
        for role, expected_name, expect_staff, expect_project in (
            ("owner", "Demo Owner", False, True),
            ("collaborator", "Demo Collaborator", False, True),
            ("reviewer", "Demo Reviewer", True, False),
        ):
            self.client.logout()
            response = self.client.post("/auth/demo", {"role": role})
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.url, "/")
            me = self.client.get("/api/v1/me").json()["user"]
            self.assertIsNotNone(me)
            self.assertEqual(me["name"], expected_name)
            self.assertEqual(me["staff"], expect_staff)
            self.assertEqual(bool(me["projects"]), expect_project)
        reviewer = User.objects.get(first_name="Demo Reviewer")
        self.assertTrue(reviewer.has_perm("catalog.verify_submission"))
        self.assertTrue(reviewer.has_perm("finance.review_batch"))
        self.assertTrue(reviewer.has_perm("finance.confirm_platform"))
        self.assertEqual(settings.SECURE_REFERRER_POLICY, "same-origin")
