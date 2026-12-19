import io
import json
import xml.etree.ElementTree as ET
import zipfile

from django.test import TestCase, override_settings
from PIL import Image

from apps.releases.tests import photo

from .models import Revision, Variant
from .tests import StudioSetup


class ClosedOsExportPhase7Tests(StudioSetup, TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            override_settings(
                PILOT_ENABLED={"huawei", "apple", "wearos", "garmin"}
            )
        )

    def _artwork(self, *, commercial=True, remix=True, size=(600, 600), color="#1D4ED8"):
        buf = io.BytesIO()
        Image.new("RGB", size, color).save(buf, "PNG")
        aid = self.upload("artwork", buf.getvalue())
        self.post(
            self.a,
            f"{self.base}/assets/{aid}/license",
            {
                "region": "*",
                "commercial": commercial,
                "remix": remix,
                "proof": "Original",
            },
        )
        return aid

    def test_huawei_closed_os_production_export_package(self):
        # Project name with XML special & ASCII control characters tests safe XML hygiene.
        p_id = self.post(self.a, "projects", {"name": "Ocean & Sky\x07 <Pro>\x1f"})["id"]
        self.p = p_id
        self.base = "projects/" + p_id
        aid = self._artwork(commercial=True, remix=True)

        draft = self.studio(self.a, "huawei")["draft"]
        draft["cff"]["layers"].insert(
            0,
            {
                "id": "bg_wave",
                "type": "image",
                "asset": aid,
                "anchor": [0.5, 0.5],
                "fit": "cover",
                "crop": [0.1, 0.1, 0.8, 0.8],
                "size": 0.5,
            },
        )
        rev_id = self.submit(self.a, self.save(self.a, draft))["id"]

        # Collaborator cannot export (403); non-commercial asset cannot export on Huawei (409).
        self.join()
        self.assertEqual(
            self.clients[self.b].get(f"/api/v1/revisions/{rev_id}/export").status_code,
            403,
        )

        resp = self.clients[self.a].get(f"/api/v1/revisions/{rev_id}/export")
        self.assertEqual(resp.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            names = set(zf.namelist())
            # Legacy root files retained intact
            for required in (
                "layout.json",
                "manifest.json",
                "theme.png",
                "preview.png",
                f"{aid}.png",
            ):
                self.assertIn(required, names)

            # Huawei production project structure
            for hw_file in (
                "huawei/description.xml",
                "huawei/watchface/watch_face_info.xml",
                "huawei/watchface/watch_face_config.xml",
                "huawei/watchface/res/theme_backdrop.png",
                "huawei/watchface/res/preview.png",
                "huawei/watchface/res/bg_wave.png",
                "huawei/SUBMISSION_CHECKLIST.md",
            ):
                self.assertIn(hw_file, names)

            # Validate XML files parse cleanly
            desc_root = ET.fromstring(zf.read("huawei/description.xml"))
            self.assertEqual(desc_root.findtext("title"), "Ocean & Sky <Pro>")
            info_root = ET.fromstring(zf.read("huawei/watchface/watch_face_info.xml"))
            self.assertEqual(info_root.findtext("width"), "466")
            self.assertEqual(info_root.findtext("height"), "466")
            cfg_root = ET.fromstring(zf.read("huawei/watchface/watch_face_config.xml"))
            self.assertEqual(cfg_root.attrib["width"], "466")
            layer_ids = [el.attrib["id"] for el in cfg_root.findall("Layer")]
            self.assertIn("bg_wave", layer_ids)

            with Image.open(io.BytesIO(zf.read("huawei/watchface/res/preview.png"))) as im:
                self.assertEqual(im.size, (466, 466))
            with Image.open(io.BytesIO(zf.read("huawei/watchface/res/theme_backdrop.png"))) as im:
                self.assertEqual(im.size, (466, 466))
            with Image.open(io.BytesIO(zf.read("huawei/watchface/res/bg_wave.png"))) as im:
                self.assertEqual(im.size, (233, 233))

            manifest = json.loads(zf.read("manifest.json"))
            self.assertEqual(manifest["platform"], "huawei")
            self.assertEqual(manifest["bundle_type"], "closed_os_production_project")
            self.assertEqual(manifest["warnings"], [])
            self.assertEqual(set(manifest["export_files"]), names)

            checklist = zf.read("huawei/SUBMISSION_CHECKLIST.md").decode("utf-8")
            self.assertIn("466x466", checklist)

        # Non-commercial license blocked on Huawei export.
        non_comm = self._artwork(commercial=False, remix=True)
        d2 = self.studio(self.a, "huawei")["draft"]
        d2["cff"]["layers"][0]["asset"] = non_comm
        rev2 = self.submit(self.a, self.save(self.a, d2))["id"]
        self.assertEqual(
            self.clients[self.a].get(f"/api/v1/revisions/{rev2}/export").status_code,
            409,
        )

    def test_apple_closed_os_production_export_package_and_v2_warnings(self):
        aid = self._artwork(commercial=False, remix=True)
        draft = self.studio(self.a, "apple")["draft"]
        draft["cff"]["layers"].insert(
            0,
            {
                "id": "photo_bg",
                "type": "image",
                "asset": aid,
                "anchor": [0.5, 0.5],
                "fit": "cover",
                "crop": [0, 0, 1, 1],
            },
        )
        rev_id = self.submit(self.a, self.save(self.a, draft))["id"]

        resp = self.clients[self.a].get(f"/api/v1/revisions/{rev_id}/export")
        self.assertEqual(resp.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            names = set(zf.namelist())
            for required in (
                "layout.json",
                "manifest.json",
                "theme.png",
                "preview.png",
                f"{aid}.png",
                "apple/face.json",
                "apple/metadata.json",
                "apple/resources/theme_backdrop.png",
                "apple/preview.png",
                "apple/resources/photo_bg.png",
                "apple/SUBMISSION_CHECKLIST.md",
            ):
                self.assertIn(required, names)

            with Image.open(io.BytesIO(zf.read("apple/preview.png"))) as im:
                self.assertEqual(im.size, (396, 484))
            with Image.open(io.BytesIO(zf.read("apple/resources/theme_backdrop.png"))) as im:
                self.assertEqual(im.size, (396, 484))
            with Image.open(io.BytesIO(zf.read("apple/resources/photo_bg.png"))) as im:
                self.assertEqual(im.size, (396, 484))

            face = json.loads(zf.read("apple/face.json"))
            self.assertEqual(face["faceType"], "photos")
            self.assertEqual(face["resolution"], {"width": 396, "height": 484})
            self.assertEqual(face["photos"][0]["id"], "photo_bg")

            meta = json.loads(zf.read("apple/metadata.json"))
            self.assertEqual(meta["platform"], "apple")
            self.assertTrue(meta["freeOnly"])
            self.assertEqual(meta["resolution"], "396x484")

            manifest = json.loads(zf.read("manifest.json"))
            self.assertEqual(manifest["platform"], "apple")
            self.assertEqual(manifest["bundle_type"], "closed_os_production_project")
            self.assertEqual(set(manifest["export_files"]), names)

        # Verify closed-OS export reports fallback warnings when a legacy/v2-flagged design is exported on Huawei.
        hw_variant = Variant.objects.create(project=self.project, platform="huawei")
        hw_rev = Revision.objects.create(
            variant=hw_variant,
            author=self.a,
            seq=1,
            main=True,
            digest="d" * 64,
            note="v2 on huawei",
            cff={
                "schemaVersion": 2,
                "profileVersion": 1,
                "target": "huawei-round-pilot",
                "theme": "tide",
                "aod": {"enabled": True},
                "layers": [
                    {
                        "id": "clock",
                        "type": "time",
                        "anchor": [0.5, 0.34],
                        "size": 0.17,
                        "color": "#FFFFFF",
                        "format": "HH:mm:ss",
                        "aodVisible": True,
                    }
                ],
            },
        )
        hw_resp = self.clients[self.a].get(f"/api/v1/revisions/{hw_rev.public_id}/export")
        self.assertEqual(hw_resp.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(hw_resp.content)) as zf:
            manifest = json.loads(zf.read("manifest.json"))
            self.assertTrue(manifest["warnings"])
            self.assertIn("Fallback Warnings", zf.read("huawei/SUBMISSION_CHECKLIST.md").decode("utf-8"))
