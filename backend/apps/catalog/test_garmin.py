import json
import uuid
from datetime import timedelta

from django.contrib.auth.models import Permission
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils.timezone import now

from apps.assets import storage
from apps.assets.models import Asset
from apps.releases.models import DeviceTest, Release
from apps.releases.tests import photo
from apps.studio.design import canonical, sha, uid
from apps.studio.models import Inspection, Revision, Signer, Snapshot, Task, Variant
from apps.studio.tests import StudioSetup

from .models import Publisher, Submission


class GarminCatalogSetup(StudioSetup):
    def setUp(self):
        super().setUp()
        self.enterContext(
            override_settings(PILOT_ENABLED={"huawei", "apple", "wearos", "garmin"})
        )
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
        self.garmin_pub = Publisher.objects.create(
            user=self.a,
            project=self.project,
            name="Coowatch",
            platform="garmin",
            proof="CIQ-Verified",
        )
        self.garmin_variant = Variant.objects.create(
            project=self.project, platform="garmin"
        )
        cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "garmin-round-454",
            "theme": "tide",
            "aod": {"enabled": True, "maxOnPixelRatio": 0.10},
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
        self.garmin_rev = Revision.objects.create(
            variant=self.garmin_variant,
            seq=1,
            author=self.a,
            cff=cff,
            digest=sha(canonical(cff)),
            note="Garmin init",
            main=True,
        )
        self.garmin_variant.head = self.garmin_rev
        self.garmin_variant.seq = 1
        self.garmin_variant.save(update_fields=["head", "seq"])

    def garmin_candidate(
        self,
        version="1.0.0",
        external_id="12345678-1234-5678-1234-567812345678",
        evidence="https://apps.garmin.com/receipt/1",
        price_minor=500,
    ):
        iq_bytes = b"PK\x03\x04garmin-iq-" + version.encode()
        iq_key = f"assets/{uuid.uuid4().hex}"
        storage.put(iq_key, iq_bytes)
        artifact = Asset.objects.create(
            project=self.project,
            author=self.a,
            kind="garmin",
            size=len(iq_bytes),
            state="ready",
            object_key=iq_key,
            digest=sha(iq_bytes),
        )
        photo_id = self.upload("photo", photo())
        photo_asset = Asset.objects.get(public_id=photo_id)
        rel = Release.objects.create(
            revision=self.garmin_rev,
            project=self.project,
            author=self.a,
            platform="garmin",
            artifact=artifact,
            name="Tides Garmin",
            version=version,
            publisher="Coowatch",
            region="GLOBAL",
        )
        tested_at = now()
        test = DeviceTest.objects.create(
            release=rel,
            author=self.a,
            photo=photo_asset,
            device="fenix847mm",
            watch_os="5.0",
            phone_os="",
            result="pass",
            notes="Passed on Fenix 8",
            tested_at=tested_at,
        )
        payload = {
            "price_minor": price_minor,
            "currency": "USD",
            "region": "GLOBAL",
            "publisher": "Coowatch",
        }
        task = Task.objects.create(
            project=self.project,
            author=self.a,
            kind="check",
            state="done",
            payload=payload,
            result={
                "blocks": [],
                "warnings": [],
                "test": uid(test),
                "artifact": artifact.digest,
                "revision": self.garmin_rev.digest,
                "release": uid(rel),
            },
        )
        check = Inspection.objects.create(
            task=task, release=rel, revision=self.garmin_rev
        )
        shares = {uid(self.a): 6000, uid(self.b): 4000} if price_minor else {uid(self.a): 0, uid(self.b): 0}
        signers = [self.a, self.b] if self.a.public_id < self.b.public_id else [self.b, self.a]
        doc = canonical(
            {
                "schema": 1,
                "project": uid(self.project),
                "platform": "garmin",
                "version": version,
                "name": "Tides Garmin",
                "release": uid(rel),
                "revision": uid(self.garmin_rev),
                "design": self.garmin_rev.digest,
                "artifact": artifact.digest,
                "profile": {"target": "garmin-round-454", "width": 454, "height": 454, "radius": 0.5},
                "profileVersion": 1,
                "test": uid(test),
                "device": test.device,
                "watch_os": test.watch_os,
                "phone_os": "",
                "base": "",
                "dependencies": "",
                "photo": photo_asset.digest,
                "tested_at": test.tested_at.isoformat(),
                "notes": test.notes,
                "assets": [],
                "warnings": [],
                "authors": [
                    {"id": uid(u), "name": u.first_name, "bps": shares[uid(u)]}
                    for u in signers
                ],
                "differences": "Matches",
                "fee_bps": 2000 if price_minor else 0,
                "agreement": "Coowatch terms" if price_minor else "",
                "warning_reason": "",
                **payload,
            }
        )
        snap_digest = sha(doc)
        snap = Snapshot.objects.create(
            inspection=check,
            author=self.a,
            document=doc,
            digest=snap_digest,
            state="ready",
        )
        Signer.objects.bulk_create(
            [
                Signer(
                    snapshot=snap,
                    user=u,
                    signed_at=now(),
                    digest=snap_digest,
                )
                for u in signers
            ]
        )
        self.garmin_variant.current = snap
        self.garmin_variant.save(update_fields=["current"])

        res = self.post(
            self.a,
            f"releases/{uid(rel)}/submit",
            {
                "snapshot": uid(snap),
                "external_id": external_id,
                "evidence": evidence,
            },
        )
        return Submission.objects.get(public_id=res["id"])


class GarminCatalogTests(GarminCatalogSetup, TestCase):
    def test_publisher_command_supports_garmin_and_wearos(self):
        call_command(
            "publisher",
            self.p,
            uid(self.b),
            "CoowatchGarmin",
            "Org verified",
            "garmin",
        )
        pub = Publisher.objects.get(
            project=self.project, user=self.b, platform="garmin", name="CoowatchGarmin"
        )
        self.assertTrue(pub.enabled)

        call_command(
            "publisher",
            self.p,
            uid(self.b),
            "CoowatchGarmin",
            "Org verified",
            "garmin",
            "--revoke",
        )
        pub.refresh_from_db()
        self.assertFalse(pub.enabled)

        call_command(
            "publisher",
            self.p,
            uid(self.b),
            "CoowatchWear",
            "Play verified",
            "wearos",
        )
        self.assertTrue(
            Publisher.objects.filter(
                project=self.project, user=self.b, platform="wearos", enabled=True
            ).exists()
        )
        with self.assertRaises(CommandError):
            call_command(
                "publisher",
                self.p,
                uid(self.b),
                "CoowatchGarmin",
                " ",
                "garmin",
            )

    def test_garmin_submit_uuid_normalization_and_idempotency(self):
        app_uuid_upper = "AABBCCDD-1122-3344-5566-778899AABBCC"
        app_uuid_lower = app_uuid_upper.lower()

        # Invalid UUID and blank evidence are rejected with 400.
        sub = self.garmin_candidate(version="1.0.0", external_id=app_uuid_upper)
        self.assertEqual(sub.external_id, app_uuid_lower)

        rel = sub.snapshot.inspection.release
        snap = sub.snapshot
        path = f"releases/{uid(rel)}/submit"

        # Invalid UUID -> 400
        self.post(
            self.a,
            path,
            {"snapshot": uid(snap), "external_id": "not-a-uuid", "evidence": "Receipt"},
            400,
        )
        # Blank evidence -> 400
        self.post(
            self.a,
            path,
            {"snapshot": uid(snap), "external_id": app_uuid_lower, "evidence": "   "},
            400,
        )
        # Re-submitting with lowercase UUID matches normalized old.external_id -> idempotent 200.
        again = self.post(
            self.a,
            path,
            {
                "snapshot": uid(snap),
                "external_id": app_uuid_lower,
                "evidence": "https://apps.garmin.com/receipt/1",
            },
        )
        self.assertEqual(again["id"], uid(sub))
        # Different UUID or evidence -> 409 Conflict.
        self.post(
            self.a,
            path,
            {
                "snapshot": uid(snap),
                "external_id": str(uuid.uuid4()),
                "evidence": "https://apps.garmin.com/receipt/1",
            },
            409,
        )

    def test_garmin_decide_replace_withdraw_and_public_work(self):
        app_uuid = "11111111-2222-3333-4444-555555555555"
        first = self.garmin_candidate(version="1.0.0", external_id=app_uuid)

        # Self-review or unauthorized user blocked.
        self.post(
            self.a,
            f"submissions/{uid(first)}/verify",
            {"accept": True, "reason": "Self"},
            403,
        )
        self.post(
            self.b,
            f"submissions/{uid(first)}/verify",
            {"accept": True, "reason": "Member"},
            403,
        )

        # Reviewer approves without explicit channel_start -> defaults to sub.start.
        res = self.post(
            self.c,
            f"submissions/{uid(first)}/verify",
            {"accept": True, "reason": "CIQ Store Live"},
        )
        self.assertEqual(res["state"], "live")
        first.refresh_from_db()
        self.assertEqual(first.channel_start, first.start)
        self.assertIsNone(first.channel_end)

        # Public work returns OPEN_GARMIN, app_uuid, url, and omits evidence.
        params = {
            "device": "fenix847mm",
            "os": "5.0",
            "platform": "garmin",
            "region": "GLOBAL",
        }
        pub_resp = self.client.get(self.path, params)
        self.assertEqual(pub_resp.status_code, 200)
        body = pub_resp.json()
        self.assertEqual(body["reason_code"], "OK")
        self.assertEqual(body["action"], "OPEN_GARMIN")
        self.assertEqual(body["search"], "Tides Garmin")
        self.assertEqual(body["app_uuid"], app_uuid)
        self.assertEqual(body["url"], f"https://apps.garmin.com/apps/{app_uuid}")
        self.assertNotContains(pub_resp, "receipt/1")

        # Seamless replacement: clear first.channel_start to simulate legacy record and replace.
        first.channel_start = None
        first.save(update_fields=["channel_start"])
        second = self.garmin_candidate(version="1.0.1", external_id=app_uuid)
        self.post(
            self.c,
            f"submissions/{uid(second)}/verify",
            {
                "accept": True,
                "reason": "CIQ Store Updated",
                "channel_start": now().isoformat(),
            },
        )
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.state, "replaced")
        self.assertEqual(first.channel_start, first.start)
        self.assertEqual(first.channel_end, second.channel_start)
        self.assertEqual(second.state, "live")

        # Withdraw closes channel_end = sub.end for Garmin.
        self.post(
            self.a,
            f"listings/{uid(second.listing)}/withdraw",
            {"submission": uid(second), "reason": "Delisted"},
        )
        second.refresh_from_db()
        self.assertEqual(second.state, "withdrawn")
        self.assertIsNotNone(second.end)
        self.assertEqual(second.channel_end, second.end)
        self.assertEqual(
            self.client.get(self.path).json()["reason_code"], "UNAVAILABLE"
        )

    def test_garmin_timeline_isolation_and_confirm(self):
        app_uuid = "22222222-3333-4444-5555-666666666666"
        # Same publisher name, external_id, region on huawei does not conflict with garmin.
        Publisher.objects.create(
            user=self.a,
            project=self.project,
            name="Coowatch",
            platform="huawei",
            proof="Huawei-Verified",
        )
        hw_asset = self.upload("huawei", b"PK\x03\x04hw" + b"0" * 16)
        from apps.releases.tests import archive
        hw_asset = self.upload("huawei", archive("huawei") + b"hw1")
        hw_rel = self.post(
            self.a,
            "releases",
            {
                "project": self.p,
                "name": "Tides",
                "platform": "huawei",
                "revision": self.rev,
                "version": "1.0",
                "artifact": hw_asset,
                "publisher": "Coowatch",
                "region": "GLOBAL",
            },
        )
        hw_r = "releases/" + hw_rel["id"]
        self.post(
            self.a,
            hw_r + "/tests",
            {
                "device": "pilot",
                "watch_os": "1",
                "photo": self.upload("photo", photo()),
                "tested_at": now().isoformat(),
                "result": "pass",
                "notes": "Confirmed",
            },
        )
        hw_job = self.post(
            self.a,
            hw_r + "/preflight",
            {
                "revision": self.rev,
                "price_minor": 100,
                "currency": "USD",
                "region": "GLOBAL",
                "publisher": "Coowatch",
            },
        )
        from apps.studio.jobs import work
        self.assertTrue(work())
        hw_job = self.clients[self.a].get("/api/v1/jobs/" + hw_job["id"]).json()
        hw_snap = self.post(
            self.a,
            hw_r + "/snapshots",
            {
                "job": hw_job["id"],
                "differences": "Matches",
                "shares": {uid(self.a): 6000, uid(self.b): 4000},
                "fee_bps": 2000,
                "agreement": "Agreement",
            },
        )
        for u in [self.a, self.b]:
            self.post(u, "snapshots/" + hw_snap["id"] + "/approve", hw_snap)
        hw_sub = self.post(
            self.a,
            hw_r + "/submit",
            {"snapshot": hw_snap["id"], "external_id": app_uuid, "evidence": "HW-Receipt"},
        )
        t_start = now() - timedelta(hours=2)
        self.post(
            self.c,
            f"submissions/{hw_sub['id']}/verify",
            {"accept": True, "reason": "HW Live", "channel_start": t_start.isoformat()},
        )

        # Garmin submission with same publisher="Coowatch", external_id=app_uuid, region="GLOBAL" succeeds!
        sub = self.garmin_candidate(version="2.0.0", external_id=app_uuid)
        self.post(
            self.c,
            f"submissions/{uid(sub)}/verify",
            {"accept": True, "reason": "Live", "channel_start": t_start.isoformat()},
        )
        sub.refresh_from_db()
        # Simulate unverified channel_start on a withdrawn garmin submission and backfill via /channel.
        self.post(
            self.a,
            f"listings/{uid(sub.listing)}/withdraw",
            {"submission": uid(sub), "reason": "Withdraw"},
        )
        Submission.objects.filter(pk=sub.pk).update(channel_start=None, channel_end=None)
        t_end = now() - timedelta(minutes=5)
        self.post(
            self.c,
            f"submissions/{uid(sub)}/channel",
            {
                "channel_start": t_start.isoformat(),
                "channel_end": t_end.isoformat(),
                "reason": "Backfilled CIQ dates",
            },
        )
        sub.refresh_from_db()
        self.assertEqual(sub.channel_start, t_start)
        self.assertEqual(sub.channel_end, t_end)
        # Cannot overwrite already confirmed timestamps.
        self.post(
            self.c,
            f"submissions/{uid(sub)}/channel",
            {
                "channel_start": t_start.isoformat(),
                "channel_end": t_end.isoformat(),
                "reason": "Retry",
            },
            409,
        )
