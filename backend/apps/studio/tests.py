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
            {"schemaVersion": 2},
            {"target": "wrong"},
            {"layers": [d["cff"]["layers"][0]] * 2},
        ]:
            current = self.studio(self.a)["draft"]
            current["cff"].update(change)
            self.save(self.a, current, status=400)
        apple = self.studio(self.a, "apple")["draft"]
        apple["cff"]["layers"][0]["anchor"] = [0, 0]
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
