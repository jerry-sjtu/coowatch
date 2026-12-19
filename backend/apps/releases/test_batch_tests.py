import io
import tempfile
import uuid
import zipfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase, override_settings
from django.utils.timezone import now
from PIL import Image

from apps.accounts.models import Admission, User
from apps.assets.models import Asset
from apps.assets.services import process_one
from apps.projects.models import Member, Project
from apps.studio.models import Inspection, Revision, Snapshot, Task, Variant

from .models import DeviceTest, Release


def archive(kind, layout="apk"):
    if kind == "garmin" and layout == "prg":
        return b"\xd0\x00\xd0\x00" + b"COOWATCH_PRG_BIN"
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as file:
        if kind == "wearos":
            file.writestr("AndroidManifest.xml", "<manifest/>")
            file.writestr("res/raw/watchface.xml", "<WatchFace/>")
        elif kind == "garmin":
            file.writestr("manifest.xml", "<iq:manifest/>")
        else:
            file.writestr("description.xml" if kind == "huawei" else "face.json", "{}")
    return data.getvalue()


def photo(color="blue"):
    data = io.BytesIO()
    Image.new("RGB", (100, 100), color).save(data, "JPEG", exif=b"Exif\x00\x00private")
    return data.getvalue()


def state(response):
    return parse_qs(urlsplit(response.url).query)["state"][0]


@override_settings(
    S3_BUCKET="",
    SECURE_SSL_REDIRECT=False,
    PILOT_ENABLED={"huawei", "apple", "wearos", "garmin"},
    OAUTH={p: {"id": "test", "secret": "test"} for p in ("github", "google", "apple")},
)
class BatchDeviceTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(override_settings(PRIVATE_ROOT=Path(folder.name)))
        self.grant = Admission.objects.create(
            provider="github", uid="123", display_name="Lin", initial_role="owner"
        )
        start = self.client.post("/auth/github/start", {"purpose": "login"})
        with patch("apps.accounts.providers.exchange", return_value="123"):
            self.assertEqual(
                self.client.get(
                    "/auth/github/callback", {"state": state(start), "code": "test"}
                ).url,
                "/",
            )
        self.project = Project.objects.get()
        self.user = User.objects.get()

    def post(self, path, data, key=None):
        return self.client.post(
            "/api/v1/" + path,
            data,
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=key or str(uuid.uuid4()),
        )

    def upload(self, kind, raw=None):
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
        self.assertEqual(
            self.post("assets/" + entry["id"] + "/complete", {}).status_code, 202
        )
        self.assertTrue(process_one())
        return entry["id"]

    def create_release(self, platform="garmin", version="1.0.0", revision=None):
        artifact_id = self.upload(platform, raw=archive(platform) + version.encode())
        asset = Asset.objects.get(public_id=artifact_id)
        return Release.objects.create(
            project=self.project,
            platform=platform,
            artifact=asset,
            revision=revision,
            author=self.user,
            name="Tides",
            version=version,
            publisher="Coowatch" if platform in ("wearos", "garmin", "huawei") else "",
            region="GLOBAL" if platform in ("wearos", "garmin", "huawei") else "",
            base="Photos" if platform == "apple" else "",
            dependencies="None" if platform == "apple" else "",
        )

    def test_multi_device_batch_creation_and_serialization(self):
        release = self.create_release("garmin", "1.0.0")
        photo_id = self.upload("photo")
        tested_at = (now() - timedelta(minutes=5)).isoformat()

        payload = {
            "photo": photo_id,
            "watch_os": "15.20",
            "result": "pass",
            "notes": "Verified MIP rendering and AOD sleep transition",
            "tested_at": tested_at,
            "devices": ["fenix7", "fr255", "fr955"],
        }
        resp = self.post(f"releases/{release.public_id}/tests/batch", payload)
        self.assertEqual(resp.status_code, 201, resp.content)
        body = resp.json()

        self.assertEqual(body["count"], 3)
        self.assertEqual(body["digest"], release.artifact.digest)
        batch_id = body["batch_id"]
        self.assertTrue(uuid.UUID(str(batch_id)))
        self.assertEqual(len(body["tests"]), 3)
        self.assertEqual([t["device"] for t in body["tests"]], ["fenix7", "fr255", "fr955"])
        for t in body["tests"]:
            self.assertEqual(str(t["batch_id"]), str(batch_id))
            self.assertEqual(t["watch_os"], "15.20")
            self.assertEqual(t["phone_os"], "")
            self.assertEqual(t["result"], "pass")
            self.assertEqual(str(t["photo"]), photo_id)

        db_rows = list(DeviceTest.objects.filter(release=release).order_by("id"))
        self.assertEqual(len(db_rows), 3)
        self.assertEqual({str(r.batch_id) for r in db_rows}, {str(batch_id)})

        # Workspace and paged endpoint include batch_id
        ws = self.client.get(f"/api/v1/projects/{self.project.public_id}").json()
        ws_tests = ws["releases"][0]["tests"]
        self.assertEqual(len(ws_tests), 3)
        self.assertEqual({str(t["batch_id"]) for t in ws_tests}, {str(batch_id)})

        page_resp = self.client.get(f"/api/v1/releases/{release.public_id}/tests/page").json()
        self.assertEqual(len(page_resp["tests"]), 3)
        self.assertEqual({str(t["batch_id"]) for t in page_resp["tests"]}, {str(batch_id)})

    def test_per_device_overrides_and_same_device_different_watch_os(self):
        release = self.create_release("wearos", "1.0.0")
        default_photo = self.upload("photo", photo("blue"))
        override_photo = self.upload("photo", photo("green"))
        tested_at = (now() - timedelta(minutes=2)).isoformat()

        payload = {
            "photo": default_photo,
            "watch_os": "Wear OS 4",
            "phone_os": "Android 14",
            "result": "pass",
            "notes": "Default batch notes",
            "tested_at": tested_at,
            "devices": [
                "Pixel Watch 2",
                {
                    "device": "Pixel Watch 2",
                    "watch_os": "Wear OS 5",
                    "phone_os": "Android 15",
                    "result": "fail",
                    "notes": "Complication alignment clipped",
                    "photo": override_photo,
                },
                {
                    "device": "Galaxy Watch 6",
                    "result": "blocked",
                },
            ],
        }
        resp = self.post(f"releases/{release.public_id}/tests/batch", payload)
        self.assertEqual(resp.status_code, 201, resp.content)
        tests = resp.json()["tests"]
        self.assertEqual(len(tests), 3)

        self.assertEqual(tests[0]["device"], "Pixel Watch 2")
        self.assertEqual(tests[0]["watch_os"], "Wear OS 4")
        self.assertEqual(tests[0]["phone_os"], "Android 14")
        self.assertEqual(tests[0]["result"], "pass")
        self.assertEqual(tests[0]["notes"], "Default batch notes")
        self.assertEqual(str(tests[0]["photo"]), default_photo)

        self.assertEqual(tests[1]["device"], "Pixel Watch 2")
        self.assertEqual(tests[1]["watch_os"], "Wear OS 5")
        self.assertEqual(tests[1]["phone_os"], "Android 15")
        self.assertEqual(tests[1]["result"], "fail")
        self.assertEqual(tests[1]["notes"], "Complication alignment clipped")
        self.assertEqual(str(tests[1]["photo"]), override_photo)

        self.assertEqual(tests[2]["device"], "Galaxy Watch 6")
        self.assertEqual(tests[2]["watch_os"], "Wear OS 4")
        self.assertEqual(tests[2]["result"], "blocked")
        self.assertEqual(tests[2]["notes"], "Default batch notes")
        self.assertEqual(str(tests[2]["photo"]), default_photo)

    def test_duplicate_device_watch_os_rejection_and_payload_limits(self):
        release = self.create_release("garmin", "1.0.0")
        photo_id = self.upload("photo")
        base = {
            "photo": photo_id,
            "watch_os": "15.20",
            "result": "pass",
            "notes": "OK",
            "tested_at": now().isoformat(),
        }

        # Duplicate string items
        r1 = self.post(
            f"releases/{release.public_id}/tests/batch",
            dict(base, devices=["fenix7", "fenix7"]),
        )
        self.assertEqual(r1.status_code, 400)

        # String item + object item resolving to same (device, watch_os)
        r2 = self.post(
            f"releases/{release.public_id}/tests/batch",
            dict(base, devices=["fenix7", {"device": "fenix7", "watch_os": "15.20"}]),
        )
        self.assertEqual(r2.status_code, 400)

        # String item + object item inheriting default watch_os
        r3 = self.post(
            f"releases/{release.public_id}/tests/batch",
            dict(base, devices=["fenix7", {"device": "fenix7", "result": "fail"}]),
        )
        self.assertEqual(r3.status_code, 400)

        # Empty devices list
        r4 = self.post(
            f"releases/{release.public_id}/tests/batch",
            dict(base, devices=[]),
        )
        self.assertEqual(r4.status_code, 400)

        # >20 devices
        r5 = self.post(
            f"releases/{release.public_id}/tests/batch",
            dict(base, devices=[f"dev-{i}" for i in range(21)]),
        )
        self.assertEqual(r5.status_code, 400)

        # Blank device string / invalid element type / future tested_at
        for bad_devices in ([""], ["   "], [123], [None]):
            r = self.post(
                f"releases/{release.public_id}/tests/batch",
                dict(base, devices=bad_devices),
            )
            self.assertEqual(r.status_code, 400)

        r_future = self.post(
            f"releases/{release.public_id}/tests/batch",
            dict(
                base,
                devices=["fenix7"],
                tested_at=(now() + timedelta(minutes=5)).isoformat(),
            ),
        )
        self.assertEqual(r_future.status_code, 400)
        self.assertEqual(DeviceTest.objects.count(), 0)

    def test_apple_phone_os_validation(self):
        release = self.create_release("apple", "1.0.0")
        photo_id = self.upload("photo")
        base = {
            "photo": photo_id,
            "watch_os": "watchOS 11",
            "result": "pass",
            "notes": "Safari install OK",
            "tested_at": now().isoformat(),
        }

        # Missing phone_os entirely
        r1 = self.post(
            f"releases/{release.public_id}/tests/batch",
            dict(base, devices=["Apple Watch Ultra 2"]),
        )
        self.assertEqual(r1.status_code, 400)

        # One device provides phone_os, another lacks it
        r2 = self.post(
            f"releases/{release.public_id}/tests/batch",
            dict(
                base,
                devices=[
                    {"device": "Apple Watch S9", "phone_os": "iOS 18"},
                    {"device": "Apple Watch SE"},
                ],
            ),
        )
        self.assertEqual(r2.status_code, 400)

        # Blank per-device phone_os overrides default
        r3 = self.post(
            f"releases/{release.public_id}/tests/batch",
            dict(
                base,
                phone_os="iOS 18",
                devices=[{"device": "Apple Watch S9", "phone_os": ""}],
            ),
        )
        self.assertEqual(r3.status_code, 400)

        # Valid when every device provides phone_os even without top-level phone_os
        r4 = self.post(
            f"releases/{release.public_id}/tests/batch",
            dict(
                base,
                devices=[
                    {"device": "Apple Watch S9", "phone_os": "iOS 18.1"},
                    {"device": "Apple Watch Ultra 2", "phone_os": "iOS 18.2"},
                ],
            ),
        )
        self.assertEqual(r4.status_code, 201, r4.content)
        self.assertEqual(
            [t["phone_os"] for t in r4.json()["tests"]], ["iOS 18.1", "iOS 18.2"]
        )

        # Valid when top-level phone_os is given
        r5 = self.post(
            f"releases/{release.public_id}/tests/batch",
            dict(
                base,
                phone_os="iOS 18.0",
                devices=["Apple Watch S10"],
            ),
        )
        self.assertEqual(r5.status_code, 201, r5.content)
        self.assertEqual(r5.json()["tests"][0]["phone_os"], "iOS 18.0")

    def test_photo_ownership_timestamp_and_cross_release_uniqueness(self):
        variant = Variant.objects.create(project=self.project, platform="garmin", seq=1)
        old_photo_id = self.upload("photo", photo("red"))
        revision = Revision.objects.create(
            variant=variant,
            seq=1,
            author=self.user,
            cff={"schemaVersion": 2, "target": "garmin-ciq", "layers": []},
            digest="a" * 64,
            note="v1",
            main=True,
        )
        variant.head = revision
        variant.save(update_fields=["head"])
        # Ensure revision.created is in the past and strictly after old_photo.created
        Revision.objects.filter(pk=revision.pk).update(
            created=now() - timedelta(minutes=10)
        )
        revision.refresh_from_db()
        Asset.objects.filter(public_id=old_photo_id).update(
            created=revision.created - timedelta(seconds=10)
        )

        rel1 = self.create_release("garmin", "1.0.0", revision=revision)
        rel2 = self.create_release("garmin", "1.0.1", revision=revision)
        new_photo_1 = self.upload("photo", photo("green"))
        new_photo_2 = self.upload("photo", photo("yellow"))
        Asset.objects.filter(public_id__in=[new_photo_1, new_photo_2]).update(
            created=revision.created + timedelta(seconds=5)
        )

        # Photo created before revision is rejected (default and override)
        r_old_default = self.post(
            f"releases/{rel1.public_id}/tests/batch",
            {
                "photo": old_photo_id,
                "watch_os": "15.20",
                "result": "pass",
                "notes": "Old photo",
                "tested_at": now().isoformat(),
                "devices": ["fenix7"],
            },
        )
        self.assertEqual(r_old_default.status_code, 409)

        r_old_override = self.post(
            f"releases/{rel1.public_id}/tests/batch",
            {
                "photo": new_photo_1,
                "watch_os": "15.20",
                "result": "pass",
                "notes": "Old override photo",
                "tested_at": now().isoformat(),
                "devices": [
                    "fenix7",
                    {"device": "fr255", "photo": old_photo_id},
                ],
            },
        )
        self.assertEqual(r_old_override.status_code, 409)

        # Non-photo asset rejected
        artifact_id = str(rel1.artifact.public_id)
        r_wrong_kind = self.post(
            f"releases/{rel1.public_id}/tests/batch",
            {
                "photo": artifact_id,
                "watch_os": "15.20",
                "result": "pass",
                "notes": "Wrong kind",
                "tested_at": now().isoformat(),
                "devices": ["fenix7"],
            },
        )
        self.assertEqual(r_wrong_kind.status_code, 409)

        # Unready photo rejected
        unready = Asset.objects.create(
            project=self.project,
            author=self.user,
            kind="photo",
            state="checking",
            size=100,
            object_key="unready.jpg",
        )
        r_unready = self.post(
            f"releases/{rel1.public_id}/tests/batch",
            {
                "photo": str(unready.public_id),
                "watch_os": "15.20",
                "result": "pass",
                "notes": "Unready",
                "tested_at": now().isoformat(),
                "devices": ["fenix7"],
            },
        )
        self.assertEqual(r_unready.status_code, 409)

        # Cross-project photo rejected (404 from ready())
        other_project = Project.objects.create(name="Other", slug="other-proj")
        other_photo = Asset.objects.create(
            project=other_project,
            author=self.user,
            kind="photo",
            state="ready",
            size=100,
            object_key="other.jpg",
        )
        r_other_proj = self.post(
            f"releases/{rel1.public_id}/tests/batch",
            {
                "photo": str(other_photo.public_id),
                "watch_os": "15.20",
                "result": "pass",
                "notes": "Other project",
                "tested_at": now().isoformat(),
                "devices": ["fenix7"],
            },
        )
        self.assertEqual(r_other_proj.status_code, 404)

        # Valid batch on rel1 using new_photo_1 and new_photo_2
        r_ok = self.post(
            f"releases/{rel1.public_id}/tests/batch",
            {
                "photo": new_photo_1,
                "watch_os": "15.20",
                "result": "pass",
                "notes": "OK",
                "tested_at": now().isoformat(),
                "devices": [
                    "fenix7",
                    {"device": "fr255", "photo": new_photo_2},
                ],
            },
        )
        self.assertEqual(r_ok.status_code, 201, r_ok.content)

        # Cross-release photo reuse rejected on rel2 (both default and override)
        r_cross_default = self.post(
            f"releases/{rel2.public_id}/tests/batch",
            {
                "photo": new_photo_1,
                "watch_os": "15.20",
                "result": "pass",
                "notes": "Reused photo",
                "tested_at": now().isoformat(),
                "devices": ["fenix7"],
            },
        )
        self.assertEqual(r_cross_default.status_code, 409)

        new_photo_3 = self.upload("photo", photo("white"))
        Asset.objects.filter(public_id=new_photo_3).update(
            created=revision.created + timedelta(seconds=6)
        )
        r_cross_override = self.post(
            f"releases/{rel2.public_id}/tests/batch",
            {
                "photo": new_photo_3,
                "watch_os": "15.20",
                "result": "pass",
                "notes": "Reused override photo",
                "tested_at": now().isoformat(),
                "devices": [
                    "fenix7",
                    {"device": "fr255", "photo": new_photo_2},
                ],
            },
        )
        self.assertEqual(r_cross_override.status_code, 409)

    def test_idempotent_write_once_replay_and_key_reuse_conflict(self):
        release = self.create_release("garmin", "1.0.0")
        photo_id = self.upload("photo")
        payload = {
            "photo": photo_id,
            "watch_os": "15.20",
            "result": "pass",
            "notes": "Batch replay check",
            "tested_at": now().isoformat(),
            "devices": ["fenix7", "fr255"],
        }
        key = "batch-idem-key-1"
        r1 = self.post(f"releases/{release.public_id}/tests/batch", payload, key=key)
        self.assertEqual(r1.status_code, 201, r1.content)

        # Exact replay returns identical batch rows and does not insert new rows
        r2 = self.post(f"releases/{release.public_id}/tests/batch", payload, key=key)
        self.assertEqual(r2.status_code, 201, r2.content)
        self.assertEqual(r2.json(), r1.json())
        self.assertEqual(DeviceTest.objects.filter(release=release).count(), 2)

        # Reusing same key with modified payload returns 409 Conflict
        r3 = self.post(
            f"releases/{release.public_id}/tests/batch",
            dict(payload, devices=["fenix7", "fr955"]),
            key=key,
        )
        self.assertEqual(r3.status_code, 409)
        self.assertEqual(DeviceTest.objects.filter(release=release).count(), 2)

    def test_evidence_changed_called_once_only_when_evidence_changes(self):
        variant = Variant.objects.create(project=self.project, platform="garmin", seq=1)
        revision = Revision.objects.create(
            variant=variant,
            seq=1,
            author=self.user,
            cff={"schemaVersion": 2, "target": "garmin-ciq", "layers": []},
            digest="b" * 64,
            note="v1",
            main=True,
        )
        Revision.objects.filter(pk=revision.pk).update(
            created=now() - timedelta(minutes=10)
        )
        revision.refresh_from_db()
        variant.head = revision
        variant.save(update_fields=["head"])

        release = self.create_release("garmin", "1.0.0", revision=revision)
        t_initial = now() - timedelta(minutes=2)
        p1 = self.upload("photo", photo("blue"))
        p2 = self.upload("photo", photo("green"))
        p3 = self.upload("photo", photo("yellow"))
        Asset.objects.filter(public_id__in=[p1, p2, p3]).update(
            created=revision.created + timedelta(seconds=1)
        )

        initial_test = DeviceTest.objects.create(
            release=release,
            author=self.user,
            photo=Asset.objects.get(public_id=p1),
            device="fenix7x",
            watch_os="15.20",
            phone_os="",
            result="pass",
            notes="Initial",
            tested_at=t_initial,
        )

        task = Task.objects.create(
            project=self.project,
            author=self.user,
            kind="check",
            state="done",
            payload={"price_minor": 0, "region": "GLOBAL", "publisher": "Coowatch"},
            result={"blocks": [], "warnings": []},
        )
        inspection = Inspection.objects.create(
            task=task, release=release, revision=revision
        )
        snap = Snapshot.objects.create(
            inspection=inspection,
            author=self.user,
            document=b"{}",
            digest="c" * 64,
            state="draft",
        )
        variant.current = snap
        variant.save(update_fields=["current"])

        # 1. Older tested_at does NOT change evidence -> snapshot stays valid, evidence_changed NOT called
        with patch(
            "apps.studio.signing.evidence_changed",
            wraps=__import__("apps.studio.signing", fromlist=["evidence_changed"]).evidence_changed,
        ) as spy:
            r_older = self.post(
                f"releases/{release.public_id}/tests/batch",
                {
                    "photo": p2,
                    "watch_os": "15.20",
                    "result": "pass",
                    "notes": "Backfilled earlier test",
                    "tested_at": (t_initial - timedelta(seconds=5)).isoformat(),
                    "devices": ["fr255", "fr955"],
                },
            )
            self.assertEqual(r_older.status_code, 201, r_older.content)
            self.assertEqual(spy.call_count, 0)

        variant.refresh_from_db()
        snap.refresh_from_db()
        self.assertEqual(variant.current_id, snap.pk)
        self.assertEqual(snap.state, "draft")

        # 2. Newer tested_at changes evidence -> evidence_changed called ONCE and snapshot superseded
        with patch(
            "apps.studio.signing.evidence_changed",
            wraps=__import__("apps.studio.signing", fromlist=["evidence_changed"]).evidence_changed,
        ) as spy:
            r_newer = self.post(
                f"releases/{release.public_id}/tests/batch",
                {
                    "photo": p3,
                    "watch_os": "15.21",
                    "result": "pass",
                    "notes": "Newer batch test",
                    "tested_at": (t_initial + timedelta(seconds=5)).isoformat(),
                    "devices": ["fenix7", "fr255", "fr955"],
                },
            )
            self.assertEqual(r_newer.status_code, 201, r_newer.content)
            self.assertEqual(spy.call_count, 1)
            spy.assert_called_once_with(release)

        variant.refresh_from_db()
        snap.refresh_from_db()
        self.assertIsNone(variant.current_id)
        self.assertEqual(snap.state, "superseded")
        self.assertNotEqual(initial_test.public_id, r_newer.json()["tests"][-1]["id"])

    def test_permissions_and_platform_pause(self):
        release = self.create_release("garmin", "1.0.0")
        photo_id = self.upload("photo")
        payload = {
            "photo": photo_id,
            "watch_os": "15.20",
            "result": "pass",
            "notes": "OK",
            "tested_at": now().isoformat(),
            "devices": ["fenix7"],
        }

        with override_settings(PILOT_ENABLED={"huawei", "apple"}):
            r_paused = self.post(f"releases/{release.public_id}/tests/batch", payload)
            self.assertEqual(r_paused.status_code, 403)

        Member.objects.filter(project=self.project, user=self.user).delete()
        r_removed = self.post(f"releases/{release.public_id}/tests/batch", payload)
        self.assertEqual(r_removed.status_code, 404)
