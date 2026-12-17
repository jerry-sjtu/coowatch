from datetime import timedelta
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.utils.timezone import now

from . import providers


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
