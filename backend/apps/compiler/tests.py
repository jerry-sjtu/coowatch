import base64
import hashlib
import io
import json
import os
import stat
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from allauth.socialaccount.models import SocialAccount
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils.timezone import now
from PIL import Image

from apps.accounts.models import Admission, User
from apps.assets.models import Asset
from apps.assets.services import process_one
from apps.finance.models import Dispute
from apps.projects.models import Member, Project
from apps.releases.models import Release
from apps.studio import jobs
from apps.studio.models import License, Revision, Task

from .models import Build
from .wearos import ANDROID_NS, BuildError, WearOsWffEmitter


def make_artwork_png(color=(40, 120, 220, 255), size=(256, 256), with_exif=True):
    img = Image.new("RGBA", size, color)
    buf = io.BytesIO()
    if with_exif:
        exif = Image.Exif()
        exif[0x010F] = "SecretCamera"
        img.convert("RGB").save(buf, "PNG", pnginfo=None)
    else:
        img.save(buf, "PNG")
    return buf.getvalue()


def make_artwork_jpeg_with_exif():
    img = Image.new("RGB", (200, 100), (20, 180, 140))
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=b"Exif\x00\x00secret-exif-payload")
    return buf.getvalue()


class FakeToolchain:
    def __init__(
        self,
        *,
        validator_stdout='{"validationToken":"tok_valid_123"}',
        validator_returncode=0,
        validator_stderr="",
        fail_tool=None,
    ):
        self.calls = []
        self.seen_keystore_modes = []
        self.seen_sandboxes = []
        self.validator_stdout = validator_stdout
        self.validator_returncode = validator_returncode
        self.validator_stderr = validator_stderr
        self.fail_tool = fail_tool

    def _write_zip(self, path, entries):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for k, v in entries.items():
                zf.writestr(k, v)
        Path(path).write_bytes(buf.getvalue())

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), dict(kwargs)))
        cwd = Path(kwargs["cwd"])
        exe = Path(argv[0]).name
        self.seen_sandboxes.append(cwd if exe == "keytool" else cwd.parent)

        if exe == "keytool":
            ks = Path(argv[argv.index("-keystore") + 1])
            ks.write_bytes(b"EPHEMERAL_PKCS12_KEYSTORE")
            return subprocess.CompletedProcess(argv, 0, "", "")

        if exe == "aapt2":
            sub = argv[1]
            if sub == "compile":
                out = Path(argv[argv.index("-o") + 1])
                res_dir = Path(argv[argv.index("--dir") + 1])
                assert (res_dir / "raw" / "watchface.xml").exists()
                assert (res_dir / "drawable-nodpi" / "theme_backdrop.png").exists()
                self._write_zip(
                    out,
                    {
                        "raw_watchface.xml.flat": (res_dir / "raw" / "watchface.xml").read_bytes(),
                    },
                )
                return subprocess.CompletedProcess(argv, 0, "", "")
            if sub == "link":
                out = Path(argv[argv.index("-o") + 1])
                manifest = Path(argv[argv.index("--manifest") + 1])
                if "--proto-format" in argv:
                    self._write_zip(
                        out,
                        {
                            "AndroidManifest.xml": manifest.read_bytes(),
                            "resources.pb": b"proto-resources",
                            "res/raw/watchface.xml": b"<WatchFace/>",
                        },
                    )
                else:
                    self._write_zip(
                        out,
                        {
                            "AndroidManifest.xml": manifest.read_bytes(),
                            "res/raw/watchface.xml": b"<WatchFace/>",
                        },
                    )
                return subprocess.CompletedProcess(argv, 0, "", "")

        if exe == "zipalign":
            src = Path(argv[-2])
            dst = Path(argv[-1])
            dst.write_bytes(src.read_bytes())
            return subprocess.CompletedProcess(argv, 0, "", "")

        if exe == "apksigner":
            ks = Path(argv[argv.index("--ks") + 1])
            self.seen_keystore_modes.append(stat.S_IMODE(ks.stat().st_mode))
            out = Path(argv[argv.index("--out") + 1])
            src = Path(argv[-1])
            out.write_bytes(src.read_bytes())
            return subprocess.CompletedProcess(argv, 0, "", "")

        if exe == "jarsigner":
            ks = Path(argv[argv.index("-keystore") + 1])
            self.seen_keystore_modes.append(stat.S_IMODE(ks.stat().st_mode))
            return subprocess.CompletedProcess(argv, 0, "jar signed.", "")

        if exe == "java":
            jar = argv[argv.index("-jar") + 1]
            if "bundletool" in jar:
                mod = next(a.split("=", 1)[1] for a in argv if a.startswith("--modules="))
                out = next(a.split("=", 1)[1] for a in argv if a.startswith("--output="))
                with zipfile.ZipFile(mod, "r") as zf:
                    names = set(zf.namelist())
                    assert "manifest/AndroidManifest.xml" in names
                    assert "resources.pb" in names
                self._write_zip(
                    out,
                    {
                        "base/manifest/AndroidManifest.xml": b"<manifest/>",
                        "base/res/raw/watchface.xml": b"<WatchFace/>",
                    },
                )
                return subprocess.CompletedProcess(argv, 0, "", "")
            if "validator-push-cli" in jar:
                if self.fail_tool == "validator":
                    return subprocess.CompletedProcess(
                        argv, 1, self.validator_stdout, self.validator_stderr
                    )
                return subprocess.CompletedProcess(
                    argv,
                    self.validator_returncode,
                    self.validator_stdout,
                    self.validator_stderr,
                )
        raise AssertionError(f"Unexpected subprocess call: {argv}")


@override_settings(
    S3_BUCKET="",
    SECURE_SSL_REDIRECT=False,
    PILOT_ENABLED={"huawei", "apple", "wearos"},
    COMPILER_ENABLED=True,
    COMPILER_VERSION="wff-phase5-v1",
)
class CompilerTestBase(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(override_settings(PRIVATE_ROOT=Path(folder.name)))
        self.owner, self.collab, self.outsider = [
            User.objects.create_user(username=name, first_name=name)
            for name in ("Owner", "Collab", "Outsider")
        ]
        self.clients = {}
        for u in (self.owner, self.collab, self.outsider):
            identity = SocialAccount.objects.create(
                user=u, provider="github", uid=f"gh-{u.pk}"
            )
            Admission.objects.create(
                provider="github",
                uid=f"gh-{u.pk}",
                bound_user=u,
                display_name=u.first_name,
            )
            client = Client()
            client.force_login(u)
            session = client.session
            session["identity"] = identity.pk
            session.save()
            self.clients[u] = client

        resp = self.post(self.owner, "projects", {"name": "Wear Studio"})
        self.project = Project.objects.get(public_id=resp["id"])
        Member.objects.create(project=self.project, user=self.collab, role="creator")
        self.base = f"projects/{self.project.public_id}"

    def post(self, user, path, data=None, *, expected=None, key=None, put=False, etag=None):
        headers = {"HTTP_IDEMPOTENCY_KEY": key or str(uuid.uuid4())}
        if etag is not None:
            headers["HTTP_IF_MATCH"] = f'"{etag}"'
        client = self.clients[user]
        fn = client.put if put else client.post
        r = fn("/api/v1/" + path, data or {}, content_type="application/json", **headers)
        if expected is not None:
            self.assertEqual(r.status_code, expected, r.content)
        else:
            self.assertTrue(200 <= r.status_code < 300, r.content)
        return r.json()

    def upload_artwork(self, user=None, raw=None, *, licensed=True, commercial=True, remix=True, expires=None):
        user = user or self.owner
        raw = raw or make_artwork_jpeg_with_exif()
        entry = self.post(
            user,
            "assets/uploads",
            {"project": str(self.project.public_id), "kind": "artwork", "size": len(raw)},
        )
        self.assertEqual(
            self.clients[user].put(entry["url"], raw, content_type="application/octet-stream").status_code,
            204,
        )
        self.post(user, f"assets/{entry['id']}/complete", {}, expected=202)
        self.assertTrue(process_one())
        if licensed:
            self.post(
                user,
                f"{self.base}/assets/{entry['id']}/license",
                {
                    "commercial": commercial,
                    "remix": remix,
                    "proof": "Original artwork",
                    "region": "*",
                    "expires": expires.isoformat() if expires else None,
                },
            )
        return entry["id"]

    def create_wearos_revision(self, cff=None, *, main=True):
        studio = self.post(self.owner, f"{self.base}/studio/wearos")
        draft = studio["draft"]
        if cff is not None:
            draft = self.post(
                self.owner,
                f"drafts/{draft['id']}",
                {"cff": cff, "base": draft["base"], "source": draft["source"]},
                put=True,
                etag=draft["etag"],
            )
        endpoint = f"drafts/{draft['id']}/revisions" if main else f"drafts/{draft['id']}/proposals"
        if not main:
            # Make collaborator commit proposal if main already exists
            col_studio = self.post(self.collab, f"{self.base}/studio/wearos")
            col_draft = self.post(
                self.collab,
                f"drafts/{col_studio['draft']['id']}",
                {"cff": cff or col_studio["draft"]["cff"], "base": col_studio["draft"]["base"], "source": None},
                put=True,
                etag=col_studio["draft"]["etag"],
            )
            res = self.post(
                self.collab,
                f"drafts/{col_draft['id']}/proposals",
                {"note": "proposal"},
                expected=201,
            )
            rev = Revision.objects.get(proposal__public_id=res["id"])
            return rev
        res = self.post(
            self.owner, endpoint, {"note": "v1"}, expected=201, etag=draft["etag"]
        )
        return Revision.objects.get(public_id=res["id"])


class WearOsEmitterTests(CompilerTestBase):
    def test_emitter_generates_all_six_layers_manifest_and_warnings(self):
        art_cover = self.upload_artwork()
        art_contain = self.upload_artwork(raw=make_artwork_png((200, 50, 50, 255)))
        cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "wearos-round-450",
            "theme": "dusk",
            "aod": {
                "enabled": True,
                "maxOnPixelRatio": 0.10,
                "dimColor": "#8A8A8A",
                "pixelShift": True,
            },
            "layers": [
                {
                    "id": "bg_cover",
                    "type": "image",
                    "asset": art_cover,
                    "anchor": [0.5, 0.5],
                    "fit": "cover",
                    "crop": [0.1, 0.1, 0.8, 0.8],
                    "size": 0.4,
                    "aodVisible": False,
                },
                {
                    "id": "badge_contain",
                    "type": "image",
                    "asset": art_contain,
                    "anchor": [0.25, 0.5],
                    "fit": "contain",
                    "crop": [0, 0, 1, 1],
                    "size": 0.2,
                    "aodVisible": True,
                    "aodStyle": "dim",
                },
                {
                    "id": "clock_12",
                    "type": "time",
                    "anchor": [0.5, 0.25],
                    "format": "hh:mm",
                    "size": 0.10,
                    "color": "#FFFFFF",
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
                {
                    "id": "clock_sec",
                    "type": "time",
                    "anchor": [0.5, 0.42],
                    "format": "HH:mm:ss",
                    "size": 0.08,
                    "color": "#FFFFFF",
                    "aodVisible": True,
                    "aodStyle": "keep",
                },
                {
                    "id": "date_fmt",
                    "type": "date",
                    "anchor": [0.5, 0.58],
                    "format": "EEE dd",
                    "size": 0.05,
                    "color": "#FFFFFF",
                    "aodVisible": False,
                    "aodStyle": "hide",
                },
                {
                    "id": "hr_hand",
                    "type": "hand",
                    "unit": "hour",
                    "anchor": [0.5, 0.5],
                    "length": 0.22,
                    "width": 0.02,
                    "color": "#FFFFFF",
                    "pivotRadius": 0.02,
                    "aodVisible": True,
                    "aodStyle": "keep",
                },
                {
                    "id": "sec_hand",
                    "type": "hand",
                    "unit": "second",
                    "anchor": [0.5, 0.5],
                    "length": 0.35,
                    "width": 0.008,
                    "color": "#FF5555",
                    "aodVisible": True,
                },
                {
                    "id": "kcal_metric",
                    "type": "metric",
                    "anchor": [0.3, 0.75],
                    "binding": "calories",
                    "size": 0.05,
                    "color": "#FFD166",
                    "template": "{value} kcal",
                    "aodVisible": False,
                },
                {
                    "id": "bb_metric",
                    "type": "metric",
                    "anchor": [0.7, 0.75],
                    "binding": "body_battery",
                    "fallback": "heart_rate",
                    "size": 0.05,
                    "color": "#6EE7B7",
                    "aodVisible": False,
                },
                {
                    "id": "steps_arc",
                    "type": "arc",
                    "anchor": [0.5, 0.5],
                    "binding": "steps",
                    "radius": 0.44,
                    "stroke": 0.02,
                    "startAngle": -135,
                    "sweepAngle": 270,
                    "color": "#38BDF8",
                    "trackColor": "#1E293B",
                    "aodVisible": False,
                },
            ],
        }
        rev = self.create_wearos_revision(cff)
        assets = {
            "bg_cover": Asset.objects.get(public_id=art_cover),
            "badge_contain": Asset.objects.get(public_id=art_contain),
        }
        build = Build(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            target_format="wearos_wff_apk",
            signing_mode="platform_push",
            version_name="2.1.0",
            version_code=7,
            package_name="com.coowatch.watchface.wear_studio",
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            diag = WearOsWffEmitter().emit(build, rev, assets, out)

            self.assertIn("aod_on_pixel_ratio", diag)
            self.assertTrue(
                any("calories" in w for w in diag["warnings"]), diag["warnings"]
            )
            self.assertTrue(
                any("body_battery" in w for w in diag["warnings"]), diag["warnings"]
            )

            # Check drawables exist and EXIF was stripped
            drawable = out / "res" / "drawable-nodpi"
            for name in (
                "theme_backdrop.png",
                "preview.png",
                "preview_circular.png",
                "layer_0_bg_cover.png",
                "layer_1_badge_contain.png",
                "layer_5_hr_hand.png",
                "layer_6_sec_hand.png",
            ):
                self.assertTrue((drawable / name).exists(), name)
            self.assertNotIn(
                b"secret-exif-payload",
                (drawable / "layer_0_bg_cover.png").read_bytes(),
            )

            # Validate watchface.xml structure
            wf = ET.parse(out / "res" / "raw" / "watchface.xml").getroot()
            self.assertEqual(wf.tag, "WatchFace")
            self.assertEqual(wf.attrib["width"], "450")
            self.assertEqual(wf.attrib["height"], "450")
            self.assertEqual(wf.attrib["clipShape"], "CIRCLE")
            self.assertEqual(wf.find("Metadata").attrib["value"], "HYBRID")

            scene = wf.find("Scene")
            self.assertIsNotNone(scene)
            part_images = scene.findall("PartImage")
            self.assertEqual(part_images[0].find("Image").attrib["resource"], "theme_backdrop")
            self.assertEqual(
                part_images[0].find("Variant").attrib,
                {"mode": "AMBIENT", "target": "alpha", "value": "0"},
            )

            clocks = scene.findall("DigitalClock")
            self.assertEqual(clocks[0].find("TimeText").attrib["hourFormat"], "TWELVE")
            sec_tts = clocks[1].findall("TimeText")
            self.assertEqual(len(sec_tts), 2)
            self.assertEqual(sec_tts[0].attrib["format"], "HH:mm:ss")
            self.assertEqual(sec_tts[0].find("Variant").attrib["value"], "0")
            self.assertEqual(sec_tts[1].attrib["format"], "HH:mm")
            self.assertEqual(sec_tts[1].attrib["alpha"], "0")

            # SecondHand always hidden in ambient
            second_hand = scene.findall("AnalogClock")[1].find("SecondHand")
            self.assertEqual(
                second_hand.find("Variant").attrib,
                {"mode": "AMBIENT", "target": "alpha", "value": "0"},
            )

            # Metric expressions + arc clamp transform
            xml_text = (out / "res" / "raw" / "watchface.xml").read_text()
            self.assertIn("[STEP_PERCENT]", xml_text)
            self.assertIn("[HEART_RATE]", xml_text)
            self.assertIn("[DAY_OF_WEEK_S]", xml_text)
            self.assertIn("clamp(([STEP_COUNT]) / 10000, 0, 1)", xml_text)

            # AndroidManifest.xml assertions
            manifest = ET.parse(out / "AndroidManifest.xml").getroot()
            self.assertEqual(manifest.attrib["package"], "com.coowatch.watchface.wear_studio")
            uses_sdk = manifest.find("uses-sdk")
            self.assertEqual(uses_sdk.attrib[f"{{{ANDROID_NS}}}minSdkVersion"], "36")
            self.assertEqual(uses_sdk.attrib[f"{{{ANDROID_NS}}}targetSdkVersion"], "36")
            app = manifest.find("application")
            self.assertEqual(app.attrib[f"{{{ANDROID_NS}}}hasCode"], "false")
            prop = app.find("property")
            self.assertEqual(
                prop.attrib[f"{{{ANDROID_NS}}}name"],
                "com.google.wear.watchface.format.version",
            )

    def test_emitter_rejects_excessive_aod_on_pixel_ratio(self):
        art = self.upload_artwork(raw=make_artwork_png((255, 255, 255, 255), size=(450, 450)))
        cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "wearos-round-450",
            "theme": "tide",
            "aod": {"enabled": True, "maxOnPixelRatio": 0.10, "dimColor": "#FFFFFF"},
            "layers": [
                {
                    "id": "bright_bg",
                    "type": "image",
                    "asset": art,
                    "anchor": [0.5, 0.5],
                    "fit": "cover",
                    "crop": [0, 0, 1, 1],
                    "size": 1,
                    "aodVisible": True,
                    "aodStyle": "keep",
                },
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.3],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                    "size": 0.15,
                    "aodVisible": True,
                },
            ],
        }
        rev = self.create_wearos_revision(cff)
        build = Build(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            target_format="wearos_wff_apk",
            signing_mode="debug",
            version_name="1.0.1",
            version_code=1,
            package_name="com.coowatch.watchface.wear_studio",
        )
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(BuildError) as ctx:
                WearOsWffEmitter().emit(
                    build, rev, {"bright_bg": Asset.objects.get(public_id=art)}, Path(tmp)
                )
            self.assertEqual(ctx.exception.code, "aod_on_pixel_ratio_exceeded")


class CompilerPipelineAndApiTests(CompilerTestBase):
    def test_debug_apk_build_ephemeral_keytool_and_member_download(self):
        rev = self.create_wearos_revision()
        idem_key = str(uuid.uuid4())
        created = self.post(
            self.collab,
            f"{self.base}/builds",
            {"revision": str(rev.public_id), "target_format": "wearos_wff_apk"},
            expected=202,
            key=idem_key,
        )
        # Idempotent retry returns same build
        retried = self.post(
            self.collab,
            f"{self.base}/builds",
            {"revision": str(rev.public_id), "target_format": "wearos_wff_apk"},
            expected=202,
            key=idem_key,
        )
        self.assertEqual(created["id"], retried["id"])
        self.assertEqual(created["state"], "queued")
        self.assertFalse(created["register_release"])

        fake = FakeToolchain(validator_stdout="validationToken=tok_debug_999")
        with (
            override_settings(WEAROS_DEBUG_KEYSTORE_B64=""),
            patch("apps.compiler.services.subprocess.run", side_effect=fake),
        ):
            call_command("worker", "--once", "--queue=compile")

        detail = self.clients[self.collab].get(f"/api/v1/builds/{created['id']}").json()
        self.assertEqual(detail["state"], "done")
        self.assertEqual(detail["validation_token"], "tok_debug_999")
        self.assertEqual(detail["compiler_version"], "wff-phase5-v1")
        self.assertIsNotNone(detail["artifact"])
        self.assertIsNone(detail["release"])
        self.assertEqual(Asset.objects.get(public_id=detail["artifact"]).kind, "wearos")

        # Keytool fallback used env: passwords, never literal passwords
        keytool_calls = [c for c in fake.calls if Path(c[0][0]).name == "keytool"]
        self.assertEqual(len(keytool_calls), 1)
        self.assertIn("COOWATCH_KS_PASS", keytool_calls[0][1]["env"])
        self.assertNotIn(
            keytool_calls[0][1]["env"]["COOWATCH_KS_PASS"],
            " ".join(keytool_calls[0][0]),
        )

        # Sandbox temp dirs cleaned up
        for sandbox in fake.seen_sandboxes:
            self.assertFalse(sandbox.exists())

        # Any member can download debug APK; outsider gets 404
        dl = self.clients[self.collab].get(f"/api/v1/builds/{created['id']}/download")
        self.assertEqual(dl.status_code, 200)
        self.assertEqual(dl["Content-Type"], "application/vnd.android.package-archive")
        self.assertIn(".apk", dl["Content-Disposition"])
        self.assertEqual(
            hashlib.sha256(dl.content).hexdigest(),
            Asset.objects.get(public_id=detail["artifact"]).digest,
        )
        self.assertEqual(
            self.clients[self.outsider].get(f"/api/v1/builds/{created['id']}/download").status_code,
            404,
        )

    def test_platform_store_aab_build_auto_registers_release_and_enforces_owner(self):
        rev = self.create_wearos_revision()
        # Non-owner cannot create platform_store build
        self.post(
            self.collab,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_aab",
                "signing_mode": "platform_store",
            },
            expected=403,
        )
        # AAB requires platform_store
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_aab",
                "signing_mode": "debug",
            },
            expected=400,
        )
        # Garmin rejected while disabled
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "garmin_iq",
                "signing_mode": "debug",
            },
            expected=400,
        )

        created = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_aab",
                "signing_mode": "platform_store",
                "version_name": "1.0.0",
                "version_code": 10,
            },
            expected=202,
        )
        # Active build with same release version blocked with 409
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_aab",
                "signing_mode": "platform_store",
                "version_name": "1.0.0",
                "version_code": 11,
            },
            expected=409,
        )

        fake = FakeToolchain(validator_stdout='{"result":{"validationToken":"tok_store_aab"}}')
        store_b64 = base64.b64encode(b"STORE_KEYSTORE_BYTES").decode()
        with (
            override_settings(
                WEAROS_STORE_KEYSTORE_B64=store_b64,
                WEAROS_STORE_KEYSTORE_PASS="super-secret-ks-pass",
                WEAROS_STORE_KEY_ALIAS="store-alias",
                WEAROS_STORE_KEY_PASS="super-secret-key-pass",
            ),
            patch("apps.compiler.services.subprocess.run", side_effect=fake),
        ):
            call_command("worker", "--once", "--queue=compile")

        build = Build.objects.get(public_id=created["id"])
        self.assertEqual(build.task.state, "done")
        self.assertEqual(build.validation_token, "tok_store_aab")
        self.assertIsNotNone(build.release)
        self.assertEqual(build.release.platform, "wearos")
        self.assertEqual(build.release.version, "1.0.0")
        self.assertEqual(build.release.publisher, "Coowatch")
        self.assertEqual(build.release.region, "GLOBAL")
        self.assertEqual(fake.seen_keystore_modes, [0o600, 0o600])

        # Secrets never leak into diagnostics or task result
        serialized = json.dumps(build.diagnostics) + json.dumps(build.task.result)
        self.assertNotIn("super-secret", serialized)

        # Duplicate release version rejected pre-enqueue
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_aab",
                "signing_mode": "platform_store",
                "version_name": "1.0.0",
                "version_code": 12,
            },
            expected=409,
        )

        # Non-owner gets 403 on platform_store download; owner downloads .aab
        self.assertEqual(
            self.clients[self.collab].get(f"/api/v1/builds/{created['id']}/download").status_code,
            403,
        )
        dl = self.clients[self.owner].get(f"/api/v1/builds/{created['id']}/download")
        self.assertEqual(dl.status_code, 200)
        self.assertEqual(dl["Content-Type"], "application/octet-stream")
        self.assertIn(".aab", dl["Content-Disposition"])

        listed = self.clients[self.owner].get(f"/api/v1/{self.base}/builds?platform=wearos").json()
        self.assertEqual(len(listed["builds"]), 1)
        self.assertEqual(listed["builds"][0]["id"], created["id"])

    def test_validator_failure_and_lease_expiration_mark_failed_never_review(self):
        rev = self.create_wearos_revision()
        created = self.post(
            self.owner,
            f"{self.base}/builds",
            {"revision": str(rev.public_id), "target_format": "wearos_wff_apk"},
            expected=202,
        )
        fake = FakeToolchain(
            fail_tool="validator",
            validator_stderr="ERROR: Missing ambient fallback\nsecret-check",
        )
        with patch("apps.compiler.services.subprocess.run", side_effect=fake):
            call_command("worker", "--once", "--queue=compile")

        build = Build.objects.get(public_id=created["id"])
        self.assertEqual(build.task.state, "failed")
        self.assertIsNotNone(build.finished_at)
        self.assertIn("validator_errors", build.diagnostics)
        self.assertIn("ERROR: Missing ambient fallback", build.diagnostics["validator_errors"])

        # Lease expiration in claim() marks Task and Build failed cleanly
        created2 = self.post(
            self.owner,
            f"{self.base}/builds",
            {"revision": str(rev.public_id), "target_format": "wearos_wff_apk"},
            expected=202,
        )
        build2 = Build.objects.get(public_id=created2["id"])
        Task.objects.filter(pk=build2.task_id).update(
            state="running", attempts=3, due=now() - timedelta(minutes=1)
        )
        self.assertIsNone(jobs.claim(("compile",)))
        build2.refresh_from_db()
        self.assertEqual(build2.task.state, "failed")
        self.assertIsNotNone(build2.finished_at)
        self.assertEqual(build2.diagnostics.get("error"), "compile_lease_expired")

    def test_worker_revalidates_license_and_handles_missing_keystore_and_frozen_project(self):
        art_id = self.upload_artwork(commercial=False)
        cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "wearos-round-450",
            "theme": "tide",
            "aod": {"enabled": True},
            "layers": [
                {
                    "id": "bg",
                    "type": "image",
                    "asset": art_id,
                    "anchor": [0.5, 0.5],
                    "fit": "cover",
                    "crop": [0, 0, 1, 1],
                    "size": 1,
                },
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.3],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                },
            ],
        }
        rev = self.create_wearos_revision(cff)
        # Non-commercial rejected pre-enqueue for platform_store
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_store",
            },
            expected=400,
        )
        # Allowed for debug, then expire license before worker runs
        created = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "debug",
            },
            expected=202,
        )
        License.objects.filter(asset__public_id=art_id).update(
            expires=now() - timedelta(minutes=5)
        )
        call_command("worker", "--once", "--queue=compile")
        b = Build.objects.get(public_id=created["id"])
        self.assertEqual(b.task.state, "failed")
        self.assertIn("license_errors", b.diagnostics)

        # Missing platform_push keystore fails cleanly with non-secret error
        clean_rev = self.create_wearos_revision(
            {
                "schemaVersion": 2,
                "profileVersion": 1,
                "target": "wearos-round-450",
                "theme": "tide",
                "aod": {"enabled": True},
                "layers": [
                    {
                        "id": "clock",
                        "type": "time",
                        "anchor": [0.5, 0.3],
                        "format": "HH:mm",
                        "color": "#FFFFFF",
                    }
                ],
            }
        )
        push_build = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(clean_rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
            },
            expected=202,
        )
        with override_settings(WEAROS_PUSH_WF_KEYSTORE_B64=""):
            call_command("worker", "--once", "--queue=compile")
        pb = Build.objects.get(public_id=push_build["id"])
        self.assertEqual(pb.task.state, "failed")
        self.assertEqual(pb.diagnostics.get("error"), "missing_platform_push_keystore")

        # Frozen project rejects build creation with 409
        Dispute.objects.create(
            project=self.project, author=self.collab, evidence="Dispute test"
        )
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(clean_rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "debug",
            },
            expected=409,
        )

    def test_concurrent_duplicate_release_savepoint_fails_cleanly(self):
        rev = self.create_wearos_revision()
        b1 = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
                "version_name": "3.0.0",
            },
            expected=202,
        )

        # Simulate another process committing the same Release mid-compilation
        # right before the worker's persistence transaction runs.
        fake = FakeToolchain()

        def racing_run(argv, **kwargs):
            res = fake(argv, **kwargs)
            if Path(argv[0]).name == "java" and "validator-push-cli" in " ".join(argv):
                asset = Asset.objects.create(
                    project=self.project,
                    author=self.owner,
                    kind="wearos",
                    state="ready",
                    size=10,
                    object_key="private/other",
                    digest="a" * 64,
                )
                Release.objects.create(
                    project=self.project,
                    revision=rev,
                    platform="wearos",
                    artifact=asset,
                    author=self.owner,
                    name=self.project.name,
                    version="3.0.0",
                    publisher="Coowatch",
                    region="GLOBAL",
                )
            return res

        push_b64 = base64.b64encode(b"PUSH_KEYSTORE").decode()
        with (
            override_settings(
                WEAROS_PUSH_WF_KEYSTORE_B64=push_b64,
                WEAROS_PUSH_WF_KEYSTORE_PASS="push-ks-pass",
                WEAROS_PUSH_WF_KEY_ALIAS="push-alias",
                WEAROS_PUSH_WF_KEY_PASS="push-key-pass",
            ),
            patch("apps.compiler.services.subprocess.run", side_effect=racing_run),
        ):
            call_command("worker", "--once", "--queue=compile")
        build = Build.objects.get(public_id=b1["id"])
        self.assertEqual(build.task.state, "failed")
        self.assertIn("release_error", build.diagnostics)
        self.assertIsNone(build.artifact)
        self.assertEqual(Asset.objects.filter(project=self.project).count(), 1)

    def test_wff_percent_escaping_xml_sanitization_and_lease_loss_non_clobber(self):
        cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "wearos-round-450",
            "theme": "tide",
            "aod": {"enabled": True},
            "layers": [
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.3],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                    "aodVisible": True,
                },
                {
                    "id": "bat",
                    "type": "metric",
                    "anchor": [0.5, 0.6],
                    "binding": "battery_pct",
                    "color": "#FFFFFF",
                    "aodVisible": False,
                },
                {
                    "id": "custom_pct",
                    "type": "metric",
                    "anchor": [0.5, 0.75],
                    "binding": "steps",
                    "template": "goal\x00 100% {value}\x1f",
                    "color": "#FFFFFF",
                    "aodVisible": False,
                },
            ],
        }
        self.project.name = "Watch\x00\x0bFace"
        self.project.save(update_fields=["name"])
        rev = self.create_wearos_revision(cff)
        build = Build(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            target_format="wearos_wff_apk",
            signing_mode="debug",
            version_name="1.0\x0c.0",
            version_code=1,
            package_name="com.coowatch.watchface.wear_studio",
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            WearOsWffEmitter().emit(build, rev, {}, out)
            wf = ET.parse(out / "res" / "raw" / "watchface.xml").getroot()
            ET.parse(out / "AndroidManifest.xml")
            templates = [el.text for el in wf.findall(".//PartText//Template")]
            self.assertIn("%s%%", templates)
            self.assertIn("goal 100%% %s", templates)

        # Lease loss inside execute_build_task must not clobber Build
        created = self.post(
            self.owner,
            f"{self.base}/builds",
            {"revision": str(rev.public_id), "target_format": "wearos_wff_apk"},
            expected=202,
        )
        fake = FakeToolchain()

        def expire_lease_mid_build(argv, **kwargs):
            res = fake(argv, **kwargs)
            if Path(argv[0]).name == "java" and "validator-push-cli" in " ".join(argv):
                Task.objects.filter(build__public_id=created["id"]).update(
                    due=now() - timedelta(seconds=10)
                )
            return res

        with patch("apps.compiler.services.subprocess.run", side_effect=expire_lease_mid_build):
            jobs.work(("compile",))

        b = Build.objects.get(public_id=created["id"])
        self.assertIsNone(b.finished_at)
        self.assertIsNone(b.artifact)
        self.assertEqual(b.diagnostics, {})

    def test_stale_worker_failure_does_not_overwrite_completed_build(self):
        from apps.compiler.services import execute_build_task

        rev = self.create_wearos_revision()
        created = self.post(
            self.owner,
            f"{self.base}/builds",
            {"revision": str(rev.public_id), "target_format": "wearos_wff_apk"},
            expected=202,
        )
        job_a = jobs.claim(("compile",))
        self.assertIsNotNone(job_a)

        # Simulate Worker A's lease expiring, Worker B reclaiming and succeeding,
        # while Worker A subsequently fails inside aapt2.
        def steal_complete_then_fail(argv, **kwargs):
            if Path(argv[0]).name == "aapt2":
                Task.objects.filter(pk=job_a.pk).update(due=now() - timedelta(seconds=10))
                with patch(
                    "apps.compiler.services.subprocess.run", side_effect=FakeToolchain()
                ):
                    self.assertTrue(jobs.work(("compile",)))
                return subprocess.CompletedProcess(argv, 1, "", "stale aapt2 error")
            return FakeToolchain()(argv, **kwargs)

        with patch(
            "apps.compiler.services.subprocess.run",
            side_effect=steal_complete_then_fail,
        ):
            state, result = execute_build_task(job_a)

        self.assertEqual(state, "failed")
        self.assertEqual(result, {"error": "compile_lease_expired"})
        b = Build.objects.get(public_id=created["id"])
        self.assertEqual(b.task.state, "done")
        self.assertIsNotNone(b.artifact)
        self.assertEqual(b.validation_token, "tok_valid_123")
        self.assertNotIn("error", b.diagnostics)

    def test_platform_push_enforces_commercial_license_and_requires_token(self):
        art_id = self.upload_artwork(commercial=False)
        cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "wearos-round-450",
            "theme": "tide",
            "aod": {"enabled": True},
            "layers": [
                {
                    "id": "bg",
                    "type": "image",
                    "asset": art_id,
                    "anchor": [0.5, 0.5],
                    "fit": "cover",
                    "crop": [0, 0, 1, 1],
                    "size": 1,
                },
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.3],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                },
            ],
        }
        rev = self.create_wearos_revision(cff)
        # Non-commercial artwork rejected pre-enqueue for platform_push
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
            },
            expected=400,
        )

        # Flip commercial to True to enqueue, then revoke commercial before worker runs
        License.objects.filter(asset__public_id=art_id).update(commercial=True)
        created = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
                "version_name": "4.0.0",
            },
            expected=202,
        )
        License.objects.filter(asset__public_id=art_id).update(commercial=False)
        call_command("worker", "--once", "--queue=compile")
        b = Build.objects.get(public_id=created["id"])
        self.assertEqual(b.task.state, "failed")
        self.assertIn("license_errors", b.diagnostics)

        # Re-enable commercial; validator succeeding with empty stdout must fail platform_push
        License.objects.filter(asset__public_id=art_id).update(commercial=True)
        push2 = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
                "version_name": "4.0.1",
            },
            expected=202,
        )
        fake_empty = FakeToolchain(validator_stdout="OK", validator_returncode=0)
        with (
            override_settings(
                WEAROS_PUSH_WF_KEYSTORE_B64=base64.b64encode(b"PUSH_KS").decode(),
                WEAROS_PUSH_WF_KEYSTORE_PASS="kspass",
                WEAROS_PUSH_WF_KEY_ALIAS="pushalias",
                WEAROS_PUSH_WF_KEY_PASS="keypass",
            ),
            patch("apps.compiler.services.subprocess.run", side_effect=fake_empty),
        ):
            call_command("worker", "--once", "--queue=compile")
        b2 = Build.objects.get(public_id=push2["id"])
        self.assertEqual(b2.task.state, "failed")
        self.assertEqual(b2.diagnostics.get("error"), "missing_validation_token")
        self.assertIsNone(b2.artifact)
        self.assertIsNone(b2.release)

    def test_wff_multi_value_template_and_java_keyword_package_name(self):
        from types import SimpleNamespace
        from apps.compiler.wearos import sanitize_package_name

        for kw in ("default", "class", "public", "new"):
            pkg = sanitize_package_name(SimpleNamespace(slug=kw, public_id=uuid.uuid4()))
            self.assertRegex(pkg, rf"^com\.coowatch\.watchface\.wf_{kw}_[0-9a-f]{{8}}$")

        # Distinct slugs that normalize to the same token must produce distinct stable package names
        p1 = SimpleNamespace(slug="ocean-face", public_id=uuid.uuid4())
        p2 = SimpleNamespace(slug="ocean_face", public_id=uuid.uuid4())
        self.assertEqual(sanitize_package_name(p1), sanitize_package_name(p1))
        self.assertNotEqual(sanitize_package_name(p1), sanitize_package_name(p2))

        cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "wearos-round-450",
            "theme": "tide",
            "aod": {"enabled": True},
            "layers": [
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.3],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                    "aodVisible": True,
                },
                {
                    "id": "dup_metric",
                    "type": "metric",
                    "anchor": [0.5, 0.65],
                    "binding": "heart_rate",
                    "template": "{value}/{value} BPM",
                    "color": "#FFFFFF",
                    "aodVisible": False,
                },
            ],
        }
        rev = self.create_wearos_revision(cff)
        build = Build(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            target_format="wearos_wff_apk",
            signing_mode="debug",
            version_name="1.0.0",
            version_code=1,
            package_name="com.coowatch.watchface.wf_default",
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            WearOsWffEmitter().emit(build, rev, {}, out)
            wf = ET.parse(out / "res" / "raw" / "watchface.xml").getroot()
            tpl_el = wf.find(".//PartText//Template")
            self.assertIsNotNone(tpl_el)
            self.assertEqual(tpl_el.text, "%s/%s BPM")
            params = tpl_el.findall("Parameter")
            self.assertEqual(len(params), 2)
            self.assertTrue(all(p.attrib["expression"] == "[HEART_RATE]" for p in params))

    def test_emitter_emits_actual_outline_geometry_for_ambient_outline_layers(self):
        cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "wearos-round-450",
            "theme": "tide",
            "aod": {"enabled": True, "dimColor": "#778899"},
            "layers": [
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.3],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
                {
                    "id": "day",
                    "type": "date",
                    "anchor": [0.5, 0.5],
                    "format": "dd",
                    "color": "#FFFFFF",
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
                {
                    "id": "hr",
                    "type": "metric",
                    "anchor": [0.5, 0.65],
                    "binding": "heart_rate",
                    "color": "#FFFFFF",
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
                {
                    "id": "min_hand",
                    "type": "hand",
                    "unit": "minute",
                    "anchor": [0.5, 0.5],
                    "length": 0.32,
                    "width": 0.04,
                    "color": "#FFFFFF",
                    "pivotRadius": 0.02,
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
                {
                    "id": "bat_arc",
                    "type": "arc",
                    "anchor": [0.5, 0.5],
                    "binding": "battery_pct",
                    "radius": 0.44,
                    "stroke": 0.03,
                    "startAngle": -135,
                    "sweepAngle": 270,
                    "color": "#4ADE80",
                    "trackColor": "#1F2937",
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
            ],
        }
        rev = self.create_wearos_revision(cff)
        build = Build(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            target_format="wearos_wff_apk",
            signing_mode="debug",
            version_name="1.0.0",
            version_code=1,
            package_name=f"com.coowatch.watchface.outline_{uuid.uuid4().hex[:8]}",
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            WearOsWffEmitter().emit(build, rev, {}, out)

            drawable = out / "res" / "drawable-nodpi"
            solid_path = drawable / "layer_3_min_hand.png"
            outline_path = drawable / "layer_3_min_hand_aod.png"
            self.assertTrue(solid_path.exists())
            self.assertTrue(outline_path.exists())

            # Outlined hand bitmap must have strictly fewer opaque pixels than the filled hand
            with Image.open(solid_path) as s_img, Image.open(outline_path) as o_img:
                s_alpha = sum(1 for a in s_img.split()[3].getdata() if a > 0)
                o_alpha = sum(1 for a in o_img.split()[3].getdata() if a > 0)
                self.assertGreater(o_alpha, 0)
                self.assertLess(o_alpha, s_alpha)

            wf = ET.parse(out / "res" / "raw" / "watchface.xml").getroot()
            scene = wf.find("Scene")

            # Time: active hidden in ambient, ambient uses hollow #000000 + <Outline>
            tts = scene.find("DigitalClock").findall("TimeText")
            self.assertEqual(len(tts), 2)
            self.assertEqual(tts[0].find("Variant").attrib["value"], "0")
            self.assertEqual(tts[1].attrib["alpha"], "0")
            self.assertEqual(tts[1].find("Font").attrib["color"], "#000000")
            self.assertEqual(tts[1].find("Font/Outline").attrib["color"], "#778899")

            # Date & metric: active hidden in ambient, ambient uses <Outline>
            part_texts = scene.findall("PartText")
            self.assertEqual(len(part_texts), 4)
            for idx in (0, 2):
                self.assertEqual(part_texts[idx].find("Variant").attrib["value"], "0")
            for idx in (1, 3):
                self.assertEqual(part_texts[idx].attrib["alpha"], "0")
                font = part_texts[idx].find("Text/Font")
                self.assertEqual(font.attrib["color"], "#000000")
                self.assertEqual(font.find("Outline").attrib["color"], "#778899")

            # Hand: active hidden in ambient, ambient references _aod hollow bitmap
            hands = scene.find("AnalogClock").findall("MinuteHand")
            self.assertEqual(len(hands), 2)
            self.assertEqual(hands[0].attrib["resource"], "layer_3_min_hand")
            self.assertEqual(hands[0].find("Variant").attrib["value"], "0")
            self.assertEqual(hands[1].attrib["resource"], "layer_3_min_hand_aod")
            self.assertEqual(hands[1].attrib["alpha"], "0")

            # Arc: active has track+fg hidden in ambient, ambient is foreground-only with thinner stroke
            draws = scene.findall("PartDraw")
            self.assertEqual(len(draws), 2)
            self.assertEqual(len(draws[0].findall("Arc")), 2)
            self.assertEqual(draws[0].find("Variant").attrib["value"], "0")
            self.assertEqual(draws[1].attrib["alpha"], "0")
            aod_arcs = draws[1].findall("Arc")
            self.assertEqual(len(aod_arcs), 1)
            active_thickness = int(draws[0].findall("Arc")[1].find("Stroke").attrib["thickness"])
            aod_thickness = int(aod_arcs[0].find("Stroke").attrib["thickness"])
            self.assertLess(aod_thickness, active_thickness)

