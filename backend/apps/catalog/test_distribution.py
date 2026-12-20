import hashlib
import io
import json
import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.utils.timezone import now
from PIL import Image
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.accounts.models import MemberToken, User
from apps.assets import storage
from apps.assets.models import Asset
from apps.compiler.models import Build
from apps.projects.models import Member, Project
from apps.releases.models import DeviceTest, Release
from apps.releases.tests import photo
from apps.studio.design import canonical, sha, uid
from apps.studio.models import (
    Inspection,
    License,
    Reference,
    Revision,
    Signer,
    Snapshot,
    Task,
    Variant,
)
from apps.studio.tests import StudioSetup

from . import publishing
from .models import Listing, Publisher, Submission


def _issue_member_token(user, device_id="wearos-watch-1"):
    raw = f"tok-{uuid.uuid4().hex}"
    MemberToken.objects.create(
        user=user,
        token_hash=hashlib.sha256(raw.encode()).hexdigest(),
        device_id=device_id,
        expires_at=now() + timedelta(days=30),
    )
    return raw


class DistributionTests(StudioSetup, TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            override_settings(
                PILOT_ENABLED={"huawei", "apple", "wearos", "garmin"},
                COMPILER_VERSION="wff-ciq-phase8-v1",
            )
        )
        self.rev = self.first()
        self.join()
        for user in (self.a, self.c):
            user.is_staff = True
            user.save(update_fields=["is_staff"])
            user.user_permissions.add(
                *Permission.objects.filter(
                    codename__in=["verify_submission", "review_batch"]
                )
            )
        self.member = User.objects.create_user(
            username="mobile_member_1", first_name="Mobile User"
        )
        self.member_token = _issue_member_token(self.member)
        self.other_member = User.objects.create_user(
            username="mobile_member_2", first_name="Other Mobile"
        )
        self.other_token = _issue_member_token(self.other_member)

        self.wearos_pub = Publisher.objects.create(
            user=self.a,
            project=self.project,
            name="Coowatch",
            platform="wearos",
            proof="Play-Verified",
        )
        self.wearos_variant = Variant.objects.create(
            project=self.project, platform="wearos"
        )

    def _create_wearos_entry(
        self,
        *,
        project=None,
        publisher=None,
        variant=None,
        slug_suffix=None,
        region="GLOBAL",
        version="1.0.0",
        price_minor=199,
        compiler_version="wff-ciq-phase8-v1",
        validation_token="vtok_valid_123",
        aod_ratio=0.072,
        category="digital",
        tags=None,
        description="Clean Wear OS face",
        featured=False,
        play_product_id=None,
        live=True,
        with_build=True,
        with_licensed_image=False,
        license_region="*",
    ):
        if project is None:
            project = self.project
            publisher = self.wearos_pub
            variant = self.wearos_variant
        else:
            Member.objects.get_or_create(project=project, user=self.a, role="owner")
            Member.objects.get_or_create(project=project, user=self.b, role="creator")
            publisher, _ = Publisher.objects.get_or_create(
                user=self.a,
                project=project,
                platform="wearos",
                name="Coowatch",
                defaults={"proof": "Play-Verified"},
            )
            variant, _ = Variant.objects.get_or_create(
                project=project, platform="wearos"
            )

        layers = [
            {
                "id": "clock",
                "type": "time",
                "anchor": [0.5, 0.34],
                "size": 0.17,
                "color": "#FFFFFF",
                "format": "HH:mm",
                "aodVisible": True,
                "aodStyle": "outline",
            },
            {
                "id": "day",
                "type": "date",
                "anchor": [0.5, 0.53],
                "size": 0.07,
                "color": "#FFFFFF",
                "format": "dd",
                "aodVisible": True,
            },
        ]
        bg_asset = None
        if with_licensed_image:
            img = Image.new("RGBA", (128, 128), (15, 60, 140, 255))
            buf = io.BytesIO()
            img.save(buf, "PNG")
            img_bytes = buf.getvalue()
            img_key = f"assets/{uuid.uuid4().hex}"
            storage.put(img_key, img_bytes)
            bg_asset = Asset.objects.create(
                project=project,
                author=self.a,
                kind="artwork",
                state="ready",
                size=len(img_bytes),
                object_key=img_key,
                digest=sha(img_bytes),
            )
            License.objects.create(
                asset=bg_asset,
                author=self.a,
                region=license_region,
                proof="owned-art",
                commercial=True,
                remix=True,
            )
            layers.insert(
                0,
                {
                    "id": "bg",
                    "type": "image",
                    "asset": uid(bg_asset),
                    "anchor": [0.5, 0.5],
                    "size": 1.0,
                    "fit": "cover",
                    "crop": [0, 0, 1, 1],
                    "aodVisible": False,
                },
            )

        cff = {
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
            "layers": layers,
        }
        variant.seq += 1
        rev = Revision.objects.create(
            variant=variant,
            seq=variant.seq,
            author=self.a,
            cff=cff,
            digest=sha(canonical(cff)),
            note=f"Rev {version}",
            main=True,
        )
        variant.head = rev
        variant.save(update_fields=["head", "seq"])
        if bg_asset is not None:
            Reference.objects.create(revision=rev, asset=bg_asset, layer="bg")

        aab_bytes = b"PK\x03\x04wearos-aab-" + version.encode()
        aab_key = f"assets/{uuid.uuid4().hex}"
        storage.put(aab_key, aab_bytes)
        rel_artifact = Asset.objects.create(
            project=project,
            author=self.a,
            kind="wearos",
            state="ready",
            size=len(aab_bytes),
            object_key=aab_key,
            digest=sha(aab_bytes),
        )
        rel = Release.objects.create(
            revision=rev,
            project=project,
            author=self.a,
            platform="wearos",
            artifact=rel_artifact,
            name=f"{project.name} {version}",
            version=version,
            publisher="Coowatch",
            region=region,
        )
        photo_id = self.upload("photo", photo())
        photo_asset = Asset.objects.get(public_id=photo_id)
        test = DeviceTest.objects.create(
            release=rel,
            author=self.a,
            photo=photo_asset,
            device="wearos-round-450",
            watch_os="Wear OS 6",
            phone_os="Android 15",
            result="pass",
            notes="Verified on watch",
            tested_at=now(),
        )
        check_task = Task.objects.create(
            project=project,
            author=self.a,
            kind="check",
            state="done",
            payload={"release": uid(rel)},
            result={
                "blocks": [],
                "warnings": [],
                "test": uid(test),
                "artifact": rel_artifact.digest,
                "revision": rev.digest,
                "release": uid(rel),
            },
        )
        inspection = Inspection.objects.create(
            task=check_task, release=rel, revision=rev
        )
        doc_data = {
            "release": uid(rel),
            "platform": "wearos",
            "name": f"{project.name} Face",
            "version": version,
            "publisher": "Coowatch",
            "region": region,
            "device": test.device,
            "watch_os": test.watch_os,
            "phone_os": test.phone_os,
            "test": uid(test),
            "photo": photo_asset.digest,
            "artifact": rel_artifact.digest,
            "revision": uid(rev),
            "design": rev.digest,
            "base": "",
            "dependencies": "",
            "price_minor": price_minor,
            "currency": "USD",
            "fee_bps": 2000,
            "authors": [
                {"id": uid(self.a), "name": self.a.first_name, "bps": 6000},
                {"id": uid(self.b), "name": self.b.first_name, "bps": 4000},
            ],
        }
        if price_minor == 0:
            doc_data["fee_bps"] = 0
            doc_data["authors"] = [
                {"id": uid(self.a), "name": self.a.first_name, "bps": 0},
                {"id": uid(self.b), "name": self.b.first_name, "bps": 0},
            ]
        doc_bytes = canonical(doc_data)
        snap = Snapshot.objects.create(
            inspection=inspection,
            author=self.a,
            document=doc_bytes,
            digest=sha(doc_bytes),
            state="ready",
        )
        Signer.objects.create(
            snapshot=snap, user=self.a, signed_at=now(), digest=snap.digest
        )
        Signer.objects.create(
            snapshot=snap, user=self.b, signed_at=now(), digest=snap.digest
        )
        variant.current = snap
        variant.save(update_fields=["current"])

        listing, _ = Listing.objects.get_or_create(variant=variant, region=region)
        listing.category = category
        listing.tags = tags if tags is not None else ["amoled", "minimal"]
        listing.description = description
        listing.featured = featured
        listing.play_product_id = play_product_id
        listing.save()

        sub = Submission.objects.create(
            listing=listing,
            snapshot=snap,
            publisher=publisher,
            generation=listing.generation,
            external_id=f"com.coowatch.{project.slug}.{region.lower()}",
            evidence="Play Console approved",
            state="live" if live else "reviewing",
            reviewer=self.c if live else None,
            decision="Approved" if live else "",
            start=now() if live else None,
        )
        if live:
            listing.live = sub
            listing.generation += 1
            listing.save(update_fields=["live", "generation"])

        build = None
        if with_build:
            apk_bytes = b"PK\x03\x04signed-wff-push-apk-" + version.encode()
            apk_key = f"private/builds/{uuid.uuid4().hex}/signed.apk"
            storage.put(apk_key, apk_bytes)
            apk_asset = Asset.objects.create(
                project=project,
                author=self.a,
                kind="wearos",
                state="ready",
                size=len(apk_bytes),
                object_key=apk_key,
                digest=sha(apk_bytes),
            )
            compile_task = Task.objects.create(
                project=project,
                author=self.a,
                kind="compile",
                state="done",
                payload={"revision": uid(rev)},
            )
            build = Build.objects.create(
                project=project,
                variant=variant,
                revision=rev,
                author=self.a,
                task=compile_task,
                target_format="wearos_wff_apk",
                signing_mode="platform_push",
                target_devices=["wearos-round-450"],
                artifact=apk_asset,
                package_name=f"com.coowatch.watchface.{project.slug.replace('-', '_')}",
                version_name=version,
                version_code=variant.seq,
                register_release=False,
                validation_token=validation_token,
                diagnostics={"aod_on_pixel_ratio": aod_ratio},
                compiler_version=compiler_version,
                finished_at=now(),
            )
        return listing, sub, build

    def test_listing_metadata_permissions_uniqueness_and_submit_protection(self):
        # Empty play_product_id normalizes to None so multiple listings do not collide
        p2 = Project.objects.create(name="Aurora", slug="aurora")
        l1, sub1, _ = self._create_wearos_entry(play_product_id="")
        l2, _, _ = self._create_wearos_entry(project=p2, play_product_id="")
        l1.refresh_from_db()
        l2.refresh_from_db()
        self.assertIsNone(l1.play_product_id)
        self.assertIsNone(l2.play_product_id)

        # Submit endpoint never self-promotes featured or play_product_id
        self.post(
            self.a,
            "listings/" + uid(l1) + "/withdraw",
            {"submission": uid(sub1), "reason": "Relist test"},
        )
        rel = sub1.snapshot.inspection.release
        relist = self.post(
            self.a,
            f"releases/{uid(rel)}/submit",
            {
                "snapshot": uid(sub1.snapshot),
                "relist_of": uid(sub1),
                "external_id": "ext-2",
                "evidence": "receipt-2",
                "featured": True,
                "play_product_id": "wf_hacked",
            },
        )
        self.assertEqual(relist["state"], "reviewing")
        l1.refresh_from_db()
        self.assertFalse(l1.featured)
        self.assertIsNone(l1.play_product_id)

        factory = APIRequestFactory()

        def call_metadata(user, listing, payload):
            req = factory.post(
                f"/api/v1/listings/{uid(listing)}/metadata",
                payload,
                format="json",
            )
            req.request_id = uuid.uuid4()
            force_authenticate(req, user=user)
            return publishing.metadata(req, id=listing.public_id)

        # Unrelated user and collaborator are rejected (403)
        self.assertEqual(
            call_metadata(self.member, l1, {"category": "analog"}).status_code, 403
        )
        self.assertEqual(
            call_metadata(self.b, l1, {"category": "analog"}).status_code, 403
        )

        # Staff user without catalog.verify_submission cannot edit unowned listing or set featured/play_product_id
        staff_no_perm = User.objects.create_user(
            username="staff_no_perm", first_name="StaffNoPerm", is_staff=True
        )
        self.assertEqual(
            call_metadata(staff_no_perm, l1, {"category": "analog"}).status_code, 403
        )
        self.assertEqual(
            call_metadata(staff_no_perm, l1, {"featured": True}).status_code, 403
        )
        self.assertEqual(
            call_metadata(
                staff_no_perm, l1, {"play_product_id": "wf_staff_hack"}
            ).status_code,
            403,
        )

        # Non-staff user with verify_submission permission also cannot act as operator
        perm_only = User.objects.create_user(
            username="perm_only", first_name="PermOnly", is_staff=False
        )
        perm_only.user_permissions.add(
            Permission.objects.get(codename="verify_submission")
        )
        self.assertEqual(
            call_metadata(perm_only, l1, {"featured": True}).status_code, 403
        )

        # Staff project owner without verify_submission still cannot set featured/play_product_id
        self.a.is_staff = True
        self.a.user_permissions.clear()
        self.a.save(update_fields=["is_staff"])
        self.assertEqual(
            call_metadata(self.a, l1, {"featured": True}).status_code, 403
        )
        self.assertEqual(
            call_metadata(self.a, l1, {"play_product_id": "wf_owner_hack"}).status_code,
            403,
        )

        # Non-staff project owner may update category/tags/description but NOT featured/play_product_id
        self.a.is_staff = False
        self.a.save(update_fields=["is_staff"])
        self.a.user_permissions.clear()
        self.assertEqual(
            call_metadata(self.a, l1, {"featured": True}).status_code, 403
        )
        self.assertEqual(
            call_metadata(self.a, l1, {"play_product_id": "wf_owner_hack"}).status_code,
            403,
        )
        ok_owner = call_metadata(
            self.a,
            l1,
            {
                "category": "analog",
                "tags": ["classic", "minimal", "classic"],
                "description": "Updated by owner",
            },
        )
        self.assertEqual(ok_owner.status_code, 200)
        self.assertEqual(ok_owner.data["tags"], ["classic", "minimal"])

        # Staff operator can set featured & unique play_product_id
        op_resp = call_metadata(
            self.c,
            l1,
            {
                "featured": True,
                "play_product_id": "wf_tides_01",
                "category": "hybrid",
            },
        )
        self.assertEqual(op_resp.status_code, 200)
        self.assertTrue(op_resp.data["featured"])
        self.assertEqual(op_resp.data["play_product_id"], "wf_tides_01")

        # Duplicate play_product_id collides with 409 Conflict
        dup_resp = call_metadata(self.c, l2, {"play_product_id": "wf_tides_01"})
        self.assertEqual(dup_resp.status_code, 409)

        # Clearing play_product_id stores None cleanly
        clr_resp = call_metadata(self.c, l1, {"play_product_id": "   "})
        self.assertEqual(clr_resp.status_code, 200)
        self.assertIsNone(clr_resp.data["play_product_id"])
        l1.refresh_from_db()
        self.assertIsNone(l1.play_product_id)

    def test_catalog_listing_search_filters_pagination_and_build_selection(self):
        p2 = Project.objects.create(name="Aurora", slug="aurora")
        p3 = Project.objects.create(name="Solstice", slug="solstice")
        p_no_push = Project.objects.create(name="NoPush", slug="no-push")

        # Tides: paid, featured, GLOBAL, with an older compiler_version build AND preferred current version build
        l1, sub1, old_build = self._create_wearos_entry(
            version="1.0.0",
            price_minor=299,
            category="digital",
            tags=["amoled", "ocean"],
            description="Deep tide waves",
            featured=True,
            play_product_id="wf_tides_1",
            compiler_version="old-v0",
            validation_token="vtok_old",
        )
        new_apk = b"PK\x03\x04preferred-build"
        new_key = f"private/builds/{uuid.uuid4().hex}/pref.apk"
        storage.put(new_key, new_apk)
        new_asset = Asset.objects.create(
            project=self.project,
            author=self.a,
            kind="wearos",
            state="ready",
            size=len(new_apk),
            object_key=new_key,
            digest=sha(new_apk),
        )
        new_task = Task.objects.create(
            project=self.project,
            author=self.a,
            kind="compile",
            state="done",
            payload={},
        )
        pref_build = Build.objects.create(
            project=self.project,
            variant=self.wearos_variant,
            revision=old_build.revision,
            author=self.a,
            task=new_task,
            target_format="wearos_wff_apk",
            signing_mode="platform_push",
            target_devices=["wearos-round-450"],
            artifact=new_asset,
            package_name=old_build.package_name,
            version_name="1.0.0",
            version_code=2,
            validation_token="vtok_preferred",
            compiler_version=settings.COMPILER_VERSION,
            finished_at=now() - timedelta(hours=1),
        )

        # Aurora: free, analog, US region only
        self._create_wearos_entry(
            project=p2,
            region="US",
            version="2.0.0",
            price_minor=0,
            category="analog",
            tags=["minimal", "aurora"],
            description="Northern lights dial",
            featured=False,
        )
        # Solstice: free, digital, GLOBAL
        self._create_wearos_entry(
            project=p3,
            region="GLOBAL",
            version="1.2.0",
            price_minor=0,
            category="digital",
            tags=["solar"],
            description="Minimal solar",
            featured=False,
        )
        # NoPush: has only platform_store AAB, must not appear
        _, _, aab_build = self._create_wearos_entry(
            project=p_no_push,
            region="GLOBAL",
            version="1.0.0",
            price_minor=0,
        )
        aab_build.target_format = "wearos_wff_aab"
        aab_build.signing_mode = "platform_store"
        aab_build.save(update_fields=["target_format", "signing_mode"])

        # Default GLOBAL catalog returns Tides + Solstice (featured first), never validation_token
        resp = self.client.get("/api/v1/mobile/catalog")
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        slugs = [item["slug"] for item in data["items"]]
        self.assertEqual(slugs, [self.project.slug, "solstice"])
        self.assertEqual(data["items"][0]["build_id"], uid(pref_build))
        self.assertNotIn("validation_token", data["items"][0])
        self.assertFalse(data["items"][0]["entitled"])

        # Region=US includes US + GLOBAL (Tides, Solstice, Aurora)
        us_resp = self.client.get("/api/v1/mobile/catalog?region=US")
        self.assertEqual(
            {i["slug"] for i in us_resp.json()["items"]},
            {self.project.slug, "aurora", "solstice"},
        )

        # Category, featured, pricing, and search q filters
        self.assertEqual(
            [
                i["slug"]
                for i in self.client.get(
                    "/api/v1/mobile/catalog?region=US&category=analog"
                ).json()["items"]
            ],
            ["aurora"],
        )
        self.assertEqual(
            [
                i["slug"]
                for i in self.client.get(
                    "/api/v1/mobile/catalog?featured=1"
                ).json()["items"]
            ],
            [self.project.slug],
        )
        self.assertEqual(
            [
                i["slug"]
                for i in self.client.get(
                    "/api/v1/mobile/catalog?pricing=free"
                ).json()["items"]
            ],
            ["solstice"],
        )
        self.assertEqual(
            [
                i["slug"]
                for i in self.client.get(
                    "/api/v1/mobile/catalog?pricing=paid"
                ).json()["items"]
            ],
            [self.project.slug],
        )
        self.assertEqual(
            [
                i["slug"]
                for i in self.client.get(
                    "/api/v1/mobile/catalog?q=ocean"
                ).json()["items"]
            ],
            [self.project.slug],
        )
        self.assertEqual(
            [
                i["slug"]
                for i in self.client.get(
                    "/api/v1/mobile/catalog?region=US&q=northern"
                ).json()["items"]
            ],
            ["aurora"],
        )

        # Pagination with limit=1 and before cursor
        p1 = self.client.get("/api/v1/mobile/catalog?limit=1").json()
        self.assertEqual(len(p1["items"]), 1)
        self.assertEqual(p1["items"][0]["slug"], self.project.slug)
        self.assertIsNotNone(p1["next"])
        p2_page = self.client.get(
            f"/api/v1/mobile/catalog?limit=1&before={p1['next']}"
        ).json()
        self.assertEqual([i["slug"] for i in p2_page["items"]], ["solstice"])
        self.assertIsNone(p2_page["next"])

        # Invalid limit / pricing
        self.assertEqual(
            self.client.get("/api/v1/mobile/catalog?limit=51").status_code, 400
        )
        self.assertEqual(
            self.client.get("/api/v1/mobile/catalog?pricing=bogus").status_code, 400
        )

        # Disabled wearos pilot hides catalog
        with override_settings(PILOT_ENABLED={"huawei"}):
            hidden = self.client.get("/api/v1/mobile/catalog")
            self.assertEqual(hidden.status_code, 200)
            self.assertEqual(hidden.json(), {"items": [], "next": None})

    def test_detail_preview_multiregion_and_404_410_states(self):
        l_global, sub_global, _ = self._create_wearos_entry(
            region="GLOBAL", version="1.0.0", aod_ratio=0.065
        )
        l_us, sub_us, _ = self._create_wearos_entry(
            region="US", version="1.1.0", aod_ratio=0.081, with_licensed_image=True
        )

        # Unknown slug -> 404
        self.assertEqual(
            self.client.get("/api/v1/mobile/catalog/unknown-face").status_code, 404
        )

        slug = self.project.slug
        # Multi-region resolution: default GLOBAL vs ?region=US vs ?listing=<uuid>
        d_global = self.client.get(f"/api/v1/mobile/catalog/{slug}")
        self.assertEqual(d_global.status_code, 200)
        self.assertEqual(d_global.json()["region"], "GLOBAL")
        self.assertEqual(d_global.json()["aod_on_pixel_ratio"], 0.065)
        self.assertEqual(d_global.json()["target_devices"], ["wearos-round-450"])
        self.assertNotIn("validation_token", d_global.json())

        d_us = self.client.get(f"/api/v1/mobile/catalog/{slug}?region=US")
        self.assertEqual(d_us.status_code, 200)
        self.assertEqual(d_us.json()["id"], uid(l_us))
        self.assertEqual(d_us.json()["aod_on_pixel_ratio"], 0.081)

        d_by_id = self.client.get(f"/api/v1/mobile/catalog/{slug}?listing={uid(l_global)}")
        self.assertEqual(d_by_id.status_code, 200)
        self.assertEqual(d_by_id.json()["id"], uid(l_global))

        # Active & AOD preview PNGs are 450x450
        for url in (
            f"/api/v1/mobile/catalog/{slug}/preview.png",
            f"/api/v1/mobile/catalog/{slug}/preview.png?aod=1",
            f"/api/v1/mobile/catalog/{slug}/preview.png?region=US",
        ):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r["Content-Type"], "image/png")
            with Image.open(io.BytesIO(r.content)) as im:
                self.assertEqual(im.size, (450, 450))

        # Withdraw US listing -> ?listing=<us_id> returns 410, while ?region=US falls back to GLOBAL
        self.post(
            self.a,
            "listings/" + uid(l_us) + "/withdraw",
            {"submission": uid(sub_us), "reason": "US withdrawn"},
        )
        self.assertEqual(
            self.client.get(
                f"/api/v1/mobile/catalog/{slug}?listing={uid(l_us)}"
            ).status_code,
            410,
        )
        self.assertEqual(
            self.client.get(f"/api/v1/mobile/catalog/{slug}?region=US").json()["id"],
            uid(l_global),
        )

        # Withdraw GLOBAL too -> 410 on detail and preview
        self.post(
            self.a,
            "listings/" + uid(l_global) + "/withdraw",
            {"submission": uid(sub_global), "reason": "All withdrawn"},
        )
        self.assertEqual(
            self.client.get(f"/api/v1/mobile/catalog/{slug}").status_code, 410
        )
        self.assertEqual(
            self.client.get(f"/api/v1/mobile/catalog/{slug}/preview.png").status_code, 410
        )

    @patch("apps.catalog.distribution.record_push_download")
    @patch("apps.catalog.distribution.revalidate_build")
    @patch("apps.catalog.distribution.check_catalog_entitlement")
    @patch("apps.catalog.distribution.get_user_entitlements")
    def test_entitlements_authorize_push_payload_and_apk_download(
        self, mock_get_ent, mock_check_ent, mock_reval, mock_record_dl
    ):
        listing, sub, build = self._create_wearos_entry(
            region="US",
            price_minor=299,
            play_product_id="wf_tides_us",
            validation_token="tok_push_secret_999",
        )
        mock_get_ent.return_value = {
            "subscription": {"state": "active"},
            "purchased_listings": [uid(listing)],
            "purchased_products": ["wf_tides_us"],
            "ai_push_quota": {"limit": 20, "used": 0, "remaining": 20},
        }
        mock_reval.return_value = ({}, [])

        slug = self.project.slug
        # Unauthenticated rejected with 401
        self.assertEqual(
            self.client.get("/api/v1/mobile/entitlements").status_code, 401
        )
        self.assertEqual(
            self.client.post(f"/api/v1/mobile/catalog/{slug}/authorize?region=US").status_code,
            401,
        )
        self.assertEqual(
            self.client.get(f"/api/v1/mobile/builds/{uid(build)}/apk?region=US").status_code,
            401,
        )

        # Authenticated /mobile/entitlements
        auth_header = {"HTTP_AUTHORIZATION": f"Bearer {self.member_token}"}
        ent_resp = self.client.get("/api/v1/mobile/entitlements", **auth_header)
        self.assertEqual(ent_resp.status_code, 200)
        self.assertEqual(ent_resp.json()["purchased_products"], ["wf_tides_us"])

        # Unentitled -> 403 ENTITLEMENT_REQUIRED on authorize, push-payload, and apk
        mock_check_ent.return_value = (False, None)
        for method, url in (
            ("post", f"/api/v1/mobile/catalog/{slug}/authorize?region=US"),
            ("get", f"/api/v1/mobile/catalog/{slug}/push-payload?region=US"),
            ("get", f"/api/v1/mobile/builds/{uid(build)}/apk?region=US"),
        ):
            r = getattr(self.client, method)(url, **auth_header)
            self.assertEqual(r.status_code, 403, r.content)
            self.assertEqual(r.json()["code"], "ENTITLEMENT_REQUIRED")

        # Entitled -> 200 with validation_token and download_url
        mock_check_ent.return_value = (True, "purchase")
        auth_resp = self.client.post(
            f"/api/v1/mobile/catalog/{slug}/authorize",
            {"region": "US"},
            content_type="application/json",
            **auth_header,
        )
        self.assertEqual(auth_resp.status_code, 200, auth_resp.content)
        payload = auth_resp.json()
        self.assertEqual(payload["build_id"], uid(build))
        self.assertEqual(payload["validation_token"], "tok_push_secret_999")
        self.assertEqual(payload["artifact_digest"], build.artifact.digest)
        self.assertEqual(payload["entitlement_source"], "purchase")
        self.assertEqual(
            payload["download_url"],
            f"/api/v1/mobile/builds/{uid(build)}/apk?listing={uid(listing)}",
        )
        mock_reval.assert_called_with(build, region="US")

        # GET push-payload returns identical contract
        pp_resp = self.client.get(
            f"/api/v1/mobile/catalog/{slug}/push-payload?region=US", **auth_header
        )
        self.assertEqual(pp_resp.status_code, 200)
        self.assertEqual(pp_resp.json()["validation_token"], "tok_push_secret_999")

        # Download APK bytes with headers & record_push_download
        apk_resp = self.client.get(payload["download_url"], **auth_header)
        self.assertEqual(apk_resp.status_code, 200)
        self.assertEqual(
            apk_resp["Content-Type"], "application/vnd.android.package-archive"
        )
        self.assertEqual(apk_resp["X-Validation-Token"], "tok_push_secret_999")
        self.assertEqual(apk_resp["X-Artifact-Digest"], build.artifact.digest)
        self.assertEqual(sha(apk_resp.content), build.artifact.digest)
        mock_record_dl.assert_called_once_with(self.member, build, sub, "purchase")

        # Revalidate failure rejects with 410
        mock_reval.return_value = ({}, ["License expired"])
        self.assertEqual(
            self.client.post(
                f"/api/v1/mobile/catalog/{slug}/authorize?region=US", **auth_header
            ).status_code,
            410,
        )
        self.assertEqual(
            self.client.get(payload["download_url"], **auth_header).status_code, 410
        )

        # Artifact digest mismatch returns 409
        mock_reval.return_value = ({}, [])
        build.artifact.digest = "0" * 64
        build.artifact.save(update_fields=["digest"])
        self.assertEqual(
            self.client.get(payload["download_url"], **auth_header).status_code, 409
        )

    @patch("apps.catalog.distribution.record_push_download")
    @patch("apps.catalog.distribution.revalidate_build")
    @patch("apps.catalog.distribution._ai_push_job_queryset")
    def test_personal_ai_push_apk_owner_only(
        self, mock_ai_qs, mock_reval, mock_record_dl
    ):
        apk_bytes = b"PK\x03\x04ai-personal-push-apk"
        apk_key = f"private/builds/{uuid.uuid4().hex}/ai.apk"
        storage.put(apk_key, apk_bytes)
        ai_project = Project.objects.create(
            name="AI Personal", slug=f"ai-{self.member.public_id.hex[:20]}"
        )
        ai_variant = Variant.objects.create(project=ai_project, platform="wearos")
        cff = {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "wearos-round-450",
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
        ai_rev = Revision.objects.create(
            variant=ai_variant,
            seq=1,
            author=self.member,
            cff=cff,
            digest=sha(canonical(cff)),
            note="AI",
            main=True,
        )
        ai_asset = Asset.objects.create(
            project=ai_project,
            author=self.member,
            kind="wearos",
            state="ready",
            size=len(apk_bytes),
            object_key=apk_key,
            digest=sha(apk_bytes),
        )
        ai_task = (
            None
            if Build._meta.get_field("task").null
            else Task.objects.create(
                project=ai_project,
                author=self.member,
                kind="ai_push",
                state="done",
                payload={},
            )
        )
        ai_build = Build.objects.create(
            project=ai_project,
            variant=ai_variant,
            revision=ai_rev,
            author=self.member,
            task=ai_task,
            target_format="wearos_wff_apk",
            signing_mode="platform_push",
            target_devices=["wearos-round-450"],
            artifact=ai_asset,
            package_name="com.coowatch.watchface.ai_test",
            version_name="1.0.1",
            version_code=1,
            validation_token="tok_ai_push_abc",
            compiler_version=settings.COMPILER_VERSION,
            finished_at=now(),
        )
        mock_reval.return_value = ({}, [])

        qs_mock = MagicMock()
        qs_mock.exists.return_value = True
        qs_mock.filter.side_effect = lambda author: MagicMock(
            exists=MagicMock(return_value=(author == self.member))
        )
        mock_ai_qs.return_value = qs_mock

        # Another member cannot download personal AI push APK (403)
        other_resp = self.client.get(
            f"/api/v1/mobile/builds/{uid(ai_build)}/apk",
            HTTP_AUTHORIZATION=f"Bearer {self.other_token}",
        )
        self.assertEqual(other_resp.status_code, 403)

        # Owning member downloads personal AI push APK cleanly without record_push_download
        owner_resp = self.client.get(
            f"/api/v1/mobile/builds/{uid(ai_build)}/apk",
            HTTP_AUTHORIZATION=f"Bearer {self.member_token}",
        )
        self.assertEqual(owner_resp.status_code, 200)
        self.assertEqual(owner_resp["X-Validation-Token"], "tok_ai_push_abc")
        self.assertEqual(sha(owner_resp.content), ai_asset.digest)
        mock_reval.assert_called_with(ai_build)
        mock_record_dl.assert_not_called()

        # Non-push build returns 404
        ai_build.signing_mode = "debug"
        ai_build.save(update_fields=["signing_mode"])
        self.assertEqual(
            self.client.get(
                f"/api/v1/mobile/builds/{uid(ai_build)}/apk",
                HTTP_AUTHORIZATION=f"Bearer {self.member_token}",
            ).status_code,
            404,
        )
