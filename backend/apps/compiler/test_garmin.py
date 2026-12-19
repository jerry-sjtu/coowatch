import base64
import hashlib
import io
import json
import stat
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest.mock import patch

from allauth.socialaccount.models import SocialAccount
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils.timezone import now
from PIL import Image

from apps.accounts.models import Admission, User
from apps.assets.models import Asset
from apps.assets.services import process_one
from apps.projects.models import Member, Project
from apps.releases.models import DeviceTest, Release
from apps.studio.design import canonical, sha
from apps.studio.models import Inspection, Reference, Revision, Task, Variant
from apps.studio.signing import inspect as run_inspect

from .garmin import (
    GARMIN_DEVICES,
    GARMIN_MAX_AOD_ON_PIXEL_RATIO,
    GARMIN_RESOLUTION_BUCKETS,
    GarminCiqEmitter,
    IQ_NS,
    estimate_garmin_memory,
)
from .models import Build
from .wearos import BuildError


def make_png(color=(40, 120, 220, 255), size=(256, 256)):
    buf = io.BytesIO()
    Image.new("RGBA", size, color).save(buf, "PNG")
    return buf.getvalue()


def make_jpeg_with_exif(size=(454, 454), color=(25, 110, 180)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(
        buf, "JPEG", exif=b"Exif\x00\x00secret-garmin-exif"
    )
    return buf.getvalue()


def make_garmin_all_components_cff(asset_id, *, image_size=0.45):
    return {
        "schemaVersion": 2,
        "profileVersion": 1,
        "target": "garmin-round-454",
        "theme": "tide",
        "aod": {
            "enabled": True,
            "maxOnPixelRatio": 0.10,
            "dimColor": "#8A8A8A",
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
                "size": image_size,
                "aodVisible": False,
                "aodStyle": "hide",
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
                "goal": 10000,
                "aodVisible": False,
            },
            {
                "id": "clock",
                "type": "time",
                "anchor": [0.5, 0.34],
                "format": "HH:mm:ss",
                "color": "#FFFFFF",
                "font": "round",
                "size": 0.13,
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
                "size": 0.055,
                "aodVisible": True,
                "aodStyle": "dim",
            },
            {
                "id": "hr_metric",
                "type": "metric",
                "anchor": [0.34, 0.68],
                "binding": "heart_rate",
                "template": "{value} BPM",
                "size": 0.05,
                "color": "#F472B6",
                "aodVisible": False,
            },
            {
                "id": "wx_metric",
                "type": "metric",
                "anchor": [0.66, 0.68],
                "binding": "weather_temp",
                "template": "{value}°C",
                "fallback": "battery_pct",
                "size": 0.05,
                "color": "#60A5FA",
                "aodVisible": False,
            },
            {
                "id": "bb_metric",
                "type": "metric",
                "anchor": [0.5, 0.78],
                "binding": "body_battery",
                "fallback": "battery_pct",
                "size": 0.05,
                "color": "#4ADE80",
                "aodVisible": False,
            },
            {
                "id": "hour_hand",
                "type": "hand",
                "anchor": [0.5, 0.5],
                "unit": "hour",
                "length": 0.22,
                "width": 0.022,
                "pivotRadius": 0.02,
                "color": "#FFFFFF",
                "aodVisible": True,
                "aodStyle": "outline",
            },
            {
                "id": "sec_hand",
                "type": "hand",
                "anchor": [0.5, 0.5],
                "unit": "second",
                "length": 0.36,
                "width": 0.008,
                "color": "#EF4444",
                "aodVisible": True,
                "aodStyle": "keep",
            },
        ],
    }


def make_garmin_analog_only_cff(asset_id):
    return {
        "schemaVersion": 2,
        "profileVersion": 1,
        "target": "garmin-round-454",
        "theme": "dusk",
        "aod": {
            "enabled": True,
            "maxOnPixelRatio": 0.10,
            "dimColor": "#8A8A8A",
            "pixelShift": True,
        },
        "layers": [
            {
                "id": "dial",
                "type": "image",
                "anchor": [0.5, 0.5],
                "asset": str(asset_id),
                "fit": "cover",
                "crop": [0, 0, 1, 1],
                "size": 0.85,
                "aodVisible": False,
            },
            {
                "id": "bat_arc",
                "type": "arc",
                "anchor": [0.5, 0.5],
                "binding": "battery_pct",
                "radius": 0.44,
                "stroke": 0.02,
                "startAngle": -135,
                "sweepAngle": 270,
                "color": "#22C55E",
                "aodVisible": False,
            },
            {
                "id": "hr_hand",
                "type": "hand",
                "anchor": [0.5, 0.5],
                "unit": "hour",
                "length": 0.24,
                "width": 0.025,
                "pivotRadius": 0.025,
                "color": "#FFFFFF",
                "aodVisible": True,
                "aodStyle": "keep",
            },
            {
                "id": "min_hand",
                "type": "hand",
                "anchor": [0.5, 0.5],
                "unit": "minute",
                "length": 0.35,
                "width": 0.018,
                "color": "#E2E8F0",
                "aodVisible": True,
                "aodStyle": "outline",
            },
        ],
    }


class MockMonkeybrainsCli:
    def __init__(self, *, fail_returncode=0, fail_stderr="", fail_stdout=""):
        self.calls = []
        self.seen_key_modes = []
        self.seen_key_bytes = []
        self.seen_sandboxes = []
        self.fail_returncode = fail_returncode
        self.fail_stderr = fail_stderr
        self.fail_stdout = fail_stdout

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), dict(kwargs)))
        cwd = Path(kwargs["cwd"])
        self.seen_sandboxes.append(cwd.parent)
        key_path = Path(argv[argv.index("-y") + 1])
        self.seen_key_modes.append(stat.S_IMODE(key_path.stat().st_mode))
        self.seen_key_bytes.append(key_path.read_bytes())

        jungle_path = Path(argv[argv.index("-f") + 1])
        assert jungle_path.exists()
        manifest_path = jungle_path.parent / "manifest.xml"
        assert manifest_path.exists()

        if self.fail_returncode != 0:
            return subprocess.CompletedProcess(
                argv, self.fail_returncode, self.fail_stdout, self.fail_stderr
            )

        out_path = Path(argv[argv.index("-o") + 1])
        if "-e" in argv:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("manifest.xml", manifest_path.read_bytes())
                zf.writestr("fenix847mm/watchface.prg", b"\xd0\x00\xd0\x00IQ_PRG")
            out_path.write_bytes(buf.getvalue())
        else:
            out_path.write_bytes(b"\xd0\x00\xd0\x00" + b"GARMIN_PRG_BINARY_PAYLOAD")
        return subprocess.CompletedProcess(argv, 0, "BUILD SUCCESSFUL", "")


@override_settings(
    S3_BUCKET="",
    SECURE_SSL_REDIRECT=False,
    PILOT_ENABLED={"huawei", "apple", "wearos", "garmin"},
    COMPILER_ENABLED=True,
    COMPILER_VERSION="wff-ciq-phase6-v1",
)
class GarminCompilerAndPreflightTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(override_settings(PRIVATE_ROOT=Path(folder.name)))
        self.owner, self.collab, self.outsider = [
            User.objects.create_user(username=name, first_name=name)
            for name in ("GarminOwner", "GarminCollab", "GarminOutsider")
        ]
        self.clients = {}
        for u in (self.owner, self.collab, self.outsider):
            identity = SocialAccount.objects.create(
                user=u, provider="github", uid=f"gh-g-{u.pk}"
            )
            Admission.objects.create(
                provider="github",
                uid=f"gh-g-{u.pk}",
                bound_user=u,
                display_name=u.first_name,
            )
            client = Client()
            client.force_login(u)
            session = client.session
            session["identity"] = identity.pk
            session.save()
            self.clients[u] = client

        resp = self.post(self.owner, "projects", {"name": "Garmin Studio"})
        self.project = Project.objects.get(public_id=resp["id"])
        Member.objects.create(project=self.project, user=self.collab, role="creator")
        self.base = f"projects/{self.project.public_id}"

    def post(self, user, path, data=None, *, expected=None, key=None):
        headers = {"HTTP_IDEMPOTENCY_KEY": key or str(uuid.uuid4())}
        r = self.clients[user].post(
            "/api/v1/" + path, data or {}, content_type="application/json", **headers
        )
        if expected is not None:
            self.assertEqual(r.status_code, expected, r.content)
        else:
            self.assertTrue(200 <= r.status_code < 300, r.content)
        return r.json()

    def upload_artwork(self, raw=None, *, commercial=True):
        raw = raw or make_jpeg_with_exif()
        entry = self.post(
            self.owner,
            "assets/uploads",
            {
                "project": str(self.project.public_id),
                "kind": "artwork",
                "size": len(raw),
            },
        )
        self.assertEqual(
            self.clients[self.owner]
            .put(entry["url"], raw, content_type="application/octet-stream")
            .status_code,
            204,
        )
        self.post(self.owner, f"assets/{entry['id']}/complete", {}, expected=202)
        self.assertTrue(process_one())
        self.post(
            self.owner,
            f"{self.base}/assets/{entry['id']}/license",
            {
                "commercial": commercial,
                "remix": True,
                "proof": "Original Garmin artwork",
                "region": "*",
            },
        )
        return entry["id"]

    def create_garmin_revision(self, cff, *, main=True):
        variant, _ = Variant.objects.get_or_create(
            project=self.project, platform="garmin"
        )
        variant.seq += 1
        raw = canonical(cff)
        rev = Revision.objects.create(
            variant=variant,
            seq=variant.seq,
            author=self.owner,
            cff=cff,
            digest=sha(raw),
            note="garmin rev",
            main=main,
        )
        rev.contributors.add(self.owner)
        if main:
            variant.head = rev
        variant.save()
        for layer in cff["layers"]:
            if layer["type"] == "image":
                asset = Asset.objects.get(public_id=layer["asset"])
                Reference.objects.create(revision=rev, asset=asset, layer=layer["id"])
        return rev

    def test_device_catalog_and_resolution_buckets(self):
        self.assertEqual(
            set(GARMIN_RESOLUTION_BUCKETS.keys()),
            {
                "round-454x454",
                "round-416x416",
                "round-390x390",
                "round-280x280",
                "round-260x260",
                "round-240x240",
                "round-208x208",
            },
        )
        self.assertEqual(len(GARMIN_DEVICES), 16)
        self.assertEqual(GARMIN_DEVICES["fenix847mm"]["memory_limit_bytes"], 262144)
        self.assertEqual(GARMIN_DEVICES["fenix847mm"]["screen_type"], "amoled")
        self.assertEqual(GARMIN_DEVICES["venu2plus"]["memory_limit_bytes"], 98304)
        self.assertEqual(GARMIN_DEVICES["fr165"]["memory_limit_bytes"], 98304)
        self.assertEqual(GARMIN_DEVICES["fenix7"]["screen_type"], "mip")
        self.assertEqual(GARMIN_DEVICES["fenix7"]["bucket"], "round-260x260")
        self.assertEqual(GARMIN_DEVICES["fr955"]["memory_limit_bytes"], 98304)
        self.assertEqual(GARMIN_DEVICES["fr255"]["memory_limit_bytes"], 65536)
        self.assertEqual(GARMIN_DEVICES["fr55"]["memory_limit_bytes"], 49152)
        self.assertEqual(GARMIN_DEVICES["fr55"]["palette_colors"], 16)
        self.assertTrue(GARMIN_DEVICES["fr255"]["dither"])
        self.assertEqual(GARMIN_MAX_AOD_ON_PIXEL_RATIO, 0.10)

    def test_emitter_generates_buckets_bmfont_monkey_c_aod_and_guards(self):
        art_id = self.upload_artwork()
        cff = make_garmin_all_components_cff(art_id, image_size=1.0)
        rev = self.create_garmin_revision(cff)
        assets = {"bg_photo": Asset.objects.get(public_id=art_id)}
        build = Build(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            target_format="garmin_iq",
            signing_mode="debug",
            target_devices=list(GARMIN_DEVICES.keys()),
            version_name="1.2.0",
            version_code=2,
            package_name="com.coowatch.watchface.garmin_studio",
        )

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            diag = GarminCiqEmitter().emit(build, rev, assets, out)

            # Calibration invariant: 1-bg face stays < 0.85 across all 16 AMOLED + MIP devices
            self.assertEqual(len(diag["devices"]), 16)
            for dev_id, dev_diag in diag["devices"].items():
                self.assertLess(dev_diag["ratio"], 0.85, f"{dev_id}: {dev_diag}")
                self.assertEqual(dev_diag["status"], "ok")

            # manifest.xml
            manifest_root = ET.parse(out / "manifest.xml").getroot()
            self.assertEqual(manifest_root.tag, f"{{{IQ_NS}}}manifest")
            self.assertEqual(manifest_root.attrib["version"], "3")
            app_el = manifest_root.find(f"{{{IQ_NS}}}application")
            self.assertIsNotNone(app_el)
            self.assertEqual(app_el.attrib["entry"], "CoowatchApp")
            self.assertEqual(app_el.attrib["type"], "watchface")
            self.assertEqual(len(app_el.attrib["id"]), 32)
            products = [
                el.attrib["id"]
                for el in app_el.findall(f"{{{IQ_NS}}}products/{{{IQ_NS}}}product")
            ]
            self.assertEqual(products, list(GARMIN_DEVICES.keys()))
            perms = [
                el.attrib["id"]
                for el in app_el.findall(
                    f"{{{IQ_NS}}}permissions/{{{IQ_NS}}}uses-permission"
                )
            ]
            self.assertIn("SensorHistory", perms)

            # monkey.jungle
            jungle = (out / "monkey.jungle").read_text(encoding="utf-8")
            self.assertIn("base.sourcePath = source;source-full", jungle)
            self.assertIn("base.resourcePath = resources", jungle)
            for dev_id, spec in GARMIN_DEVICES.items():
                if diag["devices"][dev_id]["low_memory_mode"]:
                    self.assertIn(f"{dev_id}.sourcePath = source;source-lowmem", jungle)
                else:
                    self.assertIn(
                        f"{dev_id}.resourcePath = $({dev_id}.resourcePath);resources-{spec['bucket']}",
                        jungle,
                    )
            self.assertTrue(diag["devices"]["fr255"]["low_memory_mode"])
            self.assertTrue(diag["devices"]["fr55"]["low_memory_mode"])
            self.assertIn("bg_photo", diag["devices"]["fr55"]["disabled_layers"])
            self.assertIn(
                "fr255.resourcePath = $(fr255.resourcePath);resources-round-260x260-lowmem",
                jungle,
            )
            self.assertIn(
                "fr55.resourcePath = $(fr55.resourcePath);resources-round-208x208",
                jungle,
            )

            # Base resources
            self.assertTrue((out / "resources" / "strings" / "strings.xml").exists())
            self.assertTrue((out / "resources" / "drawables" / "drawables.xml").exists())
            with Image.open(
                out / "resources" / "drawables" / "launcher_icon.png"
            ) as icon_img:
                self.assertEqual(icon_img.size, (40, 40))

            # All standard buckets generated with EXIF-stripped drawables & subsetted BMFonts;
            # low-memory buckets omit theme_backdrop.png
            for bucket, (bw, bh) in GARMIN_RESOLUTION_BUCKETS.items():
                bdir = out / f"resources-{bucket}"
                self.assertTrue((bdir / "drawables" / "drawables.xml").exists())
                if bucket != "round-208x208":
                    bg_png = bdir / "drawables" / "layer_0_bg_photo.png"
                    self.assertTrue(bg_png.exists())
                    self.assertNotIn(b"secret-garmin-exif", bg_png.read_bytes())
                    with Image.open(bdir / "drawables" / "theme_backdrop.png") as tb:
                        self.assertEqual(tb.size, (bw, bh))
                        self.assertEqual(tb.mode, "P")
                else:
                    self.assertFalse((bdir / "drawables" / "theme_backdrop.png").exists())
                    self.assertFalse((bdir / "drawables" / "layer_0_bg_photo.png").exists())

                fonts_dir = bdir / "fonts"
                self.assertTrue((fonts_dir / "fonts.xml").exists())
                fonts_xml = ET.parse(fonts_dir / "fonts.xml").getroot()
                font_els = fonts_xml.findall("font")
                self.assertGreaterEqual(len(font_els), 2)
                for f_el in font_els:
                    fnt_path = fonts_dir / f_el.attrib["filename"]
                    self.assertTrue(fnt_path.exists())
                    fnt_txt = fnt_path.read_text(encoding="utf-8")
                    self.assertIn("info face=", fnt_txt)
                    self.assertIn("common lineHeight=", fnt_txt)
                    self.assertIn("page id=0 file=", fnt_txt)
                    self.assertIn("chars count=", fnt_txt)
                    self.assertTrue((fonts_dir / f"{f_el.attrib['id']}.png").exists())

                # Verify time font is subsetted strictly to "0123456789:"
                time_fnt = (fonts_dir / "font_0.fnt").read_text(encoding="utf-8")
                char_ids = [
                    int(line.split()[1].split("=")[1])
                    for line in time_fnt.splitlines()
                    if line.startswith("char id=")
                ]
                self.assertEqual("".join(chr(c) for c in char_ids), "0123456789:")

            # Monkey C source assertions
            app_mc = (out / "source" / "CoowatchApp.mc").read_text(encoding="utf-8")
            view_mc = (out / "source" / "CoowatchView.mc").read_text(encoding="utf-8")
            self.assertIn("class CoowatchApp extends Application.AppBase", app_mc)
            self.assertIn("dc.getWidth()", view_mc)
            self.assertIn("dc.getHeight()", view_mc)
            self.assertIn("onEnterSleep()", view_mc)
            self.assertIn("onExitSleep()", view_mc)
            self.assertIn("shiftX = (clockTime.min % 5) - 2", view_mc)
            self.assertIn("shiftY = ((clockTime.min / 5) % 5) - 2", view_mc)
            self.assertIn("dc has :setAntiAlias", view_mc)
            self.assertIn(
                "Toybox has :Weather && Toybox.Weather has :getCurrentConditions",
                view_mc,
            )
            self.assertIn(
                "Toybox has :SensorHistory && Toybox.SensorHistory has :getHeartRateHistory",
                view_mc,
            )
            self.assertIn(
                "Toybox has :SensorHistory && Toybox.SensorHistory has :getBodyBatteryHistory",
                view_mc,
            )
            self.assertIn(
                "Toybox has :ActivityMonitor && Toybox.ActivityMonitor has :getInfo",
                view_mc,
            )
            self.assertIn("_drawOutlineText", view_mc)
            self.assertEqual(
                set(GARMIN_DEVICES[d]["bucket"] for d in diag["target_devices"]),
                set(GARMIN_RESOLUTION_BUCKETS.keys()),
            )
            self.assertIn("requiresBurnInProtection", view_mc)
            # In AOD branch, :ss is stripped and second hand is never drawn
            aod_section = view_mc.split("if (_isSleeping) {", 1)[1].split("} else {", 1)[0]
            self.assertNotIn("clockTime.sec", aod_section)
            self.assertIn("dc.drawLine", aod_section)

    def test_analog_only_face_omits_fonts_xml_and_rez_fonts(self):
        art_id = self.upload_artwork()
        cff = make_garmin_analog_only_cff(art_id)
        rev = self.create_garmin_revision(cff)
        assets = {"dial": Asset.objects.get(public_id=art_id)}
        build = Build(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            target_format="garmin_prg",
            signing_mode="debug",
            target_devices=["fenix847mm"],
            version_name="1.0.0",
            version_code=1,
        )

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            GarminCiqEmitter().emit(build, rev, assets, out)

            self.assertFalse((out / "resources-round-454x454" / "fonts").exists())
            view_mc = (out / "source" / "CoowatchView.mc").read_text(encoding="utf-8")
            self.assertNotIn("Rez.Fonts", view_mc)
            manifest_txt = (out / "manifest.xml").read_text(encoding="utf-8")
            self.assertNotIn("SensorHistory", manifest_txt)

    def test_memory_budget_warning_and_blocking_error(self):
        art_id = self.upload_artwork()
        asset_obj = Asset.objects.get(public_id=art_id)

        # 1. Warning zone: 0.85 < ratio <= 0.95 on 96 KB devices (venu2plus / fr165)
        warn_cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "garmin-round-454",
            "theme": "tide",
            "aod": {"enabled": True, "maxOnPixelRatio": 0.10, "pixelShift": True},
            "layers": [
                {
                    "id": "img1",
                    "type": "image",
                    "anchor": [0.5, 0.5],
                    "asset": art_id,
                    "fit": "cover",
                    "crop": [0, 0, 1, 1],
                    "size": 1.0,
                    "aodVisible": False,
                },
                {
                    "id": "img2",
                    "type": "image",
                    "anchor": [0.5, 0.5],
                    "asset": art_id,
                    "fit": "contain",
                    "crop": [0, 0, 1, 1],
                    "size": 0.72,
                    "aodVisible": False,
                },
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.3],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                    "size": 0.15,
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
            ],
        }
        warn_rev = self.create_garmin_revision(warn_cff)
        warn_assets = {"img1": asset_obj, "img2": asset_obj}
        standalone_diag = estimate_garmin_memory(
            warn_rev, warn_assets, target_devices=["venu2plus", "fenix847mm"]
        )
        self.assertEqual(standalone_diag["venu2plus"]["status"], "warning")
        self.assertEqual(standalone_diag["fenix847mm"]["status"], "ok")

        warn_build = Build(
            project=self.project,
            author=self.owner,
            variant=warn_rev.variant,
            revision=warn_rev,
            target_format="garmin_iq",
            signing_mode="debug",
            target_devices=["venu2plus", "fenix847mm"],
            version_name="1.0.1",
            version_code=1,
        )
        with tempfile.TemporaryDirectory() as tmp:
            diag = GarminCiqEmitter().emit(warn_build, warn_rev, warn_assets, Path(tmp))
            self.assertEqual(diag["devices"], standalone_diag)
            self.assertTrue(any("venu2plus" in w for w in diag["warnings"]))

        # 2. Blocking error: > 0.95 on target device stops compilation before monkeybrains.jar
        heavy_cff = {
            **warn_cff,
            "layers": [
                {
                    "id": f"big_{i}",
                    "type": "image",
                    "anchor": [0.5, 0.5],
                    "asset": art_id,
                    "fit": "cover",
                    "crop": [0, 0, 1, 1],
                    "size": 1.5,
                    "aodVisible": False,
                }
                for i in range(3)
            ]
            + [
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.3],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                    "size": 0.15,
                    "aodVisible": True,
                }
            ],
        }
        heavy_rev = self.create_garmin_revision(heavy_cff)
        created = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(heavy_rev.public_id),
                "target_format": "garmin_iq",
                "signing_mode": "debug",
            },
            expected=202,
        )
        mock_cli = MockMonkeybrainsCli()
        with patch("apps.compiler.services.subprocess.run", side_effect=mock_cli):
            call_command("worker", "--once", "--queue=compile")

        self.assertEqual(mock_cli.calls, [])
        failed_build = Build.objects.get(public_id=created["id"])
        self.assertEqual(failed_build.task.state, "failed")
        self.assertEqual(failed_build.diagnostics.get("error"), "memory_budget_exceeded")
        self.assertIsNone(failed_build.artifact)

    def test_aod_on_pixel_ratio_cap_blocks_above_10_percent_and_warns_above_target(self):
        bright_art = self.upload_artwork(raw=make_png((255, 255, 255, 255), size=(454, 454)))
        bright_cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "garmin-round-454",
            "theme": "tide",
            "aod": {"enabled": True, "maxOnPixelRatio": 0.10, "pixelShift": True},
            "layers": [
                {
                    "id": "bright_bg",
                    "type": "image",
                    "anchor": [0.5, 0.5],
                    "asset": bright_art,
                    "fit": "cover",
                    "crop": [0, 0, 1, 1],
                    "size": 1.0,
                    "aodVisible": True,
                    "aodStyle": "keep",
                },
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.3],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                    "size": 0.14,
                    "aodVisible": True,
                },
            ],
        }
        bright_rev = self.create_garmin_revision(bright_cff)
        b = Build(
            project=self.project,
            author=self.owner,
            variant=bright_rev.variant,
            revision=bright_rev,
            target_format="garmin_prg",
            signing_mode="debug",
            target_devices=["fenix847mm"],
            version_name="1.0.0",
            version_code=1,
        )
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(BuildError) as ctx:
                GarminCiqEmitter().emit(
                    b,
                    bright_rev,
                    {"bright_bg": Asset.objects.get(public_id=bright_art)},
                    Path(tmp),
                )
            self.assertEqual(ctx.exception.code, "aod_on_pixel_ratio_exceeded")
            self.assertGreater(ctx.exception.diagnostics["aod_on_pixel_ratio"], 0.10)

        # Target warning when maxOnPixelRatio < ratio <= 0.10
        warn_aod_cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "garmin-round-454",
            "theme": "tide",
            "aod": {"enabled": True, "maxOnPixelRatio": 0.01, "pixelShift": True},
            "layers": [
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.35],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                    "size": 0.18,
                    "aodVisible": True,
                    "aodStyle": "keep",
                }
            ],
        }
        warn_aod_rev = self.create_garmin_revision(warn_aod_cff)
        b_warn = Build(
            project=self.project,
            author=self.owner,
            variant=warn_aod_rev.variant,
            revision=warn_aod_rev,
            target_format="garmin_prg",
            signing_mode="debug",
            target_devices=["fenix847mm"],
            version_name="1.0.0",
            version_code=1,
        )
        with tempfile.TemporaryDirectory() as tmp:
            diag = GarminCiqEmitter().emit(b_warn, warn_aod_rev, {}, Path(tmp))
            self.assertGreater(diag["aod_on_pixel_ratio"], 0.01)
            self.assertLessEqual(diag["aod_on_pixel_ratio"], 0.10)
            self.assertTrue(
                any("maxOnPixelRatio" in w for w in diag["warnings"]), diag["warnings"]
            )

    def test_compile_pipeline_prg_iq_and_signing_key_security(self):
        art_id = self.upload_artwork(commercial=True)
        cff = make_garmin_all_components_cff(art_id, image_size=0.5)
        rev = self.create_garmin_revision(cff, main=True)
        non_main = self.create_garmin_revision(cff, main=False)

        # Validation guards
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "garmin_iq",
                "signing_mode": "platform_push",
            },
            expected=400,
        )
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "garmin_prg",
                "signing_mode": "platform_store",
            },
            expected=400,
        )
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "garmin_prg",
                "signing_mode": "debug",
                "register_release": True,
            },
            expected=400,
        )
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "garmin_prg",
                "target_devices": ["fenix847mm", "venu3"],
            },
            expected=400,
        )
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "garmin_iq",
                "target_devices": [],
            },
            expected=400,
        )
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "garmin_iq",
                "target_devices": ["unknown_watch"],
            },
            expected=400,
        )
        self.post(
            self.collab,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "garmin_iq",
                "signing_mode": "platform_store",
            },
            expected=403,
        )
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(non_main.public_id),
                "target_format": "garmin_iq",
                "signing_mode": "platform_store",
            },
            expected=400,
        )
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
            },
            expected=400,
        )

        # 1. Debug .prg build with ephemeral 4096-bit RSA DER key
        prg_created = self.post(
            self.collab,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "garmin_prg",
                "signing_mode": "debug",
            },
            expected=202,
        )
        self.assertEqual(prg_created["target_devices"], ["fenix847mm"])
        self.assertFalse(prg_created["register_release"])

        fake_prg = MockMonkeybrainsCli()
        with (
            override_settings(GARMIN_DEBUG_KEY_DER_B64=""),
            patch("apps.compiler.services.subprocess.run", side_effect=fake_prg),
        ):
            call_command("worker", "--once", "--queue=compile")

        prg_detail = self.clients[self.collab].get(
            f"/api/v1/builds/{prg_created['id']}"
        ).json()
        self.assertEqual(prg_detail["state"], "done")
        self.assertIsNotNone(prg_detail["artifact"])
        self.assertIsNone(prg_detail["release"])
        self.assertEqual(Asset.objects.get(public_id=prg_detail["artifact"]).kind, "garmin")
        self.assertEqual(fake_prg.seen_key_modes, [0o600])
        loaded_key = serialization.load_der_private_key(
            fake_prg.seen_key_bytes[0], password=None
        )
        self.assertIsInstance(loaded_key, rsa.RSAPrivateKey)
        self.assertEqual(loaded_key.key_size, 4096)
        self.assertIn("-d", fake_prg.calls[0][0])
        self.assertNotIn("-e", fake_prg.calls[0][0])
        for sb in fake_prg.seen_sandboxes:
            self.assertFalse(sb.exists())

        dl_prg = self.clients[self.collab].get(
            f"/api/v1/builds/{prg_created['id']}/download"
        )
        self.assertEqual(dl_prg.status_code, 200)
        self.assertEqual(dl_prg["Content-Type"], "application/octet-stream")
        self.assertIn(".prg", dl_prg["Content-Disposition"])
        self.assertEqual(
            hashlib.sha256(dl_prg.content).hexdigest(),
            Asset.objects.get(public_id=prg_detail["artifact"]).digest,
        )

        # 2. Platform Store .iq build auto-registers Release(platform="garmin", publisher="Coowatch", region="GLOBAL")
        iq_created = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "garmin_iq",
                "signing_mode": "platform_store",
                "version_name": "2.0.0",
            },
            expected=202,
        )
        self.assertEqual(iq_created["target_devices"], list(GARMIN_DEVICES.keys()))
        self.assertTrue(iq_created["register_release"])

        dev_key_b64 = base64.b64encode(b"GARMIN_STORE_DEVELOPER_KEY_DER").decode()
        fake_iq = MockMonkeybrainsCli()
        with (
            override_settings(GARMIN_DEVELOPER_KEY_DER_B64=dev_key_b64),
            patch("apps.compiler.services.subprocess.run", side_effect=fake_iq),
        ):
            call_command("worker", "--once", "--queue=compile")

        iq_detail = self.clients[self.owner].get(
            f"/api/v1/builds/{iq_created['id']}"
        ).json()
        self.assertEqual(iq_detail["state"], "done")
        self.assertIsNotNone(iq_detail["release"])
        rel = Release.objects.get(public_id=iq_detail["release"])
        self.assertEqual(rel.platform, "garmin")
        self.assertEqual(rel.publisher, "Coowatch")
        self.assertEqual(rel.region, "GLOBAL")
        self.assertEqual(rel.version, "2.0.0")
        self.assertIn("-e", fake_iq.calls[0][0])
        self.assertEqual(fake_iq.seen_key_modes, [0o600])

        # Non-owner cannot download platform_store .iq; owner can
        self.assertEqual(
            self.clients[self.collab]
            .get(f"/api/v1/builds/{iq_created['id']}/download")
            .status_code,
            403,
        )
        dl_iq = self.clients[self.owner].get(
            f"/api/v1/builds/{iq_created['id']}/download"
        )
        self.assertEqual(dl_iq.status_code, 200)
        self.assertIn(".iq", dl_iq["Content-Disposition"])
        self.assertTrue(dl_iq.content.startswith(b"PK\x03\x04"))

        # 3. Missing developer key & secret scrubbing on monkeybrains failure
        iq_missing = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "garmin_iq",
                "signing_mode": "platform_store",
                "version_name": "2.0.1",
            },
            expected=202,
        )
        with override_settings(GARMIN_DEVELOPER_KEY_DER_B64=""):
            call_command("worker", "--once", "--queue=compile")
        b_miss = Build.objects.get(public_id=iq_missing["id"])
        self.assertEqual(b_miss.task.state, "failed")
        self.assertEqual(b_miss.diagnostics.get("error"), "missing_garmin_developer_key")

        iq_fail = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "garmin_iq",
                "signing_mode": "platform_store",
                "version_name": "2.0.2",
            },
            expected=202,
        )
        secret_b64 = base64.b64encode(b"TOP_SECRET_GARMIN_KEY_BYTES").decode()
        fake_fail = MockMonkeybrainsCli(
            fail_returncode=1,
            fail_stderr=f"ERROR: bad key {secret_b64}",
        )
        with (
            override_settings(GARMIN_DEVELOPER_KEY_DER_B64=secret_b64),
            patch("apps.compiler.services.subprocess.run", side_effect=fake_fail),
        ):
            call_command("worker", "--once", "--queue=compile")
        b_fail = Build.objects.get(public_id=iq_fail["id"])
        self.assertEqual(b_fail.task.state, "failed")
        self.assertEqual(b_fail.diagnostics.get("error"), "monkeybrains_failed")
        self.assertNotIn(secret_b64, json.dumps(b_fail.diagnostics))

    def test_inspection_runs_garmin_memory_and_aod_diagnostics(self):
        art_id = self.upload_artwork(commercial=True)
        cff = make_garmin_all_components_cff(art_id, image_size=0.45)
        rev = self.create_garmin_revision(cff, main=True)

        # Build an .iq release first via mocked CLI
        created = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "garmin_iq",
                "signing_mode": "platform_store",
                "version_name": "3.0.0",
            },
            expected=202,
        )
        dev_key_b64 = base64.b64encode(b"GARMIN_STORE_KEY").decode()
        with (
            override_settings(GARMIN_DEVELOPER_KEY_DER_B64=dev_key_b64),
            patch(
                "apps.compiler.services.subprocess.run",
                side_effect=MockMonkeybrainsCli(),
            ),
        ):
            call_command("worker", "--once", "--queue=compile")

        build = Build.objects.get(public_id=created["id"])
        rel = build.release

        # Upload device test photo
        photo_raw = make_jpeg_with_exif((300, 300), (10, 40, 80))
        photo_entry = self.post(
            self.owner,
            "assets/uploads",
            {
                "project": str(self.project.public_id),
                "kind": "photo",
                "size": len(photo_raw),
            },
        )
        self.clients[self.owner].put(
            photo_entry["url"], photo_raw, content_type="application/octet-stream"
        )
        self.post(self.owner, f"assets/{photo_entry['id']}/complete", {}, expected=202)
        self.assertTrue(process_one())
        photo_asset = Asset.objects.get(public_id=photo_entry["id"])

        DeviceTest.objects.create(
            release=rel,
            author=self.owner,
            photo=photo_asset,
            device="Garmin fenix 8 47mm",
            watch_os="CIQ 5.0",
            result="pass",
            notes="Verified active and AOD",
            tested_at=now(),
        )
        task = Task.objects.create(
            project=self.project,
            author=self.owner,
            kind="check",
            payload={
                "price_minor": 299,
                "currency": "USD",
                "region": "GLOBAL",
                "publisher": "Coowatch",
            },
        )
        check = Inspection.objects.create(task=task, release=rel, revision=rev)
        res = run_inspect(check)
        self.assertEqual(res["blocks"], [])
        self.assertIn("diagnostics", res)
        self.assertIn("aod_on_pixel_ratio", res["diagnostics"])
        self.assertLessEqual(res["diagnostics"]["aod_on_pixel_ratio"], 0.10)
        self.assertEqual(
            set(res["diagnostics"]["devices"].keys()), set(GARMIN_DEVICES.keys())
        )

        # Now inspect a revision with excessive memory & AOD > 10%
        bright_art = self.upload_artwork(
            raw=make_png((255, 255, 255, 255), size=(454, 454)), commercial=True
        )
        bad_cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "garmin-round-454",
            "theme": "tide",
            "aod": {"enabled": True, "maxOnPixelRatio": 0.10},
            "layers": [
                {
                    "id": f"bg_{i}",
                    "type": "image",
                    "anchor": [0.5, 0.5],
                    "asset": bright_art,
                    "fit": "cover",
                    "crop": [0, 0, 1, 1],
                    "size": 1.4,
                    "aodVisible": True,
                    "aodStyle": "keep",
                }
                for i in range(3)
            ]
            + [
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.3],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                    "size": 0.15,
                    "aodVisible": True,
                }
            ],
        }
        bad_rev = self.create_garmin_revision(bad_cff, main=True)
        rel.revision = bad_rev
        rel.save(update_fields=["revision"])
        bad_task = Task.objects.create(
            project=self.project,
            author=self.owner,
            kind="check",
            payload={
                "price_minor": 0,
                "currency": "USD",
                "region": "GLOBAL",
                "publisher": "Coowatch",
            },
        )
        bad_check = Inspection.objects.create(task=bad_task, release=rel, revision=bad_rev)
        bad_res = run_inspect(bad_check)
        self.assertTrue(
            any("AOD lit-pixel ratio" in b for b in bad_res["blocks"]), bad_res["blocks"]
        )
        self.assertTrue(
            any("memory budget exceeded" in b for b in bad_res["blocks"]),
            bad_res["blocks"],
        )
        self.assertGreater(bad_res["diagnostics"]["aod_on_pixel_ratio"], 0.10)
        self.assertEqual(bad_res["diagnostics"]["devices"]["fr165"]["status"], "error")

    def test_cross_bucket_font_ids_stay_consistent_when_pixel_sizes_collide(self):
        cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "garmin-round-454",
            "theme": "tide",
            "aod": {"enabled": True, "maxOnPixelRatio": 0.10, "pixelShift": True},
            "layers": [
                {
                    "id": "day",
                    "type": "date",
                    "anchor": [0.5, 0.2],
                    "format": "dd",
                    "color": "#FFFFFF",
                    "size": 0.060,
                    "aodVisible": False,
                },
                {
                    "id": "steps_metric",
                    "type": "metric",
                    "anchor": [0.5, 0.72],
                    "binding": "steps",
                    "color": "#E2E8F0",
                    "size": 0.061,
                    "aodVisible": False,
                },
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.45],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                    "size": 0.170,
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
            ],
        }
        rev = self.create_garmin_revision(cff)
        build = Build(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            target_format="garmin_iq",
            signing_mode="debug",
            target_devices=["fr165", "fenix847mm"],
            version_name="1.0.0",
            version_code=1,
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            GarminCiqEmitter().emit(build, rev, {}, out)

            view_mc = (out / "source" / "CoowatchView.mc").read_text(encoding="utf-8")
            import re

            mc_font_ids = sorted(set(re.findall(r"Rez\.Fonts\.(font_\d+)", view_mc)))
            self.assertEqual(mc_font_ids, ["font_0", "font_1", "font_2"])

            for bucket in ("round-390x390", "round-454x454"):
                fonts_xml = ET.parse(out / f"resources-{bucket}" / "fonts" / "fonts.xml").getroot()
                bucket_ids = [el.attrib["id"] for el in fonts_xml.findall("font")]
                self.assertEqual(bucket_ids, ["font_0", "font_1", "font_2"])
                for fid in mc_font_ids:
                    self.assertTrue(
                        (out / f"resources-{bucket}" / "fonts" / f"{fid}.fnt").exists()
                    )

    def test_arc_360_sweep_emits_draw_circle_instead_of_degenerate_draw_arc(self):
        cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "garmin-round-454",
            "theme": "tide",
            "aod": {"enabled": True, "maxOnPixelRatio": 0.10, "pixelShift": True},
            "layers": [
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.5],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                    "size": 0.15,
                    "aodVisible": True,
                },
                {
                    "id": "full_cw_ring",
                    "type": "arc",
                    "anchor": [0.5, 0.5],
                    "binding": "battery_pct",
                    "radius": 0.44,
                    "stroke": 0.02,
                    "startAngle": -45,
                    "sweepAngle": 360,
                    "color": "#22C55E",
                    "trackColor": "#1E293B",
                    "aodVisible": False,
                },
                {
                    "id": "full_ccw_ring",
                    "type": "arc",
                    "anchor": [0.5, 0.5],
                    "binding": "steps",
                    "radius": 0.38,
                    "stroke": 0.02,
                    "startAngle": 90,
                    "sweepAngle": -360,
                    "color": "#38BDF8",
                    "trackColor": "#334155",
                    "aodVisible": False,
                },
            ],
        }
        rev = self.create_garmin_revision(cff)
        build = Build(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            target_format="garmin_prg",
            signing_mode="debug",
            target_devices=["fenix847mm"],
            version_name="1.0.0",
            version_code=1,
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            GarminCiqEmitter().emit(build, rev, {}, out)
            view_mc = (out / "source" / "CoowatchView.mc").read_text(encoding="utf-8")

            # Track for 360/-360 sweeps uses drawCircle, never drawArc with start == end
            self.assertIn("dc.drawCircle(acx_1, acy_1, ar_1);", view_mc)
            self.assertIn("dc.drawCircle(acx_2, acy_2, ar_2);", view_mc)
            self.assertNotIn("135, 135)", view_mc)
            self.assertNotIn("0, 0)", view_mc)
            # Runtime foreground checks full sweep -> drawCircle, partial sweep -> drawArc
            self.assertIn("absFgSweep_1 >= 360.0", view_mc)
            self.assertIn("dc.drawArc(acx_1, acy_1, ar_1, Graphics.ARC_CLOCKWISE, 135, fgEnd_1);", view_mc)
            self.assertIn("dc.drawArc(acx_2, acy_2, ar_2, Graphics.ARC_COUNTER_CLOCKWISE, 0, fgEnd_2);", view_mc)
