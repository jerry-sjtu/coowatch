from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils.timezone import now

from apps.assets.models import Asset
from apps.finance.models import Dispute
from apps.releases.tests import photo

from .design import SCHEMA, _requires_cff_v2, derive_garmin_cff, template
from .models import Draft, License, Reference, Revision, Variant
from .render import render
from .tests import StudioSetup


class GarminDeriveTests(StudioSetup, TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            override_settings(
                PILOT_ENABLED={"huawei", "apple", "wearos", "garmin"}
            )
        )

    def _licensed_artwork(self, *, user=None, remix=True, expires=None):
        user = user or self.a
        aid = self.upload("artwork", photo(), user)
        if remix is not None:
            payload = {
                "region": "*",
                "commercial": True,
                "remix": remix,
                "proof": "Original",
            }
            if expires is not None:
                payload["expires"] = expires.isoformat()
            self.post(user, f"{self.base}/assets/{aid}/license", payload)
        return aid

    def test_garmin_template_and_requires_cff_v2(self):
        tpl = template("garmin")
        self.assertEqual(tpl["schemaVersion"], 2)
        self.assertEqual(tpl["profileVersion"], 1)
        self.assertEqual(tpl["target"], "garmin-round-454")
        self.assertEqual(
            tpl["aod"],
            {
                "enabled": True,
                "maxOnPixelRatio": 0.10,
                "dimColor": "#8A8A8A",
                "pixelShift": True,
            },
        )
        self.assertTrue(SCHEMA.is_valid(tpl))
        self.assertTrue(_requires_cff_v2({"target": "garmin-round-454", "layers": []}))
        self.assertTrue(_requires_cff_v2({"target": "wearos-round-450", "layers": []}))
        self.assertFalse(
            _requires_cff_v2({"target": "huawei-round-pilot", "layers": []})
        )

    def test_derive_from_wearos_semantic_fallbacks_aod_and_clamping(self):
        # Owner commits initial Wear OS revision before inviting collaborator.
        base_draft = self.studio(self.a, "wearos")["draft"]
        base_rev_id = self.submit(self.a, base_draft)["id"]
        self.join()
        aid = self._licensed_artwork(user=self.b, remix=True)
        # Collaborator contributes artwork via proposal; owner merges to Wear OS mainline.

        prop_draft = self.studio(self.b, "wearos")["draft"]
        prop_draft["cff"] = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "wearos-round-450",
            "theme": "dusk",
            "aod": {
                "enabled": True,
                "maxOnPixelRatio": 0.22,
                "dimColor": "#777777",
                "pixelShift": False,
            },
            "layers": [
                {
                    "id": "bg",
                    "type": "image",
                    "asset": aid,
                    "anchor": [0.5, 0.5],
                    "fit": "cover",
                    "crop": [0, 0, 1, 1],
                    "aodVisible": False,
                },
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.30],
                    "size": 0.14,
                    "color": "#FFFFFF",
                    "format": "HH:mm",
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
                {
                    "id": "edge_date",
                    "type": "date",
                    "anchor": [0.92, 0.12],
                    "size": 0.08,
                    "color": "#FFFFFF",
                    "format": "MM-dd",
                    "aodVisible": False,
                },
                {
                    "id": "bb",
                    "type": "metric",
                    "anchor": [0.30, 0.65],
                    "binding": "body_battery",
                    "size": 0.06,
                    "color": "#38BDF8",
                    "aodVisible": False,
                },
                {
                    "id": "wx",
                    "type": "metric",
                    "anchor": [0.50, 0.72],
                    "binding": "weather_temp",
                    "size": 0.06,
                    "color": "#FBBF24",
                    "aodVisible": False,
                },
                {
                    "id": "cal",
                    "type": "metric",
                    "anchor": [0.70, 0.65],
                    "binding": "calories",
                    "size": 0.06,
                    "color": "#FB7185",
                    "aodVisible": False,
                },
                {
                    "id": "sec",
                    "type": "hand",
                    "anchor": [0.5, 0.5],
                    "unit": "second",
                    "length": 0.50,
                    "width": 0.01,
                    "color": "#EF4444",
                    "aodVisible": True,
                },
            ],
        }
        prop_id = self.submit(self.b, self.save(self.b, prop_draft), proposal=True)["id"]
        wearos_rev_id = self.post(
            self.a, f"proposals/{prop_id}/merge", {"expected_head": base_rev_id}
        )["id"]

        idem_key = "derive-wearos-key-1"
        res = self.post(
            self.a,
            f"{self.base}/studio/garmin/derive",
            {"source_platform": "wearos"},
            status=201,
            key=idem_key,
        )
        self.assertEqual(res["revision"]["source"], wearos_rev_id)
        self.assertEqual(res["revision"]["seq"], 1)
        self.assertTrue(res["revision"]["main"])
        self.assertEqual(res["draft"]["base"], res["id"])
        self.assertEqual(res["draft"]["source"], wearos_rev_id)

        cff = res["revision"]["cff"]
        self.assertEqual(cff["schemaVersion"], 2)
        self.assertEqual(cff["target"], "garmin-round-454")
        self.assertEqual(cff["theme"], "dusk")
        self.assertEqual(cff["aod"]["maxOnPixelRatio"], 0.10)
        self.assertFalse(cff["aod"]["pixelShift"])
        self.assertTrue(SCHEMA.is_valid(cff))

        layers_by_id = {l["id"]: l for l in cff["layers"]}
        self.assertEqual(layers_by_id["bb"]["fallback"], "battery_pct")
        self.assertFalse(layers_by_id["sec"]["aodVisible"])
        self.assertLessEqual(layers_by_id["sec"]["length"], 0.485)
        self.assertNotEqual(layers_by_id["edge_date"]["anchor"], [0.92, 0.12])

        warnings_joined = " | ".join(res["warnings"])
        self.assertIn("maxOnPixelRatio", warnings_joined)
        self.assertIn("body_battery", warnings_joined)
        self.assertIn("Toybox.Weather", warnings_joined)
        self.assertIn("ActivityMonitor.getInfo().calories", warnings_joined)
        self.assertIn("Second hand", warnings_joined)
        self.assertIn("safe area", warnings_joined)

        rev = Revision.objects.get(public_id=res["id"])
        self.assertEqual(
            set(rev.contributors.values_list("pk", flat=True)),
            {self.a.pk, self.b.pk},
        )
        self.assertEqual(
            list(Reference.objects.filter(revision=rev).values_list("layer", flat=True)),
            ["bg"],
        )

        # Clamped derived design must pass inspect safe-area checks.
        _, blocks, _ = render(rev, inspect=True)
        self.assertFalse(any("Out of safe area" in b for b in blocks), blocks)

        # Idempotent replay with same Idempotency-Key returns the same revision.
        replay = self.post(
            self.a,
            f"{self.base}/studio/garmin/derive",
            {"source_platform": "wearos"},
            status=201,
            key=idem_key,
        )
        self.assertEqual(replay["id"], res["id"])

        # One-time enforcement: a new derive request returns 409 Conflict.
        self.post(
            self.a,
            f"{self.base}/studio/garmin/derive",
            {"source_platform": "wearos"},
            status=409,
        )

    def test_derive_from_huawei_v1_upgrade_and_empty_tab_not_shadowing_other(self):
        aid = self._licensed_artwork(remix=True)
        huawei_draft = self.studio(self.a, "huawei")["draft"]
        self.assertEqual(huawei_draft["cff"]["schemaVersion"], 2)
        # Save a legacy CFF v1 revision on Huawei to verify v1 -> v2 upgrade during derivation.
        huawei_draft["cff"] = {
            "schemaVersion": 1,
            "profileVersion": 1,
            "target": "huawei-round-pilot",
            "theme": "tide",
            "layers": [
                {
                    "id": "bg",
                    "type": "image",
                    "asset": aid,
                    "anchor": [0.5, 0.5],
                    "fit": "cover",
                    "crop": [0, 0, 1, 1],
                },
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.34],
                    "size": 0.17,
                    "color": "#FFFFFF",
                    "format": "HH:mm",
                },
                {
                    "id": "day",
                    "type": "date",
                    "anchor": [0.5, 0.53],
                    "size": 0.07,
                    "color": "#FFFFFF",
                    "format": "dd",
                },
            ],
        }
        huawei_rev_id = self.submit(self.a, self.save(self.a, huawei_draft))["id"]

        # Opening empty apple & garmin studio tabs must not shadow committed huawei variant in `other`.
        self.studio(self.a, "apple")
        garmin_studio = self.studio(self.a, "garmin")
        self.assertIsNotNone(garmin_studio["other"])
        self.assertEqual(garmin_studio["other"]["id"], huawei_rev_id)

        # Omit source_platform -> auto-selects huawei.
        res = self.post(self.a, f"{self.base}/studio/garmin/derive", {}, status=201)
        self.assertEqual(res["revision"]["source"], huawei_rev_id)
        self.assertEqual(res["draft"]["etag"], garmin_studio["draft"]["etag"] + 1)

        cff = res["revision"]["cff"]
        self.assertEqual(cff["schemaVersion"], 2)
        self.assertEqual(cff["target"], "garmin-round-454")
        self.assertEqual(
            cff["aod"],
            {
                "enabled": True,
                "maxOnPixelRatio": 0.10,
                "dimColor": "#8A8A8A",
                "pixelShift": True,
            },
        )
        layers = {l["id"]: l for l in cff["layers"]}
        self.assertEqual(layers["bg"]["aodVisible"], False)
        self.assertEqual(layers["bg"]["aodStyle"], "hide")
        self.assertEqual(layers["clock"]["aodVisible"], True)
        self.assertEqual(layers["clock"]["aodStyle"], "outline")
        self.assertEqual(layers["day"]["aodVisible"], True)
        self.assertEqual(layers["day"]["aodStyle"], "keep")
        self.assertTrue(SCHEMA.is_valid(cff))

    def test_derive_from_apple_normalization_clamping_unlock_and_priority(self):
        aid = self._licensed_artwork(remix=True)
        apple_draft = self.studio(self.a, "apple")["draft"]
        apple_draft["cff"]["layers"].insert(
            0,
            {
                "id": "bg",
                "type": "image",
                "asset": aid,
                "anchor": [0.5, 0.5],
                "fit": "cover",
                "crop": [0, 0, 1, 1],
            },
        )
        apple_rev_id = self.submit(self.a, self.save(self.a, apple_draft))["id"]

        # Verify aspect-preserving normalization & radial clamping directly on off-center Apple coords.
        apple_variant = Variant.objects.get(project=self.project, platform="apple")
        synthetic_apple_rev = Revision(
            variant=apple_variant,
            author=self.a,
            seq=99,
            main=False,
            digest="0" * 64,
            note="synthetic",
            cff={
                "schemaVersion": 1,
                "profileVersion": 1,
                "target": "apple-photos-pilot",
                "theme": "jade",
                "layers": [
                    {
                        "id": "corner_img",
                        "type": "image",
                        "asset": aid,
                        "anchor": [0.05, 0.05],
                        "fit": "cover",
                        "crop": [0, 0, 1, 1],
                        "size": 0.25,
                    },
                    {
                        "id": "clock",
                        "type": "time",
                        "anchor": [0.5, 0.23],
                        "format": "HH:mm",
                        "size": 0.16,
                        "color": "#FFFFFF",
                        "locked": True,
                    },
                    {
                        "id": "corner_date",
                        "type": "date",
                        "anchor": [0.85, 0.12],
                        "format": "dd",
                        "size": 0.08,
                        "color": "#FFFFFF",
                    },
                ],
            },
        )
        norm_cff, norm_warnings = derive_garmin_cff(synthetic_apple_rev)
        self.assertTrue(SCHEMA.is_valid(norm_cff))
        norm_layers = {l["id"]: l for l in norm_cff["layers"]}
        # Apple clock at [0.5, 0.23] preserves y=0.23, scales size by 396/484, and unlocks.
        self.assertAlmostEqual(norm_layers["clock"]["anchor"][0], 0.5, places=5)
        self.assertAlmostEqual(norm_layers["clock"]["anchor"][1], 0.23, places=5)
        self.assertAlmostEqual(
            norm_layers["clock"]["size"], 0.16 * (396.0 / 484.0), places=5
        )
        self.assertFalse(norm_layers["clock"]["locked"])
        self.assertAlmostEqual(
            norm_layers["corner_img"]["size"], 0.25 * (396.0 / 484.0), places=5
        )
        self.assertIn("Unlocked Apple system clock", " | ".join(norm_warnings))
        self.assertIn("safe area", " | ".join(norm_warnings))

        # API derive from Apple revision.
        res = self.post(
            self.a,
            f"{self.base}/studio/garmin/derive",
            {"source_platform": "apple"},
            status=201,
        )
        self.assertEqual(res["revision"]["source"], apple_rev_id)
        api_layers = {l["id"]: l for l in res["revision"]["cff"]["layers"]}
        self.assertFalse(api_layers["clock"]["locked"])
        self.assertEqual(api_layers["clock"]["aodVisible"], True)
        self.assertEqual(api_layers["clock"]["aodStyle"], "outline")
        self.assertIn("Unlocked Apple system clock", " | ".join(res["warnings"]))

        # Verify auto-select priority: wearos > huawei > apple on a fresh project.
        p2 = self.post(self.a, "projects", {"name": "Priority"})["id"]
        d_apple = self.post(self.a, f"projects/{p2}/studio/apple")["draft"]
        self.submit(self.a, d_apple)
        d_huawei = self.post(self.a, f"projects/{p2}/studio/huawei")["draft"]
        huawei_id = self.submit(self.a, d_huawei)["id"]
        d_wearos = self.post(self.a, f"projects/{p2}/studio/wearos")["draft"]
        wearos_id = self.submit(self.a, d_wearos)["id"]
        derived_p2 = self.post(
            self.a, f"projects/{p2}/studio/garmin/derive", {}, status=201
        )
        self.assertEqual(derived_p2["revision"]["source"], wearos_id)

        p3 = self.post(self.a, "projects", {"name": "Priority2"})["id"]
        self.submit(self.a, self.post(self.a, f"projects/{p3}/studio/apple")["draft"])
        huawei_p3 = self.submit(
            self.a, self.post(self.a, f"projects/{p3}/studio/huawei")["draft"]
        )["id"]
        derived_p3 = self.post(
            self.a, f"projects/{p3}/studio/garmin/derive", {}, status=201
        )
        self.assertEqual(derived_p3["revision"]["source"], huawei_p3)
        self.assertNotEqual(huawei_id, huawei_p3)

    def test_derive_permissions_frozen_and_initialized_guards(self):
        # No committed source variant returns 409.
        self.post(self.a, f"{self.base}/studio/garmin/derive", {}, status=409)

        # Disabled garmin toggle returns 403.
        with override_settings(PILOT_ENABLED={"huawei", "apple", "wearos"}):
            self.post(self.a, f"{self.base}/studio/garmin/derive", {}, status=403)

        # Commit wearos source, invite collaborator, verify collaborator cannot derive (403).
        self.submit(self.a, self.studio(self.a, "wearos")["draft"])
        self.join()
        self.post(self.b, f"{self.base}/studio/garmin/derive", {}, status=403)

        # Freeze project -> 409.
        dispute = Dispute.objects.create(
            project=self.project, author=self.a, evidence="Pending review"
        )
        self.post(self.a, f"{self.base}/studio/garmin/derive", {}, status=409)
        dispute.closed = now()
        dispute.save()

        # If garmin variant was already initialized manually, derive returns 409.
        garmin_draft = self.studio(self.a, "garmin")["draft"]
        self.submit(self.a, garmin_draft)
        self.post(self.a, f"{self.base}/studio/garmin/derive", {}, status=409)

    def test_derive_license_and_asset_enforcement(self):
        # 1. Missing license -> 400.
        unlicensed_id = self._licensed_artwork(remix=None)
        wearos_draft = self.studio(self.a, "wearos")["draft"]
        wearos_draft["cff"]["layers"].insert(
            0,
            {
                "id": "bg",
                "type": "image",
                "asset": unlicensed_id,
                "anchor": [0.5, 0.5],
                "fit": "cover",
                "crop": [0, 0, 1, 1],
            },
        )
        self.submit(self.a, self.save(self.a, wearos_draft))
        self.post(self.a, f"{self.base}/studio/garmin/derive", {}, status=400)
        # Ensure garmin variant was not initialized on failure.
        gv = Variant.objects.filter(project=self.project, platform="garmin").first()
        self.assertTrue(gv is None or (gv.head_id is None and gv.seq == 0))

        # 2. Expired license -> 400.
        self.post(
            self.a,
            f"{self.base}/assets/{unlicensed_id}/license",
            {
                "region": "*",
                "commercial": True,
                "remix": True,
                "proof": "Original",
                "expires": (now() + timedelta(days=1)).isoformat(),
            },
        )
        License.objects.filter(asset__public_id=unlicensed_id).update(
            expires=now() - timedelta(minutes=1)
        )
        self.post(self.a, f"{self.base}/studio/garmin/derive", {}, status=400)

        # 3. remix=False license -> 400 (even by the asset author).
        no_remix_id = self._licensed_artwork(remix=False)
        wearos_draft = self.studio(self.a, "wearos")["draft"]
        wearos_draft["cff"]["layers"][0]["asset"] = no_remix_id
        self.submit(self.a, self.save(self.a, wearos_draft))
        self.post(self.a, f"{self.base}/studio/garmin/derive", {}, status=400)

        # 4. Valid remix=True license, then asset becomes non-ready -> 400.
        valid_id = self._licensed_artwork(remix=True)
        wearos_draft = self.studio(self.a, "wearos")["draft"]
        wearos_draft["cff"]["layers"][0]["asset"] = valid_id
        self.submit(self.a, self.save(self.a, wearos_draft))
        Asset.objects.filter(public_id=valid_id).update(state="failed")
        self.post(self.a, f"{self.base}/studio/garmin/derive", {}, status=400)

        # 5. Restore ready state -> derivation succeeds with 201!
        Asset.objects.filter(public_id=valid_id).update(state="ready")
        ok = self.post(self.a, f"{self.base}/studio/garmin/derive", {}, status=201)
        self.assertEqual(ok["revision"]["seq"], 1)
