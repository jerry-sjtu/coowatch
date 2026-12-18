from django.contrib.auth.models import Permission
from django.test import TestCase
from django.utils.timezone import now

from apps.finance.models import Posting
from apps.finance.views import HEADER, distribute, period_of
from apps.releases.tests import archive, photo
from apps.studio.design import uid
from apps.studio.jobs import work
from apps.studio.tests import StudioSetup

from .models import Publisher, Submission


class Pilot(StudioSetup):
    def setUp(self):
        super().setUp()
        self.rev = self.first()
        self.join()
        for user in [self.a, self.c]:
            user.is_staff = True
            user.save()
            user.user_permissions.add(
                *Permission.objects.filter(
                    codename__in=["verify_submission", "review_batch"]
                )
            )
        self.path = "/api/v1/works/" + self.project.slug
        self.pub = Publisher.objects.create(
            user=self.a,
            project=self.project,
            name="Designer",
            platform="huawei",
            proof="Verified",
        )

    def candidate(self, version="1", apple=False):
        if apple:
            self.pub.platform = "apple"
            self.pub.save()
            rev = self.submit(self.a, self.studio(self.a, "apple")["draft"])["id"]
            r = (
                "releases/"
                + self.post(
                    self.a,
                    "releases",
                    {
                        "project": self.p,
                        "platform": "apple",
                        "revision": rev,
                        "artifact": self.upload("apple", archive("apple")),
                        "name": "Tides",
                        "version": version,
                        "base": "Photos",
                        "dependencies": "none",
                    },
                )["id"]
            )
            self.post(
                self.a,
                r + "/tests",
                {
                    "device": "pilot",
                    "watch_os": "1",
                    "phone_os": "2",
                    "photo": self.upload("photo", photo()),
                    "tested_at": now().isoformat(),
                    "result": "pass",
                    "notes": "Safari",
                },
            )
            job = self.post(
                self.a,
                r + "/preflight",
                {
                    "revision": rev,
                    "price_minor": 0,
                    "currency": "USD",
                    "publisher": "Designer",
                    "region": "CN",
                },
            )
            self.assertTrue(work())
        else:
            rev = self.rev
            r = self.package(version)
            job = self.check(r, rev)
        terms = {
            "job": job["id"],
            "differences": "Matches",
            "shares": {
                uid(self.a): 0 if apple else 6000,
                uid(self.b): 0 if apple else 4000,
            },
            "fee_bps": 0 if apple else 2000,
            "agreement": "Agreement",
        }
        snap = self.post(self.a, r + "/snapshots", terms)
        for u in [self.a, self.b]:
            self.post(u, "snapshots/" + snap["id"] + "/approve", snap)
        payload = {"snapshot": snap["id"], "external_id": "HW001", "evidence": "Receipt"}
        self.post(self.b, r + "/submit", payload, 404)
        sub = self.post(self.a, r + "/submit", payload)
        self.assertEqual(sub, self.post(self.a, r + "/submit", payload))
        return Submission.objects.get(public_id=sub["id"])

    def verify(self, sub, by=None, status=200, accept=True):
        self.post(
            by or self.c,
            "submissions/" + uid(sub) + "/verify",
            {"accept": accept, "reason": "Verified", "channel_start": now().isoformat()},
            status,
        )
        sub.refresh_from_db()

    def withdraw(self, sub):
        self.post(
            self.a,
            "listings/" + uid(sub.listing) + "/withdraw",
            {"submission": uid(sub), "reason": "Withdrawn"},
        )


class Publishing(Pilot, TestCase):
    def test_public(self):
        sub = self.candidate()
        self.assertEqual(self.client.get(self.path).status_code, 404)
        self.verify(sub, self.a, 403)
        self.verify(sub, self.b, 403)
        self.verify(sub)
        self.verify(sub)
        self.assertEqual(
            self.client.get(self.path).json()["reason_code"], "SELECT_DEVICE"
        )
        self.assertEqual(self.client.get(self.path + "/cover.png").status_code, 200)
        params = {"device": "pilot", "os": "1", "platform": "huawei", "region": "CN"}
        response = self.client.get(self.path, params)
        self.assertEqual(response.json()["action"], "SEARCH_HUAWEI")
        self.assertNotContains(response, "artifact")
        self.assertNotContains(response, "Receipt")
        self.assertEqual(
            self.client.get(self.path, dict(params, region="US")).json()["reason_code"],
            "UNTESTED",
        )
        self.pub.enabled = False
        self.pub.save()
        self.assertFalse(self.client.get(self.path, params).json()["action"])

    def test_apple(self):
        sub = self.candidate(apple=True)
        self.verify(sub)
        params = {
            "device": "pilot",
            "os": "1",
            "phone": "2",
            "platform": "apple",
            "region": "CN",
        }
        url = self.client.get(self.path, params).json()["url"]
        self.assertEqual(
            self.client.get(url)["Content-Type"], "application/vnd.apple.watchface"
        )
        self.assertEqual(self.client.get(url.split("?")[0]).status_code, 410)
        self.assertEqual(self.client.get(self.path + "/qr.png").status_code, 200)
        self.withdraw(sub)
        self.assertEqual(self.client.get(url).status_code, 410)
        self.assertEqual(
            self.client.get(self.path).json()["reason_code"], "UNAVAILABLE"
        )
        self.assertEqual(
            self.client.post(
                self.path + "/feedback",
                {"device": "1", "message": "help"},
                content_type="application/json",
            ).status_code,
            201,
        )

    def test_withdraw_during_review(self):
        old = self.candidate()
        self.verify(old)
        new = self.candidate("2")
        self.assertEqual(
            self.client.get(self.path).json()["profiles"][0]["version"], "1"
        )
        self.withdraw(old)
        self.verify(new, status=409)
        self.verify(new, accept=False)
        self.verify(new, status=409)

    def test_reports(self):
        old = self.candidate()
        self.verify(old)
        sale = now()
        new = self.candidate("2")
        self.verify(new)
        old.refresh_from_db()
        self.assertEqual(old.end, new.start)
        raw = HEADER + f"\nA,HW001,CN,{sale.isoformat()},1001\nB,HW001,CN,,77"
        args = {
            "publisher": "Designer",
            "period": period_of(sale),
            "currency": "USD",
            "simulation": True,
            "csv": raw,
        }
        self.post(self.b, "imports", args, 403)
        batch = self.post(self.a, "imports", args)
        self.assertEqual(self.post(self.a, "imports", args)["id"], batch["id"])
        row = batch["lines"][0]
        self.assertEqual(row["snapshot"], uid(old.snapshot))
        url = "imports/" + batch["id"] + "/review"
        data = {
            "line": row["id"],
            "file_hash": batch["file_hash"],
            "digest": batch["digest"],
            "snapshot": row["snapshot"],
            "reason": "Verified original",
            "accept": True,
        }
        self.post(self.a, url, data, 403)
        self.post(self.c, url, dict(data, digest="x"), 409)
        self.post(self.c, url, dict(data, snapshot=uid(new.snapshot)), 409)
        for _ in range(2):
            result = self.post(self.c, url, data)
            self.assertEqual((result["posted"], result["pending"]), (1001, 77))
        self.assertEqual(Posting.objects.count(), 1)
        self.assertEqual(
            self.post(self.a, "imports", dict(args, csv=raw + "\n"))["duplicates"], 1001
        )
        self.assertEqual(
            self.post(self.a, "imports", dict(args, csv=raw.replace("1001", "999")))[
                "lines"
            ][0]["status"],
            "Conflicting data for source",
        )
        self.assertEqual(
            self.post(self.a, "imports", dict(args, simulation=False))["posted"], 0
        )
        self.project.member_set.filter(user=self.b).delete()
        for user, total in [(self.a, 481), (self.b, 320)]:
            path = "/api/v1/me/statements"
            self.assertFalse(self.clients[user].get(path).json()["groups"])
            self.assertEqual(
                self.clients[user]
                .get(path + "?simulation=1")
                .json()["groups"][0]["total"],
                total,
            )

    def test_conflicting_rows_and_missing_ids(self):
        sub = self.candidate()
        self.verify(sub)
        sale = now()
        row = f",HW001,CN,{sale.isoformat()},"
        args = {
            "publisher": "Designer",
            "period": period_of(sale),
            "currency": "USD",
            "simulation": True,
            "csv": HEADER + "\nA" + row + "100\nA" + row + "101\n" + row + "99",
        }
        batch = self.post(self.a, "imports", args)
        self.assertTrue(all(l["snapshot"] is None for l in batch["lines"][:2]))
        url = "imports/" + batch["id"] + "/review"
        data = {
            "line": batch["lines"][0]["id"],
            "file_hash": batch["file_hash"],
            "digest": batch["digest"],
            "snapshot": uid(sub.snapshot),
            "reason": "Manual check",
            "accept": True,
        }
        self.post(self.c, url, data, 409)
        data["line"] = batch["lines"][2]["id"]
        self.post(self.c, url, data, 409)
        data["reference"] = "manual-3"
        self.assertEqual(self.post(self.c, url, data)["posted"], 99)

    def test_rounding(self):
        d = {"fee_bps": 0, "authors": [{"id": k, "bps": 5000} for k in ["b", "a"]]}
        self.assertEqual(distribute(1, d), {"a": 1, "b": 0, "platform": 0})
