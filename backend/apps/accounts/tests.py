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

from io import StringIO

from django.core.management import call_command

from apps.projects.models import Member

from . import providers
from .models import Admission, Audit, Authorization, InviteCode, User
from .views import digest, normalize_invite_code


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


@override_settings(
    SECURE_SSL_REDIRECT=False,
    OAUTH={p: {"id": "test", "secret": "test"} for p in ("github", "google", "apple")},
)
class InviteCodeRegistrationTests(TestCase):
    def _create_invite(self, raw="ABCD-1234-EFGH", **kwargs):
        return InviteCode.objects.create(
            code_digest=digest(normalize_invite_code(raw)),
            code_prefix=f"{raw[:4]}…",
            **kwargs,
        )

    def _start_and_callback(self, provider, uid, invite_code=""):
        data = {"purpose": "login"}
        if invite_code:
            data["invite_code"] = invite_code
        start = self.client.post(f"/auth/{provider}/start", data)
        if start.status_code == 302 and start.url.startswith("/?auth="):
            return start
        self.assertEqual(start.status_code, 302)
        state = parse_qs(urlsplit(start.url).query)["state"][0]
        with patch("apps.accounts.providers.exchange", return_value=uid):
            return self.client.get(
                f"/auth/{provider}/callback", {"state": state, "code": "test-code"}
            )

    def test_google_and_github_register_with_invite_code(self):
        inv_google = self._create_invite(
            "GOOG-1111-2222", default_name="G User", initial_role="creator"
        )
        res = self._start_and_callback("google", "g-uid-1", "  goog-1111-2222 ")
        self.assertEqual(res.url, "/")
        inv_google.refresh_from_db()
        self.assertEqual(inv_google.used_count, 1)
        me = self.client.get("/api/v1/me").json()["user"]
        self.assertEqual(me["name"], "G User")
        self.assertEqual(me["identities"], ["google"])
        self.assertEqual(len(me["projects"]), 1)
        self.assertTrue(
            Admission.objects.filter(provider="google", uid="g-uid-1", enabled=True).exists()
        )
        self.assertTrue(Member.objects.filter(role="creator").exists())
        audit_row = Audit.objects.filter(action="auth.register").first()
        self.assertIsNotNone(audit_row)
        self.assertEqual(audit_row.target, "google:GOOG…")
        self.assertNotIn("1111", audit_row.target)

        self.client.logout()
        inv_github = self._create_invite("GITH-3333-4444", default_name="GH User")
        res = self._start_and_callback("github", "987654", "GITH-3333-4444")
        self.assertEqual(res.url, "/")
        inv_github.refresh_from_db()
        self.assertEqual(inv_github.used_count, 1)
        me = self.client.get("/api/v1/me").json()["user"]
        self.assertEqual(me["name"], "GH User")
        self.assertEqual(me["identities"], ["github"])
        self.assertEqual(me["projects"], [])

    def test_unregistered_without_invite_redirects_to_invite_notice(self):
        res = self._start_and_callback("google", "new-uid")
        self.assertEqual(res.url, "/?auth=invite")
        self.assertFalse(User.objects.exists())

    def test_single_use_multi_use_expired_revoked_and_invalid_codes(self):
        self._create_invite("ONCE-0000-1111", max_uses=1)
        self.assertEqual(
            self._start_and_callback("google", "u1", "ONCE-0000-1111").url, "/"
        )
        self.client.logout()
        self.assertEqual(
            self._start_and_callback("github", "222", "ONCE-0000-1111").url,
            "/?auth=invite_invalid",
        )

        self._create_invite("TWIC-0000-2222", max_uses=2)
        self.assertEqual(
            self._start_and_callback("google", "u2", "TWIC-0000-2222").url, "/"
        )
        self.client.logout()
        self.assertEqual(
            self._start_and_callback("github", "333", "TWIC-0000-2222").url, "/"
        )
        self.client.logout()
        self.assertEqual(
            self._start_and_callback("google", "u4", "TWIC-0000-2222").url,
            "/?auth=invite_invalid",
        )

        self._create_invite(
            "EXPD-0000-3333", expires_at=now() - timedelta(minutes=1)
        )
        self.assertEqual(
            self._start_and_callback("google", "u5", "EXPD-0000-3333").url,
            "/?auth=invite_invalid",
        )

        self._create_invite("REVK-0000-4444", enabled=False)
        self.assertEqual(
            self._start_and_callback("google", "u6", "REVK-0000-4444").url,
            "/?auth=invite_invalid",
        )

        self.assertEqual(
            self._start_and_callback("google", "u7", "DOES-NOT-EXIST").url,
            "/?auth=invite_invalid",
        )

    def test_apple_registration_rejected_even_with_valid_code(self):
        inv = self._create_invite("APPL-1234-5678")
        res = self._start_and_callback("apple", "apple-sub-1", "APPL-1234-5678")
        self.assertEqual(res.url, "/?auth=invite_provider")
        inv.refresh_from_db()
        self.assertEqual(inv.used_count, 0)

        # Even if an Authorization row existed for apple with the invite digest, callback rejects it.
        entry = Authorization.objects.create(
            digest=digest("apple-state"),
            browser=digest("browser"),
            provider="apple",
            nonce="nonce",
            purpose="login",
            invite_code_digest=inv.code_digest,
            verified_uid="apple-sub-1",
            expires=now() + timedelta(minutes=5),
        )
        session = self.client.session
        session["oauth_browser"] = "browser"
        session.save()
        res = self.client.get("/auth/apple/finish", {"state": "apple-state"})
        self.assertEqual(res.url, "/?auth=invite_provider")
        self.assertFalse(User.objects.exists())
        self.assertFalse(Authorization.objects.filter(pk=entry.pk).exists())
        inv.refresh_from_db()
        self.assertEqual(inv.used_count, 0)

    def test_existing_user_does_not_consume_invite_and_revoked_cannot_bypass(self):
        inv = self._create_invite("KEEP-1111-2222")
        Admission.objects.create(
            provider="google", uid="existing-uid", display_name="Old", enabled=True
        )
        self.assertEqual(
            self._start_and_callback("google", "existing-uid", "KEEP-1111-2222").url, "/"
        )
        inv.refresh_from_db()
        self.assertEqual(inv.used_count, 0)
        self.client.logout()

        # Revoked admission cannot re-register using a valid invite code
        Admission.objects.filter(provider="google", uid="existing-uid").update(
            enabled=False
        )
        self.assertEqual(
            self._start_and_callback("google", "existing-uid", "KEEP-1111-2222").url,
            "/?auth=denied",
        )
        inv.refresh_from_db()
        self.assertEqual(inv.used_count, 0)

    def test_invite_code_exhausted_between_start_and_callback(self):
        inv = self._create_invite("RACE-1111-2222", max_uses=1)
        start = self.client.post(
            "/auth/google/start", {"purpose": "login", "invite_code": "RACE-1111-2222"}
        )
        state = parse_qs(urlsplit(start.url).query)["state"][0]
        # Simulate another signup consuming the last use before callback arrives
        inv.used_count = 1
        inv.save(update_fields=["used_count"])
        with patch("apps.accounts.providers.exchange", return_value="late-uid"):
            res = self.client.get(
                "/auth/google/callback", {"state": state, "code": "test-code"}
            )
        self.assertEqual(res.url, "/?auth=invite_invalid")
        self.assertFalse(User.objects.exists())

    def test_invite_management_command(self):
        out = StringIO()
        call_command(
            "invite",
            "--code",
            "PILOT-2026-VIP",
            "--max-uses",
            "3",
            "--days",
            "7",
            "--note",
            "batch-1",
            stdout=out,
        )
        self.assertIn("PILOT-2026-VIP", out.getvalue())

        out_list = StringIO()
        call_command("invite", "--list", stdout=out_list)
        self.assertIn("PILO…", out_list.getvalue())
        self.assertIn("[enabled] 0/3", out_list.getvalue())
        self.assertIn("batch-1", out_list.getvalue())

        out_revoke = StringIO()
        call_command("invite", "--revoke", "pilot-2026-vip", stdout=out_revoke)
        self.assertIn("revoked", out_revoke.getvalue())
        self.assertFalse(InviteCode.objects.get().enabled)
