import hashlib
import io
import tempfile
import uuid
import zipfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from allauth.socialaccount.models import SocialAccount
from django.test import Client, TestCase, override_settings
from django.utils.timezone import now
from PIL import Image

from apps.accounts.models import Admission, User
from apps.assets.models import Asset, Verification
from apps.assets.services import claim, finish, process_one
from apps.projects.models import Member, Project

from .models import Release


def archive(kind, layout="apk"):
    if kind == "garmin" and layout == "prg":
        return b"\xd0\x00\xd0\x00" + b"COOWATCH_PRG_BIN"
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as file:
        if kind == "wearos":
            if layout == "aab":
                file.writestr("base/manifest/AndroidManifest.xml", "<manifest/>")
                file.writestr("base/res/raw/watchface.xml", "<WatchFace/>")
            else:
                file.writestr("AndroidManifest.xml", "<manifest/>")
                file.writestr("res/raw/watchface.xml", "<WatchFace/>")
        elif kind == "garmin":
            file.writestr("manifest.xml", "<iq:manifest/>")
        else:
            file.writestr("description.xml" if kind == "huawei" else "face.json", "{}")
    return data.getvalue()


def photo():
    data = io.BytesIO()
    Image.new("RGB", (100, 100), "blue").save(data, "JPEG", exif=b"Exif\x00\x00private")
    return data.getvalue()


def state(response):
    return parse_qs(urlsplit(response.url).query)["state"][0]


@override_settings(
    S3_BUCKET="",
    SECURE_SSL_REDIRECT=False,
    PILOT_ENABLED={"huawei", "apple"},
    OAUTH={p: {"id": "test", "secret": "test"} for p in ("github", "google", "apple")},
)
class Pilot(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(override_settings(PRIVATE_ROOT=Path(folder.name)))
        self.grant = Admission.objects.create(
            provider="github", uid="123", display_name="Lin", initial_role="owner"
        )

    def auth(self, p="github", uid="123", purpose="login"):
        start = self.client.post(f"/auth/{p}/start", {"purpose": purpose})
        code = {"state": state(start), "code": "test"}
        with patch("apps.accounts.providers.exchange", return_value=uid):
            if p == "apple":
                result = Client(enforce_csrf_checks=True).post(
                    "/auth/apple/callback", code
                )
                self.assertEqual(result.status_code, 303)
                return self.client.get(result.url)
            return self.client.get(f"/auth/{p}/callback", code)

    def login(self):
        self.assertEqual(self.auth().url, "/")
        self.project = Project.objects.get()
        self.user = User.objects.get()

    def post(self, path, data, key=None):
        return self.client.post(
            "/api/v1/" + path,
            data,
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=key or str(uuid.uuid4()),
        )

    def upload(self, kind, raw=None, run=True):
        raw = raw or (photo() if kind == "photo" else archive(kind))
        r = self.post(
            "assets/uploads",
            {"project": str(self.project.public_id), "kind": kind, "size": len(raw)},
        )
        self.assertEqual(r.status_code, 201, r.content)
        entry = r.json()
        self.assertEqual(
            self.client.put(
                entry["url"], raw, content_type="application/octet-stream"
            ).status_code,
            204,
        )
        path = "assets/" + entry["id"]
        self.assertEqual(self.post(path + "/complete", {}).status_code, 202)
        self.assertEqual(self.post(path + "/complete", {}).status_code, 202)
        self.assertEqual(Verification.objects.count(), 1)
        if run:
            self.assertTrue(process_one())
        return entry["id"]

    def package(self, kind="apple", version="1"):
        item = self.upload(kind)
        data = {
            "platform": kind,
            "artifact": item,
            "name": "Tides",
            "version": version,
            "project": str(self.project.public_id),
        }
        if kind == "apple":
            data.update(base="Photos", dependencies="None")
        else:
            data.update(publisher="Pilot", region="US")
        return data

    def test_login_logout_admin_and_revocation(self):
        self.login()
        self.assertFalse(self.user.has_usable_password())
        self.assertEqual(self.client.get("/admin/login/").status_code, 403)
        self.assertEqual(self.client.post("/api/v1/logout").status_code, 200)
        self.assertIsNone(self.client.get("/api/v1/me").json()["user"])
        self.auth()
        self.assertEqual(User.objects.count(), 1)
        self.grant.enabled = False
        self.grant.save()
        self.assertIsNone(self.client.get("/api/v1/me").json()["user"])
        self.assertEqual(self.auth().url, "/?auth=denied")

    def test_csrf_and_no_password_routes(self):
        c = Client(enforce_csrf_checks=True)
        self.assertEqual(c.post("/auth/google/start").status_code, 403)
        csrf = c.get("/api/v1/me").json()["csrf"]
        self.assertEqual(
            c.post("/auth/google/start", HTTP_X_CSRFTOKEN=csrf).status_code, 302
        )
        self.assertEqual(c.get("/admin/login/").url, "/")
        for path in [
            "/accounts/login/",
            "/accounts/password/reset/",
            "/auth/email/start",
            "/api/v1/login",
        ]:
            self.assertEqual(self.client.post(path).status_code, 404)

    def test_apple_lax_bridge_and_missing_email(self):
        Admission.objects.create(provider="apple", uid="abc", display_name="A")
        self.assertEqual(self.auth("apple", "abc").url, "/")
        self.assertEqual(User.objects.get().email, "")
        self.assertEqual(
            self.client.get("/api/v1/me").json()["user"]["identities"], ["apple"]
        )

    def test_wrong_browser_cancel_and_replay(self):
        url = "/auth/google/callback"
        token = state(self.client.post("/auth/google/start"))
        params = {"state": token, "error": "access_denied"}
        self.assertEqual(Client().get(url, params).url, "/?auth=denied")
        self.assertEqual(self.client.get(url, params).url, "/?auth=cancel")
        self.assertEqual(self.client.get(url, params).url, "/?auth=denied")
        self.assertEqual(self.auth("google", "unknown").url, "/?auth=invite")
        self.assertFalse(User.objects.exists())

    def test_secondary_identity(self):
        self.login()
        self.assertEqual(self.client.post("/auth/github/unbind").url, "/?auth=reauth")
        self.assertEqual(self.auth(purpose="reauth").url, "/?auth=reauth")
        self.assertEqual(self.auth("google", "subject", "bind").url, "/?auth=bind")
        self.assertEqual(SocialAccount.objects.count(), 2)
        self.auth(purpose="reauth")
        self.client.post("/auth/google/unbind")
        self.assertEqual(SocialAccount.objects.count(), 1)
        self.assertEqual(self.auth("google", "subject").url, "/?auth=denied")

    def test_register_idempotency_and_new_version(self):
        self.login()
        data = self.package()
        r = self.post("releases", data, "abc")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.post("releases", data, "abc").json(), r.json())
        self.assertEqual(
            self.post("releases", dict(data, name="x"), "abc").status_code, 409
        )
        self.assertEqual(self.post("releases", data).status_code, 409)
        file = self.client.get(f"/api/v1/assets/{data['artifact']}/face.watchface")
        self.assertEqual(file["Content-Type"], "application/vnd.apple.watchface")
        self.assertEqual(hashlib.sha256(file.content).hexdigest(), r.json()["digest"])
        path = "releases/" + r.json()["id"] + "/tests"
        test = {
            "device": "Watch",
            "watch_os": "26",
            "result": "pass",
            "notes": "Safari",
            "tested_at": now().isoformat(),
            "photo": self.upload("photo"),
        }
        self.assertEqual(self.post(path, test).status_code, 400)
        self.assertEqual(self.post(path, dict(test, phone_os="26")).status_code, 201)
        self.assertNotIn(
            b"private", self.client.get(f"/api/v1/assets/{test['photo']}/file").content
        )
        self.assertEqual(
            self.post("releases", self.package(version="2")).status_code, 201
        )
        rows = self.client.get(f"/api/v1/projects/{self.project.public_id}").json()[
            "releases"
        ]
        self.assertEqual([len(row["tests"]) for row in rows], [0, 1])

    def test_huawei_and_platform_pause(self):
        self.login()
        apple = self.package()
        with override_settings(PILOT_ENABLED={"huawei"}):
            self.assertEqual(
                self.client.get(
                    f"/api/v1/assets/{apple['artifact']}/face.watchface"
                ).status_code,
                403,
            )
            self.assertEqual(
                self.post(
                    "assets/uploads",
                    {
                        "kind": "apple",
                        "size": 30,
                        "project": str(self.project.public_id),
                    },
                ).status_code,
                403,
            )
            self.assertEqual(self.post("releases", apple).status_code, 403)
            r = self.post("releases", self.package("huawei"))
            self.assertEqual(r.status_code, 201, r.content)
            path = "releases/" + r.json()["id"] + "/trials"
            data = {
                "status": "submitted",
                "qualification": "Verified",
                "report_sample": "Pending sample",
                "evidence": self.upload("photo"),
            }
            self.assertEqual(self.post(path, data).status_code, 400)
            data.update(reference="123")
            self.assertEqual(self.post(path, data).status_code, 201)
            Member.objects.update(role="creator")
            self.assertEqual(self.post(path, data).status_code, 403)

    def test_cross_project_and_removed_member(self):
        self.login()
        data = self.package()
        other = Project.objects.create(name="other", slug="other")
        Member.objects.create(project=other, user=self.user, role="creator")
        self.assertEqual(
            self.post("releases", dict(data, project=str(other.public_id))).status_code,
            404,
        )
        self.assertEqual(self.post("releases", data, "k").status_code, 201)
        Member.objects.filter(project=self.project).delete()
        self.assertEqual(self.post("releases", data, "k").status_code, 404)
        self.assertEqual(
            self.client.get(f"/api/v1/assets/{data['artifact']}/file").status_code, 404
        )

    def test_invalid_files(self):
        self.login()
        for kind, raw in [
            ("apple", b"not a zip"),
            ("huawei", archive("apple")),
            ("photo", b"bad"),
        ]:
            id = self.upload(kind, raw)
            self.assertEqual(Asset.objects.get(public_id=id).state, "failed")
            self.assertEqual(
                self.client.get(f"/api/v1/assets/{id}/file").status_code, 404
            )
        self.assertFalse(Release.objects.exists())

    def test_stale_worker(self):
        self.login()
        id = self.upload("huawei", run=False)
        old = claim()
        Verification.objects.update(run_after=now() - timedelta(seconds=1))
        self.assertTrue(process_one())
        self.assertFalse(finish(old, error="expired"))
        self.assertEqual(Asset.objects.get(public_id=id).state, "ready")

    @override_settings(PILOT_ENABLED={"huawei", "apple", "wearos"})
    def test_wearos_upload_download_and_release_registration(self):
        self.login()
        apk_id = self.upload("wearos", raw=archive("wearos", "apk"))
        aab_id = self.upload("wearos", raw=archive("wearos", "aab"))

        apk_resp = self.client.get(f"/api/v1/assets/{apk_id}/file")
        self.assertEqual(apk_resp.status_code, 200)
        self.assertEqual(
            apk_resp["Content-Type"], "application/vnd.android.package-archive"
        )
        self.assertIn(".apk", apk_resp["Content-Disposition"])

        aab_resp = self.client.get(f"/api/v1/assets/{aab_id}/file")
        self.assertEqual(aab_resp.status_code, 200)
        self.assertEqual(aab_resp["Content-Type"], "application/octet-stream")
        self.assertIn(".aab", aab_resp["Content-Disposition"])

        rel = self.post(
            "releases",
            {
                "project": str(self.project.public_id),
                "platform": "wearos",
                "artifact": aab_id,
                "name": "Tides Wear",
                "version": "1.0.0",
            },
        )
        self.assertEqual(rel.status_code, 201, rel.content)
        created = Release.objects.get(public_id=rel.json()["id"])
        self.assertEqual(created.publisher, "Coowatch")
        self.assertEqual(created.region, "GLOBAL")

        ws = self.client.get(f"/api/v1/projects/{self.project.public_id}").json()
        self.assertIn("wearos", ws["enabled"])
        self.assertEqual(len(ws["releases"]), 1)
        self.assertEqual(ws["releases"][0]["platform"], "wearos")

    @override_settings(PILOT_ENABLED={"huawei", "apple", "wearos", "garmin"})
    def test_garmin_upload_download_and_release_registration(self):
        self.login()
        iq_id = self.upload("garmin", raw=archive("garmin", "iq"))
        prg_id = self.upload("garmin", raw=archive("garmin", "prg"))

        iq_resp = self.client.get(f"/api/v1/assets/{iq_id}/file")
        self.assertEqual(iq_resp.status_code, 200)
        self.assertEqual(iq_resp["Content-Type"], "application/octet-stream")
        self.assertIn(".iq", iq_resp["Content-Disposition"])

        prg_resp = self.client.get(f"/api/v1/assets/{prg_id}/file")
        self.assertEqual(prg_resp.status_code, 200)
        self.assertEqual(prg_resp["Content-Type"], "application/octet-stream")
        self.assertIn(".prg", prg_resp["Content-Disposition"])

        rel = self.post(
            "releases",
            {
                "project": str(self.project.public_id),
                "platform": "garmin",
                "artifact": iq_id,
                "name": "Tides Garmin",
                "version": "1.0.0",
            },
        )
        self.assertEqual(rel.status_code, 201, rel.content)
        created = Release.objects.get(public_id=rel.json()["id"])
        self.assertEqual(created.publisher, "Coowatch")
        self.assertEqual(created.region, "GLOBAL")

        ws = self.client.get(f"/api/v1/projects/{self.project.public_id}").json()
        self.assertIn("garmin", ws["enabled"])
        self.assertEqual(len(ws["releases"]), 1)
        self.assertEqual(ws["releases"][0]["platform"], "garmin")

        # Empty publisher/region defaults to Coowatch/GLOBAL, explicit values are preserved.
        iq2_id = self.upload("garmin", raw=archive("garmin", "iq") + b"\x00")
        rel2 = self.post(
            "releases",
            {
                "project": str(self.project.public_id),
                "platform": "garmin",
                "artifact": iq2_id,
                "name": "Tides Garmin Pro",
                "version": "1.0.1",
                "publisher": "Coowatch CIQ",
                "region": "EU",
            },
        )
        self.assertEqual(rel2.status_code, 201, rel2.content)
        created2 = Release.objects.get(public_id=rel2.json()["id"])
        self.assertEqual(created2.publisher, "Coowatch CIQ")
        self.assertEqual(created2.region, "EU")
