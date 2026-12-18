import base64
import hashlib
import io
import json
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest.mock import patch

from allauth.socialaccount.models import SocialAccount
from django.conf import settings
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from PIL import Image

from apps.accounts.models import Admission, User
from apps.assets.models import Asset
from apps.assets.services import process_one, verify
from apps.projects.models import Member, Project
from apps.releases.models import Release
from apps.studio import design, render
from apps.studio.models import Revision

from .models import Build
from .wearos import ANDROID_NS, WearOsWffEmitter


# ---------------------------------------------------------------------------
# Reusable Phase 5 Sample Fixtures (CFF v2 + CFF v1 + Phase 7+ rejections)
# ---------------------------------------------------------------------------


def make_wearos_digital_health_fixture(asset_id):
    """CFF v2 watch face exercising all 6 core layer types + AOD config."""
    return {
        "schemaVersion": 2,
        "profileVersion": 1,
        "target": "wearos-round-450",
        "theme": "tide",
        "aod": {
            "enabled": True,
            "maxOnPixelRatio": 0.12,
            "dimColor": "#7A8490",
            "pixelShift": True,
        },
        "layers": [
            {
                "id": "bg_photo",
                "type": "image",
                "anchor": [0.5, 0.5],
                "asset": str(asset_id),
                "fit": "contain",
                "crop": [0.0, 0.0, 1.0, 1.0],
                "size": 0.72,
                "aodVisible": False,
                "aodStyle": "hide",
            },
            {
                "id": "steps_ring",
                "type": "arc",
                "anchor": [0.5, 0.5],
                "binding": "steps",
                "radius": 0.43,
                "stroke": 0.025,
                "startAngle": -135,
                "sweepAngle": 270,
                "color": "#38BDF8",
                "trackColor": "#1E293B",
                "goal": 8000,
                "aodVisible": False,
            },
            {
                "id": "clock",
                "type": "time",
                "anchor": [0.5, 0.36],
                "format": "HH:mm:ss",
                "color": "#FFFFFF",
                "font": "round",
                "size": 0.15,
                "aodVisible": True,
                "aodStyle": "outline",
                "aodColor": "#94A3B8",
            },
            {
                "id": "day",
                "type": "date",
                "anchor": [0.5, 0.52],
                "format": "EEE dd",
                "color": "#E2E8F0",
                "font": "square",
                "size": 0.06,
                "aodVisible": True,
                "aodStyle": "dim",
            },
            {
                "id": "hr_metric",
                "type": "metric",
                "anchor": [0.34, 0.68],
                "binding": "heart_rate",
                "template": "{value} BPM",
                "size": 0.055,
                "color": "#F472B6",
                "font": "round",
                "aodVisible": False,
            },
            {
                "id": "cal_metric",
                "type": "metric",
                "anchor": [0.66, 0.68],
                "binding": "calories",
                "template": "{value} kcal",
                "size": 0.055,
                "color": "#FBBF24",
                "aodVisible": False,
            },
            {
                "id": "sec_hand",
                "type": "hand",
                "anchor": [0.5, 0.5],
                "unit": "second",
                "length": 0.36,
                "width": 0.01,
                "pivotRadius": 0.02,
                "color": "#EF4444",
                "aodVisible": True,
                "aodStyle": "keep",
            },
        ],
    }


def make_wearos_analog_fixture(asset_id):
    """CFF v2 analog-only watch face (no digital `time` layer) with metrics/arc."""
    return {
        "schemaVersion": 2,
        "profileVersion": 1,
        "target": "wearos-round-450",
        "theme": "dusk",
        "aod": {
            "enabled": True,
            "maxOnPixelRatio": 0.10,
            "dimColor": "#8A8A8A",
            "pixelShift": False,
        },
        "layers": [
            {
                "id": "dial_art",
                "type": "image",
                "anchor": [0.5, 0.5],
                "asset": str(asset_id),
                "fit": "cover",
                "crop": [0.1, 0.1, 0.8, 0.8],
                "size": 0.65,
                "aodVisible": False,
            },
            {
                "id": "battery_arc",
                "type": "arc",
                "anchor": [0.5, 0.5],
                "binding": "battery_pct",
                "radius": 0.44,
                "stroke": 0.02,
                "startAngle": 0,
                "sweepAngle": 360,
                "color": "#22C55E",
                "trackColor": "#14532D",
                "aodVisible": False,
            },
            {
                "id": "date_badge",
                "type": "date",
                "anchor": [0.5, 0.72],
                "format": "MM-dd",
                "color": "#FFFFFF",
                "size": 0.06,
                "aodVisible": True,
                "aodStyle": "dim",
            },
            {
                "id": "body_batt",
                "type": "metric",
                "anchor": [0.5, 0.28],
                "binding": "body_battery",
                "fallback": "battery_pct",
                "template": "{value}%",
                "size": 0.05,
                "color": "#A5B4FC",
                "aodVisible": False,
            },
            {
                "id": "hour_hand",
                "type": "hand",
                "anchor": [0.5, 0.5],
                "unit": "hour",
                "length": 0.24,
                "width": 0.025,
                "pivotRadius": 0.03,
                "color": "#FFFFFF",
                "aodVisible": True,
                "aodStyle": "keep",
            },
            {
                "id": "minute_hand",
                "type": "hand",
                "anchor": [0.5, 0.5],
                "unit": "minute",
                "length": 0.34,
                "width": 0.018,
                "pivotRadius": 0.025,
                "color": "#E2E8F0",
                "aodVisible": True,
                "aodStyle": "outline",
            },
        ],
    }


def make_cff_v1_huawei_fixture(asset_id):
    return {
        "schemaVersion": 1,
        "profileVersion": 1,
        "target": "huawei-round-pilot",
        "theme": "jade",
        "layers": [
            {
                "id": "bg",
                "type": "image",
                "anchor": [0.5, 0.5],
                "asset": str(asset_id),
                "fit": "cover",
                "crop": [0, 0, 1, 1],
                "size": 1,
            },
            {
                "id": "clock",
                "type": "time",
                "anchor": [0.5, 0.32],
                "format": "HH:mm",
                "color": "#FFFFFF",
                "font": "round",
                "size": 0.17,
            },
            {
                "id": "day",
                "type": "date",
                "anchor": [0.5, 0.68],
                "format": "dd",
                "color": "#FFFFFF",
                "font": "round",
                "size": 0.07,
            },
        ],
    }


def make_phase7_rejected_fixtures():
    base = {
        "schemaVersion": 2,
        "profileVersion": 1,
        "target": "wearos-round-450",
        "aod": {"enabled": True},
    }
    return [
        {
            **base,
            "layers": [
                {
                    "id": "slot1",
                    "type": "complication",
                    "anchor": [0.5, 0.5],
                }
            ],
        },
        {
            **base,
            "layers": [
                {
                    "id": "anim1",
                    "type": "animation",
                    "anchor": [0.5, 0.5],
                }
            ],
        },
        {
            **base,
            "layers": [
                {
                    "id": "expr1",
                    "type": "script",
                    "anchor": [0.5, 0.5],
                }
            ],
        },
        {
            **base,
            "layers": [
                {
                    "id": "ring_bad",
                    "type": "arc",
                    "anchor": [0.5, 0.5],
                    "binding": "battery_pct",
                    "radius": 0.4,
                    "stroke": 0.02,
                    "startAngle": 0,
                    "sweepAngle": 360,
                    "color": "#FFFFFF",
                    "size": 0.1,
                }
            ],
        },
    ]


# ---------------------------------------------------------------------------
# Helpers for fake CLI toolchain & test PNG/ZIP payloads
# ---------------------------------------------------------------------------


def _sample_png(color=(30, 144, 255, 255), size=(240, 240)):
    buf = io.BytesIO()
    Image.new("RGBA", size, color).save(buf, "PNG")
    return buf.getvalue()


def _sample_jpeg_photo():
    buf = io.BytesIO()
    Image.new("RGB", (120, 120), (15, 80, 160)).save(buf, "JPEG")
    return buf.getvalue()


def _sample_zip(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for k, v in entries.items():
            zf.writestr(k, v)
    return buf.getvalue()


class MockedAndroidToolchain:
    """Mocks keytool, aapt2, zipalign, apksigner, bundletool, jarsigner, validator-push-cli."""

    def __init__(self, *, validator_stdout='{"validationToken":"wff_tok_98765"}', validator_rc=0, validator_stderr=""):
        self.calls = []
        self.captured_watchface_xml = None
        self.captured_manifest_xml = None
        self.validator_stdout = validator_stdout
        self.validator_rc = validator_rc
        self.validator_stderr = validator_stderr

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), dict(kwargs)))
        exe = Path(argv[0]).name

        if exe == "keytool":
            ks = Path(argv[argv.index("-keystore") + 1])
            ks.write_bytes(b"EPHEMERAL_DEBUG_PKCS12")
            return subprocess.CompletedProcess(argv, 0, "", "")

        if exe == "aapt2":
            sub = argv[1]
            if sub == "compile":
                res_dir = Path(argv[argv.index("--dir") + 1])
                out = Path(argv[argv.index("-o") + 1])
                wf_xml = res_dir / "raw" / "watchface.xml"
                if wf_xml.exists():
                    self.captured_watchface_xml = wf_xml.read_text(encoding="utf-8")
                Path(out).write_bytes(
                    _sample_zip({"res_raw_watchface.xml.flat": wf_xml.read_bytes()})
                )
                return subprocess.CompletedProcess(argv, 0, "", "")
            if sub == "link":
                out = Path(argv[argv.index("-o") + 1])
                manifest = Path(argv[argv.index("--manifest") + 1])
                self.captured_manifest_xml = manifest.read_text(encoding="utf-8")
                entries = {
                    "AndroidManifest.xml": manifest.read_bytes(),
                    "res/raw/watchface.xml": (self.captured_watchface_xml or "<WatchFace/>").encode("utf-8"),
                }
                if "--proto-format" in argv:
                    entries["resources.pb"] = b"proto-table"
                Path(out).write_bytes(_sample_zip(entries))
                return subprocess.CompletedProcess(argv, 0, "", "")

        if exe == "zipalign":
            Path(argv[-1]).write_bytes(Path(argv[-2]).read_bytes())
            return subprocess.CompletedProcess(argv, 0, "", "")

        if exe == "apksigner":
            in_apk = Path(argv[-1])
            out_apk = Path(argv[argv.index("--out") + 1])
            with zipfile.ZipFile(in_apk, "r") as zin:
                entries = {n: zin.read(n) for n in zin.namelist()}
            entries["META-INF/CERT.RSA"] = b"APK_SIG"
            out_apk.write_bytes(_sample_zip(entries))
            return subprocess.CompletedProcess(argv, 0, "", "")

        if exe == "jarsigner":
            target_aab = Path(argv[-2])
            with zipfile.ZipFile(target_aab, "a") as zf:
                zf.writestr("META-INF/CERT.SF", b"AAB_SIG")
            return subprocess.CompletedProcess(argv, 0, "", "")

        if exe == "java":
            joined = " ".join(argv)
            if "bundletool" in joined:
                mod = next(a.split("=", 1)[1] for a in argv if a.startswith("--modules="))
                out = next(a.split("=", 1)[1] for a in argv if a.startswith("--output="))
                with zipfile.ZipFile(mod, "r") as zm:
                    entries = {f"base/{n}": zm.read(n) for n in zm.namelist()}
                Path(out).write_bytes(_sample_zip(entries))
                return subprocess.CompletedProcess(argv, 0, "", "")
            if "validator-push-cli" in joined:
                return subprocess.CompletedProcess(
                    argv, self.validator_rc, self.validator_stdout, self.validator_stderr
                )

        raise AssertionError(f"Unexpected subprocess command: {argv}")


# ---------------------------------------------------------------------------
# Phase 5 Black-Box Acceptance Suite
# ---------------------------------------------------------------------------


@override_settings(
    S3_BUCKET="",
    SECURE_SSL_REDIRECT=False,
    IMAGE_GATEWAY="",
    COMPILER_ENABLED=False,
)
class Phase5AcceptanceTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(override_settings(PRIVATE_ROOT=Path(tmp.name)))

        self.owner = User.objects.create_user(username="owner_acc", first_name="Owner")
        self.collab = User.objects.create_user(username="collab_acc", first_name="Collab")
        self.clients = {}
        for u in (self.owner, self.collab):
            ident = SocialAccount.objects.create(user=u, provider="github", uid=str(u.pk))
            Admission.objects.create(
                provider="github", uid=str(u.pk), bound_user=u, display_name=u.first_name
            )
            c = Client()
            c.force_login(u)
            s = c.session
            s["identity"] = ident.pk
            s.save()
            self.clients[u] = c

        resp = self._post(self.owner, "projects", {"name": "ChronoPulse"}, expected=201)
        self.project_id = resp["id"]
        self.project = Project.objects.get(public_id=self.project_id)
        Member.objects.create(project=self.project, user=self.collab, role="creator")

    def _get(self, user, path, expected=200):
        r = self.clients[user].get("/api/v1/" + path)
        self.assertEqual(r.status_code, expected, r.content)
        return r.json() if r.get("Content-Type", "").startswith("application/json") else r

    def _post(self, user, path, data=None, expected=200, etag=None):
        headers = {"HTTP_IDEMPOTENCY_KEY": str(uuid.uuid4())}
        if etag is not None:
            headers["HTTP_IF_MATCH"] = f'"{etag}"'
        r = self.clients[user].post(
            "/api/v1/" + path,
            data or {},
            content_type="application/json",
            **headers,
        )
        self.assertEqual(r.status_code, expected, r.content)
        return r.json()

    def _put_draft(self, user, draft_id, cff, etag, base=None, expected=200):
        r = self.clients[user].put(
            f"/api/v1/drafts/{draft_id}",
            {"cff": cff, "base": base},
            content_type="application/json",
            HTTP_IF_MATCH=f'"{etag}"',
        )
        self.assertEqual(r.status_code, expected, r.content)
        return r.json()

    def _upload_asset(self, user, kind, raw, *, license_commercial=True):
        init = self._post(
            user,
            "assets/uploads",
            {"project": self.project_id, "kind": kind, "size": len(raw)},
            expected=201,
        )
        put_res = self.clients[user].put(
            init["url"], raw, content_type="application/octet-stream"
        )
        self.assertEqual(put_res.status_code, 204)
        self._post(user, f"assets/{init['id']}/complete", expected=202)
        self.assertTrue(process_one())
        asset = Asset.objects.get(public_id=init["id"])
        self.assertEqual(asset.state, "ready")
        if kind == "artwork":
            self._post(
                user,
                f"projects/{self.project_id}/assets/{init['id']}/license",
                {
                    "source": "owner_original",
                    "commercial": license_commercial,
                    "remix": True,
                    "region": "GLOBAL",
                    "proof": "ACC-LIC-001",
                },
                expected=201,
            )
        return init["id"]

    # 1. R1 + R2: Platform config, geometry, and CFF v1/v2 schema lock
    def test_platform_geometry_and_schema_contracts(self):
        self.assertIn("wearos", settings.PILOT_ENABLED)
        self.assertNotIn("garmin", settings.PILOT_ENABLED)
        self.assertIn("wearos", design.GEOMETRY)
        self.assertEqual(design.GEOMETRY["wearos"]["target"], "wearos-round-450")
        self.assertEqual(design.GEOMETRY["wearos"]["width"], 450)
        self.assertEqual(design.GEOMETRY["wearos"]["height"], 450)

        sample_uuid = str(uuid.uuid4())
        self.assertTrue(design.SCHEMA.is_valid(make_wearos_digital_health_fixture(sample_uuid)))
        self.assertTrue(design.SCHEMA.is_valid(make_wearos_analog_fixture(sample_uuid)))
        self.assertTrue(design.SCHEMA.is_valid(make_cff_v1_huawei_fixture(sample_uuid)))
        for bad in make_phase7_rejected_fixtures():
            self.assertFalse(design.SCHEMA.is_valid(bad), f"Expected rejection for {bad}")

    # 2. R2: Studio API save/commit + active vs AOD rendering + analog preflight
    def test_studio_v2_active_and_aod_rendering_plus_analog_preflight(self):
        art_id = self._upload_asset(self.owner, "artwork", _sample_png())
        studio = self._post(self.owner, f"projects/{self.project_id}/studio/wearos", expected=200)
        self.assertEqual(studio["draft"]["cff"]["schemaVersion"], 2)
        self.assertEqual(studio["draft"]["cff"]["target"], "wearos-round-450")

        cff = make_wearos_digital_health_fixture(art_id)
        saved = self._put_draft(
            self.owner,
            studio["draft"]["id"],
            cff,
            studio["draft"]["etag"],
            base=studio["draft"]["base"],
        )
        committed = self._post(
            self.owner,
            f"drafts/{studio['draft']['id']}/revisions",
            {"note": "Digital + Health + Arc v2"},
            expected=201,
            etag=saved["etag"],
        )
        rev = Revision.objects.get(public_id=committed["id"])

        active_img, active_errors, _ = render.render(rev, clock="08:08", date="28", inspect=True, aod=False)
        aod_img, _, _ = render.render(rev, clock="08:08", date="28", inspect=False, aod=True)
        self.assertEqual(active_img.size, (450, 450))
        self.assertEqual(aod_img.size, (450, 450))
        self.assertEqual(active_errors, [])
        # Active has tide backdrop; AOD is pure black background with dimmed/outlined layers only
        self.assertNotEqual(active_img.tobytes(), aod_img.tobytes())
        self.assertEqual(aod_img.getpixel((225, 40))[:3], (0, 0, 0))
        ratio = render.aod_on_pixel_ratio(aod_img, 450, 450)
        self.assertGreater(ratio, 0.0)
        self.assertLess(ratio, 0.15)

        # Analog-only CFF v2 (hand layers, no digital time) passes inspect and preflight
        analog_cff = make_wearos_analog_fixture(art_id)
        saved_analog = self._put_draft(
            self.owner,
            studio["draft"]["id"],
            analog_cff,
            committed["draft"]["etag"],
            base=committed["draft"]["base"],
        )
        committed_analog = self._post(
            self.owner,
            f"drafts/{studio['draft']['id']}/revisions",
            {"note": "Analog-only v2"},
            expected=201,
            etag=saved_analog["etag"],
        )
        analog_rev = Revision.objects.get(public_id=committed_analog["id"])
        _, analog_errors, _ = render.render(analog_rev, clock="11:11", date="31", inspect=True)
        self.assertEqual(analog_errors, [])

        apk_id = self._upload_asset(
            self.owner,
            "wearos",
            _sample_zip(
                {
                    "AndroidManifest.xml": "<manifest/>",
                    "res/raw/watchface.xml": "<WatchFace/>",
                }
            ),
        )
        rel = self._post(
            self.owner,
            "releases",
            {
                "project": self.project_id,
                "revision": committed_analog["id"],
                "artifact": apk_id,
                "platform": "wearos",
                "name": "ChronoPulse Analog",
                "version": "1.0.2",
            },
            expected=201,
        )
        photo_id = self._upload_asset(self.owner, "photo", _sample_jpeg_photo())
        from django.utils.timezone import now

        self._post(
            self.owner,
            f"releases/{rel['id']}/tests",
            {
                "photo": photo_id,
                "device": "Pixel Watch 2",
                "watch_os": "Wear OS 5",
                "result": "pass",
                "notes": "Verified active and AOD",
                "tested_at": now().isoformat(),
            },
            expected=201,
        )
        pre = self._post(
            self.owner,
            f"releases/{rel['id']}/preflight",
            {
                "revision": committed_analog["id"],
                "price_minor": 299,
                "currency": "USD",
                "region": "GLOBAL",
                "publisher": "Coowatch",
            },
            expected=202,
        )
        call_command("worker", "--once", "--queue=checks")
        job_state = self._get(self.owner, f"jobs/{pre['id']}")
        self.assertEqual(job_state["state"], "done")
        self.assertEqual(job_state["result"]["blocks"], [])

    # 3. R3 + R4: Debug APK, Platform Store AAB, Platform Push APK, Release auto-registration & worker isolation
    def test_wearos_wff_closed_loop_apk_aab_push_and_worker_isolation(self):
        art_id = self._upload_asset(self.owner, "artwork", _sample_png(), license_commercial=True)
        studio = self._post(self.owner, f"projects/{self.project_id}/studio/wearos", expected=200)
        cff = make_wearos_digital_health_fixture(art_id)
        saved = self._put_draft(
            self.owner,
            studio["draft"]["id"],
            cff,
            studio["draft"]["etag"],
            base=studio["draft"]["base"],
        )
        committed = self._post(
            self.owner,
            f"drafts/{studio['draft']['id']}/revisions",
            {"note": "Release Candidate"},
            expected=201,
            etag=saved["etag"],
        )
        rev_id = committed["id"]

        # A) Debug APK build + non-compile queues leave compile build queued
        dbg = self._post(
            self.owner,
            f"projects/{self.project_id}/builds",
            {
                "revision": rev_id,
                "target_format": "wearos_wff_apk",
                "signing_mode": "debug",
                "version_name": "1.0.0",
                "version_code": 1,
            },
            expected=202,
        )
        self.assertEqual(dbg["state"], "queued")
        call_command("worker", "--once", "--queue=generation")
        call_command("worker", "--once", "--queue=checks")
        self.assertEqual(self._get(self.owner, f"builds/{dbg['id']}")["state"], "queued")

        fake = MockedAndroidToolchain(validator_stdout='{"validationToken":"tok_dbg_001"}')
        with (
            override_settings(WEAROS_DEBUG_KEYSTORE_B64=""),
            patch("apps.compiler.services.subprocess.run", side_effect=fake),
        ):
            call_command("worker", "--once", "--queue=compile")

        dbg_detail = self._get(self.owner, f"builds/{dbg['id']}")
        self.assertEqual(dbg_detail["state"], "done")
        self.assertEqual(dbg_detail["validation_token"], "tok_dbg_001")
        self.assertIsNotNone(dbg_detail["artifact"])
        self.assertIsNone(dbg_detail["release"])
        self.assertIn("aod_on_pixel_ratio", dbg_detail["diagnostics"])
        self.assertTrue(
            any("calories" in w for w in dbg_detail["diagnostics"].get("warnings", []))
        )

        # Verify generated WFF XML + Manifest contents from emitter
        wf_root = ET.fromstring(fake.captured_watchface_xml)
        self.assertEqual(wf_root.tag, "WatchFace")
        self.assertEqual(wf_root.attrib["width"], "450")
        self.assertEqual(wf_root.attrib["height"], "450")
        self.assertEqual(wf_root.attrib["clipShape"], "CIRCLE")
        self.assertIn("<PartImage", fake.captured_watchface_xml)
        self.assertIn("<DigitalClock", fake.captured_watchface_xml)
        self.assertIn("<AnalogClock", fake.captured_watchface_xml)
        self.assertIn("<PartText", fake.captured_watchface_xml)
        self.assertIn("<PartDraw", fake.captured_watchface_xml)
        self.assertIn('mode="AMBIENT"', fake.captured_watchface_xml)
        manifest_root = ET.fromstring(fake.captured_manifest_xml)
        app_el = manifest_root.find("application")
        self.assertEqual(app_el.attrib[f"{{{ANDROID_NS}}}hasCode"], "false")

        # Collaborator can download debug APK
        dl_dbg = self._get(self.collab, f"builds/{dbg['id']}/download", expected=200)
        self.assertEqual(dl_dbg["Content-Type"], "application/vnd.android.package-archive")
        self.assertTrue(dl_dbg.content.startswith(b"PK\x03\x04"))

        # B) Platform Store AAB build -> auto-registers Release + owner-only download + no secret leaks
        store_ks_secret = base64.b64encode(b"SECRET_STORE_KEYSTORE_BYTES").decode()
        store_build = self._post(
            self.owner,
            f"projects/{self.project_id}/builds",
            {
                "revision": rev_id,
                "target_format": "wearos_wff_aab",
                "signing_mode": "platform_store",
                "version_name": "2.0.0",
                "version_code": 200,
            },
            expected=202,
        )
        fake_aab = MockedAndroidToolchain(validator_stdout="validationToken: tok_aab_200\n")
        with (
            override_settings(
                WEAROS_STORE_KEYSTORE_B64=store_ks_secret,
                WEAROS_STORE_KEYSTORE_PASS="s3cr3t-ks-pass",
                WEAROS_STORE_KEY_ALIAS="store-alias",
                WEAROS_STORE_KEY_PASS="s3cr3t-key-pass",
            ),
            patch("apps.compiler.services.subprocess.run", side_effect=fake_aab),
        ):
            call_command("worker", "--once", "--queue=compile")

        aab_detail = self._get(self.owner, f"builds/{store_build['id']}")
        self.assertEqual(aab_detail["state"], "done")
        self.assertEqual(aab_detail["validation_token"], "tok_aab_200")
        self.assertIsNotNone(aab_detail["release"])
        rel = Release.objects.get(public_id=aab_detail["release"])
        self.assertEqual(rel.platform, "wearos")
        self.assertEqual(rel.version, "2.0.0")
        self.assertEqual(rel.publisher, "Coowatch")
        self.assertEqual(rel.region, "GLOBAL")
        self.assertNotIn("s3cr3t", json.dumps(aab_detail))

        # Owner downloads .aab; collaborator is forbidden (403)
        dl_aab = self._get(self.owner, f"builds/{store_build['id']}/download", expected=200)
        self.assertEqual(dl_aab["Content-Type"], "application/octet-stream")
        self.assertIn(".aab", dl_aab["Content-Disposition"])
        self._get(self.collab, f"builds/{store_build['id']}/download", expected=403)

        # C) Platform Push APK build -> minSdkVersion=36 & auto-registered Release
        push_ks_secret = base64.b64encode(b"SECRET_PUSH_KEYSTORE").decode()
        push_build = self._post(
            self.owner,
            f"projects/{self.project_id}/builds",
            {
                "revision": rev_id,
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
                "version_name": "2.1.0",
                "version_code": 210,
            },
            expected=202,
        )
        fake_push = MockedAndroidToolchain(validator_stdout='{"validationToken":"tok_push_210"}')
        with (
            override_settings(
                WEAROS_PUSH_WF_KEYSTORE_B64=push_ks_secret,
                WEAROS_PUSH_WF_KEYSTORE_PASS="push-ks-pass",
                WEAROS_PUSH_WF_KEY_ALIAS="push-alias",
                WEAROS_PUSH_WF_KEY_PASS="push-key-pass",
            ),
            patch("apps.compiler.services.subprocess.run", side_effect=fake_push),
        ):
            call_command("worker", "--once", "--queue=compile")

        push_detail = self._get(self.owner, f"builds/{push_build['id']}")
        self.assertEqual(push_detail["state"], "done")
        self.assertEqual(push_detail["validation_token"], "tok_push_210")
        self.assertIsNotNone(push_detail["release"])
        push_manifest = ET.fromstring(fake_push.captured_manifest_xml)
        uses_sdk = push_manifest.find("uses-sdk")
        self.assertEqual(uses_sdk.attrib[f"{{{ANDROID_NS}}}minSdkVersion"], "36")
        self.assertEqual(uses_sdk.attrib[f"{{{ANDROID_NS}}}targetSdkVersion"], "36")

    # 4. Validator failure diagnostics & never entering "review"
    def test_validator_failure_records_diagnostics_and_fails_cleanly(self):
        art_id = self._upload_asset(self.owner, "artwork", _sample_png())
        studio = self._post(self.owner, f"projects/{self.project_id}/studio/wearos", expected=200)
        cff = make_wearos_analog_fixture(art_id)
        saved = self._put_draft(
            self.owner,
            studio["draft"]["id"],
            cff,
            studio["draft"]["etag"],
            base=studio["draft"]["base"],
        )
        committed = self._post(
            self.owner,
            f"drafts/{studio['draft']['id']}/revisions",
            {"note": "Validator Failure Case"},
            expected=201,
            etag=saved["etag"],
        )
        b = self._post(
            self.owner,
            f"projects/{self.project_id}/builds",
            {
                "revision": committed["id"],
                "target_format": "wearos_wff_apk",
                "signing_mode": "debug",
            },
            expected=202,
        )
        failing = MockedAndroidToolchain(
            validator_stdout="",
            validator_rc=2,
            validator_stderr="WFF Error: Invalid ambient pixel budget",
        )
        with (
            override_settings(WEAROS_DEBUG_KEYSTORE_B64=""),
            patch("apps.compiler.services.subprocess.run", side_effect=failing),
        ):
            call_command("worker", "--once", "--queue=compile")

        detail = self._get(self.owner, f"builds/{b['id']}")
        self.assertEqual(detail["state"], "failed")
        self.assertEqual(detail["validation_token"], "")
        self.assertIsNone(detail["artifact"])
        self.assertIsNone(detail["release"])
        self.assertIn("validator_errors", detail["diagnostics"])
        self.assertIn("Invalid ambient pixel budget", " ".join(detail["diagnostics"]["validator_errors"]))

    # 5. Assets wearos verification/download & Releases upload/validation
    def test_assets_wearos_verification_and_releases_registration(self):
        apk_bytes = _sample_zip(
            {
                "AndroidManifest.xml": "<manifest/>",
                "res/raw/watchface.xml": "<WatchFace/>",
            }
        )
        aab_bytes = _sample_zip(
            {
                "base/manifest/AndroidManifest.xml": "<manifest/>",
                "base/res/raw/watchface.xml": "<WatchFace/>",
            }
        )
        bad_zip = _sample_zip({"readme.txt": "missing manifest and watchface"})

        self.assertEqual(verify("wearos", apk_bytes), apk_bytes)
        self.assertEqual(verify("wearos", aab_bytes), aab_bytes)
        with self.assertRaises(ValueError):
            verify("wearos", bad_zip)

        apk_asset_id = self._upload_asset(self.owner, "wearos", apk_bytes)
        aab_asset_id = self._upload_asset(self.owner, "wearos", aab_bytes)

        dl_apk = self._get(self.owner, f"assets/{apk_asset_id}/file", expected=200)
        self.assertEqual(dl_apk["Content-Type"], "application/vnd.android.package-archive")
        self.assertIn(".apk", dl_apk["Content-Disposition"])

        dl_aab = self._get(self.owner, f"assets/{aab_asset_id}/file", expected=200)
        self.assertEqual(dl_aab["Content-Type"], "application/octet-stream")
        self.assertIn(".aab", dl_aab["Content-Disposition"])

        # Register manual Wear OS release via /api/v1/releases without base/dependencies
        rel = self._post(
            self.owner,
            "releases",
            {
                "project": self.project_id,
                "artifact": apk_asset_id,
                "platform": "wearos",
                "name": "ChronoPulse",
                "version": "1.2.0",
            },
            expected=201,
        )
        rel_obj = Release.objects.get(public_id=rel["id"])
        self.assertEqual(rel_obj.platform, "wearos")
        self.assertEqual(rel_obj.publisher, "Coowatch")
        self.assertEqual(rel_obj.region, "GLOBAL")

        # Invalid wearos zip upload becomes rejected and cannot be registered
        bad_init = self._post(
            self.owner,
            "assets/uploads",
            {"project": self.project_id, "kind": "wearos", "size": len(bad_zip)},
            expected=201,
        )
        self.clients[self.owner].put(bad_init["url"], bad_zip, content_type="application/octet-stream")
        self._post(self.owner, f"assets/{bad_init['id']}/complete", expected=202)
        self.assertTrue(process_one())
        self.assertEqual(Asset.objects.get(public_id=bad_init["id"]).state, "failed")
        self._post(
            self.owner,
            "releases",
            {
                "project": self.project_id,
                "artifact": bad_init["id"],
                "platform": "wearos",
                "name": "ChronoPulse",
                "version": "1.2.1",
            },
            expected=409,
        )

    # 6. Backward compatibility: CFF v1 + Huawei & Apple releases
    def test_cff_v1_and_huawei_apple_backward_compatibility(self):
        art_id = self._upload_asset(self.owner, "artwork", _sample_png())
        hw_studio = self._post(self.owner, f"projects/{self.project_id}/studio/huawei", expected=200)
        self.assertEqual(hw_studio["draft"]["cff"]["schemaVersion"], 1)
        hw_cff = make_cff_v1_huawei_fixture(art_id)
        hw_saved = self._put_draft(
            self.owner,
            hw_studio["draft"]["id"],
            hw_cff,
            hw_studio["draft"]["etag"],
            base=hw_studio["draft"]["base"],
        )
        hw_rev = self._post(
            self.owner,
            f"drafts/{hw_studio['draft']['id']}/revisions",
            {"note": "Huawei v1 still works"},
            expected=201,
            etag=hw_saved["etag"],
        )

        hw_pkg_id = self._upload_asset(
            self.owner, "huawei", _sample_zip({"description.xml": "<theme/>"})
        )
        hw_rel = self._post(
            self.owner,
            "releases",
            {
                "project": self.project_id,
                "revision": hw_rev["id"],
                "artifact": hw_pkg_id,
                "platform": "huawei",
                "name": "ChronoPulse HW",
                "version": "1.0.0",
                "publisher": "Owner Studio",
                "region": "CN",
            },
            expected=201,
        )
        self.assertEqual(Release.objects.get(public_id=hw_rel["id"]).platform, "huawei")

        ap_pkg_id = self._upload_asset(
            self.owner, "apple", _sample_zip({"face.json": "{}"})
        )
        ap_rel = self._post(
            self.owner,
            "releases",
            {
                "project": self.project_id,
                "artifact": ap_pkg_id,
                "platform": "apple",
                "name": "ChronoPulse AP",
                "version": "1.0.0",
                "base": "Photos",
                "dependencies": "None",
            },
            expected=201,
        )
        self.assertEqual(Release.objects.get(public_id=ap_rel["id"]).platform, "apple")
