import base64
import io
import json
import tempfile
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from allauth.socialaccount.models import SocialAccount
from django.core.management import call_command
from django.db import connections
from django.test import (
    Client,
    TestCase,
    TransactionTestCase,
    override_settings,
    skipUnlessDBFeature,
)
from django.utils.timezone import now

from apps.accounts.models import Admission, User
from apps.assets.models import Asset
from apps.assets.services import process_one
from apps.projects.models import Member, Project
from apps.releases.tests import archive, photo

from . import jobs
from .models import Link, Revision, Signer, Snapshot, Task
from .render import PALETTES, backdrop, png


class StudioSetup:
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(
            override_settings(
                PRIVATE_ROOT=Path(folder.name),
                S3_BUCKET="",
                SECURE_SSL_REDIRECT=False,
                IMAGE_GATEWAY="",
                IMAGE_MODEL="local-tides-v1",
                IMAGE_DAILY_LIMIT=20,
                PILOT_ENABLED={"huawei", "apple"},
            )
        )
        self.a, self.b, self.c = [
            User.objects.create_user(username=name, first_name=name)
            for name in ("Lin", "He", "Mo")
        ]
        self.clients = {}
        for u in (self.a, self.b, self.c):
            identity = SocialAccount.objects.create(
                user=u, provider="github", uid=str(u.pk)
            )
            Admission.objects.create(
                provider="github",
                uid=str(u.pk),
                bound_user=u,
                display_name=u.first_name,
            )
            client = Client()
            client.force_login(u)
            session = client.session
            session["identity"] = identity.pk
            session.save()
            self.clients[u] = client
        self.p = self.post(self.a, "projects", {"name": "Tides"})["id"]
        self.project = Project.objects.get(public_id=self.p)
        self.base = "projects/" + self.p

    def post(self, u, path, data=None, status=None, key=None, etag=None, put=False):
        headers = {"HTTP_IDEMPOTENCY_KEY": key or str(uuid.uuid4())}
        if etag is not None:
            headers["HTTP_IF_MATCH"] = f'"{etag}"'
        client = self.clients[u]
        r = (client.put if put else client.post)(
            "/api/v1/" + path, data or {}, content_type="application/json", **headers
        )
        if status:
            self.assertEqual(r.status_code, status, r.content)
        else:
            self.assertTrue(200 <= r.status_code < 300, r.content)
        return r.json()

    def studio(self, u, platform="huawei"):
        return self.post(u, self.base + "/studio/" + platform)

    def first(self):
        draft = self.studio(self.a)["draft"]
        return self.submit(self.a, draft)["id"]

    def save(self, u, d, **kw):
        return self.post(u, "drafts/" + d["id"], d, put=True, etag=d["etag"], **kw)

    def submit(self, u, d, proposal=False, **kw):
        return self.post(
            u,
            "drafts/" + d["id"] + ("/proposals" if proposal else "/revisions"),
            {"note": "Initial", "minutes": 13},
            etag=d["etag"],
            **kw,
        )

    def join(self):
        invite = self.post(
            self.a, self.base + "/invites", {"recipient": str(self.b.public_id)}
        )
        self.post(self.b, "invites/accept", invite)
        return invite

    def upload(self, kind, raw, u=None):
        u = u or self.a
        entry = self.post(
            u, "assets/uploads", {"kind": kind, "project": self.p, "size": len(raw)}
        )
        self.assertEqual(
            self.clients[u]
            .put(entry["url"], raw, content_type="application/octet-stream")
            .status_code,
            204,
        )
        self.post(u, "assets/" + entry["id"] + "/complete")
        self.assertTrue(process_one())
        return entry["id"]

    def package(self, version="1", test=True):
        asset = self.upload("huawei", archive("huawei") + version.encode())
        r = self.post(
            self.a,
            "releases",
            {
                "project": self.p,
                "name": "Tides",
                "platform": "huawei",
                "revision": self.studio(self.a)["head"],
                "version": version,
                "artifact": asset,
                "publisher": "Designer",
                "region": "CN",
            },
        )
        if test:
            self.post(
                self.a,
                "releases/" + r["id"] + "/tests",
                {
                    "device": "pilot",
                    "watch_os": "1",
                    "photo": self.upload("photo", photo()),
                    "tested_at": now().isoformat(),
                    "result": "pass",
                    "notes": "Confirmed",
                },
            )
        return "releases/" + r["id"]

    def check(self, path, rev):
        job = self.post(
            self.a,
            path + "/preflight",
            {
                "revision": rev,
                "price_minor": 100,
                "currency": "USD",
                "region": "CN",
                "publisher": "Designer",
            },
        )
        self.assertTrue(jobs.work())
        return self.clients[self.a].get("/api/v1/jobs/" + job["id"]).json()

    def proposal(self, u, anchor):
        d = self.studio(u)["draft"]
        d["cff"]["layers"][0]["anchor"] = anchor
        return self.submit(u, self.save(u, d), True)["id"]


class Studio(StudioSetup, TestCase):
    def test_invites_and_flattened_preview(self):
        rev = self.first()
        invite = self.post(
            self.a, self.base + "/invites", {"recipient": str(self.b.public_id)}
        )
        self.post(self.c, "invites/accept", invite, 404)
        self.post(self.a, "invites/" + invite["id"] + "/revoke")
        self.post(self.b, "invites/accept", invite, 409)
        another = self.post(
            self.a, self.base + "/invites", {"recipient": str(self.b.public_id)}
        )
        Link.objects.update(expires=now() - timedelta(seconds=1))
        self.post(self.b, "invites/accept", another, 409)
        accepted = self.join()
        self.post(self.b, "invites/accept", accepted, 409)
        item = self.post(self.a, self.base + "/invites", {"revision": rev})
        self.post(self.c, "invites/accept", item, 404)
        self.post(self.c, self.base + "/studio/huawei", status=404)
        guest = Client()
        self.assertEqual(
            guest.post("/api/v1/preview", item)["Content-Type"], "image/png"
        )
        self.post(self.a, "invites/" + item["id"] + "/revoke")
        self.assertEqual(guest.post("/api/v1/preview", item).status_code, 404)

    def test_stale_and_invalid_drafts(self):
        self.first()
        self.join()
        d = self.studio(self.a)["draft"]
        self.save(self.b, d, status=404)
        self.save(self.a, d)
        self.save(self.a, d, status=412)
        for change in [
            {"schemaVersion": 1},
            {"target": "wrong"},
            {"layers": [d["cff"]["layers"][0]] * 2},
        ]:
            current = self.studio(self.a)["draft"]
            current["cff"].update(change)
            self.save(self.a, current, status=400)
        apple = self.studio(self.a, "apple")["draft"]
        self.assertEqual(apple["cff"]["schemaVersion"], 2)
        self.assertEqual(apple["cff"]["aod"], {"enabled": False})
        apple["cff"]["layers"][0]["anchor"] = [0, 0]
        self.save(self.a, apple, status=400)
        apple = self.studio(self.a, "apple")["draft"]
        apple["cff"]["aod"] = {"enabled": True}
        self.save(self.a, apple, status=400)
        aid = self.upload("artwork", photo())
        self.post(
            self.a,
            f"{self.base}/assets/{aid}/license",
            {"region": "*", "commercial": False, "remix": True, "proof": "OK"},
        )
        apple = self.studio(self.a, "apple")["draft"]
        apple["cff"]["layers"].insert(
            0,
            {
                "id": "photo_aod",
                "type": "image",
                "asset": aid,
                "anchor": [0.5, 0.5],
                "fit": "contain",
                "crop": [0, 0, 1, 1],
                "aodVisible": True,
            },
        )
        self.save(self.a, apple, status=400)
        apple["cff"]["layers"][0].pop("aodVisible")
        self.save(self.a, apple)
        apple = self.studio(self.a, "apple")["draft"]
        apple["cff"]["layers"].insert(
            0,
            {
                "id": "hour_hand",
                "type": "hand",
                "unit": "hour",
                "anchor": [0.5, 0.5],
                "length": 0.3,
                "width": 0.02,
                "color": "#FFFFFF",
            },
        )
        self.save(self.a, apple, status=400)

    def test_collision_sign_resign_replace(self):
        rev = self.first()
        self.join()
        prop = self.proposal(self.b, [0.51, 0.35])
        d = self.studio(self.a)["draft"]
        d["cff"]["layers"][0]["anchor"] = [0.49, 0.3]
        head = self.submit(self.a, self.save(self.a, d))["id"]
        merge = "proposals/" + prop + "/merge"
        self.post(self.b, merge, {"expected_head": head}, 403)
        conflict = self.post(self.a, merge, {"expected_head": rev}, 409)
        self.assertIn("clock", conflict["details"]["conflicting_layer_ids"])
        self.post(self.a, merge, {"expected_head": head}, 409)
        merged = self.post(
            self.a, merge, {"expected_head": head, "choices": {"clock": "proposal"}}
        )["id"]
        self.assertEqual(self.studio(self.b)["draft"]["base"], rev)
        self.assertEqual(
            self.studio(self.a)["history"][0]["cff"]["layers"][0]["anchor"],
            [0.51, 0.35],
        )
        r = self.package()
        job = self.check(r, merged)
        self.assertEqual(job["result"]["blocks"], [])
        a, b = str(self.a.public_id), str(self.b.public_id)
        terms = {"job": job["id"], "shares": {a: 10000}, "differences": "Confirmed"}
        self.post(self.a, r + "/snapshots", terms, 400)
        terms["shares"] = {a: 6000, b: 4000}
        item = self.post(self.a, r + "/snapshots", terms)
        path = "snapshots/" + item["id"] + "/approve"
        self.post(self.a, path, {"digest": "0" * 64}, 409)
        for _ in range(2):
            self.assertEqual(self.post(self.a, path, item)["state"], "signing")
        self.assertEqual(self.post(self.b, path, item)["state"], "ready")
        terms["shares"] = {a: 5000, b: 5000}
        new = self.post(self.a, r + "/snapshots", terms)
        self.assertNotEqual(item["digest"], new["digest"])
        self.assertEqual(new["signed"], [])
        self.post(self.b, path, item, 409)
        for user in [self.a, self.b]:
            self.post(user, "snapshots/" + new["id"] + "/approve", new)
        self.assertEqual(Signer.objects.filter(signed_at__isnull=False).count(), 4)
        self.assertTrue(
            self.check(self.package("2", False), merged)["result"]["blocks"]
        )
        self.post(self.a, "snapshots/" + new["id"] + "/approve", new, 409)
        self.assertEqual(Snapshot.objects.filter(state="superseded").count(), 2)

    def test_apple_free_signatures_and_retest(self):
        rev = self.submit(self.a, self.studio(self.a, "apple")["draft"])["id"]
        self.join()
        release = self.post(
            self.b,
            "releases",
            {
                "project": self.p,
                "platform": "apple",
                "revision": rev,
                "name": "Tides",
                "artifact": self.upload("apple", archive("apple"), self.b),
                "version": "1",
                "base": "Photos",
                "dependencies": "none",
            },
        )
        path = "releases/" + release["id"]
        evidence = {
            "device": "pilot",
            "watch_os": "1",
            "phone_os": "1",
            "photo": self.upload("photo", photo()),
            "tested_at": now().isoformat(),
            "result": "pass",
            "notes": "Matches",
        }
        self.post(self.a, path + "/tests", evidence)
        offer = {
            "revision": rev,
            "publisher": "Author",
            "region": "CN",
            "currency": "USD",
            "price_minor": 1,
        }
        self.post(self.a, path + "/preflight", offer, 400)
        offer["price_minor"] = 0
        task = self.post(self.a, path + "/preflight", offer)
        self.assertTrue(jobs.work())
        terms = {
            "job": task["id"],
            "differences": "Matches",
            "shares": {str(self.a.public_id): 0},
        }
        self.post(self.a, path + "/snapshots", terms, 400)
        terms["shares"][str(self.b.public_id)] = 0
        snap = self.post(self.a, path + "/snapshots", terms)
        approve = "snapshots/" + snap["id"] + "/approve"
        self.assertEqual(self.post(self.a, approve, snap)["state"], "signing")
        self.assertEqual(self.post(self.b, approve, snap)["state"], "ready")
        evidence.update(
            result="fail",
            photo=self.upload("photo", photo()),
            tested_at=now().isoformat(),
        )
        self.post(self.a, path + "/tests", evidence)
        self.assertIsNone(self.studio(self.a, "apple")["snapshot"])
        self.post(self.b, approve, snap, 409)
        self.post(self.a, path + "/snapshots", terms, 409)

    def test_crops_permissions_and_license(self):
        self.first()
        self.join()
        aid = self.upload("artwork", photo())
        digest = Asset.objects.get(public_id=aid).digest
        layer = {
            "id": "sea",
            "type": "image",
            "asset": aid,
            "anchor": [0.5, 0.5],
            "fit": "cover",
            "crop": [0, 0, 1, 1],
        }
        d = self.studio(self.a)["draft"]
        d["cff"]["layers"].insert(0, layer)
        rev = self.submit(self.a, self.save(self.a, d))["id"]
        apple = self.studio(self.b, "apple")["draft"]
        layer["crop"] = [0.1, 0.1, 0.5, 0.5]
        apple["cff"]["layers"].insert(0, layer)
        self.save(self.b, apple)
        self.assertEqual(
            self.studio(self.a)["draft"]["cff"]["layers"][0]["crop"], [0, 0, 1, 1]
        )
        self.assertEqual(Asset.objects.get(public_id=aid).digest, digest)
        license_path = self.base + "/assets/" + aid + "/license"
        data = {"region": "*", "commercial": False, "remix": False, "proof": "Personal"}
        self.post(self.b, license_path, data, 404)
        self.post(self.a, license_path, data)
        self.assertIn(aid, str(self.check(self.package(), rev)["result"]["blocks"]))
        self.assertEqual(
            self.clients[self.a]
            .get("/api/v1/revisions/" + rev + "/export")
            .status_code,
            409,
        )
        self.assertEqual(
            self.clients[self.c].get("/api/v1/assets/" + aid + "/file").status_code, 404
        )
        other = self.post(self.c, "projects", {"name": "other"})["id"]
        d = self.post(self.c, f"projects/{other}/studio/huawei")["draft"]
        d["cff"]["layers"].insert(0, layer)
        self.save(self.c, d, status=400)

    def test_rollback_comments_and_preflight(self):
        first = self.first()
        d = self.studio(self.a)["draft"]
        d["cff"]["layers"][1]["anchor"] = [0.5, 0.34]
        rev = self.submit(self.a, self.save(self.a, d))["id"]
        r = self.package()
        self.assertIn("overlaps", str(self.check(r, rev)))
        rolled = self.post(
            self.a, f"revisions/{first}/rollback", {"expected_head": rev}
        )["id"]
        self.assertNotEqual(first, rolled)
        self.post(
            self.a,
            r + "/preflight",
            {
                "revision": rolled,
                "price_minor": 100,
                "currency": "USD",
                "region": "CN",
                "publisher": "Designer",
            },
            409,
        )
        r = self.package("2")
        c = self.post(
            self.a,
            f"revisions/{rolled}/comments",
            {
                "layer": "clock",
                "position": [0.5, 0.5],
                "body": "Adjust",
                "blocking": True,
            },
        )
        self.assertIn("blocking", str(self.check(r, rolled)).lower())
        self.post(self.a, "comments/" + c["id"] + "/resolve")
        self.assertFalse(self.check(r, rolled)["result"]["blocks"])
        data = (
            self.clients[self.a].get("/api/v1/revisions/" + rolled + "/export").content
        )
        self.assertIn("layout.json", zipfile.ZipFile(io.BytesIO(data)).namelist())

    def test_generation_isolated_and_idempotent(self):
        d = self.studio(self.a)["draft"]
        request = {"project": self.p, "prompt": "ocean"}
        task = self.post(self.a, "ai/jobs", request, key="same")
        self.assertEqual(
            self.post(self.a, "ai/jobs", request, key="same")["id"], task["id"]
        )
        jobs.work()
        task = self.clients[self.a].get("/api/v1/jobs/" + task["id"]).json()
        self.assertEqual(len(task["result"]["assets"]), 2)
        pick = {"asset": task["result"]["assets"][0]}
        url = "ai/jobs/" + task["id"] + "/upscale"
        self.post(self.a, url, pick)
        self.post(self.a, url, pick)
        jobs.work()
        self.assertEqual(Asset.objects.filter(kind="artwork").count(), 1)
        self.assertEqual(jobs.quota(self.a), 18)
        self.assertEqual(d, self.studio(self.a)["draft"])
        self.assertEqual(
            self.clients[self.c].get("/api/v1/jobs/" + task["id"]).status_code, 404
        )

    def test_gateway_consent_retry_and_selection(self):
        with (
            override_settings(
                IMAGE_GATEWAY="https://example.invalid",
                IMAGE_MODEL="test",
                IMAGE_API_KEY="key",
                IMAGE_DAILY_LIMIT=2,
            ),
            patch("apps.studio.jobs.requests.post") as gateway,
        ):
            body = {"project": self.p, "prompt": "ocean"}
            self.post(self.a, "ai/jobs", body, 400)
            body["consent"] = True
            task = self.post(self.a, "ai/jobs", body)
            gateway.return_value.status_code = 422
            jobs.work()
            self.assertEqual(jobs.quota(self.a), 2)
            self.post(self.a, "ai/jobs/" + task["id"] + "/retry")
            gateway.return_value.status_code = 200
            image = base64.b64encode(photo()).decode()
            gateway.return_value.json.return_value = {"images": [image, image]}
            jobs.work()
            self.assertEqual(
                [
                    c.kwargs["headers"]["Idempotency-Key"]
                    for c in gateway.call_args_list
                ],
                [task["id"]] * 2,
            )
            asset = Task.objects.get().result["assets"][1]
            self.post(self.a, "ai/jobs/" + task["id"] + "/upscale", {"asset": asset})
            gateway.return_value.json.return_value = {
                "images": [base64.b64encode(png(backdrop("jade", 768, 768))).decode()]
            }
            jobs.work()
            actual = gateway.call_args.kwargs["json"]
            self.assertEqual((actual["stage"], actual["count"]), ("upscale", 1))
            self.assertEqual(
                base64.b64decode(actual["candidate"]),
                jobs.read_asset(Asset.objects.get(public_id=asset)),
            )
            self.assertEqual(Asset.objects.filter(kind="artwork").count(), 1)
            self.post(self.a, "ai/jobs", body, 409)

    def test_five_pilot_designs(self):
        # Synthetic minutes only. No production fixtures or fabricated pilot data.
        for theme in PALETTES:
            self.p = self.post(self.a, "projects", {"name": theme})["id"]
            self.base = "projects/" + self.p
            for platform in ("huawei", "apple"):
                draft = self.studio(self.a, platform)["draft"]
                draft["cff"]["theme"] = theme
                rev = self.submit(self.a, self.save(self.a, draft))["id"]
                response = self.clients[self.a].get(
                    "/api/v1/revisions/" + rev + "/export"
                )
                with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
                    self.assertEqual(
                        json.loads(bundle.read("layout.json"))["theme"], theme
                    )
                    self.assertTrue(bundle.read("theme.png").startswith(b"\x89PNG"))
                    self.assertTrue(bundle.read("preview.png").startswith(b"\x89PNG"))
        out = io.StringIO()
        call_command("adaptation_report", stdout=out)
        report = json.loads(out.getvalue())
        self.assertEqual(len(report), 10)
        self.assertEqual({r["name"] for r in report}, set(PALETTES))
        self.assertEqual(sum(r["minutes"] for r in report), 130)

    def test_timeout_and_expired_lease(self):
        with override_settings(
            IMAGE_GATEWAY="https://example.invalid", IMAGE_API_KEY="test"
        ):
            params = {"project": self.p, "prompt": "sea", "consent": True}
            self.post(self.a, "ai/jobs", params, key="same")
            with patch("apps.studio.jobs.requests.post", side_effect=TimeoutError):
                jobs.work()
            item = Task.objects.get()
            self.assertEqual(item.state, "review")
            self.post(self.a, "ai/jobs", params, key="same")
            self.post(self.a, f"ai/jobs/{item.public_id}/retry")
            self.assertFalse(jobs.work())
            self.assertEqual(jobs.quota(self.a), 19)
        self.post(self.a, "ai/jobs", {"project": self.p, "prompt": "x"})
        job = jobs.claim()
        Task.objects.filter(pk=job.pk).update(due=now() - timedelta(seconds=1))
        jobs.claim()
        self.assertFalse(jobs.publish(job, "done", {}, []))


class Race(StudioSetup, TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_two_owners_cannot_merge_over_same_head(self):
        rev = self.first()
        self.join()
        Member.objects.filter(user=self.b).update(role="owner")
        props = [self.proposal(self.a, [0.4, 0.3]), self.proposal(self.b, [0.6, 0.3])]
        barrier = Barrier(2)

        def run(pair):
            user, prop = pair
            try:
                barrier.wait(timeout=5)
                return (
                    self.clients[user]
                    .post(
                        "/api/v1/proposals/" + prop + "/merge",
                        {"expected_head": rev},
                        content_type="application/json",
                        HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
                    )
                    .status_code
                )
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(
                sorted(pool.map(run, zip([self.a, self.b], props))), [200, 409]
            )
        self.assertEqual(Revision.objects.filter(main=True).count(), 2)


class Phase5CffV2AndStudioTests(StudioSetup, TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            override_settings(PILOT_ENABLED={"huawei", "apple", "wearos"})
        )

    def _wearos_v2_cff(self, artwork_id):
        return {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "wearos-round-450",
            "theme": "tide",
            "aod": {
                "enabled": True,
                "maxOnPixelRatio": 0.10,
                "dimColor": "#8A8A8A",
                "pixelShift": True,
            },
            "layers": [
                {
                    "id": "bg",
                    "type": "image",
                    "asset": artwork_id,
                    "anchor": [0.5, 0.5],
                    "fit": "contain",
                    "crop": [0, 0, 1, 1],
                    "size": 0.9,
                    "aodVisible": False,
                },
                {
                    "id": "ring",
                    "type": "arc",
                    "anchor": [0.5, 0.5],
                    "binding": "battery_pct",
                    "radius": 0.45,
                    "stroke": 0.025,
                    "startAngle": -135,
                    "sweepAngle": 270,
                    "color": "#4ADE80",
                    "trackColor": "#1F2937",
                    "goal": 100,
                    "fallback": "steps",
                    "aodVisible": False,
                },
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.30],
                    "size": 0.14,
                    "color": "#FFFFFF",
                    "font": "round",
                    "format": "HH:mm:ss",
                    "aodVisible": True,
                    "aodStyle": "outline",
                    "aodColor": "#CCCCCC",
                },
                {
                    "id": "day",
                    "type": "date",
                    "anchor": [0.5, 0.48],
                    "size": 0.06,
                    "color": "#FFFFFF",
                    "font": "square",
                    "format": "EEE dd",
                    "aodVisible": True,
                    "aodStyle": "dim",
                },
                {
                    "id": "hr",
                    "type": "metric",
                    "anchor": [0.5, 0.65],
                    "binding": "heart_rate",
                    "size": 0.06,
                    "color": "#FF6B6B",
                    "font": "round",
                    "template": "{value} BPM",
                    "fallback": "steps",
                    "aodVisible": True,
                    "aodStyle": "keep",
                },
                {
                    "id": "minute_hand",
                    "type": "hand",
                    "anchor": [0.5, 0.5],
                    "unit": "minute",
                    "length": 0.35,
                    "width": 0.02,
                    "color": "#FFFFFF",
                    "pivotRadius": 0.02,
                    "aodVisible": True,
                    "aodStyle": "outline",
                },
            ],
        }

    def test_v2_schema_validation_and_phase7_rejection(self):
        from rest_framework.exceptions import ValidationError

        from .design import SCHEMA, merge, template, validate_design
        from .models import Variant

        # Huawei and Apple templates now default to valid CFF v2 (with Apple AOD disabled).
        for plat in ("huawei", "apple"):
            tpl = template(plat)
            self.assertEqual(tpl["schemaVersion"], 2)
            self.assertTrue(SCHEMA.is_valid(tpl))
            self.assertEqual(tpl["aod"]["enabled"], plat != "apple")

        # Wear OS default v2 template is valid and passes studio API.
        wearos_studio = self.studio(self.a, "wearos")
        draft = wearos_studio["draft"]
        self.assertEqual(draft["cff"]["schemaVersion"], 2)
        self.assertEqual(draft["cff"]["target"], "wearos-round-450")
        self.assertTrue(SCHEMA.is_valid(draft["cff"]))

        aid = self.upload("artwork", photo())
        cff = self._wearos_v2_cff(aid)
        self.assertTrue(SCHEMA.is_valid(cff))
        variant = Variant.objects.get(project=self.project, platform="wearos")
        refs = validate_design(variant, cff)
        self.assertEqual(list(refs.keys()), ["bg"])

        # Phase 7 valid complication, animation, and expression pass schema & validate_design.
        aid2 = self.upload("artwork", photo())
        phase7_cff = {
            **cff,
            "layers": [
                *cff["layers"],
                {
                    "id": "comp_slot",
                    "type": "complication",
                    "anchor": [0.25, 0.5],
                    "slotId": 1,
                    "slotType": "SHORT_TEXT",
                    "supportedTypes": ["SHORT_TEXT", "RANGED_VALUE"],
                    "defaultProvider": "STEP_COUNT",
                    "size": 0.2,
                    "color": "#FFFFFF",
                    "backgroundColor": "#111827",
                    "label": "STEPS",
                },
                {
                    "id": "anim_fx",
                    "type": "animation",
                    "anchor": [0.75, 0.5],
                    "frames": [aid, aid2],
                    "fps": 4,
                    "loop": True,
                    "size": 0.25,
                    "fit": "contain",
                },
                {
                    "id": "expr_metric",
                    "type": "metric",
                    "anchor": [0.5, 0.8],
                    "binding": "steps",
                    "expression": "clamp(round(steps / 100), 0, 100)",
                    "size": 0.06,
                    "color": "#A7F3D0",
                },
            ],
        }
        self.assertTrue(SCHEMA.is_valid(phase7_cff))
        phase7_refs = validate_design(variant, phase7_cff)
        self.assertIn("anim_fx#0", phase7_refs)
        self.assertIn("anim_fx#1", phase7_refs)

        # Reject script, incomplete complication/animation, and mixed invalid fields.
        invalid_layers = [
            {"id": "comp", "type": "complication", "anchor": [0.5, 0.5]},
            {"id": "anim", "type": "animation", "anchor": [0.5, 0.5]},
            {"id": "scr", "type": "script", "anchor": [0.5, 0.5]},
            {
                "id": "bad_hand",
                "type": "hand",
                "anchor": [0.5, 0.5],
                "unit": "hour",
                "length": 0.3,
                "width": 0.02,
                "color": "#FFFFFF",
                "size": 0.1,
            },
            {
                "id": "bad_arc",
                "type": "arc",
                "anchor": [0.5, 0.5],
                "binding": "battery_pct",
                "radius": 0.3,
                "stroke": 0.02,
                "startAngle": 0,
                "sweepAngle": 180,
                "color": "#FFFFFF",
                "font": "round",
            },
            {
                "id": "bad_img",
                "type": "image",
                "asset": aid,
                "anchor": [0.5, 0.5],
                "fit": "cover",
                "crop": [0, 0, 1, 1],
                "color": "#FFFFFF",
            },
        ]
        for bad in invalid_layers:
            candidate = {**cff, "layers": [bad]}
            self.assertFalse(SCHEMA.is_valid(candidate), bad)
            with self.assertRaises(ValidationError):
                validate_design(variant, candidate)

        # Reject unsafe expressions and duplicate complication slotIds.
        for bad_expr in (
            "steps / 0",
            "steps % (1 - 1)",
            "unknown_var + 1",
            "__import__('os')",
            "min(1)",
            "abs(abs(abs(abs(abs(abs(steps))))))",
        ):
            bad_metric = {
                **cff,
                "layers": [
                    {
                        "id": "bad_expr",
                        "type": "metric",
                        "anchor": [0.5, 0.5],
                        "binding": "steps",
                        "color": "#FFFFFF",
                        "expression": bad_expr,
                    }
                ],
            }
            with self.assertRaises(ValidationError, msg=bad_expr):
                validate_design(variant, bad_metric)

        dup_slots = {
            **cff,
            "layers": [
                {
                    "id": "c1",
                    "type": "complication",
                    "anchor": [0.3, 0.5],
                    "slotId": 2,
                    "slotType": "SHORT_TEXT",
                    "supportedTypes": ["SHORT_TEXT"],
                    "color": "#FFFFFF",
                },
                {
                    "id": "c2",
                    "type": "complication",
                    "anchor": [0.7, 0.5],
                    "slotId": 2,
                    "slotType": "SHORT_TEXT",
                    "supportedTypes": ["SHORT_TEXT"],
                    "color": "#FFFFFF",
                },
            ],
        }
        with self.assertRaises(ValidationError):
            validate_design(variant, dup_slots)

        # Missing aod in v2 is rejected.
        no_aod = {k: v for k, v in cff.items() if k != "aod"}
        self.assertFalse(SCHEMA.is_valid(no_aod))

        # 3-way merge supports $aod on v2.
        base = template("wearos")
        head = json.loads(json.dumps(base))
        proposed = json.loads(json.dumps(base))
        head["aod"]["dimColor"] = "#777777"
        proposed["aod"]["dimColor"] = "#999999"
        merged, conflicts = merge(base, head, proposed, {})
        self.assertEqual(conflicts, ["$aod"])
        resolved, conflicts = merge(base, head, proposed, {"$aod": "proposal"})
        self.assertEqual(conflicts, [])
        self.assertEqual(resolved["aod"]["dimColor"], "#999999")

    def test_v2_render_aod_and_inspect_rules(self):
        from PIL import Image

        from .render import aod_on_pixel_ratio, render

        # theme_image supports wearos and rejects non-platform keys.
        self.assertEqual(
            self.clients[self.a].get("/api/v1/themes/wearos/tide").status_code, 200
        )
        self.assertEqual(
            self.clients[self.a].get("/api/v1/themes/strokes/tide").status_code, 404
        )

        # Upload non-square artwork to test fit="contain".
        rect_buf = io.BytesIO()
        Image.new("RGB", (200, 100), "#115599").save(rect_buf, "PNG")
        aid = self.upload("artwork", rect_buf.getvalue())

        draft = self.studio(self.a, "wearos")["draft"]
        draft["cff"] = self._wearos_v2_cff(aid)
        rev_id = self.submit(self.a, self.save(self.a, draft))["id"]
        rev = Revision.objects.get(public_id=rev_id)

        active_img, blocks, _ = render(rev, clock="08:08:30", date="28", inspect=True)
        self.assertEqual(active_img.size, (450, 450))
        self.assertEqual(blocks, [])

        aod_img, aod_blocks, _ = render(rev, clock="08:08:30", date="28", inspect=True, aod=True)
        self.assertEqual(aod_blocks, [])
        ratio = aod_on_pixel_ratio(aod_img, 450, 450)
        self.assertGreater(ratio, 0.0)
        self.assertLess(ratio, 0.15)
        self.assertEqual(aod_on_pixel_ratio(Image.new("RGB", (450, 450), "#000000"), 450, 450), 0.0)

        # Analog-only face with multiple hands, metrics, and arcs passes without Missing time or Duplicate field.
        analog_cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "wearos-round-450",
            "theme": "dusk",
            "aod": {"enabled": True, "maxOnPixelRatio": 0.10},
            "layers": [
                {
                    "id": "ring_bat",
                    "type": "arc",
                    "anchor": [0.5, 0.5],
                    "binding": "battery_pct",
                    "radius": 0.45,
                    "stroke": 0.02,
                    "startAngle": -135,
                    "sweepAngle": 120,
                    "color": "#4ADE80",
                },
                {
                    "id": "ring_steps",
                    "type": "arc",
                    "anchor": [0.5, 0.5],
                    "binding": "steps",
                    "radius": 0.40,
                    "stroke": 0.02,
                    "startAngle": 15,
                    "sweepAngle": 120,
                    "color": "#60A5FA",
                },
                {
                    "id": "m1",
                    "type": "metric",
                    "anchor": [0.3, 0.5],
                    "binding": "steps",
                    "size": 0.06,
                    "color": "#FFFFFF",
                },
                {
                    "id": "m2",
                    "type": "metric",
                    "anchor": [0.7, 0.5],
                    "binding": "heart_rate",
                    "size": 0.06,
                    "color": "#FFFFFF",
                },
                {
                    "id": "h_hand",
                    "type": "hand",
                    "anchor": [0.5, 0.5],
                    "unit": "hour",
                    "length": 0.25,
                    "width": 0.025,
                    "color": "#FFFFFF",
                },
                {
                    "id": "m_hand",
                    "type": "hand",
                    "anchor": [0.5, 0.5],
                    "unit": "minute",
                    "length": 0.38,
                    "width": 0.015,
                    "color": "#FFFFFF",
                },
            ],
        }
        draft = self.studio(self.a, "wearos")["draft"]
        draft["cff"] = analog_cff
        rev2_id = self.submit(self.a, self.save(self.a, draft))["id"]
        _, analog_blocks, _ = render(Revision.objects.get(public_id=rev2_id), inspect=True)
        self.assertEqual(analog_blocks, [])

        # Hand/arc exceeding safe radius triggers Out of safe area; missing time+hand triggers Missing time layer.
        oob_cff = {
            **analog_cff,
            "layers": [
                {
                    "id": "oob_hand",
                    "type": "hand",
                    "anchor": [0.5, 0.5],
                    "unit": "second",
                    "length": 0.5,
                    "width": 0.01,
                    "color": "#FFFFFF",
                },
                {
                    "id": "oob_arc",
                    "type": "arc",
                    "anchor": [0.5, 0.5],
                    "binding": "battery_pct",
                    "radius": 0.49,
                    "stroke": 0.03,
                    "startAngle": 0,
                    "sweepAngle": 180,
                    "color": "#FFFFFF",
                },
            ],
        }
        draft = self.studio(self.a, "wearos")["draft"]
        draft["cff"] = oob_cff
        rev3_id = self.submit(self.a, self.save(self.a, draft))["id"]
        _, oob_blocks, _ = render(Revision.objects.get(public_id=rev3_id), inspect=True)
        self.assertIn("oob_hand Out of safe area", oob_blocks)
        self.assertIn("oob_arc Out of safe area", oob_blocks)

        no_time_cff = {
            **analog_cff,
            "layers": [analog_cff["layers"][2]],
        }
        draft = self.studio(self.a, "wearos")["draft"]
        draft["cff"] = no_time_cff
        rev4_id = self.submit(self.a, self.save(self.a, draft))["id"]
        _, missing_blocks, _ = render(Revision.objects.get(public_id=rev4_id), inspect=True)
        self.assertIn("Missing time layer", missing_blocks)

    def test_studio_excludes_compile_jobs_and_wearos_preflight(self):
        from apps.releases.models import Release

        draft = self.studio(self.a, "wearos")["draft"]
        rev_id = self.submit(self.a, draft)["id"]
        rev = Revision.objects.get(public_id=rev_id)

        Task.objects.create(
            project=self.project,
            author=self.a,
            kind="compile",
            payload={"revision": rev_id},
        )
        studio_data = self.studio(self.a, "wearos")
        self.assertEqual(studio_data["jobs"], [])

        # Wear OS preflight allows paid releases and does not enforce Huawei publisher/region match.
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("AndroidManifest.xml", "<manifest/>")
            zf.writestr("res/raw/watchface.xml", "<WatchFace/>")
        wearos_asset = Asset.objects.create(
            project=self.project,
            author=self.a,
            kind="wearos",
            state="ready",
            size=len(buf.getvalue()),
        )
        rel = Release.objects.create(
            project=self.project,
            author=self.a,
            platform="wearos",
            revision=rev,
            artifact=wearos_asset,
            name="Tides Wear",
            version="1.0.1",
            publisher="Coowatch",
            region="GLOBAL",
        )
        resp = self.post(
            self.a,
            f"releases/{rel.public_id}/preflight",
            {
                "revision": rev_id,
                "price_minor": 199,
                "currency": "USD",
                "region": "US",
                "publisher": "Coowatch Store",
            },
        )
        self.assertIn("id", resp)

    def test_compile_job_routing_and_never_review(self):
        import sys
        import types

        task = Task.objects.create(
            project=self.project,
            author=self.a,
            kind="compile",
            payload={"test": True},
        )
        fake_services = types.ModuleType("apps.compiler.services")
        fake_models = types.ModuleType("apps.compiler.models")

        build_updates = []

        class _FakeQuerySet:
            def update(self, **kwargs):
                build_updates.append(kwargs)
                return 1

        class _FakeManager:
            def filter(self, **kwargs):
                return _FakeQuerySet()

        class _FakeBuild:
            objects = _FakeManager()

        fake_models.Build = _FakeBuild
        fake_services.execute_build_task = lambda job: ("done", {"ok": True})
        fake_pkg = types.ModuleType("apps.compiler")

        with patch.dict(
            sys.modules,
            {
                "apps.compiler": fake_pkg,
                "apps.compiler.services": fake_services,
                "apps.compiler.models": fake_models,
            },
        ):
            self.assertTrue(jobs.work(("compile",)))
            task.refresh_from_db()
            self.assertEqual(task.state, "done")
            self.assertEqual(task.result, {"ok": True})

            # On exception, compile tasks transition to failed, never review (even with IMAGE_GATEWAY set).
            task2 = Task.objects.create(
                project=self.project,
                author=self.a,
                kind="compile",
                payload={},
            )

            def _boom(_job):
                raise RuntimeError("secret_boom")

            fake_services.execute_build_task = _boom
            with override_settings(IMAGE_GATEWAY="https://example.invalid"):
                self.assertTrue(jobs.work(("compile",)))
            task2.refresh_from_db()
            self.assertEqual(task2.state, "failed")
            self.assertEqual(task2.result, {"error": "RuntimeError"})
            self.assertEqual(build_updates[-1]["diagnostics"], {"error": "RuntimeError"})

            # On lease expiry after 3 attempts in claim(), compile tasks transition to failed, never review.
            task3 = Task.objects.create(
                project=self.project,
                author=self.a,
                kind="compile",
                payload={},
            )
            for expected_attempt in (1, 2, 3):
                claimed = jobs.claim(("compile",))
                self.assertEqual(claimed.pk, task3.pk)
                self.assertEqual(claimed.attempts, expected_attempt)
                Task.objects.filter(pk=task3.pk).update(due=now() - timedelta(seconds=1))
            self.assertIsNone(jobs.claim(("compile",)))
            task3.refresh_from_db()
            self.assertEqual(task3.state, "failed")
            self.assertEqual(
                build_updates[-1]["diagnostics"], {"error": "compile_lease_expired"}
            )

    def test_stale_compile_worker_does_not_update_build_after_lease_loss(self):
        import importlib

        task = Task.objects.create(
            project=self.project,
            author=self.a,
            kind="compile",
            payload={},
        )

        # If apps.compiler is available, also assert against a real Build row.
        build = None
        try:
            compiler_models = importlib.import_module("apps.compiler.models")
            from .models import Variant

            variant = Variant.objects.create(project=self.project, platform="wearos")
            rev = Revision.objects.create(
                variant=variant,
                author=self.a,
                seq=1,
                cff={"schemaVersion": 2},
                digest="0" * 64,
                note="v1",
                main=True,
            )
            build = compiler_models.Build.objects.create(
                project=self.project,
                author=self.a,
                variant=variant,
                revision=rev,
                task=task,
                target_format="wearos_wff_apk",
            )
        except Exception:
            pass

        def _lose_lease_and_fail(job):
            # Simulate lease expiration and re-claim by another worker.
            Task.objects.filter(pk=job.pk).update(due=now() - timedelta(seconds=1))
            reclaimed = jobs.claim(("compile",))
            self.assertIsNotNone(reclaimed)
            self.assertNotEqual(reclaimed.lease, job.lease)
            raise RuntimeError("stale_worker_boom")

        with patch("apps.compiler.services.execute_build_task", side_effect=_lose_lease_and_fail):
            self.assertTrue(jobs.work(("compile",)))

        task.refresh_from_db()
        self.assertEqual(task.state, "running")
        self.assertEqual(task.attempts, 2)
        if build is not None:
            build.refresh_from_db()
            self.assertIsNone(build.finished_at)
            self.assertEqual(build.diagnostics, {})

    def test_cff_v1_v2_three_way_merge_preserves_schema_validity(self):
        from .design import SCHEMA, merge

        v1_base = {
            "schemaVersion": 1,
            "profileVersion": 1,
            "target": "huawei-round-pilot",
            "theme": "tide",
            "layers": [
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.34],
                    "size": 0.17,
                    "color": "#FFFFFF",
                    "format": "HH:mm",
                }
            ],
        }
        v2_prop = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "huawei-round-pilot",
            "theme": "dusk",
            "aod": {"enabled": True, "dimColor": "#777777"},
            "layers": [
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.34],
                    "size": 0.17,
                    "color": "#FFFFFF",
                    "format": "HH:mm",
                    "aodVisible": True,
                }
            ],
        }
        # v1 head + v2 proposal -> upgrades cleanly to valid v2 with aod
        merged, conflicts = merge(v1_base, v1_base, v2_prop, {})
        self.assertEqual(conflicts, [])
        self.assertEqual(merged["schemaVersion"], 2)
        self.assertEqual(merged["aod"], {"enabled": True, "dimColor": "#777777"})
        self.assertTrue(SCHEMA.is_valid(merged))

        # v2 head + v1 proposal -> stays valid v2 and keeps head's aod
        merged2, conflicts2 = merge(v1_base, v2_prop, v1_base, {})
        self.assertEqual(conflicts2, [])
        self.assertEqual(merged2["schemaVersion"], 2)
        self.assertEqual(merged2["aod"], {"enabled": True, "dimColor": "#777777"})
        self.assertTrue(SCHEMA.is_valid(merged2))

        # v2 base & head downgraded by v1 proposal (only v1 layers) -> valid v1 without aod
        v2_base = {**v1_base, "schemaVersion": 2, "aod": {"enabled": True}}
        merged3, conflicts3 = merge(v2_base, v2_base, v1_base, {})
        self.assertEqual(conflicts3, [])
        self.assertEqual(merged3["schemaVersion"], 1)
        self.assertNotIn("aod", merged3)
        self.assertTrue(SCHEMA.is_valid(merged3))

        # v2 head with v2-only hand layer + v1 proposal -> stays valid v2 with aod
        v2_head_hand = {
            **v2_base,
            "layers": [
                *v2_base["layers"],
                {
                    "id": "min",
                    "type": "hand",
                    "unit": "minute",
                    "anchor": [0.5, 0.5],
                    "length": 0.35,
                    "width": 0.02,
                    "color": "#FFFFFF",
                },
            ],
        }
        merged4, conflicts4 = merge(v2_base, v2_head_hand, v1_base, {})
        self.assertEqual(conflicts4, [])
        self.assertEqual(merged4["schemaVersion"], 2)
        self.assertIn("aod", merged4)
        self.assertTrue(SCHEMA.is_valid(merged4))

    def test_aod_render_respects_disabled_flag_hides_second_hand_and_strips_seconds(self):
        from .models import Variant
        from .render import aod_on_pixel_ratio, render

        variant = Variant.objects.create(project=self.project, platform="wearos")

        # 1. aod.enabled=False must render all-black even if layers have aodVisible=True
        rev_disabled = Revision.objects.create(
            variant=variant,
            author=self.a,
            seq=1,
            cff={
                "schemaVersion": 2,
                "profileVersion": 1,
                "target": "wearos-round-450",
                "theme": "tide",
                "aod": {"enabled": False},
                "layers": [
                    {
                        "id": "clock",
                        "type": "time",
                        "anchor": [0.5, 0.5],
                        "size": 0.18,
                        "color": "#FFFFFF",
                        "format": "HH:mm",
                        "aodVisible": True,
                    }
                ],
            },
            digest="a" * 64,
            note="aod disabled",
            main=True,
        )
        img_disabled, _, _ = render(rev_disabled, clock="08:08:45", aod=True)
        self.assertEqual(aod_on_pixel_ratio(img_disabled, 450, 450), 0.0)

        # 2. Second hand with aodVisible=True is hidden in AOD, and HH:mm:ss degrades to HH:mm
        rev_sec = Revision.objects.create(
            variant=variant,
            author=self.a,
            seq=2,
            cff={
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
                        "size": 0.16,
                        "color": "#FFFFFF",
                        "format": "HH:mm:ss",
                        "aodVisible": True,
                    },
                    {
                        "id": "sec",
                        "type": "hand",
                        "unit": "second",
                        "anchor": [0.5, 0.5],
                        "length": 0.4,
                        "width": 0.04,
                        "color": "#FF0000",
                        "aodVisible": True,
                    },
                ],
            },
            digest="b" * 64,
            note="with seconds",
            main=True,
        )
        rev_min = Revision.objects.create(
            variant=variant,
            author=self.a,
            seq=3,
            cff={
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
                        "size": 0.16,
                        "color": "#FFFFFF",
                        "format": "HH:mm",
                        "aodVisible": True,
                    }
                ],
            },
            digest="c" * 64,
            note="minutes only",
            main=True,
        )
        img_sec_aod, _, _ = render(rev_sec, clock="08:08:45", aod=True)
        img_min_aod, _, _ = render(rev_min, clock="08:08:45", aod=True)
        self.assertEqual(img_sec_aod.tobytes(), img_min_aod.tobytes())

    def test_project_assets_webp_metadata_and_safe_deletion(self):
        import io
        from PIL import Image
        from apps.assets.models import Asset
        from apps.finance.models import Dispute

        buf = io.BytesIO()
        Image.new("RGBA", (64, 64), (20, 94, 222, 180)).save(buf, "WEBP")
        webp_id = self.upload("artwork", buf.getvalue())

        studio_data = self.studio(self.a, "huawei")
        found = next(a for a in studio_data["assets"] if a["id"] == webp_id)
        self.assertGreater(found["size"], 0)
        self.assertTrue(found["created"])

        # Collaborator cannot delete owner's asset (403).
        self.first()
        self.join()
        self.post(
            self.b, f"{self.base}/assets/{webp_id}/delete", {}, status=403
        )

        # Asset used in an active draft cannot be deleted (409).
        draft = self.studio(self.a, "huawei")["draft"]
        draft["cff"]["layers"].insert(
            0,
            {
                "id": "bg_webp",
                "type": "image",
                "asset": webp_id,
                "anchor": [0.5, 0.5],
                "fit": "cover",
                "crop": [0, 0, 1, 1],
            },
        )
        saved_draft = self.save(self.a, draft)
        self.post(
            self.a, f"{self.base}/assets/{webp_id}/delete", {}, status=409
        )

        # Asset referenced by a saved revision cannot be deleted even after removing from draft (409).
        self.submit(self.a, saved_draft)
        draft2 = self.studio(self.a, "huawei")["draft"]
        draft2["cff"]["layers"] = [
            l for l in draft2["cff"]["layers"] if l["id"] != "bg_webp"
        ]
        self.save(self.a, draft2)
        self.post(
            self.a, f"{self.base}/assets/{webp_id}/delete", {}, status=409
        )

        # Unused asset cannot be deleted while project is frozen (409), then succeeds once unfrozen.
        unused_id = self.upload("artwork", photo(), self.b)
        self.post(
            self.b,
            f"{self.base}/assets/{unused_id}/license",
            {"region": "*", "commercial": True, "remix": True, "proof": "Original"},
        )
        dispute = Dispute.objects.create(
            project=self.project, author=self.a, evidence="Hold"
        )
        self.post(
            self.b, f"{self.base}/assets/{unused_id}/delete", {}, status=409
        )
        dispute.closed = dispute.created
        dispute.save()

        self.post(self.b, f"{self.base}/assets/{unused_id}/delete", {}, status=200)
        self.assertFalse(Asset.objects.filter(public_id=unused_id).exists())

