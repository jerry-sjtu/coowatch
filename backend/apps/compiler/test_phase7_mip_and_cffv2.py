import base64
import io
import json
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest.mock import patch

from allauth.socialaccount.models import SocialAccount
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils.timezone import now
from PIL import Image
from rest_framework.exceptions import ValidationError

from apps.accounts.models import Admission, User
from apps.assets.models import Asset
from apps.assets.services import process_one
from apps.projects.models import Member, Project
from apps.releases.models import DeviceTest, Release
from apps.studio.design import canonical, sha
from apps.studio.models import Inspection, Reference, Revision, Task, Variant
from apps.studio.signing import inspect as run_inspect

from .expr import compile_expression_garmin, compile_expression_wearos
from .garmin import (
    GARMIN_DEVICES,
    GARMIN_RESOLUTION_BUCKETS,
    GarminCiqEmitter,
    IQ_NS,
    estimate_garmin_memory,
    quantize_for_mip,
)
from .models import Build
from .toolchain import MockCompilerToolchain, detect_toolchains
from .wearos import BuildError, WearOsWffEmitter


def _make_gradient_rgba(size=(180, 180), *, transparent_border=True):
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    px = img.load()
    w, h = size
    for y in range(h):
        for x in range(w):
            if transparent_border and (x < 10 or y < 10 or x >= w - 10 or y >= h - 10):
                px[x, y] = (0, 0, 0, 0)
            else:
                px[x, y] = (
                    (x * 255) // max(1, w - 1),
                    (y * 255) // max(1, h - 1),
                    ((x + y) * 127) // max(1, w + h - 2),
                    255,
                )
    return img


def _png_bytes(img):
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _solid_png(color=(30, 144, 255, 255), size=(240, 240)):
    return _png_bytes(Image.new("RGBA", size, color))


class ExpressionCompilerTests(TestCase):
    def test_compile_expression_wearos_and_garmin_valid_and_fallbacks(self):
        w_warnings = []
        w_expr = compile_expression_wearos(
            "clamp(round(steps / 100), 0, 100) + abs(weather_temp)",
            layer_id="expr_m",
            warnings=w_warnings,
        )
        self.assertIn("[STEP_COUNT]", w_expr)
        self.assertIn("[WEATHER.TEMPERATURE]", w_expr)
        self.assertIn("clamp(", w_expr)
        self.assertIn("round(", w_expr)
        self.assertIn("abs(", w_expr)
        self.assertEqual(w_warnings, [])

        bb_warnings = []
        bb_expr = compile_expression_wearos(
            "max(body_battery, 10) + min(hour, 12)",
            fallback="battery_pct",
            layer_id="bb_expr",
            warnings=bb_warnings,
        )
        self.assertIn("[BATTERY_PERCENT]", bb_expr)
        self.assertIn("[HOUR_0_23]", bb_expr)
        self.assertNotIn("max(", bb_expr)
        self.assertNotIn("min(", bb_expr)
        self.assertIn(" > ", bb_expr)
        self.assertIn(" < ", bb_expr)
        self.assertTrue(any("body_battery" in w for w in bb_warnings))

        # Dynamic denominator emits zero guard
        dyn_expr = compile_expression_wearos("steps / max(1, minute)")
        self.assertIn("== 0 ? 0 :", dyn_expr)

        g_warnings = []
        g_expr, used_vars = compile_expression_garmin(
            "clamp(body_battery * 2 / (minute + 1), 0, 100) + (day % 7)",
            fallback="battery_pct",
            layer_id="g_bb",
            warnings=g_warnings,
        )
        self.assertEqual(used_vars, {"body_battery", "minute", "day"})
        self.assertIn("_exprClamp(", g_expr)
        self.assertIn("_safeDiv(", g_expr)
        self.assertIn("_safeMod(", g_expr)
        self.assertIn("_readExprVar(:body_battery, :battery_pct)", g_expr)
        self.assertTrue(any("body_battery" in w for w in g_warnings))

    def test_compile_expression_rejects_disallowed_syntax(self):
        for bad in ("__import__('os')", "steps / 0", "unknown_var + 1", "eval(1)"):
            with self.assertRaises(ValidationError):
                compile_expression_wearos(bad)
            with self.assertRaises(ValidationError):
                compile_expression_garmin(bad)


@override_settings(
    S3_BUCKET="",
    SECURE_SSL_REDIRECT=False,
    PILOT_ENABLED={"huawei", "apple", "wearos", "garmin"},
    COMPILER_ENABLED=True,
    COMPILER_VERSION="wff-ciq-phase7-v1",
)
class Phase7MipAndCffV2Tests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(override_settings(PRIVATE_ROOT=Path(tmp.name)))

        self.owner = User.objects.create_user(username="p7_owner", first_name="Owner")
        self.collab = User.objects.create_user(username="p7_collab", first_name="Collab")
        self.clients = {}
        for idx, u in enumerate((self.owner, self.collab), start=1):
            ident = SocialAccount.objects.create(
                user=u, provider="github", uid=f"p7-gh-{idx}"
            )
            Admission.objects.create(
                provider="github",
                uid=f"p7-gh-{idx}",
                bound_user=u,
                display_name=u.first_name,
            )
            c = Client()
            c.force_login(u)
            s = c.session
            s["identity"] = ident.pk
            s.save()
            self.clients[u] = c

        resp = self.post(self.owner, "projects", {"name": "Phase7 Studio"})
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
        raw = raw or _png_bytes(_make_gradient_rgba())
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
                "proof": "Phase 7 artwork",
                "region": "*",
            },
        )
        return entry["id"]

    def create_revision(self, platform, cff, *, main=True):
        variant, _ = Variant.objects.get_or_create(
            project=self.project, platform=platform
        )
        variant.seq += 1
        raw = canonical(cff)
        rev = Revision.objects.create(
            variant=variant,
            seq=variant.seq,
            author=self.owner,
            cff=cff,
            digest=sha(raw),
            note=f"{platform} p7 rev",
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
            elif layer["type"] == "animation":
                for fi, fuid in enumerate(layer["frames"]):
                    asset = Asset.objects.get(public_id=fuid)
                    Reference.objects.create(
                        revision=rev, asset=asset, layer=f"{layer['id']}#{fi}"
                    )
        return rev

    def test_quantize_for_mip_64_and_16_colors_dithering_and_transparency(self):
        grad = _make_gradient_rgba((120, 120), transparent_border=True)
        grad.info["exif"] = b"Exif\x00\x00should-be-stripped"

        png_64_dither = quantize_for_mip(grad, colors=64, dither=True)
        png_64_nodither = quantize_for_mip(grad, colors=64, dither=False)
        png_16_dither = quantize_for_mip(grad, colors=16, dither=True)

        self.assertNotIn(b"should-be-stripped", png_64_dither)
        self.assertNotIn(b"should-be-stripped", png_16_dither)
        self.assertNotEqual(png_64_dither, png_64_nodither)

        for raw_bytes, max_colors in ((png_64_dither, 64), (png_16_dither, 16)):
            with Image.open(io.BytesIO(raw_bytes)) as out:
                self.assertEqual(out.mode, "P")
                self.assertIn("transparency", out.info)
                used_indices = set(out.getdata())
                self.assertLessEqual(len(used_indices), max_colors)
                rgba = out.convert("RGBA")
                # Border pixel stays transparent
                self.assertEqual(rgba.getpixel((0, 0))[3], 0)
                # Center pixel stays opaque
                self.assertEqual(rgba.getpixel((60, 60))[3], 255)

    def test_garmin_mip_low_memory_buckets_jungle_and_burnin_sleep(self):
        art1 = self.upload_artwork(
            _png_bytes(_make_gradient_rgba((260, 260), transparent_border=False))
        )
        art2 = self.upload_artwork(_solid_png((200, 90, 40, 255), (260, 260)))
        f0 = self.upload_artwork(_solid_png((10, 200, 100, 255), (160, 160)))
        f1 = self.upload_artwork(_solid_png((200, 200, 10, 255), (160, 160)))
        f2 = self.upload_artwork(_solid_png((200, 50, 200, 255), (160, 160)))

        # Heavy design: 2 large images + 3-frame animation + metrics -> exceeds 0.85 on fr255 & fr55, fits fenix7 & fr955
        cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "garmin-round-454",
            "theme": "tide",
            "aod": {"enabled": True, "maxOnPixelRatio": 0.10, "pixelShift": True},
            "layers": [
                {
                    "id": "huge_bg",
                    "type": "image",
                    "anchor": [0.5, 0.5],
                    "asset": art1,
                    "fit": "cover",
                    "crop": [0, 0, 1, 1],
                    "size": 0.8,
                    "aodVisible": False,
                },
                {
                    "id": "overlay_img",
                    "type": "image",
                    "anchor": [0.5, 0.5],
                    "asset": art2,
                    "fit": "contain",
                    "crop": [0, 0, 1, 1],
                    "size": 0.65,
                    "aodVisible": False,
                },
                {
                    "id": "pulse_anim",
                    "type": "animation",
                    "anchor": [0.5, 0.72],
                    "frames": [f0, f1, f2],
                    "fps": 4,
                    "loop": True,
                    "size": 0.45,
                    "fit": "contain",
                    "aodVisible": False,
                },
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.28],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                    "size": 0.15,
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
                {
                    "id": "day",
                    "type": "date",
                    "anchor": [0.5, 0.48],
                    "format": "EEE dd",
                    "color": "#E2E8F0",
                    "size": 0.055,
                    "aodVisible": True,
                },
                {
                    "id": "steps_m",
                    "type": "metric",
                    "anchor": [0.5, 0.86],
                    "binding": "steps",
                    "color": "#38BDF8",
                    "size": 0.05,
                    "aodVisible": False,
                },
            ],
        }
        rev = self.create_revision("garmin", cff)
        assets = {
            "huge_bg": Asset.objects.get(public_id=art1),
            "overlay_img": Asset.objects.get(public_id=art2),
            "pulse_anim#0": Asset.objects.get(public_id=f0),
            "pulse_anim#1": Asset.objects.get(public_id=f1),
            "pulse_anim#2": Asset.objects.get(public_id=f2),
        }
        build = Build(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            target_format="garmin_iq",
            signing_mode="debug",
            target_devices=["fenix7", "fr955", "fr255", "fr55"],
            version_name="1.0.0",
            version_code=1,
        )

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            diag = GarminCiqEmitter().emit(build, rev, assets, out)

            self.assertEqual(
                set(diag["devices"].keys()), {"fenix7", "fr955", "fr255", "fr55"}
            )
            # fenix7 and fr955 stay standard 64-color
            for std_dev in ("fenix7", "fr955"):
                self.assertFalse(diag["devices"][std_dev]["low_memory_mode"])
                self.assertEqual(diag["devices"][std_dev]["palette_colors"], 64)
                self.assertTrue(diag["devices"][std_dev]["dither"])
                self.assertEqual(diag["devices"][std_dev]["screen_type"], "mip")
                self.assertEqual(diag["devices"][std_dev]["status"], "ok")

            # fr255 (shared bucket round-260x260) and fr55 (dedicated round-208x208) enter low-memory mode
            self.assertTrue(diag["devices"]["fr255"]["low_memory_mode"])
            self.assertEqual(diag["devices"]["fr255"]["palette_colors"], 16)
            self.assertTrue(diag["devices"]["fr55"]["low_memory_mode"])
            self.assertEqual(diag["devices"]["fr55"]["palette_colors"], 16)
            self.assertIn("huge_bg", diag["devices"]["fr55"]["disabled_layers"])
            self.assertTrue(
                any("Low-memory simplified rendering" in w for w in diag["warnings"])
            )

            # Standard bucket round-260x260 has theme_backdrop.png; lowmem bucket omits it
            std_260 = out / "resources-round-260x260" / "drawables"
            low_260 = out / "resources-round-260x260-lowmem" / "drawables"
            low_208 = out / "resources-round-208x208" / "drawables"
            self.assertTrue((std_260 / "theme_backdrop.png").exists())
            self.assertFalse((low_260 / "theme_backdrop.png").exists())
            self.assertFalse((low_208 / "theme_backdrop.png").exists())
            self.assertFalse((low_208 / "layer_0_huge_bg.png").exists())

            # Standard bucket has all 3 animation frames quantized at 64 colors
            for fi in range(3):
                self.assertTrue((std_260 / f"layer_2_pulse_anim_f{fi}.png").exists())

            # monkey.jungle overrides sourcePath directly for low-memory devices
            jungle = (out / "monkey.jungle").read_text(encoding="utf-8")
            self.assertIn("base.sourcePath = source;source-full", jungle)
            self.assertIn("fr255.sourcePath = source;source-lowmem", jungle)
            self.assertIn("fr55.sourcePath = source;source-lowmem", jungle)
            self.assertNotIn("$(fr255.sourcePath)", jungle)
            self.assertIn(
                "fenix7.resourcePath = $(fenix7.resourcePath);resources-round-260x260",
                jungle,
            )
            self.assertIn(
                "fr255.resourcePath = $(fr255.resourcePath);resources-round-260x260-lowmem",
                jungle,
            )
            self.assertIn(
                "fr55.resourcePath = $(fr55.resourcePath);resources-round-208x208",
                jungle,
            )

            # Mutually exclusive helper classes
            full_mc = (out / "source-full" / "CoowatchLayerHelper.mc").read_text(
                encoding="utf-8"
            )
            low_mc = (out / "source-lowmem" / "CoowatchLayerHelper.mc").read_text(
                encoding="utf-8"
            )
            self.assertIn("Rez.Drawables.theme_backdrop", full_mc)
            self.assertNotIn("Rez.Drawables.theme_backdrop", low_mc)
            self.assertNotIn("Rez.Drawables.layer_0_huge_bg", low_mc)

            # Burn-in protection check in CoowatchView.mc
            view_mc = (out / "source" / "CoowatchView.mc").read_text(encoding="utf-8")
            self.assertIn("System.getDeviceSettings()", view_mc)
            self.assertIn("requiresBurnInProtection", view_mc)

            # MockCompilerToolchain validates jungle, manifest, and no duplicate symbols
            res = MockCompilerToolchain()(
                [
                    "java",
                    "-jar",
                    "monkeybrains.jar",
                    "-e",
                    "-o",
                    str(out / "test.iq"),
                    "-f",
                    str(out / "monkey.jungle"),
                    "-y",
                    str(out / "manifest.xml"),
                    "-w",
                ]
            )
            self.assertEqual(res.returncode, 0, res.stderr)

        # Verify animation static frame-0 fallback when animation overflows fr55
        anim_cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "garmin-round-454",
            "theme": "tide",
            "aod": {"enabled": True, "maxOnPixelRatio": 0.10, "pixelShift": True},
            "layers": [
                {
                    "id": "anim8",
                    "type": "animation",
                    "anchor": [0.5, 0.5],
                    "frames": [f0, f1, f2, f0, f1, f2, f0, f1],
                    "fps": 6,
                    "loop": True,
                    "size": 0.85,
                    "fit": "contain",
                    "aodVisible": False,
                },
                cff["layers"][3],
                cff["layers"][4],
            ],
        }
        anim_rev = self.create_revision("garmin", anim_cff)
        anim_assets = {f"anim8#{i}": assets[f"pulse_anim#{i % 3}"] for i in range(8)}
        anim_build = Build(
            project=self.project,
            author=self.owner,
            variant=anim_rev.variant,
            revision=anim_rev,
            target_format="garmin_prg",
            signing_mode="debug",
            target_devices=["fr55"],
            version_name="1.0.1",
            version_code=2,
        )
        with tempfile.TemporaryDirectory() as tmp2:
            out2 = Path(tmp2)
            anim_diag = GarminCiqEmitter().emit(anim_build, anim_rev, anim_assets, out2)
            self.assertTrue(anim_diag["devices"]["fr55"]["low_memory_mode"])
            draw208 = out2 / "resources-round-208x208" / "drawables"
            self.assertTrue((draw208 / "layer_0_anim8_f0.png").exists())
            self.assertFalse((draw208 / "layer_0_anim8_f1.png").exists())

    def test_mip_extreme_memory_exceeded_fails_with_memory_budget_exceeded(self):
        # 16 text/metric layers with distinct font sizes -> exceeds 0.95 * 49152 on fr55 even without images
        layers = [
            {
                "id": "clock",
                "type": "time",
                "anchor": [0.5, 0.2],
                "format": "HH:mm",
                "color": "#FFFFFF",
                "size": 0.14,
                "aodVisible": True,
            }
        ] + [
            {
                "id": f"m_{i}",
                "type": "metric",
                "anchor": [0.5, 0.3 + i * 0.04],
                "binding": "steps",
                "color": "#FFFFFF",
                "size": round(0.03 + i * 0.005, 3),
                "aodVisible": False,
            }
            for i in range(15)
        ]
        cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "garmin-round-454",
            "theme": "tide",
            "aod": {"enabled": True, "maxOnPixelRatio": 0.10, "pixelShift": True},
            "layers": layers,
        }
        rev = self.create_revision("garmin", cff)
        build = Build(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            target_format="garmin_prg",
            signing_mode="debug",
            target_devices=["fr55"],
            version_name="1.0.0",
            version_code=1,
        )
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(BuildError) as ctx:
                GarminCiqEmitter().emit(build, rev, {}, Path(tmp))
            self.assertEqual(ctx.exception.code, "memory_budget_exceeded")
            self.assertGreater(ctx.exception.diagnostics["devices"]["fr55"]["ratio"], 0.95)

    def test_mip_only_skips_amoled_aod_10pct_cap_while_amoled_enforces_it(self):
        bright_art = self.upload_artwork(_solid_png((255, 255, 255, 255), (300, 300)))
        cff = {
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
                    "size": 0.85,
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
        rev = self.create_revision("garmin", cff)
        assets = {"bright_bg": Asset.objects.get(public_id=bright_art)}

        # MIP-only build passes despite >10% bright AOD image
        mip_build = Build(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            target_format="garmin_iq",
            signing_mode="debug",
            target_devices=["fenix7", "fr955"],
            version_name="1.0.0",
            version_code=1,
        )
        with tempfile.TemporaryDirectory() as tmp:
            diag = GarminCiqEmitter().emit(mip_build, rev, assets, Path(tmp))
            self.assertGreater(diag["aod_on_pixel_ratio"], 0.10)

        # signing.inspect() also skips 10% AOD block when release targets MIP-only
        with override_settings(COMPILER_TEST_DOUBLES=True):
            created = self.post(
                self.owner,
                f"{self.base}/builds",
                {
                    "revision": str(rev.public_id),
                    "target_format": "garmin_iq",
                    "signing_mode": "platform_store",
                    "target_devices": ["fenix7", "fr955"],
                    "version_name": "1.0.0",
                },
                expected=202,
            )
            der_b64 = base64.b64encode(b"MOCK_DEV_KEY").decode()
            with override_settings(GARMIN_DEVELOPER_KEY_DER_B64=der_b64):
                call_command("worker", "--once", "--queue=compile")

        build_obj = Build.objects.get(public_id=created["id"])
        self.assertEqual(build_obj.task.state, "done")
        rel = build_obj.release
        photo_id = self.upload_artwork(_solid_png((20, 40, 80, 255), (200, 200)))
        photo_asset = Asset.objects.get(public_id=photo_id)
        photo_asset.kind = "photo"
        photo_asset.save(update_fields=["kind"])
        DeviceTest.objects.create(
            release=rel,
            author=self.owner,
            photo=photo_asset,
            device="fenix7",
            watch_os="CIQ 4.2",
            result="pass",
            notes="MIP verified",
            tested_at=now(),
        )
        check_task = Task.objects.create(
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
        check = Inspection.objects.create(task=check_task, release=rel, revision=rev)
        res = run_inspect(check)
        self.assertEqual(res["blocks"], [])
        self.assertGreater(res["diagnostics"]["aod_on_pixel_ratio"], 0.10)

        # Mixed AMOLED + MIP target_devices DOES enforce the 10% AOD cap
        mixed_build = Build(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            target_format="garmin_iq",
            signing_mode="debug",
            target_devices=["fenix7", "fenix847mm"],
            version_name="1.0.1",
            version_code=2,
        )
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(BuildError) as ctx:
                GarminCiqEmitter().emit(mixed_build, rev, assets, Path(tmp))
            self.assertEqual(ctx.exception.code, "aod_on_pixel_ratio_exceeded")

    def test_wearos_and_garmin_cffv2_complication_animation_and_expression(self):
        f0 = self.upload_artwork(_solid_png((20, 200, 120, 255), (120, 120)))
        f1 = self.upload_artwork(_solid_png((40, 120, 240, 255), (120, 120)))
        f2 = self.upload_artwork(_solid_png((220, 100, 40, 255), (120, 120)))

        wearos_cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "wearos-round-450",
            "theme": "tide",
            "aod": {"enabled": True, "maxOnPixelRatio": 0.10, "pixelShift": True},
            "layers": [
                {
                    "id": "pulse",
                    "type": "animation",
                    "anchor": [0.5, 0.5],
                    "frames": [f0, f1, f2],
                    "fps": 6,
                    "loop": True,
                    "size": 0.3,
                    "fit": "contain",
                    "aodVisible": True,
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
                {
                    "id": "comp_bat",
                    "type": "complication",
                    "anchor": [0.3, 0.6],
                    "slotType": "SHORT_TEXT",
                    "supportedTypes": ["SHORT_TEXT", "RANGED_VALUE"],
                    "defaultProvider": "BATTERY",
                    "size": 0.18,
                    "color": "#FFFFFF",
                    "aodVisible": True,
                },
                {
                    "id": "comp_hr",
                    "type": "complication",
                    "anchor": [0.7, 0.6],
                    "slotType": "LONG_TEXT",
                    "supportedTypes": ["LONG_TEXT", "SHORT_TEXT"],
                    "defaultProvider": "HEART_RATE",
                    "size": 0.2,
                    "color": "#F472B6",
                    "label": "Pulse",
                    "aodVisible": False,
                },
                {
                    "id": "expr_metric",
                    "type": "metric",
                    "anchor": [0.5, 0.78],
                    "binding": "body_battery",
                    "fallback": "steps",
                    "expression": "clamp(round(body_battery + steps / 100), 0, 999)",
                    "template": "{value} pts",
                    "size": 0.05,
                    "color": "#4ADE80",
                    "aodVisible": False,
                },
                {
                    "id": "expr_arc",
                    "type": "arc",
                    "anchor": [0.5, 0.5],
                    "binding": "steps",
                    "expression": "min(steps, 10000)",
                    "radius": 0.44,
                    "stroke": 0.02,
                    "startAngle": -135,
                    "sweepAngle": 270,
                    "color": "#38BDF8",
                    "goal": 10000,
                    "aodVisible": False,
                },
            ],
        }
        w_rev = self.create_revision("wearos", wearos_cff)
        w_assets = {
            "pulse#0": Asset.objects.get(public_id=f0),
            "pulse#1": Asset.objects.get(public_id=f1),
            "pulse#2": Asset.objects.get(public_id=f2),
        }
        w_build = Build(
            project=self.project,
            author=self.owner,
            variant=w_rev.variant,
            revision=w_rev,
            target_format="wearos_wff_apk",
            signing_mode="debug",
            version_name="1.0.0",
            version_code=1,
            package_name="com.coowatch.watchface.p7",
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            w_diag = WearOsWffEmitter().emit(w_build, w_rev, w_assets, out)
            self.assertTrue(any("HEART_RATE" in w for w in w_diag["warnings"]))
            self.assertTrue(any("body_battery" in w for w in w_diag["warnings"]))
            self.assertTrue(any("animation" in w.lower() for w in w_diag["warnings"]))

            for fi in range(3):
                self.assertTrue(
                    (out / "res" / "drawable-nodpi" / f"layer_0_pulse_f{fi}.png").exists()
                )
            wf = ET.parse(out / "res" / "raw" / "watchface.xml").getroot()
            scene = wf.find("Scene")

            anim_el = scene.find("PartAnimatedImage")
            self.assertIsNotNone(anim_el)
            self.assertEqual(
                anim_el.find("AnimationController").attrib["play"], "ON_VISIBLE"
            )
            self.assertEqual(
                anim_el.find("AnimationController").attrib["repeatCount"], "-1"
            )
            seq_imgs = [el.attrib["resource"] for el in anim_el.findall("SequenceImage/Image")]
            self.assertEqual(
                seq_imgs, ["layer_0_pulse_f0", "layer_0_pulse_f1", "layer_0_pulse_f2"]
            )
            self.assertEqual(
                anim_el.find("Variant").attrib,
                {"mode": "AMBIENT", "target": "alpha", "value": "0"},
            )

            slots = scene.findall("ComplicationSlot")
            self.assertEqual(len(slots), 2)
            self.assertEqual([s.attrib["slotId"] for s in slots], ["0", "1"])
            self.assertEqual(
                slots[0].find("DefaultProviderPolicy").attrib["defaultSystemProvider"],
                "WATCH_BATTERY",
            )
            self.assertEqual(
                slots[1].find("DefaultProviderPolicy").attrib["defaultSystemProvider"],
                "EMPTY",
            )
            self.assertIsNotNone(slots[0].find("BoundingBox"))
            self.assertIn(
                "[COMPLICATION.TEXT]",
                ET.tostring(slots[0], encoding="unicode"),
            )
            self.assertIn(
                "[COMPLICATION.TITLE]",
                ET.tostring(slots[1], encoding="unicode"),
            )

            xml_txt = (out / "res" / "raw" / "watchface.xml").read_text(encoding="utf-8")
            self.assertIn("clamp(round(([STEP_COUNT] + ([STEP_COUNT] / 100))), 0, 999)", xml_txt)
            self.assertIn("(([STEP_COUNT]) &lt; (10000) ? ([STEP_COUNT]) : (10000))", xml_txt)

        # Duplicate explicit slotId raises BuildError
        dup_layers = [
            {**wearos_cff["layers"][2], "slotId": 2},
            {**wearos_cff["layers"][3], "slotId": 2},
            wearos_cff["layers"][1],
        ]
        with self.assertRaises(BuildError) as ctx:
            WearOsWffEmitter()._allocate_complication_slots(dup_layers, [])
        self.assertEqual(ctx.exception.code, "duplicate_complication_slot")

        # Garmin CFF v2 emitter: complication properties/settings, animation frames, expressions
        garmin_cff = {
            **wearos_cff,
            "target": "garmin-round-454",
            "layers": [
                {**wearos_cff["layers"][0], "aodVisible": False},
                wearos_cff["layers"][1],
                wearos_cff["layers"][2],
                wearos_cff["layers"][4],
                wearos_cff["layers"][5],
            ],
        }
        g_rev = self.create_revision("garmin", garmin_cff)
        g_build = Build(
            project=self.project,
            author=self.owner,
            variant=g_rev.variant,
            revision=g_rev,
            target_format="garmin_iq",
            signing_mode="debug",
            target_devices=["fenix7", "fenix847mm"],
            version_name="1.0.0",
            version_code=1,
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            g_diag = GarminCiqEmitter().emit(g_build, g_rev, w_assets, out)
            self.assertTrue(
                any("Garmin App Properties" in w for w in g_diag["warnings"])
            )
            props = out / "resources" / "settings" / "properties.xml"
            settings_xml = out / "resources" / "settings" / "settings.xml"
            self.assertTrue(props.exists())
            self.assertTrue(settings_xml.exists())
            self.assertIn("comp_comp_bat", props.read_text(encoding="utf-8"))

            view_mc = (out / "source" / "CoowatchView.mc").read_text(encoding="utf-8")
            helper_mc = (out / "source-full" / "CoowatchLayerHelper.mc").read_text(
                encoding="utf-8"
            )
            self.assertIn("Toybox.Application has :Properties", view_mc)
            self.assertIn("_readExprVar(:body_battery, :steps)", view_mc)
            self.assertIn("_safeDiv(", view_mc)
            self.assertIn("(sec * fps) % frameCount", helper_mc)

            manifest_txt = (out / "manifest.xml").read_text(encoding="utf-8")
            self.assertIn("SensorHistory", manifest_txt)

    def test_garmin_complication_hyphen_underscore_property_dedup(self):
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
                    "anchor": [0.5, 0.3],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                    "size": 0.14,
                    "aodVisible": True,
                },
                {
                    "id": "my-slot",
                    "type": "complication",
                    "anchor": [0.3, 0.65],
                    "slotType": "SHORT_TEXT",
                    "supportedTypes": ["SHORT_TEXT"],
                    "defaultProvider": "BATTERY",
                    "size": 0.16,
                    "color": "#FFFFFF",
                    "aodVisible": False,
                },
                {
                    "id": "my_slot",
                    "type": "complication",
                    "anchor": [0.7, 0.65],
                    "slotType": "SHORT_TEXT",
                    "supportedTypes": ["SHORT_TEXT"],
                    "defaultProvider": "STEP_COUNT",
                    "size": 0.16,
                    "color": "#FFFFFF",
                    "aodVisible": False,
                },
            ],
        }
        rev = self.create_revision("garmin", cff)
        build = Build(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            target_format="garmin_prg",
            signing_mode="debug",
            target_devices=["fenix7"],
            version_name="1.0.0",
            version_code=1,
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            GarminCiqEmitter().emit(build, rev, {}, out)
            props_root = ET.parse(
                out / "resources" / "settings" / "properties.xml"
            ).getroot()
            prop_ids = [el.attrib["id"] for el in props_root.findall("property")]
            self.assertEqual(len(prop_ids), 2)
            self.assertEqual(len(set(prop_ids)), 2)

            settings_root = ET.parse(
                out / "resources" / "settings" / "settings.xml"
            ).getroot()
            setting_keys = [
                el.attrib["propertyKey"] for el in settings_root.findall("setting")
            ]
            self.assertEqual(setting_keys, [f"@Properties.{pid}" for pid in prop_ids])

            strings_root = ET.parse(
                out / "resources" / "strings" / "strings.xml"
            ).getroot()
            string_ids = [el.attrib["id"] for el in strings_root.findall("string")]
            self.assertEqual(len(string_ids), len(set(string_ids)))

            view_mc = (out / "source" / "CoowatchView.mc").read_text(encoding="utf-8")
            self.assertIn("Application.Properties.getValue(propKey)", view_mc)
            for pid in prop_ids:
                self.assertIn(f'_readComplication("{pid}"', view_mc)

    def test_devices_endpoint_missing_toolchain_and_test_doubles(self):
        # Unauthenticated rejected
        anon = Client()
        self.assertIn(anon.get("/api/v1/compiler/devices").status_code, (401, 403))

        # Authenticated returns 16 devices, 7 buckets, toolchains status
        r = self.clients[self.owner].get("/api/v1/compiler/devices")
        self.assertEqual(r.status_code, 200)
        payload = r.json()
        self.assertEqual(len(payload["garmin_devices"]), 16)
        self.assertEqual(len(payload["garmin_buckets"]), 7)
        self.assertIn("toolchains", payload)
        self.assertEqual(payload["toolchains"], detect_toolchains())

        # Target devices max_length=32 allows all 16 Garmin devices
        g_cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "garmin-round-454",
            "theme": "tide",
            "aod": {"enabled": True, "maxOnPixelRatio": 0.10, "pixelShift": True},
            "layers": [
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.35],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                    "size": 0.14,
                    "aodVisible": True,
                }
            ],
        }
        g_rev = self.create_revision("garmin", g_cff)
        w_cff = {**g_cff, "target": "wearos-round-450"}
        w_rev = self.create_revision("wearos", w_cff)

        # 1. With COMPILER_TEST_DOUBLES=False and missing binaries -> missing_toolchain
        b_fail = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(w_rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "debug",
            },
            expected=202,
        )
        with (
            override_settings(COMPILER_TEST_DOUBLES=False, WEAROS_DEBUG_KEYSTORE_B64=""),
            patch("apps.compiler.services.subprocess.run", side_effect=FileNotFoundError),
        ):
            call_command("worker", "--once", "--queue=compile")
        b_fail_obj = Build.objects.get(public_id=b_fail["id"])
        self.assertEqual(b_fail_obj.task.state, "failed")
        self.assertEqual(b_fail_obj.diagnostics.get("error"), "missing_toolchain")

        # 2. With COMPILER_TEST_DOUBLES=True -> Wear OS APK, AAB, Garmin PRG, and 16-device Garmin IQ succeed
        with override_settings(COMPILER_TEST_DOUBLES=True, WEAROS_DEBUG_KEYSTORE_B64=""):
            w_apk = self.post(
                self.owner,
                f"{self.base}/builds",
                {
                    "revision": str(w_rev.public_id),
                    "target_format": "wearos_wff_apk",
                    "signing_mode": "debug",
                },
                expected=202,
            )
            with patch(
                "apps.compiler.services.subprocess.run", side_effect=FileNotFoundError
            ):
                call_command("worker", "--once", "--queue=compile")
            w_apk_detail = self.clients[self.owner].get(
                f"/api/v1/builds/{w_apk['id']}"
            ).json()
            self.assertEqual(w_apk_detail["state"], "done")
            self.assertTrue(w_apk_detail["validation_token"].startswith("tok_mock_"))

            g_iq = self.post(
                self.owner,
                f"{self.base}/builds",
                {
                    "revision": str(g_rev.public_id),
                    "target_format": "garmin_iq",
                    "signing_mode": "debug",
                    "target_devices": list(GARMIN_DEVICES.keys()),
                },
                expected=202,
            )
            with patch(
                "apps.compiler.services.subprocess.run", side_effect=FileNotFoundError
            ):
                call_command("worker", "--once", "--queue=compile")
            g_iq_detail = self.clients[self.owner].get(
                f"/api/v1/builds/{g_iq['id']}"
            ).json()
            self.assertEqual(g_iq_detail["state"], "done")
            self.assertEqual(len(g_iq_detail["target_devices"]), 16)
            dl = self.clients[self.owner].get(
                f"/api/v1/builds/{g_iq['id']}/download"
            )
            self.assertEqual(dl.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(dl.content), "r") as zf:
                names = set(zf.namelist())
                self.assertIn("manifest.xml", names)
                self.assertIn("fr255/watchface.prg", names)
                self.assertIn("fenix7/watchface.prg", names)
                self.assertIn("fr55/watchface.prg", names)
