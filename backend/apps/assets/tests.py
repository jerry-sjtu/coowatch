import uuid
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase, override_settings

from .models import Asset
from .storage import upload_url


class StorageTests(SimpleTestCase):
    @override_settings(S3_BUCKET="test", S3_ENDPOINT="https://objects.example.org")
    @patch.dict("os.environ", AWS_ACCESS_KEY_ID="dummy", AWS_SECRET_ACCESS_KEY="dummy")
    def test_presign_quarantine_only(self):
        asset = Asset(public_id=uuid.uuid4(), size=180)
        url = urlsplit(upload_url(asset))
        self.assertTrue(url.path.endswith(asset.staging_key))
        params = parse_qs(url.query)
        self.assertEqual(params["X-Amz-Expires"], ["300"])
        self.assertEqual(
            params["X-Amz-SignedHeaders"], ["content-length;content-type;host"]
        )
