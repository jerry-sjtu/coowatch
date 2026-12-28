"""End-to-end tests for CFF v3, Wear OS/Garmin v3 compilers, Deep Agents, and AG-UI 1.0 SSE bridge."""

import json
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from apps.assets.services import verify_font, verify_svg
from apps.compiler.garmin_v3 import GarminCiqEmitterV3
from apps.compiler.wearos_v3 import WearOsWffEmitterV3
from apps.projects.models import Member, Project
from apps.studio.cff_v3 import (
    eval_expression_v3,
    map_v3_to_platform,
    parse_expression_v3,
    validate_v3_design,
)
from apps.studio.fonts import resolve_catalog_ttf_path
from apps.studio.models import Draft, Revision, Variant
from apps.studio.render import read_asset
from apps.studio.render_v3 import render_preview_matrix

from .presets import build_pipboy_cff_v3

User = get_user_model()


def _parse_sse_events(streaming_content) -> list[dict]:
    raw = b"".join(
        chunk if isinstance(chunk, bytes) else chunk.encode("utf-8")
        for chunk in streaming_content
    ).decode("utf-8")
    events = []
    for block in raw.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload:
                    events.append(json.loads(payload))
    return events


class CffV3AndAgentTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="creator", email="creator@example.com", password="pw", first_name="Alex"
        )
        self.project = Project.objects.create(name="PipBoy Retro", slug="pipboy-retro")
        Member.objects.create(project=self.project, user=self.user, role="owner")
        self.wearos_variant = Variant.objects.create(project=self.project, platform="wearos")
        self.garmin_variant = Variant.objects.create(project=self.project, platform="garmin")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_svg_and_font_asset_security_verification(self):
        valid_svg = b'<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><circle cx="12" cy="12" r="8"/></svg>'
        self.assertIn(b"circle", verify_svg(valid_svg))

        with self.assertRaises(ValueError):
            verify_svg(b'<svg><script>alert(1)</script></svg>')
        with self.assertRaises(ValueError):
            verify_svg(b'<svg onload="evil()"><rect width="10" height="10"/></svg>')
        with self.assertRaises(ValueError):
            verify_svg(b'<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><svg/>')

        ttf_path = resolve_catalog_ttf_path("Share Tech Mono")
        self.assertIsNotNone(ttf_path)
        self.assertEqual(verify_font(ttf_path.read_bytes()), ttf_path.read_bytes())
        with self.assertRaises(ValueError):
            verify_font(b"not-a-font")

    def test_cff_v3_expression_engine(self):
        ctx = {"notification_count": 3, "bluetooth_connected": 0, "battery_pct": 50}
        self.assertEqual(eval_expression_v3("notification_count > 0 ? 1.0 : 0.28", ctx), 1.0)
        self.assertEqual(eval_expression_v3("bluetooth_connected > 0 ? 1.0 : 0.28", ctx), 0.28)
        self.assertEqual(eval_expression_v3("clamp(battery_pct / 100, 0, 1)", ctx), 0.5)

        with self.assertRaises(ValidationError):
            parse_expression_v3("unknown_var > 0")
        with self.assertRaises(ValidationError):
            parse_expression_v3("10 / 0")

    def test_pipboy_cff_v3_validation_render_and_dual_platform_compilers(self):
        cff = build_pipboy_cff_v3(self.project, self.user, platform="wearos")
        resolved_assets = validate_v3_design(self.wearos_variant, cff)
        self.assertGreaterEqual(len(resolved_assets), 8)

        assets_bytes = {k: read_asset(a) for k, a in resolved_assets.items()}
        matrix = render_preview_matrix(cff, assets_bytes, palette_name="pipboy_green")
        self.assertEqual(matrix["blocks"], [])
        self.assertGreater(len(matrix["active_png"]), 1000)
        self.assertGreater(len(matrix["mip64_png"]), 1000)
        self.assertLessEqual(matrix["aod_on_pixel_ratio"], 0.10)

        # Compile Wear OS WFF v3
        rev_w = Revision.objects.create(
            variant=self.wearos_variant,
            author=self.user,
            seq=1,
            cff=cff,
            digest="a" * 64,
            note="Pip-Boy v3",
            main=True,
        )
        dummy_build_w = type(
            "BuildStub",
            (),
            {
                "project": self.project,
                "revision": rev_w,
                "package_name": "com.coowatch.pipboy",
                "version_name": "1.0.1",
                "version_code": 1,
                "signing_mode": "debug",
                "target_devices": ["wearos-round-450"],
            },
        )()
        with tempfile.TemporaryDirectory() as tmp:
            w_dir = Path(tmp) / "wearos"
            w_diag = WearOsWffEmitterV3().emit(dummy_build_w, rev_w, resolved_assets, w_dir)
            self.assertEqual(w_diag["schema_version"], 3)
            self.assertIn("pipboy_green", w_diag["palette_presets"])
            self.assertIn("new_vegas_amber", w_diag["palette_presets"])
            self.assertTrue((w_dir / "res" / "raw" / "watchface.xml").is_file())
            xml_text = (w_dir / "res" / "raw" / "watchface.xml").read_text(encoding="utf-8")
            ET.fromstring(xml_text)
            self.assertIn("ColorConfiguration", xml_text)
            self.assertIn("PartAnimatedImage", xml_text)
            self.assertIn("<Condition>", xml_text)
            self.assertIn("<Launch", xml_text)
            self.assertIn("@font/", xml_text)
            self.assertTrue(any((w_dir / "res" / "font").glob("*.ttf")))

        # Project & Compile Garmin CIQ v3
        garmin_cff, map_warnings = map_v3_to_platform(cff, "garmin")
        self.assertTrue(any("tapAction" in w for w in map_warnings))
        garmin_assets = validate_v3_design(self.garmin_variant, garmin_cff)
        rev_g = Revision.objects.create(
            variant=self.garmin_variant,
            author=self.user,
            seq=1,
            cff=garmin_cff,
            digest="b" * 64,
            note="Pip-Boy Garmin v3",
            main=True,
        )
        dummy_build_g = type(
            "BuildStub",
            (),
            {
                "project": self.project,
                "revision": rev_g,
                "version_name": "1.0.1",
                "target_devices": ["fenix847mm", "fenix7", "fr55"],
            },
        )()
        with tempfile.TemporaryDirectory() as tmp:
            g_dir = Path(tmp) / "garmin"
            g_diag = GarminCiqEmitterV3().emit(dummy_build_g, rev_g, garmin_assets, g_dir)
            self.assertEqual(g_diag["schema_version"], 3)
            self.assertIn("fenix847mm", g_diag["devices"])
            self.assertTrue((g_dir / "source" / "CoowatchView.mc").is_file())
            self.assertTrue((g_dir / "resources" / "settings" / "settings.xml").is_file())
            self.assertTrue((g_dir / "resources-round-454x454" / "fonts" / "FntV3_0.fnt").is_file())

    def test_agui_1_0_full_pipboy_conversation_interrupt_edit_build_and_commit(self):
        # 1. Create thread
        resp = self.client.post(
            f"/api/v1/projects/{self.project.public_id}/agent/wearos/threads",
            data=json.dumps({"title": "Pip-Boy Session"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 201)
        thread_id = resp.json()["id"]

        # 2. Send initial Pip-Boy prompt -> expects art-director subagent + ASSET_PICKER interrupt
        run1 = self.client.post(
            f"/api/v1/agent/threads/{thread_id}/run",
            data=json.dumps(
                {
                    "threadId": thread_id,
                    "runId": "run-1",
                    "messages": [{"id": "u1", "role": "user", "content": "帮我做一个 Pip-Boy 复古荧光绿 CRT 表盘"}],
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(run1.status_code, 200)
        self.assertEqual(run1["Content-Type"], "text/event-stream")
        ev1 = _parse_sse_events(run1.streaming_content)
        types1 = [e["type"] for e in ev1]
        self.assertEqual(types1[0], "RUN_STARTED")
        self.assertIn("SUBAGENT_STARTED", types1)
        self.assertIn("ACTIVITY_SNAPSHOT", types1)
        self.assertEqual(types1[-1], "RUN_FINISHED")
        outcome1 = ev1[-1]["outcome"]
        self.assertEqual(outcome1["type"], "interrupt")
        interrupt_id = outcome1["interrupts"][0]["id"]
        chosen_cand = outcome1["interrupts"][0]["payload"]["candidates"][0]

        # 3. Resume interrupt -> scene-architect composes CFF v3 + visual critique + WATCHFACE_PREVIEW
        run2 = self.client.post(
            f"/api/v1/agent/threads/{thread_id}/run",
            data=json.dumps(
                {
                    "threadId": thread_id,
                    "runId": "run-2",
                    "messages": [],
                    "resume": [
                        {
                            "interruptId": interrupt_id,
                            "status": "resolved",
                            "payload": {
                                "style": chosen_cand["id"],
                                "asset_id": chosen_cand["asset_id"],
                                "palette": "pipboy_green",
                            },
                        }
                    ],
                }
            ),
            content_type="application/json",
        )
        ev2 = _parse_sse_events(run2.streaming_content)
        self.assertEqual(ev2[-1]["outcome"]["type"], "success")
        self.assertTrue(any(e["type"] == "STATE_DELTA" for e in ev2))
        self.assertTrue(
            any(e.get("activityType") == "WATCHFACE_PREVIEW" for e in ev2)
        )
        draft = Draft.objects.get(variant=self.wearos_variant, author=self.user)
        self.assertEqual(draft.cff["schemaVersion"], 3)

        # 4. Click-to-reference targeted tweak (@node:mascot_walk) + palette switch
        run3 = self.client.post(
            f"/api/v1/agent/threads/{thread_id}/run",
            data=json.dumps(
                {
                    "threadId": thread_id,
                    "runId": "run-3",
                    "messages": [
                        {
                            "id": "u2",
                            "role": "user",
                            "content": "@node:mascot_walk 放大 15%，动画调成 4fps，顺便切换琥珀黄",
                        }
                    ],
                    "context": [{"description": "selected_node", "value": {"nodeId": "mascot_walk"}}],
                }
            ),
            content_type="application/json",
        )
        ev3 = _parse_sse_events(run3.streaming_content)
        self.assertEqual(ev3[-1]["outcome"]["type"], "success")
        draft.refresh_from_db()
        self.assertEqual(draft.cff["palettes"]["default"], "new_vegas_amber")
        mascot = next(n for n in draft.cff["nodes"] if n["id"] == "mascot_walk")
        self.assertEqual(mascot["fps"], 4)
        self.assertGreater(mascot["w"], 0.21)

        # 5. Cross-platform compile verification
        run4 = self.client.post(
            f"/api/v1/agent/threads/{thread_id}/run",
            data=json.dumps(
                {
                    "threadId": thread_id,
                    "runId": "run-4",
                    "messages": [{"id": "u3", "role": "user", "content": "帮我编译 Wear OS 和 Garmin 包"}],
                }
            ),
            content_type="application/json",
        )
        ev4 = _parse_sse_events(run4.streaming_content)
        build_acts = [e for e in ev4 if e.get("activityType") == "BUILD_REPORT" and e.get("content", {}).get("status") == "done"]
        self.assertTrue(build_acts)
        report = build_acts[-1]["content"]["report"]
        self.assertEqual(report["wearos"]["status"], "ok")
        self.assertEqual(report["garmin"]["status"], "ok")

        # 6. Commit flow with HITL confirmation -> creates Mainline Revision v1
        run5 = self.client.post(
            f"/api/v1/agent/threads/{thread_id}/run",
            data=json.dumps(
                {
                    "threadId": thread_id,
                    "runId": "run-5",
                    "messages": [{"id": "u4", "role": "user", "content": "保存为主线版本"}],
                }
            ),
            content_type="application/json",
        )
        ev5 = _parse_sse_events(run5.streaming_content)
        self.assertEqual(ev5[-1]["outcome"]["type"], "interrupt")
        commit_int_id = ev5[-1]["outcome"]["interrupts"][0]["id"]

        run6 = self.client.post(
            f"/api/v1/agent/threads/{thread_id}/run",
            data=json.dumps(
                {
                    "threadId": thread_id,
                    "runId": "run-6",
                    "messages": [],
                    "resume": [
                        {
                            "interruptId": commit_int_id,
                            "status": "resolved",
                            "payload": {"approved": True, "note": "Ship Pip-Boy v1"},
                        }
                    ],
                }
            ),
            content_type="application/json",
        )
        ev6 = _parse_sse_events(run6.streaming_content)
        self.assertEqual(ev6[-1]["outcome"]["type"], "success")
        self.wearos_variant.refresh_from_db()
        self.assertIsNotNone(self.wearos_variant.head)
        self.assertEqual(self.wearos_variant.head.seq, 1)
        self.assertGreaterEqual(self.wearos_variant.head.reference_set.count(), 8)

    def test_pure_text_analog_chronograph_and_dual_compile(self):
        """Verify pure-text non-PipBoy request synthesizes an analog chronograph with hands and compiles cleanly."""
        resp = self.client.post(
            f"/api/v1/projects/{self.project.public_id}/agent/wearos/threads",
            data=json.dumps({"title": "Swiss Chrono"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 201)
        thread_id = resp.json()["id"]

        run1 = self.client.post(
            f"/api/v1/agent/threads/{thread_id}/run",
            data=json.dumps(
                {
                    "threadId": thread_id,
                    "runId": "chrono-1",
                    "messages": [
                        {
                            "id": "c1",
                            "role": "user",
                            "content": "帮我设计一个瑞士机械计时指针表盘，带左右对称子表盘和底部日期窗",
                        }
                    ],
                }
            ),
            content_type="application/json",
        )
        ev1 = _parse_sse_events(run1.streaming_content)
        self.assertEqual(ev1[-1]["outcome"]["type"], "interrupt")
        interrupt = ev1[-1]["outcome"]["interrupts"][0]
        self.assertEqual(interrupt["payload"]["defaultArchetype"], "analog_chrono")
        self.assertTrue(any(c["id"] == "vector_only" for c in interrupt["payload"]["candidates"]))

        run2 = self.client.post(
            f"/api/v1/agent/threads/{thread_id}/run",
            data=json.dumps(
                {
                    "threadId": thread_id,
                    "runId": "chrono-2",
                    "messages": [],
                    "resume": [
                        {
                            "interruptId": interrupt["id"],
                            "status": "resolved",
                            "payload": {
                                "archetype": "analog_chrono",
                                "style": "vector_only",
                                "asset_id": None,
                                "palette": "primary",
                            },
                        }
                    ],
                }
            ),
            content_type="application/json",
        )
        ev2 = _parse_sse_events(run2.streaming_content)
        self.assertEqual(ev2[-1]["outcome"]["type"], "success")

        draft = Draft.objects.get(variant=self.wearos_variant, author=self.user)
        node_types = {n["type"] for n in draft.cff["nodes"]}
        self.assertIn("hand", node_types)
        self.assertIn("progress", node_types)
        self.assertNotIn("sprite", node_types)

        # Verify Wear OS + Garmin compilation succeeds on the pure-text analog chronograph
        run3 = self.client.post(
            f"/api/v1/agent/threads/{thread_id}/run",
            data=json.dumps(
                {
                    "threadId": thread_id,
                    "runId": "chrono-3",
                    "messages": [{"id": "c2", "role": "user", "content": "帮我编译 Wear OS 和 Garmin 包"}],
                }
            ),
            content_type="application/json",
        )
        ev3 = _parse_sse_events(run3.streaming_content)
        build_acts = [e for e in ev3 if e.get("activityType") == "BUILD_REPORT" and e.get("content", {}).get("status") == "done"]
        self.assertTrue(build_acts)
        report = build_acts[-1]["content"]["report"]
        self.assertEqual(report["wearos"]["status"], "ok")
        self.assertEqual(report["garmin"]["status"], "ok")

    def test_multimodal_reference_image_palette_extraction_and_patch_tool(self):
        """Verify uploading a reference image extracts its palette, persists preview, and drives synthesis."""
        import base64
        import io
        from PIL import Image, ImageDraw
        from .tools import build_agent_tools

        # Create a synthetic navy + vibrant coral-orange reference image
        img = Image.new("RGBA", (96, 96), (8, 18, 42, 255))
        draw = ImageDraw.Draw(img)
        draw.ellipse((18, 18, 78, 78), outline=(255, 92, 48, 255), width=8)
        draw.rectangle((36, 40, 60, 56), fill=(255, 92, 48, 255))
        buf = io.BytesIO()
        img.save(buf, "PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        data_url = f"data:image/png;base64,{b64}"

        resp = self.client.post(
            f"/api/v1/projects/{self.project.public_id}/agent/wearos/threads",
            data=json.dumps({"title": "Ref Image Session"}),
            content_type="application/json",
        )
        thread_id = resp.json()["id"]

        run1 = self.client.post(
            f"/api/v1/agent/threads/{thread_id}/run",
            data=json.dumps(
                {
                    "threadId": thread_id,
                    "runId": "ref-1",
                    "messages": [
                        {
                            "id": "r1",
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "参考这张图的配色做一个户外战术运动表盘"},
                                {
                                    "type": "image",
                                    "dataUrl": data_url,
                                    "source": {"type": "data", "value": b64, "mimeType": "image/png"},
                                },
                            ],
                        }
                    ],
                }
            ),
            content_type="application/json",
        )
        ev1 = _parse_sse_events(run1.streaming_content)
        tool_names = [e.get("toolCallName") for e in ev1 if e.get("type") == "TOOL_CALL_START"]
        self.assertIn("analyze_reference_image", tool_names)
        self.assertIn("generate_image_assets", tool_names)

        interrupt = ev1[-1]["outcome"]["interrupts"][0]
        payload = interrupt["payload"]
        self.assertEqual(payload["defaultArchetype"], "tactical_telemetry")
        self.assertEqual(payload["defaultPalette"], "reference_match")
        self.assertIsNotNone(payload["referenceImage"])
        self.assertIsNotNone(payload["extractedPalette"])

        # Thread detail should retain reference image preview URL in messages
        detail = self.client.get(f"/api/v1/agent/threads/{thread_id}").json()
        self.assertTrue(detail["messages"][0]["images"])

        # Resume with extracted reference palette
        run2 = self.client.post(
            f"/api/v1/agent/threads/{thread_id}/run",
            data=json.dumps(
                {
                    "threadId": thread_id,
                    "runId": "ref-2",
                    "messages": [],
                    "resume": [
                        {
                            "interruptId": interrupt["id"],
                            "status": "resolved",
                            "payload": {
                                "archetype": "tactical_telemetry",
                                "style": "vector_only",
                                "asset_id": None,
                                "palette": "reference_match",
                            },
                        }
                    ],
                }
            ),
            content_type="application/json",
        )
        ev2 = _parse_sse_events(run2.streaming_content)
        self.assertEqual(ev2[-1]["outcome"]["type"], "success")

        draft = Draft.objects.get(variant=self.wearos_variant, author=self.user)
        self.assertIn("reference_match", draft.cff["palettes"]["presets"])

        # Verify surgical patch_cff_v3 tool directly
        tools = build_agent_tools(self.project, self.wearos_variant, self.user, draft)
        patch_res = json.loads(
            tools["patch_cff_v3"].invoke(
                {"patch_json": json.dumps([{"op": "replace", "path": "/name", "value": "Patched Tactical Dial"}])}
            )
        )
        self.assertTrue(patch_res["ok"])
        draft.refresh_from_db()
        self.assertEqual(draft.cff["name"], "Patched Tactical Dial")

    def test_thread_rename_delete_and_ownership_isolation(self):
        # Create a thread owned by self.user
        create_resp = self.client.post(
            f"/api/v1/projects/{self.project.public_id}/agent/wearos/threads",
            data=json.dumps({"title": "Original Title"}),
            content_type="application/json",
        )
        self.assertEqual(create_resp.status_code, 201)
        thread_id = create_resp.json()["id"]

        # PATCH renames thread, trims whitespace, returns _thread_summary (200)
        patch_resp = self.client.patch(
            f"/api/v1/agent/threads/{thread_id}",
            data=json.dumps({"title": "  Renamed Watch Face  "}),
            content_type="application/json",
        )
        self.assertEqual(patch_resp.status_code, 200)
        body = patch_resp.json()
        self.assertEqual(body["id"], thread_id)
        self.assertEqual(body["title"], "Renamed Watch Face")
        self.assertEqual(body["platform"], "wearos")
        self.assertIn("created", body)
        self.assertIn("updated", body)

        # GET reflects updated title and keeps full detail shape
        get_resp = self.client.get(f"/api/v1/agent/threads/{thread_id}")
        self.assertEqual(get_resp.status_code, 200)
        self.assertEqual(get_resp.json()["title"], "Renamed Watch Face")
        self.assertIn("state", get_resp.json())

        # PATCH caps long titles at 120 chars
        long_resp = self.client.patch(
            f"/api/v1/agent/threads/{thread_id}",
            data=json.dumps({"title": "A" * 150}),
            content_type="application/json",
        )
        self.assertEqual(long_resp.status_code, 200)
        self.assertEqual(len(long_resp.json()["title"]), 120)

        # PATCH rejects empty, whitespace-only, missing, or non-string titles with 400
        for bad_payload in [{"title": ""}, {"title": "   \t\n  "}, {}, {"title": 123}]:
            bad_resp = self.client.patch(
                f"/api/v1/agent/threads/{thread_id}",
                data=json.dumps(bad_payload),
                content_type="application/json",
            )
            self.assertEqual(bad_resp.status_code, 400)

        # Another user (even a member of the same project) cannot PATCH or DELETE
        other_user = User.objects.create_user(
            username="other", email="other@example.com", password="pw"
        )
        Member.objects.create(project=self.project, user=other_user, role="editor")
        other_client = APIClient()
        other_client.force_authenticate(other_user)

        other_patch = other_client.patch(
            f"/api/v1/agent/threads/{thread_id}",
            data=json.dumps({"title": "Hijacked"}),
            content_type="application/json",
        )
        self.assertEqual(other_patch.status_code, 404)

        other_delete = other_client.delete(f"/api/v1/agent/threads/{thread_id}")
        self.assertEqual(other_delete.status_code, 404)

        # Thread still exists for owner
        still_there = self.client.get(f"/api/v1/agent/threads/{thread_id}")
        self.assertEqual(still_there.status_code, 200)

        # Owner can DELETE thread (204) and subsequent GET returns 404
        del_resp = self.client.delete(f"/api/v1/agent/threads/{thread_id}")
        self.assertEqual(del_resp.status_code, 204)

        after_del = self.client.get(f"/api/v1/agent/threads/{thread_id}")
        self.assertEqual(after_del.status_code, 404)
