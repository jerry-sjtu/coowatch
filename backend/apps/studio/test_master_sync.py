import io
import uuid
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils.timezone import now
from PIL import Image
from rest_framework.exceptions import ValidationError

from apps.assets.models import Asset
from apps.finance.models import Dispute
from apps.releases.tests import photo

from .design import (
    SCHEMA,
    eval_expression,
    forbidden_remix,
    map_cff_to_platform,
    parse_expression,
    validate_design,
)
from .models import License, Reference, Revision, Variant
from .render import aod_on_pixel_ratio, box, render
from .tests import StudioSetup


class MasterSyncAndPhase7CffV2Tests(StudioSetup, TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            override_settings(
                PILOT_ENABLED={"huawei", "apple", "wearos", "garmin"}
            )
        )

    def _licensed_artwork(self, *, user=None, remix=True, commercial=True, expires=None):
        user = user or self.a
        aid = self.upload("artwork", photo(), user)
        if remix is not None:
            payload = {
                "region": "*",
                "commercial": commercial,
                "remix": remix,
                "proof": "Original",
            }
            if expires is not None:
                payload["expires"] = expires.isoformat()
            self.post(user, f"{self.base}/assets/{aid}/license", payload)
        return aid

    def _solid_png(self, color, size=(128, 128)):
        buf = io.BytesIO()
        Image.new("RGB", size, color).save(buf, "PNG")
        return buf.getvalue()

    def test_expression_parser_and_evaluator_security_and_bounds(self):
        ctx = {
            "battery_pct": 85,
            "steps": 6420,
            "heart_rate": 72,
            "calories": 320,
            "weather_temp": 22,
            "body_battery": 78,
            "hour": 8,
            "minute": 8,
            "second": 15,
            "day": 28,
        }
        parse_expression("clamp(round(steps / 100), 0, 100)")
        parse_expression("battery_pct * 0.5 + .5")
        self.assertEqual(eval_expression("clamp(round(steps / 100), 0, 100)", ctx), 64.0)
        self.assertEqual(eval_expression("min(battery_pct, body_battery) + abs(-2)", ctx), 80.0)
        self.assertEqual(eval_expression("max(hour, minute) * 2 - second % 4", ctx), 13.0)
        self.assertEqual(eval_expression("+weather_temp / 2", ctx), 11.0)
        # Runtime variable zero denominator returns 0.0 safely without crashing.
        self.assertEqual(eval_expression("steps / second", {**ctx, "second": 0}), 0.0)

        # Reject invalid syntax, disallowed vars/funcs, non-decimal literals, bools, zero divisors, arity, depth, and nodes.
        bad_expressions = [
            "",
            "   ",
            "x" * 65,
            "unknown_metric + 1",
            "True + 1",
            "False",
            "1e5",
            "1E-2",
            "1_000",
            "0x10",
            "0b10",
            "0o10",
            "1j",
            "__import__('os').system('ls')",
            "steps ** 2",
            "steps // 2",
            "steps / 0",
            "steps % 0",
            "steps / (2 - 2)",
            "min(1)",
            "clamp(1, 2)",
            "round(1, 2)",
            "abs(1, 2)",
            "eval('1')",
            "abs(abs(abs(abs(abs(abs(steps))))))",  # depth 7 > 6
            "+".join(["1"] * 17),  # 33 AST nodes > 32
        ]
        for expr in bad_expressions:
            with self.assertRaises(ValidationError, msg=expr):
                parse_expression(expr)

    def test_render_and_inspect_complication_animation_and_expressions(self):
        frame0 = self.upload("artwork", self._solid_png("#FF0000"))
        frame1 = self.upload("artwork", self._solid_png("#00FF00"))
        self.post(
            self.a,
            f"{self.base}/assets/{frame0}/license",
            {"region": "*", "commercial": True, "remix": True, "proof": "OK"},
        )
        self.post(
            self.a,
            f"{self.base}/assets/{frame1}/license",
            {"region": "*", "commercial": True, "remix": True, "proof": "OK"},
        )

        draft = self.studio(self.a, "wearos")["draft"]
        draft["cff"]["layers"] = [
            {
                "id": "anim_bg",
                "type": "animation",
                "anchor": [0.5, 0.72],
                "frames": [frame0, frame1],
                "fps": 1,
                "loop": True,
                "size": 0.22,
                "fit": "cover",
                "aodVisible": True,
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
                "id": "comp_steps",
                "type": "complication",
                "anchor": [0.28, 0.52],
                "slotId": 0,
                "slotType": "SHORT_TEXT",
                "supportedTypes": ["SHORT_TEXT", "RANGED_VALUE"],
                "defaultProvider": "STEP_COUNT",
                "size": 0.22,
                "color": "#FFFFFF",
                "backgroundColor": "#111827",
                "aodVisible": True,
                "aodStyle": "outline",
            },
            {
                "id": "expr_metric",
                "type": "metric",
                "anchor": [0.72, 0.52],
                "binding": "steps",
                "expression": "round(steps / 100)",
                "template": "{value}h",
                "size": 0.06,
                "color": "#FFFFFF",
                "aodVisible": False,
            },
            {
                "id": "expr_arc",
                "type": "arc",
                "anchor": [0.5, 0.5],
                "binding": "battery_pct",
                "expression": "clamp(battery_pct + second, 0, 100)",
                "radius": 0.45,
                "stroke": 0.02,
                "startAngle": -135,
                "sweepAngle": 270,
                "color": "#4ADE80",
                "goal": 100,
                "aodVisible": False,
            },
        ]
        rev_id = self.submit(self.a, self.save(self.a, draft))["id"]
        rev = Revision.objects.get(public_id=rev_id)

        self.assertEqual(
            box(draft["cff"]["layers"][0], 450, 450),
            (450 * 0.5 - 450 * 0.11, 450 * 0.72 - 450 * 0.11, 450 * 0.5 + 450 * 0.11, 450 * 0.72 + 450 * 0.11),
        )
        self.assertEqual(
            box(draft["cff"]["layers"][2], 450, 450),
            (450 * 0.28 - 450 * 0.11, 450 * 0.52 - 450 * 0.11, 450 * 0.28 + 450 * 0.11, 450 * 0.52 + 450 * 0.11),
        )

        # Frame 0 (red) vs Frame 1 (green) selected deterministically by clock seconds.
        img_f0, blocks_f0, _ = render(rev, clock="08:08:00", date="28", inspect=True)
        img_f1, blocks_f1, _ = render(rev, clock="08:08:01", date="28", inspect=True)
        self.assertEqual(blocks_f0, [])
        self.assertEqual(blocks_f1, [])
        px0 = img_f0.getpixel((225, round(450 * 0.72)))
        px1 = img_f1.getpixel((225, round(450 * 0.72)))
        self.assertGreater(px0[0], 200)
        self.assertGreater(px1[1], 200)

        # AOD skips animation (remains black at animation center) and emits AOD warning when aodVisible=True.
        aod_img, aod_blocks, aod_warnings = render(
            rev, clock="08:08:01", date="28", inspect=True, aod=True
        )
        self.assertEqual(aod_blocks, [])
        self.assertIn("anim_bg Animation disabled in AOD", aod_warnings)
        self.assertEqual(aod_img.getpixel((225, round(450 * 0.72)))[:3], (0, 0, 0))
        self.assertGreater(aod_on_pixel_ratio(aod_img, 450, 450), 0.0)

        # Inspect flags out-of-safe-area complication & animation, and animation placed after text.
        bad_draft = self.studio(self.a, "wearos")["draft"]
        bad_draft["cff"]["layers"] = [
            draft["cff"]["layers"][1],  # clock first
            {**draft["cff"]["layers"][0], "anchor": [0.95, 0.95]},  # anim after text + OOB
            {**draft["cff"]["layers"][2], "anchor": [0.05, 0.05]},  # comp OOB
        ]
        bad_rev_id = self.submit(self.a, self.save(self.a, bad_draft))["id"]
        _, bad_blocks, _ = render(Revision.objects.get(public_id=bad_rev_id), inspect=True)
        self.assertIn("anim_bg Out of safe area", bad_blocks)
        self.assertIn("anim_bg Place background below text", bad_blocks)
        self.assertIn("comp_steps Out of safe area", bad_blocks)

    def test_animation_remix_and_license_guards_normalize_frame_refs(self):
        f0 = self.upload("artwork", photo())
        f1 = self.upload("artwork", photo())
        self.post(
            self.a,
            f"{self.base}/assets/{f0}/license",
            {"region": "*", "commercial": True, "remix": False, "proof": "Mine"},
        )
        self.post(
            self.a,
            f"{self.base}/assets/{f1}/license",
            {"region": "*", "commercial": True, "remix": True, "proof": "Mine"},
        )

        # Non-remixable asset in animation at default anchor [0.5, 0.5] and size=1.0 is allowed for author,
        # reported in studio()['restricted'], and blocked if transformed or reused cross-platform.
        draft = self.studio(self.a, "wearos")["draft"]
        draft["cff"]["layers"].insert(
            0,
            {
                "id": "anim_restricted",
                "type": "animation",
                "anchor": [0.5, 0.5],
                "frames": [f0, f1],
                "fps": 2,
            },
        )
        rev_id = self.submit(self.a, self.save(self.a, draft))["id"]
        self.join()
        rev = Revision.objects.get(public_id=rev_id)
        self.assertFalse(forbidden_remix(rev))

        studio_data = self.studio(self.a, "wearos")
        self.assertIn(f0, studio_data["restricted"])

        # Collaborator cannot transform or modify the non-remixable animation.
        collab_draft = self.studio(self.b, "wearos")["draft"]
        collab_draft["cff"]["layers"].insert(
            0, {**draft["cff"]["layers"][0], "size": 0.5}
        )
        self.save(self.b, collab_draft, status=400)

        # Author cannot transform (scale/move) non-remixable animation either.
        owner_draft = self.studio(self.a, "wearos")["draft"]
        owner_draft["cff"]["layers"][0]["size"] = 0.5
        self.save(self.a, owner_draft, status=400)

        # license_asset(..., remix=False) rejects if an existing animation layer already transformed the asset.
        f2 = self.upload("artwork", photo())
        f3 = self.upload("artwork", photo())
        d2 = self.studio(self.a, "wearos")["draft"]
        d2["cff"]["layers"].insert(
            0,
            {
                "id": "anim_scaled",
                "type": "animation",
                "anchor": [0.5, 0.5],
                "frames": [f2, f3],
                "fps": 2,
                "size": 0.4,
            },
        )
        self.submit(self.a, self.save(self.a, d2))
        self.post(
            self.a,
            f"{self.base}/assets/{f2}/license",
            {"region": "*", "commercial": True, "remix": False, "proof": "Late"},
            status=409,
        )

    def test_map_cff_to_platform_all_targets(self):
        aid1 = self._licensed_artwork(remix=True)
        aid2 = self._licensed_artwork(remix=True)
        wearos_draft = self.studio(self.a, "wearos")["draft"]
        wearos_draft["cff"] = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "wearos-round-450",
            "theme": "dusk",
            "aod": {"enabled": True, "maxOnPixelRatio": 0.20, "dimColor": "#777777"},
            "layers": [
                {
                    "id": "bg",
                    "type": "image",
                    "asset": aid1,
                    "anchor": [0.5, 0.5],
                    "fit": "contain",
                    "crop": [0, 0, 1, 1],
                    "aodVisible": False,
                },
                {
                    "id": "anim",
                    "type": "animation",
                    "anchor": [0.92, 0.12],
                    "frames": [aid1, aid2],
                    "fps": 4,
                    "size": 0.25,
                    "fit": "contain",
                },
                {
                    "id": "comp",
                    "type": "complication",
                    "anchor": [0.25, 0.5],
                    "slotId": 1,
                    "slotType": "SHORT_TEXT",
                    "supportedTypes": ["SHORT_TEXT"],
                    "defaultProvider": "STEP_COUNT",
                    "size": 0.2,
                    "color": "#FFFFFF",
                },
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.3],
                    "size": 0.15,
                    "color": "#FFFFFF",
                    "format": "HH:mm:ss",
                    "aodVisible": True,
                },
                {
                    "id": "day",
                    "type": "date",
                    "anchor": [0.5, 0.5],
                    "size": 0.07,
                    "color": "#FFFFFF",
                    "format": "EEE dd",
                    "aodVisible": True,
                },
                {
                    "id": "steps_expr",
                    "type": "metric",
                    "anchor": [0.5, 0.7],
                    "binding": "steps",
                    "expression": "clamp(steps / 100, 0, 100)",
                    "size": 0.06,
                    "color": "#4ADE80",
                },
            ],
        }
        rev_id = self.submit(self.a, self.save(self.a, wearos_draft))["id"]
        wearos_rev = Revision.objects.get(public_id=rev_id)

        # 1. Wear OS -> Garmin preserves complication/animation/expression and clamps AOD & safe area.
        garmin_cff, garmin_warnings = map_cff_to_platform(wearos_rev, "garmin")
        self.assertTrue(SCHEMA.is_valid(garmin_cff))
        self.assertEqual(garmin_cff["target"], "garmin-round-454")
        self.assertEqual(garmin_cff["aod"]["maxOnPixelRatio"], 0.10)
        g_layers = {l["id"]: l for l in garmin_cff["layers"]}
        self.assertIn("comp", g_layers)
        self.assertIn("anim", g_layers)
        self.assertEqual(g_layers["steps_expr"]["expression"], "clamp(steps / 100, 0, 100)")
        self.assertNotEqual(g_layers["anim"]["anchor"], [0.92, 0.12])
        self.assertTrue(any("maxOnPixelRatio" in w for w in garmin_warnings))

        # 2. Wear OS -> Huawei produces valid CFF v2 preserving rich layers, AOD, and clamping safe area.
        huawei_cff, huawei_warnings = map_cff_to_platform(wearos_rev, "huawei")
        self.assertTrue(SCHEMA.is_valid(huawei_cff))
        self.assertEqual(huawei_cff["schemaVersion"], 2)
        self.assertEqual(huawei_cff["target"], "huawei-round-pilot")
        self.assertEqual(huawei_cff["aod"]["enabled"], True)
        h_layers = {l["id"]: l for l in huawei_cff["layers"]}
        self.assertEqual(
            set(h_layers.keys()),
            {"bg", "anim", "comp", "clock", "day", "steps_expr"},
        )
        self.assertEqual(h_layers["bg"]["fit"], "contain")
        self.assertEqual(h_layers["clock"]["format"], "HH:mm:ss")
        self.assertEqual(h_layers["day"]["format"], "EEE dd")
        self.assertNotEqual(h_layers["anim"]["anchor"], [0.92, 0.12])
        hw_joined = " | ".join(huawei_warnings)
        self.assertIn("Complication", hw_joined)

        # 3. Wear OS -> Apple produces valid CFF v2 with AOD disabled and images + appleClock on top.
        apple_cff, apple_warnings = map_cff_to_platform(wearos_rev, "apple")
        self.assertTrue(SCHEMA.is_valid(apple_cff))
        self.assertEqual(apple_cff["schemaVersion"], 2)
        self.assertEqual(apple_cff["target"], "apple-photos-pilot")
        self.assertEqual(apple_cff["aod"], {"enabled": False})
        self.assertEqual([l["id"] for l in apple_cff["layers"]], ["bg", "clock"])
        self.assertEqual(apple_cff["layers"][0]["fit"], "contain")
        self.assertNotIn("aodVisible", apple_cff["layers"][0])
        self.assertEqual(apple_cff["layers"][-1]["locked"], True)
        self.assertTrue(any("apple" in w.lower() for w in apple_warnings))

    def test_three_way_master_sync_preserves_overrides_and_resolves_conflicts(self):
        aid = self._licensed_artwork(remix=True)
        # 1. Commit Wear OS v1
        w_draft = self.studio(self.a, "wearos")["draft"]
        w_draft["cff"]["layers"] = [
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
                "size": 0.16,
                "color": "#FFFFFF",
                "format": "HH:mm",
                "aodVisible": True,
                "aodStyle": "outline",
            },
            {
                "id": "day",
                "type": "date",
                "anchor": [0.5, 0.50],
                "size": 0.07,
                "color": "#FFFFFF",
                "format": "dd",
                "aodVisible": True,
            },
        ]
        w_v1 = self.submit(self.a, self.save(self.a, w_draft))["id"]

        # Verify studio() populates sources while keeping other intact.
        g_studio = self.studio(self.a, "garmin")
        self.assertIn("wearos", g_studio["sources"])
        self.assertEqual(g_studio["sources"]["wearos"]["id"], w_v1)
        self.assertEqual(g_studio["other"]["id"], w_v1)

        # 2. Initial sync from wearos -> garmin (when garmin has no head yet).
        init_preview = self.post(
            self.a,
            f"{self.base}/studio/garmin/sync/preview",
            {"source_platform": "wearos"},
        )
        self.assertEqual(init_preview["conflicts"], [])
        self.assertEqual(init_preview["source"]["id"], w_v1)
        self.assertIsNone(init_preview["base"]["id"])
        self.assertIsNone(init_preview["head"]["id"])

        idem = "sync-init-1"
        init_sync = self.post(
            self.a,
            f"{self.base}/studio/garmin/sync",
            {"source_platform": "wearos", "expected_head": None},
            status=201,
            key=idem,
        )
        g_v1 = init_sync["id"]
        # Idempotent replay returns 201 with same revision ID.
        replay = self.post(
            self.a,
            f"{self.base}/studio/garmin/sync",
            {"source_platform": "wearos", "expected_head": None},
            status=201,
            key=idem,
        )
        self.assertEqual(replay["id"], g_v1)

        # Duplicate sync without changes returns 409 Conflict.
        self.post(
            self.a,
            f"{self.base}/studio/garmin/sync",
            {"source_platform": "wearos", "expected_head": g_v1},
            status=409,
        )

        # 3. Local override on Garmin (`day` layer color customized, plus collaborator proposal merged to check prev_source walk!).
        self.join()
        g_collab = self.studio(self.b, "garmin")["draft"]
        for l in g_collab["cff"]["layers"]:
            if l["id"] == "day":
                l["color"] = "#38BDF8"
        prop_id = self.submit(self.b, self.save(self.b, g_collab), proposal=True)["id"]
        g_v2 = self.post(
            self.a, f"proposals/{prop_id}/merge", {"expected_head": g_v1}
        )["id"]

        # 4. Update Wear OS v2 (`clock` color changed + new `comp` complication added).
        w_draft2 = self.studio(self.a, "wearos")["draft"]
        for l in w_draft2["cff"]["layers"]:
            if l["id"] == "clock":
                l["color"] = "#FDE047"
        w_draft2["cff"]["layers"].append(
            {
                "id": "comp",
                "type": "complication",
                "anchor": [0.5, 0.72],
                "slotId": 0,
                "slotType": "SHORT_TEXT",
                "supportedTypes": ["SHORT_TEXT"],
                "defaultProvider": "BATTERY",
                "size": 0.2,
                "color": "#FFFFFF",
            }
        )
        w_v2 = self.submit(self.a, self.save(self.a, w_draft2))["id"]

        # Preview on Garmin: `base` resolves to w_v1 (walking past decide()'s same-variant source),
        # `clock` & `comp` are in `changed_layers`, and `day` override is in `preserved_overrides`!
        prev2 = self.post(
            self.a,
            f"{self.base}/studio/garmin/sync/preview",
            {"source_platform": "wearos"},
        )
        self.assertEqual(prev2["base"]["id"], w_v1)
        self.assertEqual(prev2["head"]["id"], g_v2)
        self.assertEqual(prev2["source"]["id"], w_v2)
        self.assertEqual(prev2["conflicts"], [])
        self.assertIn("clock", prev2["changed_layers"])
        self.assertIn("comp", prev2["changed_layers"])
        self.assertIn("day", prev2["preserved_overrides"])
        merged_map = {l["id"]: l for l in prev2["merged"]["cff"]["layers"]}
        self.assertEqual(merged_map["clock"]["color"], "#FDE047")
        self.assertEqual(merged_map["day"]["color"], "#38BDF8")
        self.assertIn("comp", merged_map)

        # Wrong expected_head triggers 409 HEAD_CHANGED.
        err = self.post(
            self.a,
            f"{self.base}/studio/garmin/sync",
            {"source_platform": "wearos", "expected_head": g_v1},
            status=409,
        )
        self.assertEqual(err["code"], "HEAD_CHANGED")
        self.assertEqual(err["details"]["current_head"], g_v2)

        # Apply sync with current head -> succeeds!
        g_v3_res = self.post(
            self.a,
            f"{self.base}/studio/garmin/sync",
            {"source_platform": "wearos", "expected_head": g_v2},
            status=201,
        )
        g_v3 = g_v3_res["id"]
        self.assertIn("day", g_v3_res["preserved_overrides"])

        # 5. Conflicting edits on `clock` in both Garmin and Wear OS -> 409 HEAD_CHANGED until choice given.
        g_draft3 = self.studio(self.a, "garmin")["draft"]
        for l in g_draft3["cff"]["layers"]:
            if l["id"] == "clock":
                l["color"] = "#FB7185"
        g_v4 = self.submit(self.a, self.save(self.a, g_draft3))["id"]

        w_draft3 = self.studio(self.a, "wearos")["draft"]
        for l in w_draft3["cff"]["layers"]:
            if l["id"] == "clock":
                l["color"] = "#34D399"
        self.submit(self.a, self.save(self.a, w_draft3))

        prev_conflict = self.post(
            self.a,
            f"{self.base}/studio/garmin/sync/preview",
            {"source_platform": "wearos"},
        )
        self.assertEqual(prev_conflict["conflicts"], ["clock"])
        apply_conflict = self.post(
            self.a,
            f"{self.base}/studio/garmin/sync",
            {"source_platform": "wearos", "expected_head": g_v4},
            status=409,
        )
        self.assertEqual(apply_conflict["code"], "HEAD_CHANGED")
        self.assertEqual(apply_conflict["details"]["conflicting_layer_ids"], ["clock"])

        # Resolve choosing "proposal" (Wear OS color wins).
        resolved = self.post(
            self.a,
            f"{self.base}/studio/garmin/sync",
            {
                "source_platform": "wearos",
                "expected_head": g_v4,
                "choices": {"clock": "proposal"},
            },
            status=201,
        )
        res_layers = {l["id"]: l for l in resolved["revision"]["cff"]["layers"]}
        self.assertEqual(res_layers["clock"]["color"], "#34D399")
        self.assertNotEqual(g_v3, resolved["id"])

    def test_sync_guards_layer_cap_frozen_permissions_and_licenses(self):
        # 1. Missing source head -> 409, same platform -> 400.
        self.post(
            self.a,
            f"{self.base}/studio/garmin/sync/preview",
            {"source_platform": "wearos"},
            status=409,
        )
        self.post(
            self.a,
            f"{self.base}/studio/wearos/sync/preview",
            {"source_platform": "wearos"},
            status=400,
        )

        # 2. License / remix enforcement on source revision.
        no_remix = self._licensed_artwork(remix=False)
        w_draft = self.studio(self.a, "wearos")["draft"]
        w_draft["cff"]["layers"].insert(
            0,
            {
                "id": "bg",
                "type": "image",
                "asset": no_remix,
                "anchor": [0.5, 0.5],
                "fit": "cover",
                "crop": [0, 0, 1, 1],
            },
        )
        self.submit(self.a, self.save(self.a, w_draft))
        self.post(
            self.a,
            f"{self.base}/studio/garmin/sync/preview",
            {"source_platform": "wearos"},
            status=400,
        )
        self.post(
            self.a,
            f"{self.base}/studio/garmin/sync",
            {"source_platform": "wearos"},
            status=400,
        )

        # Swap to expired license -> 400; non-ready asset -> 400; valid remix=True -> 200/201.
        valid_aid = self._licensed_artwork(remix=True)
        w_draft = self.studio(self.a, "wearos")["draft"]
        w_draft["cff"]["layers"][0]["asset"] = valid_aid
        self.submit(self.a, self.save(self.a, w_draft))
        License.objects.filter(asset__public_id=valid_aid).update(
            expires=now() - timedelta(minutes=1)
        )
        self.post(
            self.a,
            f"{self.base}/studio/garmin/sync/preview",
            {"source_platform": "wearos"},
            status=400,
        )
        License.objects.filter(asset__public_id=valid_aid).update(expires=None)
        Asset.objects.filter(public_id=valid_aid).update(state="failed")
        self.post(
            self.a,
            f"{self.base}/studio/garmin/sync/preview",
            {"source_platform": "wearos"},
            status=400,
        )
        Asset.objects.filter(public_id=valid_aid).update(state="ready")

        # 3. Collaborator cannot apply sync (403); frozen project cannot apply sync (409).
        self.join()
        self.post(
            self.b,
            f"{self.base}/studio/garmin/sync",
            {"source_platform": "wearos"},
            status=403,
        )
        dispute = Dispute.objects.create(
            project=self.project, author=self.a, evidence="Dispute"
        )
        self.post(
            self.a,
            f"{self.base}/studio/garmin/sync",
            {"source_platform": "wearos"},
            status=409,
        )
        dispute.closed = now()
        dispute.save()

        # 4. Layer cap check: Huawei CFF v2 head has 13 custom image layers (+ 3 default = 16) + Wear OS adds 2 more -> > 16 -> 400!
        h_draft = self.studio(self.a, "huawei")["draft"]
        for i in range(13):
            h_draft["cff"]["layers"].insert(
                0,
                {
                    "id": f"h_img_{i}",
                    "type": "image",
                    "asset": valid_aid,
                    "anchor": [0.5, 0.5],
                    "fit": "cover",
                    "crop": [0, 0, 1, 1],
                },
            )
        h_rev = self.submit(self.a, self.save(self.a, h_draft))["id"]
        w_cap_draft = self.studio(self.a, "wearos")["draft"]
        w_cap_draft["cff"]["layers"].insert(
            0,
            {
                "id": "w_img_extra",
                "type": "image",
                "asset": valid_aid,
                "anchor": [0.5, 0.5],
                "fit": "cover",
                "crop": [0, 0, 1, 1],
            },
        )
        self.submit(self.a, self.save(self.a, w_cap_draft))
        self.post(
            self.a,
            f"{self.base}/studio/huawei/sync/preview",
            {"source_platform": "wearos"},
            status=400,
        )
        self.post(
            self.a,
            f"{self.base}/studio/huawei/sync",
            {"source_platform": "wearos", "expected_head": h_rev},
            status=400,
        )

    def test_sync_apply_409_rolls_back_phantom_variant_and_replay_preserves_overrides(self):
        # 1. Create wearos mainline so garmin does NOT exist yet.
        w_draft = self.studio(self.a, "wearos")["draft"]
        w_rev1 = self.submit(self.a, self.save(self.a, w_draft))["id"]
        self.assertFalse(
            Variant.objects.filter(project=self.project, platform="garmin").exists()
        )
        # 2. Send stale expected_head -> 409 HEAD_CHANGED must roll back get_or_create().
        self.post(
            self.a,
            f"{self.base}/studio/garmin/sync",
            {"source_platform": "wearos", "expected_head": w_rev1},
            status=409,
        )
        self.assertFalse(
            Variant.objects.filter(project=self.project, platform="garmin").exists()
        )
        # 3. Initial sync to garmin, then override day color on garmin, change clock color on wearos.
        sync1 = self.post(
            self.a,
            f"{self.base}/studio/garmin/sync",
            {"source_platform": "wearos", "expected_head": None},
            status=201,
        )
        g_draft = self.studio(self.a, "garmin")["draft"]
        for l in g_draft["cff"]["layers"]:
            if l["id"] == "day":
                l["color"] = "#FFAA00"
        g_rev2 = self.submit(self.a, self.save(self.a, g_draft))["id"]

        w_draft2 = self.studio(self.a, "wearos")["draft"]
        for l in w_draft2["cff"]["layers"]:
            if l["id"] == "clock":
                l["color"] = "#00EEFF"
        self.submit(self.a, self.save(self.a, w_draft2))

        idem = "sync-replay-overrides-key"
        first = self.post(
            self.a,
            f"{self.base}/studio/garmin/sync",
            {"source_platform": "wearos", "expected_head": g_rev2},
            key=idem,
            status=201,
        )
        replay = self.post(
            self.a,
            f"{self.base}/studio/garmin/sync",
            {"source_platform": "wearos", "expected_head": g_rev2},
            key=idem,
            status=201,
        )
        self.assertEqual(first["id"], replay["id"])
        self.assertIn("clock", first["changed_layers"])
        self.assertIn("day", first["preserved_overrides"])
        self.assertEqual(first["changed_layers"], replay["changed_layers"])
        self.assertEqual(first["preserved_overrides"], replay["preserved_overrides"])
