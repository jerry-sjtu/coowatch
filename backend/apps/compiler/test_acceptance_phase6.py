import base64
import io
import json
import subprocess
import tempfile
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from allauth.socialaccount.models import SocialAccount
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils.timezone import now
from PIL import Image

from apps.accounts.models import Admission, User
from apps.assets.models import Asset
from apps.assets.services import process_one
from apps.projects.models import Member, Project
from apps.releases.models import Release

from .garmin import GARMIN_DEVICES, GARMIN_RESOLUTION_BUCKETS


def _png_bytes(color=(30, 144, 255, 255), size=(240, 240)):
    buf = io.BytesIO()
    Image.new("RGBA", size, color).save(buf, "PNG")
    return buf.getvalue()


def _jpeg_bytes(color=(25, 110, 180), size=(160, 160)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


def _developer_der_b64():
    key = rsa.generate_private_key(public_exponent=65537, key_size=4096)
    der = key.private_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return base64.b64encode(der).decode("ascii")


class MockMonkeybrainsSubprocess:
    """Black-box mock for external monkeybrains.jar CLI invocations."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), dict(kwargs)))
        jungle_path = Path(argv[argv.index("-f") + 1])
        manifest_path = jungle_path.parent / "manifest.xml"
        assert jungle_path.exists()
        assert manifest_path.exists()

        out_path = Path(argv[argv.index("-o") + 1])
        if "-e" in argv:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("manifest.xml", manifest_path.read_bytes())
                zf.writestr("fenix847mm/watchface.prg", b"\xd0\x00\xd0\x00IQ_PRG")
            out_path.write_bytes(buf.getvalue())
        else:
            out_path.write_bytes(b"\xd0\x00\xd0\x00GARMIN_DEBUG_PRG")
        return subprocess.CompletedProcess(argv, 0, "BUILD SUCCESSFUL", "")


@override_settings(
    S3_BUCKET="",
    SECURE_SSL_REDIRECT=False,
    IMAGE_GATEWAY="",
    COMPILER_ENABLED=True,
    COMPILER_VERSION="wff-ciq-phase6-v1",
    PILOT_ENABLED={"huawei", "apple", "wearos", "garmin"},
)
class Phase6AcceptanceTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(override_settings(PRIVATE_ROOT=Path(tmp.name)))

        self.owner = User.objects.create_user(username="p6_owner", first_name="Owner")
        self.collab = User.objects.create_user(username="p6_collab", first_name="Collab")
        self.reviewer = User.objects.create_user(
            username="p6_reviewer", first_name="Reviewer", is_staff=True
        )
        self.reviewer.user_permissions.add(
            *Permission.objects.filter(
                codename__in=[
                    "verify_submission",
                    "review_batch",
                    "confirm_platform",
                ]
            )
        )

        self.clients = {}
        for idx, u in enumerate((self.owner, self.collab, self.reviewer), start=1):
            ident = SocialAccount.objects.create(
                user=u, provider="github", uid=f"p6-gh-{idx}"
            )
            Admission.objects.create(
                provider="github",
                uid=f"p6-gh-{idx}",
                bound_user=u,
                display_name=u.first_name,
            )
            c = Client()
            c.force_login(u)
            s = c.session
            s["identity"] = ident.pk
            s.save()
            self.clients[u] = c

        proj = self._post(self.owner, "projects", {"name": "GarminPulse"}, expected=201)
        self.project_id = proj["id"]
        self.project = Project.objects.get(public_id=self.project_id)
        self.project_slug = self.project.slug
        Member.objects.create(project=self.project, user=self.collab, role="creator")

    def _get(self, user, path, expected=200):
        r = self.clients[user].get("/api/v1/" + path)
        self.assertEqual(r.status_code, expected, r.content)
        return (
            r.json()
            if r.get("Content-Type", "").startswith("application/json")
            else r
        )

    def _post(self, user, path, data=None, expected=200, etag=None):
        headers = {"HTTP_IDEMPOTENCY_KEY": str(uuid.uuid4())}
        if etag is not None:
            headers["HTTP_IF_MATCH"] = f'"{etag}"'
        r = self.clients[user].post(
            "/api/v1/" + path,
            data if data is not None else {},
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

    def _upload_asset(self, user, kind, raw, *, remix=True, commercial=True):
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
                    "commercial": commercial,
                    "remix": remix,
                    "region": "*",
                    "proof": "P6-LIC-001",
                },
                expected=201,
            )
        return init["id"]

    def test_phase6_closed_loop_wearos_derive_to_garmin_compile_catalog_and_settlement(self):
        # 1. Start from an existing Wear OS variant with licensed remixable artwork + all core layers
        art_id = self._upload_asset(self.owner, "artwork", _png_bytes(), remix=True, commercial=True)
        wearos = self._post(self.owner, f"projects/{self.project_id}/studio/wearos", expected=200)
        wearos_cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "wearos-round-450",
            "theme": "tide",
            "aod": {
                "enabled": True,
                "maxOnPixelRatio": 0.15,
                "dimColor": "#7A8490",
                "pixelShift": True,
            },
            "layers": [
                {
                    "id": "bg_photo",
                    "type": "image",
                    "anchor": [0.5, 0.5],
                    "asset": art_id,
                    "fit": "contain",
                    "crop": [0.0, 0.0, 1.0, 1.0],
                    "size": 0.45,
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
                    "id": "bb_metric",
                    "type": "metric",
                    "anchor": [0.34, 0.68],
                    "binding": "body_battery",
                    "size": 0.05,
                    "color": "#4ADE80",
                    "aodVisible": False,
                },
                {
                    "id": "wx_metric",
                    "type": "metric",
                    "anchor": [0.66, 0.68],
                    "binding": "weather_temp",
                    "fallback": "battery_pct",
                    "template": "{value}°C",
                    "size": 0.05,
                    "color": "#60A5FA",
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
        saved_w = self._put_draft(
            self.owner,
            wearos["draft"]["id"],
            wearos_cff,
            wearos["draft"]["etag"],
            base=wearos["draft"]["base"],
        )
        self._post(
            self.owner,
            f"drafts/{wearos['draft']['id']}/revisions",
            {"note": "Wear OS baseline for Garmin derivation"},
            expected=201,
            etag=saved_w["etag"],
        )

        # 2. One-time derive to Garmin + 409 on repeat
        derived = self._post(
            self.owner,
            f"projects/{self.project_id}/studio/garmin/derive",
            {"source_platform": "wearos"},
            expected=201,
        )
        garmin_rev_id = derived["id"]
        derived_cff = derived["revision"]["cff"]
        self.assertEqual(derived_cff["target"], "garmin-round-454")
        self.assertEqual(derived_cff["schemaVersion"], 2)
        self.assertEqual(derived_cff["aod"]["maxOnPixelRatio"], 0.10)

        layers_by_id = {layer["id"]: layer for layer in derived_cff["layers"]}
        self.assertEqual(layers_by_id["bb_metric"].get("fallback"), "battery_pct")
        self.assertFalse(layers_by_id["sec_hand"]["aodVisible"])

        warnings_text = " | ".join(derived["warnings"]).lower()
        self.assertIn("body_battery", warnings_text)
        self.assertIn("weather_temp", warnings_text)
        self.assertIn("second", warnings_text)
        self.assertIn("0.10", warnings_text)

        # Repeating derivation returns 409 Conflict
        self._post(
            self.owner,
            f"projects/{self.project_id}/studio/garmin/derive",
            {"source_platform": "wearos"},
            expected=409,
        )

        # 3. Compile debug .prg + verify diagnostics & .prg downloads
        dbg_build = self._post(
            self.owner,
            f"projects/{self.project_id}/builds",
            {
                "revision": garmin_rev_id,
                "target_format": "garmin_prg",
                "signing_mode": "debug",
                "target_devices": ["fenix847mm"],
                "version_name": "0.9.0",
                "version_code": 9,
            },
            expected=202,
        )
        mock_cli = MockMonkeybrainsSubprocess()
        with (
            override_settings(GARMIN_DEBUG_KEY_DER_B64=""),
            patch("apps.compiler.services.subprocess.run", side_effect=mock_cli),
        ):
            call_command("worker", "--once", "--queue=compile")

        dbg_detail = self._get(self.owner, f"builds/{dbg_build['id']}")
        self.assertEqual(dbg_detail["state"], "done")
        self.assertIsNone(dbg_detail["release"])
        self.assertIsNotNone(dbg_detail["artifact"])
        self.assertEqual(dbg_detail["diagnostics"]["buckets"], ["round-454x454"])
        self.assertEqual(
            dbg_detail["diagnostics"]["devices"]["fenix847mm"]["status"], "ok"
        )
        self.assertGreater(dbg_detail["diagnostics"]["aod_on_pixel_ratio"], 0.0)
        self.assertLessEqual(dbg_detail["diagnostics"]["aod_on_pixel_ratio"], 0.10)

        dl_prg = self._get(self.collab, f"builds/{dbg_build['id']}/download", expected=200)
        self.assertEqual(dl_prg["Content-Type"], "application/octet-stream")
        self.assertIn(".prg", dl_prg["Content-Disposition"])
        self.assertTrue(dl_prg.content.startswith(b"\xd0\x00\xd0\x00"))

        dl_prg_asset = self._get(
            self.owner, f"assets/{dbg_detail['artifact']}/file", expected=200
        )
        self.assertIn(".prg", dl_prg_asset["Content-Disposition"])
        self.assertTrue(dl_prg_asset.content.startswith(b"\xd0\x00\xd0\x00"))

        # 4. Compile signed platform_store .iq + verify Release auto-registration & owner-only download
        dev_key_b64 = _developer_der_b64()
        store_build = self._post(
            self.owner,
            f"projects/{self.project_id}/builds",
            {
                "revision": garmin_rev_id,
                "target_format": "garmin_iq",
                "signing_mode": "platform_store",
                "version_name": "1.0.0",
                "version_code": 100,
                "register_release": True,
            },
            expected=202,
        )
        mock_store_cli = MockMonkeybrainsSubprocess()
        with (
            override_settings(GARMIN_DEVELOPER_KEY_DER_B64=dev_key_b64),
            patch("apps.compiler.services.subprocess.run", side_effect=mock_store_cli),
        ):
            call_command("worker", "--once", "--queue=compile")

        iq_detail = self._get(self.owner, f"builds/{store_build['id']}")
        self.assertEqual(iq_detail["state"], "done")
        self.assertIsNotNone(iq_detail["artifact"])
        self.assertIsNotNone(iq_detail["release"])
        self.assertNotIn(dev_key_b64[:16], json.dumps(iq_detail))
        self.assertEqual(
            set(iq_detail["diagnostics"]["devices"].keys()),
            set(GARMIN_DEVICES.keys()),
        )
        self.assertEqual(
            set(iq_detail["diagnostics"]["buckets"]),
            set(GARMIN_RESOLUTION_BUCKETS.keys()),
        )
        for mip_dev in ("fenix7x", "fenix7", "fr955", "fr255", "fenix7s", "fr55"):
            self.assertIn(mip_dev, iq_detail["diagnostics"]["devices"])
            self.assertEqual(
                iq_detail["diagnostics"]["devices"][mip_dev]["screen_type"], "mip"
            )

        rel_obj = Release.objects.get(public_id=iq_detail["release"])
        self.assertEqual(rel_obj.platform, "garmin")
        self.assertEqual(rel_obj.publisher, "Coowatch")
        self.assertEqual(rel_obj.region, "GLOBAL")
        self.assertEqual(rel_obj.version, "1.0.0")

        dl_iq = self._get(self.owner, f"builds/{store_build['id']}/download", expected=200)
        self.assertEqual(dl_iq["Content-Type"], "application/octet-stream")
        self.assertIn(".iq", dl_iq["Content-Disposition"])
        self.assertTrue(dl_iq.content.startswith(b"PK\x03\x04"))
        self._get(self.collab, f"builds/{store_build['id']}/download", expected=403)

        dl_iq_asset = self._get(
            self.owner, f"assets/{iq_detail['artifact']}/file", expected=200
        )
        self.assertIn(".iq", dl_iq_asset["Content-Disposition"])
        self.assertTrue(dl_iq_asset.content.startswith(b"PK\x03\x04"))

        # 5. Record device test + run Inspection (preflight) + sign off Snapshot
        photo_id = self._upload_asset(self.owner, "photo", _jpeg_bytes())
        self._post(
            self.owner,
            f"releases/{iq_detail['release']}/tests",
            {
                "photo": photo_id,
                "device": "fenix847mm",
                "watch_os": "5.0",
                "result": "pass",
                "notes": "Verified active + AOD pixel shift on Fenix 8",
                "tested_at": now().isoformat(),
            },
            expected=201,
        )
        pre = self._post(
            self.owner,
            f"releases/{iq_detail['release']}/preflight",
            {
                "revision": garmin_rev_id,
                "price_minor": 1000,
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
        self.assertIn("diagnostics", job_state["result"])
        self.assertIn("aod_on_pixel_ratio", job_state["result"]["diagnostics"])
        self.assertEqual(
            set(job_state["result"]["diagnostics"]["devices"].keys()),
            set(GARMIN_DEVICES.keys()),
        )

        snap = self._post(
            self.owner,
            f"releases/{iq_detail['release']}/snapshots",
            {
                "job": pre["id"],
                "shares": {
                    str(self.owner.public_id): 7000,
                    str(self.collab.public_id): 3000,
                },
                "fee_bps": 0,
                "differences": "Minor AOD outline brightness adjustment",
                "warning_reason": "Verified Garmin diagnostics and fallback warnings",
            },
            expected=201,
        )
        self._post(
            self.owner,
            f"snapshots/{snap['id']}/approve",
            {"digest": snap["digest"]},
            expected=200,
        )
        approved = self._post(
            self.collab,
            f"snapshots/{snap['id']}/approve",
            {"digest": snap["digest"]},
            expected=200,
        )
        self.assertEqual(approved["state"], "ready")

        # 6. Authorize Garmin publisher, submit with Connect IQ App UUID & receipt, approve & check public work()
        call_command(
            "publisher",
            self.project_id,
            str(self.owner.public_id),
            "Coowatch",
            "CIQ-PUB-PROOF-01",
            "garmin",
        )
        raw_app_uuid = "A1B2C3D4-E5F6-4789-ABCD-0123456789EF"
        norm_app_uuid = raw_app_uuid.lower()
        receipt_secret = "CIQ-STORE-RECEIPT-PRIVATE-991"

        sub = self._post(
            self.owner,
            f"releases/{iq_detail['release']}/submit",
            {
                "snapshot": snap["id"],
                "external_id": raw_app_uuid,
                "evidence": receipt_secret,
            },
            expected=201,
        )
        sale_time = now() - timedelta(hours=2)
        self._post(
            self.reviewer,
            f"submissions/{sub['id']}/verify",
            {
                "accept": True,
                "channel_start": (sale_time - timedelta(hours=1)).isoformat(),
                "reason": "Connect IQ Store listing verified",
            },
            expected=200,
        )

        pub_work = self._get(
            self.owner,
            f"works/{self.project_slug}?device=fenix847mm&os=5.0&phone=&region=GLOBAL&platform=garmin",
            expected=200,
        )
        self.assertEqual(pub_work["reason_code"], "OK")
        self.assertEqual(pub_work["action"], "OPEN_GARMIN")
        self.assertEqual(pub_work["app_uuid"], norm_app_uuid)
        self.assertEqual(pub_work["url"], f"https://apps.garmin.com/apps/{norm_app_uuid}")
        self.assertNotIn(receipt_secret, json.dumps(pub_work))

        # 7. Import garmin-v1 CSV (15% commission -> net 850 from gross 1000), review/post, verify 48h refund window
        utc_period = sale_time.astimezone(timezone.utc).strftime("%Y-%m")
        csv_body = "\n".join(
            [
                "transaction_id,app_uuid,region,sold_at,gross_minor,net_minor",
                f"CIQ-TX-001,{raw_app_uuid},GLOBAL,{sale_time.isoformat()},1000,",
            ]
        )
        batch = self._post(
            self.owner,
            "imports",
            {
                "template": "garmin-v1",
                "publisher": "Coowatch",
                "period": utc_period,
                "currency": "USD",
                "simulation": False,
                "csv": csv_body,
            },
            expected=201,
        )
        self.assertEqual(batch["template"], "garmin-v1")
        line = batch["lines"][0]
        self.assertEqual(line["external_id"], norm_app_uuid)
        self.assertEqual(line["gross_minor"], 1000)
        self.assertEqual(line["net_minor"], 850)
        self.assertEqual(line["commission_minor"], 150)
        self.assertEqual(
            line["refund_window_ends"],
            (sale_time + timedelta(hours=48)).isoformat(),
        )
        self.assertEqual(line["status"], "Ready to post")

        posted = self._post(
            self.reviewer,
            f"imports/{batch['id']}/review",
            {
                "line": line["id"],
                "accept": True,
                "reason": "Garmin payout statement matched",
                "snapshot": line["snapshot"],
                "file_hash": batch["file_hash"],
                "digest": batch["digest"],
                "category": "order",
            },
            expected=200,
        )
        self.assertEqual(posted["posted"], 850)

        # Within 48h refund window: operations shows in_refund_window=True and settle prepare is blocked (409)
        ops_locked = self._get(self.owner, "operations", expected=200)
        garmin_entries = [e for e in ops_locked["entries"] if e["source"] == "CIQ-TX-001"]
        self.assertEqual(len(garmin_entries), 2)  # owner (595) + collab (255)
        owner_entry = next(e for e in garmin_entries if e["party"] == str(self.owner.public_id))
        collab_entry = next(e for e in garmin_entries if e["party"] == str(self.collab.public_id))
        self.assertEqual(owner_entry["due"], 595)
        self.assertEqual(collab_entry["due"], 255)
        self.assertTrue(owner_entry["in_refund_window"])
        self.assertIsNotNone(owner_entry["refund_window_ends"])

        self._post(
            self.owner,
            f"allocations/{collab_entry['id']}/settle",
            {"action": "prepare", "amount": 255},
            expected=409,
        )

        # After 48h refund window elapses: in_refund_window=False and prepare -> pay -> receive succeeds
        after_48h = sale_time + timedelta(hours=49)
        with patch("apps.finance.operations.now", return_value=after_48h):
            ops_unlocked = self._get(self.owner, "operations", expected=200)
            unlocked_collab = next(
                e for e in ops_unlocked["entries"] if e["id"] == collab_entry["id"]
            )
            self.assertFalse(unlocked_collab["in_refund_window"])

            prep = self._post(
                self.owner,
                f"allocations/{collab_entry['id']}/settle",
                {"action": "prepare", "amount": 255},
                expected=200,
            )
            self.assertEqual(prep["state"], "pending")

            paid = self._post(
                self.owner,
                f"allocations/{collab_entry['id']}/settle",
                {
                    "action": "pay",
                    "amount": 255,
                    "proof": base64.b64encode(_jpeg_bytes()).decode("ascii"),
                },
                expected=200,
            )
            self.assertEqual(paid["state"], "paid")

            rcvd = self._post(
                self.collab,
                f"allocations/{collab_entry['id']}/settle",
                {"action": "receive", "amount": 255},
                expected=200,
            )
            self.assertEqual(rcvd["state"], "received")

    def test_apple_derive_aspect_normalization_and_utc_settlement_period(self):
        # Apple 396x484 -> Garmin 454x454 preserves aspect ratio, unlocks clock, clamps safe area
        art_id = self._upload_asset(self.owner, "artwork", _png_bytes(), remix=True, commercial=True)
        apple = self._post(self.owner, f"projects/{self.project_id}/studio/apple", expected=200)
        apple_clock = apple["draft"]["cff"]["layers"][-1]
        apple_cff = {
            "schemaVersion": 1,
            "profileVersion": 1,
            "target": "apple-photos-pilot",
            "theme": "tide",
            "layers": [
                {
                    "id": "bg",
                    "type": "image",
                    "anchor": [0.5, 0.5],
                    "asset": art_id,
                    "fit": "cover",
                    "crop": [0, 0, 1, 1],
                    "size": 1.0,
                },
                {
                    "id": "corner_badge",
                    "type": "image",
                    "anchor": [0.95, 0.05],
                    "asset": art_id,
                    "fit": "cover",
                    "crop": [0, 0, 1, 1],
                    "size": 0.16,
                },
                apple_clock,
            ],
        }
        saved_a = self._put_draft(
            self.owner,
            apple["draft"]["id"],
            apple_cff,
            apple["draft"]["etag"],
            base=apple["draft"]["base"],
        )
        self._post(
            self.owner,
            f"drafts/{apple['draft']['id']}/revisions",
            {"note": "Apple source for Garmin derive"},
            expected=201,
            etag=saved_a["etag"],
        )

        derived = self._post(
            self.owner,
            f"projects/{self.project_id}/studio/garmin/derive",
            {"source_platform": "apple"},
            expected=201,
        )
        cff = derived["revision"]["cff"]
        self.assertEqual(cff["target"], "garmin-round-454")
        self.assertEqual(cff["schemaVersion"], 2)
        layers = {layer["id"]: layer for layer in cff["layers"]}
        self.assertFalse(layers["clock"].get("locked", False))
        # corner_badge radially clamped inside Garmin round bezel
        dx = layers["corner_badge"]["anchor"][0] - 0.5
        dy = layers["corner_badge"]["anchor"][1] - 0.5
        self.assertLessEqual((dx * dx + dy * dy) ** 0.5, 0.485)
        # Aspect-scaled image size = 1.0 * (396 / 484) ≈ 0.8182
        self.assertAlmostEqual(layers["bg"]["size"], 396 / 484, places=3)
        self.assertTrue(any("locked" in w.lower() for w in derived["warnings"]))

        # Verify UTC period check on imports: 2026-12-01T00:30:00+08:00 is 2026-11 in UTC!
        call_command(
            "publisher",
            self.project_id,
            str(self.owner.public_id),
            "Coowatch",
            "CIQ-PUB-PROOF-02",
            "garmin",
        )
        boundary_csv = "\n".join(
            [
                "transaction_id,app_uuid,region,sold_at,gross_minor,net_minor",
                f"CIQ-UTC-01,{uuid.uuid4()},GLOBAL,2026-12-01T00:30:00+08:00,500,",
            ]
        )
        # Rejected when claiming UTC+8 month 2026-12
        self._post(
            self.owner,
            "imports",
            {
                "template": "garmin-v1",
                "publisher": "Coowatch",
                "period": "2026-12",
                "currency": "USD",
                "simulation": True,
                "csv": boundary_csv,
            },
            expected=400,
        )
        # Accepted for UTC month 2026-11 with 15% commission (500 * 0.85 = 425)
        utc_batch = self._post(
            self.owner,
            "imports",
            {
                "template": "garmin-v1",
                "publisher": "Coowatch",
                "period": "2026-11",
                "currency": "USD",
                "simulation": True,
                "csv": boundary_csv,
            },
            expected=201,
        )
        self.assertEqual(utc_batch["lines"][0]["net_minor"], 425)
        self.assertEqual(utc_batch["lines"][0]["commission_minor"], 75)
