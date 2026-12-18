from datetime import timedelta

from django.test import Client, TestCase
from django.utils.timezone import now

from apps.releases.tests import photo

from . import jobs
from .models import License
from .tests import StudioSetup


class GuardTests(StudioSetup, TestCase):
    def review(self, package, rev, status=202):
        return self.post(
            self.a,
            package + "/preflight",
            {
                "revision": rev,
                "publisher": "Designer",
                "region": "CN",
                "currency": "USD",
                "price_minor": 100,
            },
            status,
        )

    def artwork(self, remix=True):
        aid = self.upload("artwork", photo())
        self.post(
            self.a,
            self.base + "/assets/" + aid + "/license",
            {"region": "*", "commercial": True, "remix": remix, "proof": "Original"},
        )
        d = self.studio(self.a)["draft"]
        d["cff"]["layers"].insert(
            0,
            {
                "type": "image",
                "asset": aid,
                "id": "sea",
                "anchor": [0.5, 0.5],
                "fit": "cover",
                "crop": [0, 0, 1, 1],
            },
        )
        return aid, self.submit(self.a, self.save(self.a, d))["id"]

    def test_uninspected_package_cannot_follow_head(self):
        self.first()
        old = self.package()
        draft = self.studio(self.a)["draft"]
        draft["cff"]["theme"] = "jade"
        new = self.submit(self.a, self.save(self.a, draft))["id"]
        self.review(old, new, 409)

    def test_backfill_does_not_override_failure(self):
        rev = self.first()
        package = self.package(test=False)
        from apps.releases.models import Release

        first = Release.objects.get().created
        for result, t in (("fail", now().isoformat()), ("pass", first.isoformat())):
            self.post(
                self.a,
                package + "/tests",
                {
                    "device": "watch",
                    "watch_os": "1",
                    "photo": self.upload("photo", photo()),
                    "tested_at": t,
                    "result": result,
                    "notes": "test",
                },
            )
        self.assertTrue(self.check(package, rev)["result"]["blocks"])
        self.assertEqual(
            self.clients[self.a]
            .get("/api/v1/" + self.base)
            .json()["releases"][0]["tests"][-1]["result"],
            "fail",
        )

    def test_expired_guest_access(self):
        aid, rev = self.artwork()
        link = self.post(self.a, self.base + "/invites", {"revision": rev})
        client = Client()
        self.assertEqual(client.post("/api/v1/preview", link).status_code, 200)
        License.objects.filter(asset__public_id=aid).update(
            expires=now() - timedelta(seconds=1)
        )
        self.assertEqual(client.post("/api/v1/preview", link).status_code, 404)
        self.post(self.a, self.base + "/invites", {"revision": rev}, 409)

    def test_no_remix_and_proxy(self):
        import io

        from PIL import Image

        aid, rev = self.artwork(False)
        self.join()
        self.package()
        release = self.clients[self.b].get("/api/v1/" + self.base).json()["releases"][0]
        self.assertEqual(release["revision"], rev)
        original = "/api/v1/assets/" + aid
        for path in [
            original + "/file",
            "/api/v1/assets/" + release["artifact"] + "/file",
            "/api/v1/revisions/" + rev + "/export",
        ]:
            self.assertEqual(self.clients[self.a].get(path).status_code, 200)
            self.assertIn(self.clients[self.b].get(path).status_code, [403, 404])
        proxy = self.clients[self.b].get(original + "/proxy")
        with Image.open(io.BytesIO(proxy.content)) as image:
            self.assertLess(image.width, 100)
        self.assertEqual(self.clients[self.c].get(original + "/proxy").status_code, 404)
        d = self.studio(self.b)["draft"]
        d["cff"]["theme"] = "ink"
        d = self.save(self.b, d)
        d["cff"]["layers"][0]["crop"] = [0, 0, 0.6, 0.6]
        self.save(self.b, d, status=400)
        a = self.studio(self.a)["draft"]
        apple = self.studio(self.a, "apple")["draft"]
        apple["cff"]["layers"].insert(0, a["cff"]["layers"][0])
        self.save(self.a, apple, status=400)
        apple["source"] = rev
        self.save(self.a, apple, status=400)

    def test_no_legacy_or_duplicate_package(self):
        from apps.assets.models import Asset
        from apps.studio.render import read_asset

        legacy = self.package()
        rev = self.first()
        self.review(legacy, rev, 409)
        stale = self.upload("huawei", read_asset(Asset.objects.get(kind="huawei")))
        body = {
            "project": self.p,
            "name": "Tides",
            "platform": "huawei",
            "version": "2",
            "artifact": stale,
            "publisher": "Designer",
            "region": "CN",
        }
        self.post(self.a, "releases", body, 409)
        self.post(self.a, "releases", dict(body, revision=rev), 409)

    def test_queue_isolation(self):
        rev = self.first()
        package = self.package()
        self.post(self.a, "ai/jobs", {"project": self.p, "prompt": "sea"})
        self.review(package, rev)
        self.assertTrue(jobs.work(("check",)))
        self.assertEqual(jobs.Task.objects.get(kind="preview").state, "queued")
        self.assertFalse(jobs.work(("check",)))
        self.assertTrue(jobs.work(("preview", "upscale")))
        self.assertEqual(jobs.Task.objects.get(kind="preview").state, "done")

    def test_pages_keep_head_and_proposal_base(self):
        from apps.assets.models import Asset
        from apps.studio.models import Comment, Revision

        rev = self.first()
        self.join()
        for n in range(14):
            self.proposal(self.b, [0.3 + n / 100, 0.4])
        head = Revision.objects.get(public_id=rev)
        Comment.objects.bulk_create(
            [
                Comment(
                    author=self.b,
                    revision=head,
                    body=str(i),
                    blocking=False,
                    layer="clock",
                    position=[0, 0],
                )
                for i in range(21)
            ]
        )
        Asset.objects.bulk_create(
            [
                Asset(
                    project=self.project,
                    author=self.a,
                    kind="artwork",
                    size=10,
                    state="ready",
                )
                for i in range(18)
            ]
        )
        current = self.studio(self.a)
        self.assertEqual(current["current"]["id"], rev)
        self.assertEqual(len(current["history"]), 12)
        self.assertEqual(len(current["assets"]), 16)
        self.assertEqual(current["proposals"][0]["base"]["seq"], 1)
        self.assertEqual(current["minutes"], 15 * 13)

        def fetch(url):
            return self.clients[self.a].get("/api/v1/" + url).json()

        path = self.base + "/studio/huawei/"
        nxt = fetch(path + "history?before=" + current["next_history"])
        self.assertEqual([r["seq"] for r in nxt["history"]], [3, 2, 1])
        self.assertIsNone(nxt["next_history"])
        self.assertEqual(
            len(fetch(path + "assets?before=" + current["next_assets"])["assets"]), 2
        )
        url = "revisions/" + rev + "/comments/page"
        thread = fetch(url)
        self.assertEqual(len(thread["comments"]), 20)
        self.assertEqual(
            fetch(url + "?before=" + thread["next_comments"])["comments"][0]["body"],
            "0",
        )
        self.assertEqual(self.clients[self.c].get("/api/v1/" + url).status_code, 404)

    def test_evidence_paging_by_test_time(self):
        from apps.releases.models import DeviceTest, Release

        self.first()
        for i in range(6):
            self.package(str(i), False)
        latest = Release.objects.last()
        from apps.assets.models import Asset

        evidence = Asset.objects.get(public_id=self.upload("photo", photo()))
        t = now()
        for i in range(7):
            DeviceTest.objects.create(
                author=self.a,
                photo=evidence,
                release=latest,
                device=str(i),
                tested_at=t - timedelta(minutes=i),
                result="pass",
            )

        def fetch(path):
            return self.clients[self.a].get("/api/v1/" + path).json()

        data = fetch(self.base)
        self.assertEqual(len(data["releases"]), 5)
        last = data["releases"][0]
        self.assertEqual([r["device"] for r in last["tests"]], list("43210"))
        older = fetch(
            "releases/" + last["id"] + "/tests/page?before=" + last["next_tests"]
        )
        self.assertEqual([r["device"] for r in older["tests"]], list("65"))
        self.assertEqual(
            len(
                fetch(
                    self.base
                    + "?platform=huawei&before="
                    + data["next_releases"]["huawei"]
                )["releases"]
            ),
            1,
        )

    def test_collaborator_no_remix_merge_rollback_and_guards(self):
        head = self.first()
        self.join()
        aid = self.upload("artwork", photo(), self.b)
        self.post(
            self.b,
            self.base + "/assets/" + aid + "/license",
            {"region": "*", "commercial": True, "remix": False, "proof": "Original"},
        )
        layer = {
            "id": "collab-bg",
            "type": "image",
            "asset": aid,
            "anchor": [0.5, 0.5],
            "fit": "cover",
            "crop": [0, 0, 1, 1],
        }
        # Owner cannot directly insert collaborator's non-remixable asset.
        owner_draft = self.studio(self.a)["draft"]
        owner_draft["cff"]["layers"].insert(0, dict(layer))
        self.save(self.a, owner_draft, status=400)

        # Collaborator inserts unmodified asset in a proposal; owner merges it into main.
        collab_draft = self.studio(self.b)["draft"]
        collab_draft["cff"]["layers"].insert(0, dict(layer))
        prop = self.submit(self.b, self.save(self.b, collab_draft), True)["id"]
        merged = self.post(
            self.a, f"proposals/{prop}/merge", {"expected_head": head}
        )["id"]
        current = self.studio(self.a)["current"]
        self.assertEqual(current["id"], merged)
        self.assertEqual(current["cff"]["layers"][0], layer)
        self.assertEqual(
            set(current["contributors"]),
            {str(self.a.public_id), str(self.b.public_id)},
        )

        # Owner still cannot transform or modify collaborator's non-remixable asset.
        owner_draft = self.studio(self.a)["draft"]
        owner_draft["base"] = merged
        owner_draft["cff"] = {
            **current["cff"],
            "layers": [
                {**layer, "crop": [0, 0, 0.5, 0.5]},
                *current["cff"]["layers"][1:],
            ],
        }
        self.save(self.a, owner_draft, status=400)
        owner_draft["cff"]["layers"][0] = {**layer, "fit": "contain"}
        self.save(self.a, owner_draft, status=400)

        # Cross-platform reuse remains blocked for both owner and collaborator.
        for user in (self.a, self.b):
            apple = self.studio(user, "apple")["draft"]
            apple["cff"]["layers"].insert(0, dict(layer))
            self.save(user, apple, status=400)
            apple["source"] = merged
            self.save(user, apple, status=400)

        # Owner removes collaborator's layer in a later main revision, then rolls back.
        owner_draft = self.studio(self.a)["draft"]
        owner_draft["base"] = merged
        owner_draft["cff"] = {
            **current["cff"],
            "layers": current["cff"]["layers"][1:],
        }
        removed = self.submit(self.a, self.save(self.a, owner_draft))["id"]

        # Without a same-variant source, owner cannot directly re-insert the asset.
        reinsert = self.studio(self.a)["draft"]
        reinsert["cff"]["layers"].insert(0, dict(layer))
        self.save(self.a, reinsert, status=400)

        # Rolling back to the revision containing collaborator's asset succeeds.
        rolled = self.post(
            self.a, f"revisions/{merged}/rollback", {"expected_head": removed}
        )["id"]
        restored = self.studio(self.a)["current"]
        self.assertEqual(restored["id"], rolled)
        self.assertEqual(restored["cff"]["layers"][0], layer)

    def test_quota_utc_day_range(self):
        from .models import Task

        day = now().replace(hour=0, minute=0, second=0, microsecond=0)

        def create_task(author, kind, state, created):
            task = Task.objects.create(
                project=self.project,
                author=author,
                kind=kind,
                state=state,
                payload={"prompt": "sea"},
            )
            Task.objects.filter(pk=task.pk).update(created=created)
            return task

        # Counted: today's non-failed preview/upscale tasks for self.a.
        create_task(self.a, "preview", "done", day)
        create_task(self.a, "upscale", "queued", day + timedelta(hours=12))
        create_task(
            self.a,
            "preview",
            "review",
            day + timedelta(hours=23, minutes=59, seconds=59),
        )
        # Ignored: failed, non-generation kind, other user, yesterday, and tomorrow.
        create_task(self.a, "preview", "failed", day + timedelta(hours=6))
        create_task(self.a, "check", "done", day + timedelta(hours=6))
        create_task(self.b, "preview", "done", day + timedelta(hours=1))
        create_task(self.a, "preview", "done", day - timedelta(microseconds=1))
        create_task(self.a, "upscale", "done", day - timedelta(days=1))
        create_task(self.a, "preview", "done", day + timedelta(days=1))

        self.assertEqual(jobs.quota(self.a), 17)
        self.assertEqual(jobs.quota(self.b), 19)
