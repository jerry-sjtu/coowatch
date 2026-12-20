import base64
import io
import json
import logging
import stat
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from allauth.socialaccount.models import SocialAccount
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import Client, override_settings
from django.utils.timezone import now

from apps.accounts.models import Admission, User
from apps.assets import storage
from apps.assets.models import Asset
from apps.catalog.models import Listing, Publisher, Submission
from apps.finance.models import Dispute
from apps.projects.models import Member, Project
from apps.releases.models import DeviceTest, Release
from apps.studio.design import canonical, sha, uid
from apps.studio.models import (
    Inspection,
    License,
    Reference,
    Revision,
    Signer,
    Snapshot,
    Task,
)

from . import keys
from .models import Build
from .services import (
    _scrub,
    _scrub_diagnostics,
    compile_wearos_push_build,
    enqueue_catalog_recompilation,
    revalidate_build,
)
from .tests import CompilerTestBase, FakeToolchain, make_artwork_png
from .wearos import ANDROID_NS, BuildError, WearOsWffEmitter


def _custom_provider_resolve(name):
    mapping = {
        "WEAROS_PUSH_WF_KEYSTORE_B64": base64.b64encode(b"PROVIDER_PUSH_KS").decode(),
        "WEAROS_PUSH_WF_KEYSTORE_PASS": "prov-ks-pass-1234",
        "WEAROS_PUSH_WF_KEY_ALIAS": "prov-push-alias",
        "WEAROS_PUSH_WF_KEY_PASS": "prov-key-pass-5678",
    }
    return mapping.get(name, "")


def _custom_provider_decrypt(name, ciphertext_b64):
    raw = base64.b64decode(ciphertext_b64).decode()
    if raw.startswith("enc:"):
        return raw[4:]
    return raw


class Phase8CompilerTests(CompilerTestBase):
    def _make_image_cff(self, asset_id, *, transformed=False):
        return {
            "schemaVersion": 2,
            "profileVersion": 1,
            "target": "wearos-round-450",
            "theme": "tide",
            "aod": {"enabled": True},
            "layers": [
                {
                    "id": "bg",
                    "type": "image",
                    "asset": asset_id,
                    "anchor": [0.45, 0.5] if transformed else [0.5, 0.5],
                    "fit": "cover",
                    "crop": [0, 0, 1, 1],
                    "size": 1,
                },
                {
                    "id": "clock",
                    "type": "time",
                    "anchor": [0.5, 0.34],
                    "format": "HH:mm",
                    "color": "#FFFFFF",
                    "aodVisible": True,
                },
            ],
        }

    def _create_live_wearos_submission(
        self,
        *,
        project=None,
        region="GLOBAL",
        version="1.0.0",
        price_minor=199,
        commercial=True,
        license_region="*",
        expires=None,
        author_user=None,
    ):
        project = project or self.project
        author_user = author_user or self.owner
        art_id = self.upload_artwork(
            user=author_user,
            commercial=commercial,
            expires=expires,
        )
        if license_region != "*":
            License.objects.filter(asset__public_id=art_id).update(region=license_region)
        cff = self._make_image_cff(art_id)
        rev = self.create_wearos_revision(cff)
        variant = rev.variant

        rel_bytes = b"PK\x03\x04aab-release-" + version.encode()
        rel_key = f"private/releases/{uuid.uuid4().hex}"
        storage.put(rel_key, rel_bytes)
        rel_asset = Asset.objects.create(
            project=project,
            author=author_user,
            kind="wearos",
            state="ready",
            size=len(rel_bytes),
            object_key=rel_key,
            digest=sha(rel_bytes),
        )
        rel = Release.objects.create(
            project=project,
            revision=rev,
            platform="wearos",
            artifact=rel_asset,
            author=author_user,
            name=project.name,
            version=version,
            publisher="Coowatch",
            region=region,
        )

        photo_bytes = make_artwork_png(color=(10, 20, 30, 255))
        photo_key = f"private/photos/{uuid.uuid4().hex}"
        storage.put(photo_key, photo_bytes)
        photo_asset = Asset.objects.create(
            project=project,
            author=author_user,
            kind="photo",
            state="ready",
            size=len(photo_bytes),
            object_key=photo_key,
            digest=sha(photo_bytes),
        )
        test = DeviceTest.objects.create(
            release=rel,
            author=author_user,
            photo=photo_asset,
            device="Pixel Watch 4",
            watch_os="Wear OS 6",
            phone_os="Android 16",
            result="pass",
            notes="Passed",
            tested_at=now(),
        )
        check_task = Task.objects.create(
            project=project,
            author=author_user,
            kind="check",
            state="done",
            payload={"release": uid(rel)},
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
            "artifact": rel_asset.digest,
            "revision": uid(rev),
            "design": rev.digest,
            "base": "",
            "dependencies": "",
            "price_minor": price_minor,
            "currency": "USD",
            "fee_bps": 2000 if price_minor else 0,
            "authors": [
                {
                    "id": uid(author_user),
                    "name": author_user.first_name,
                    "bps": 10000 if price_minor else 0,
                }
            ],
        }
        doc_bytes = canonical(doc_data)
        snap = Snapshot.objects.create(
            inspection=inspection,
            author=author_user,
            document=doc_bytes,
            digest=sha(doc_bytes),
            state="ready",
        )
        Signer.objects.create(
            snapshot=snap, user=author_user, signed_at=now(), digest=snap.digest
        )
        variant.current = snap
        variant.save(update_fields=["current"])

        pub, _ = Publisher.objects.get_or_create(
            project=project,
            platform="wearos",
            name="Coowatch",
            user=author_user,
            defaults={"enabled": True, "proof": "verified"},
        )
        listing, _ = Listing.objects.get_or_create(variant=variant, region=region)
        sub = Submission.objects.create(
            listing=listing,
            snapshot=snap,
            publisher=pub,
            generation=listing.generation,
            external_id=f"com.coowatch.{project.slug}.{region.lower()}",
            evidence="Play Console live",
            state="live",
            reviewer=self.outsider,
            decision="Approved",
            start=now(),
        )
        listing.live = sub
        listing.generation += 1
        listing.save(update_fields=["live", "generation"])
        return sub, rev, art_id

    def test_strict_key_separation_collision_guard_and_0400_push_permissions(self):
        rev = self.create_wearos_revision()
        push_b64 = base64.b64encode(b"PUSH_ONLY_KEYSTORE_BYTES").decode()
        store_b64 = base64.b64encode(b"STORE_ONLY_KEYSTORE_BYTES").decode()
        garmin_b64 = base64.b64encode(b"GARMIN_ONLY_DER_BYTES").decode()

        # 1. platform_push reads ONLY WEAROS_PUSH_WF_KEYSTORE_*, ignoring STORE
        b_push_miss = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
                "version_name": "8.0.1",
            },
            expected=202,
        )
        with override_settings(
            WEAROS_PUSH_WF_KEYSTORE_B64="",
            WEAROS_STORE_KEYSTORE_B64=store_b64,
            WEAROS_STORE_KEYSTORE_PASS="store-pass",
            WEAROS_STORE_KEY_ALIAS="store-alias",
        ):
            call_command("worker", "--once", "--queue=compile")
        b_obj = Build.objects.get(public_id=b_push_miss["id"])
        self.assertEqual(b_obj.task.state, "failed")
        self.assertEqual(b_obj.diagnostics.get("error"), "missing_platform_push_keystore")

        # 2. platform_store reads ONLY WEAROS_STORE_KEYSTORE_*, ignoring PUSH
        b_store_miss = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_aab",
                "signing_mode": "platform_store",
                "version_name": "8.0.2",
            },
            expected=202,
        )
        with override_settings(
            WEAROS_STORE_KEYSTORE_B64="",
            WEAROS_PUSH_WF_KEYSTORE_B64=push_b64,
            WEAROS_PUSH_WF_KEYSTORE_PASS="push-pass",
            WEAROS_PUSH_WF_KEY_ALIAS="push-alias",
        ):
            call_command("worker", "--once", "--queue=compile")
        b_obj2 = Build.objects.get(public_id=b_store_miss["id"])
        self.assertEqual(b_obj2.task.state, "failed")
        self.assertEqual(
            b_obj2.diagnostics.get("error"), "missing_platform_store_keystore"
        )

        # 3. Collision between WEAROS_PUSH_WF_KEYSTORE_B64 and WEAROS_STORE_KEYSTORE_B64 fails
        b_collide = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
                "version_name": "8.0.3",
            },
            expected=202,
        )
        with override_settings(
            WEAROS_PUSH_WF_KEYSTORE_B64=push_b64,
            WEAROS_PUSH_WF_KEYSTORE_PASS="push-pass",
            WEAROS_PUSH_WF_KEY_ALIAS="push-alias",
            WEAROS_STORE_KEYSTORE_B64=push_b64,
            WEAROS_STORE_KEYSTORE_PASS="store-pass",
            WEAROS_STORE_KEY_ALIAS="store-alias",
        ):
            call_command("worker", "--once", "--queue=compile")
        b_obj3 = Build.objects.get(public_id=b_collide["id"])
        self.assertEqual(b_obj3.task.state, "failed")
        self.assertEqual(
            b_obj3.diagnostics.get("error"), "keystore_separation_violation"
        )
        self.assertEqual(
            sorted(b_obj3.diagnostics.get("conflicting_keys", [])),
            ["WEAROS_PUSH_WF_KEYSTORE_B64", "WEAROS_STORE_KEYSTORE_B64"],
        )

        # 4. Collision with GARMIN_DEVELOPER_KEY_DER_B64 also fails
        b_collide_garmin = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
                "version_name": "8.0.4",
            },
            expected=202,
        )
        with override_settings(
            WEAROS_PUSH_WF_KEYSTORE_B64=push_b64,
            WEAROS_PUSH_WF_KEYSTORE_PASS="push-pass",
            WEAROS_PUSH_WF_KEY_ALIAS="push-alias",
            WEAROS_STORE_KEYSTORE_B64=store_b64,
            GARMIN_DEVELOPER_KEY_DER_B64=push_b64,
        ):
            call_command("worker", "--once", "--queue=compile")
        b_obj4 = Build.objects.get(public_id=b_collide_garmin["id"])
        self.assertEqual(b_obj4.task.state, "failed")
        self.assertEqual(
            b_obj4.diagnostics.get("error"), "keystore_separation_violation"
        )

        # 5. Distinct keys succeed and platform_push writes keystore with 0o400 & cleans up
        b_ok = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
                "version_name": "8.0.5",
            },
            expected=202,
        )
        fake = FakeToolchain(
            validator_stdout='{"validationToken":"tok_push_0400"}'
        )
        with (
            override_settings(
                WEAROS_PUSH_WF_KEYSTORE_B64=push_b64,
                WEAROS_PUSH_WF_KEYSTORE_PASS="push-secret-pass",
                WEAROS_PUSH_WF_KEY_ALIAS="push-alias",
                WEAROS_PUSH_WF_KEY_PASS="push-key-secret",
                WEAROS_STORE_KEYSTORE_B64=store_b64,
                GARMIN_DEVELOPER_KEY_DER_B64=garmin_b64,
            ),
            patch("apps.compiler.services.subprocess.run", side_effect=fake),
        ):
            call_command("worker", "--once", "--queue=compile")
        b_done = Build.objects.get(public_id=b_ok["id"])
        self.assertEqual(b_done.task.state, "done")
        self.assertEqual(b_done.validation_token, "tok_push_0400")
        self.assertEqual(fake.seen_keystore_modes, [0o400])
        for sb in fake.seen_sandboxes:
            self.assertFalse(sb.exists())

    def test_kms_and_custom_provider_secret_resolution_and_scrubbing(self):
        rev = self.create_wearos_revision()
        raw_ks = b"KMS_DECRYPTED_PUSH_KEYSTORE"
        plaintext_b64 = base64.b64encode(raw_ks).decode()
        cipher_ks = base64.b64encode(b"enc:" + plaintext_b64.encode()).decode()
        cipher_pass = base64.b64encode(b"enc:kms-super-secret-pass").decode()
        cipher_alias = base64.b64encode(b"enc:kms-alias").decode()

        class FakeKmsClient:
            def __init__(self):
                self.calls = 0

            def decrypt(self, CiphertextBlob):
                self.calls += 1
                txt = CiphertextBlob.decode()
                assert txt.startswith("enc:")
                return {"Plaintext": txt[4:].encode()}

        fake_kms = FakeKmsClient()
        fake_tool = FakeToolchain(
            fail_tool="validator",
            validator_stderr=f"ERROR {plaintext_b64} kms-super-secret-pass {cipher_pass}",
        )
        build_resp = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
                "version_name": "8.1.0",
            },
            expected=202,
        )
        with (
            override_settings(
                SIGNING_SECRET_BACKEND="kms",
                SIGNING_SECRET_PROVIDER="",
                WEAROS_PUSH_WF_KEYSTORE_B64="",
                WEAROS_PUSH_WF_KEYSTORE_B64_KMS_CIPHERTEXT_B64=cipher_ks,
                WEAROS_PUSH_WF_KEYSTORE_PASS_KMS_CIPHERTEXT_B64=cipher_pass,
                WEAROS_PUSH_WF_KEY_ALIAS_KMS_CIPHERTEXT_B64=cipher_alias,
            ),
            patch("boto3.client", return_value=fake_kms),
            patch("apps.compiler.services.subprocess.run", side_effect=fake_tool),
        ):
            call_command("worker", "--once", "--queue=compile")

        self.assertGreater(fake_kms.calls, 0)
        b_fail = Build.objects.get(public_id=build_resp["id"])
        self.assertEqual(b_fail.task.state, "failed")
        diag_str = json.dumps(b_fail.diagnostics)
        self.assertNotIn(plaintext_b64, diag_str)
        self.assertNotIn("kms-super-secret-pass", diag_str)
        self.assertNotIn(cipher_pass, diag_str)
        self.assertIn("***", diag_str)

        # Custom dotted provider (function with name/ciphertext) + SecretRedactionFilter check
        build_resp2 = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
                "version_name": "8.1.1",
            },
            expected=202,
        )
        fake_tool2 = FakeToolchain(
            validator_stdout='{"validationToken":"tok_kms_provider"}'
        )
        with (
            override_settings(
                SIGNING_SECRET_BACKEND="kms",
                SIGNING_SECRET_PROVIDER=f"{__name__}._custom_provider_resolve",
                WEAROS_PUSH_WF_KEYSTORE_B64="",
                WEAROS_PUSH_WF_KEYSTORE_PASS="",
                WEAROS_PUSH_WF_KEY_ALIAS="",
                WEAROS_PUSH_WF_KEY_PASS="",
            ),
            patch("apps.compiler.services.subprocess.run", side_effect=fake_tool2),
        ):
            call_command("worker", "--once", "--queue=compile")
            scrubbed = _scrub(
                "leak prov-ks-pass-1234 and prov-key-pass-5678",
                (),
            )
            self.assertEqual(scrubbed, "leak *** and ***")
        b_ok2 = Build.objects.get(public_id=build_resp2["id"])
        self.assertEqual(b_ok2.task.state, "done")
        self.assertEqual(b_ok2.validation_token, "tok_kms_provider")
        self.assertEqual(fake_tool2.seen_keystore_modes, [0o400])

        # Ciphertext + 2-arg custom dotted decrypt provider
        with override_settings(
            SIGNING_SECRET_BACKEND="kms",
            SIGNING_SECRET_PROVIDER=f"{__name__}._custom_provider_decrypt",
            WEAROS_PUSH_WF_KEYSTORE_B64_KMS_CIPHERTEXT_B64=cipher_ks,
        ):
            self.assertEqual(
                keys.resolve_signing_secret("WEAROS_PUSH_WF_KEYSTORE_B64"),
                plaintext_b64,
            )

        # SecretRedactionFilter preserves empty strings and scrubs >=4-char settings
        from config.settings import SecretRedactionFilter

        filt = SecretRedactionFilter()
        with override_settings(
            WEAROS_PUSH_WF_KEYSTORE_B64="",
            WEAROS_PUSH_WF_KEYSTORE_PASS="very-secret-pw",
        ):
            rec = logging.LogRecord(
                "test",
                logging.INFO,
                __file__,
                1,
                "failed with very-secret-pw",
                (),
                None,
            )
            filt.filter(rec)
            self.assertEqual(rec.msg, "failed with ***")

        # _scrub_diagnostics resolves KMS secrets once per call (not once per leaf)
        fake_kms_once = FakeKmsClient()
        nested = {
            "error": f"bad kms-super-secret-pass",
            "lines": [
                "line 1 kms-super-secret-pass",
                "line 2 kms-super-secret-pass",
                {"inner": "line 3 kms-super-secret-pass"},
                ("tuple_item", "kms-super-secret-pass"),
            ],
        }
        with (
            override_settings(
                SIGNING_SECRET_BACKEND="kms",
                SIGNING_SECRET_PROVIDER="",
                WEAROS_PUSH_WF_KEYSTORE_PASS="",
                WEAROS_PUSH_WF_KEYSTORE_PASS_KMS_CIPHERTEXT_B64=cipher_pass,
                WEAROS_STORE_KEYSTORE_PASS_KMS_CIPHERTEXT_B64="!!!invalid-cipher!!!",
            ),
            patch("boto3.client", return_value=fake_kms_once),
        ):
            scrubbed_diag = _scrub_diagnostics(nested)
        self.assertEqual(fake_kms_once.calls, 1)
        self.assertNotIn("kms-super-secret-pass", json.dumps(scrubbed_diag))
        self.assertIn("***", json.dumps(scrubbed_diag))

    def test_wff_min_sdk_versions_and_nullable_task_compile_wearos_push_build(self):
        art_id = self.upload_artwork(commercial=True)
        rev = self.create_wearos_revision(self._make_image_cff(art_id))
        assets = {art_id: Asset.objects.get(public_id=art_id)}
        assets = {"bg": Asset.objects.get(public_id=art_id)}

        with override_settings(ANDROID_MIN_SDK=33, ANDROID_PUSH_MIN_SDK=36):
            for mode, expected_sdk in (
                ("debug", "33"),
                ("platform_store", "33"),
                ("platform_push", "36"),
            ):
                b_tmp = Build(
                    project=self.project,
                    author=self.owner,
                    variant=rev.variant,
                    revision=rev,
                    target_format="wearos_wff_apk",
                    signing_mode=mode,
                    version_name="1.0.0",
                    version_code=1,
                )
                with tempfile.TemporaryDirectory() as tmp:
                    out = Path(tmp)
                    WearOsWffEmitter().emit(b_tmp, rev, assets, out)
                    manifest = ET.parse(out / "AndroidManifest.xml").getroot()
                    uses_sdk = manifest.find("uses-sdk")
                    self.assertEqual(
                        uses_sdk.attrib[f"{{{ANDROID_NS}}}minSdkVersion"],
                        expected_sdk,
                    )

        # Build with task=None handled in build_info and compile_wearos_push_build
        push_b64 = base64.b64encode(b"AI_PUSH_KEYSTORE").decode()
        taskless_build = Build.objects.create(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            task=None,
            target_format="wearos_wff_apk",
            signing_mode="platform_push",
            target_devices=["wearos-round-450"],
            target_region="GLOBAL",
            version_name="1.0.9",
            version_code=9,
            register_release=False,
            compiler_version="wff-custom-v9",
        )
        queued_detail = self.clients[self.owner].get(
            f"/api/v1/builds/{taskless_build.public_id}"
        ).json()
        self.assertEqual(queued_detail["state"], "queued")
        self.assertEqual(queued_detail["target_region"], "GLOBAL")

        fake = FakeToolchain(
            validator_stdout='{"validationToken":"tok_direct_push_999"}'
        )
        with (
            override_settings(
                WEAROS_PUSH_WF_KEYSTORE_B64=push_b64,
                WEAROS_PUSH_WF_KEYSTORE_PASS="direct-ks-pass",
                WEAROS_PUSH_WF_KEY_ALIAS="direct-alias",
                WEAROS_PUSH_WF_KEY_PASS="direct-key-pass",
                COMPILER_VERSION="wff-different-global",
            ),
            patch("apps.compiler.services.subprocess.run", side_effect=fake),
        ):
            compiled = compile_wearos_push_build(taskless_build)

        compiled.refresh_from_db()
        self.assertIsNone(compiled.task)
        self.assertIsNotNone(compiled.artifact)
        self.assertEqual(compiled.validation_token, "tok_direct_push_999")
        self.assertEqual(compiled.compiler_version, "wff-custom-v9")
        self.assertIsNotNone(compiled.finished_at)
        self.assertEqual(fake.seen_keystore_modes, [0o400])

        done_detail = self.clients[self.owner].get(
            f"/api/v1/builds/{compiled.public_id}"
        ).json()
        self.assertEqual(done_detail["state"], "done")

        list_resp = self.clients[self.owner].get(
            f"/api/v1/{self.base}/builds?platform=wearos"
        ).json()
        self.assertEqual(list_resp["builds"][0]["state"], "done")

        # License failure inside compile_wearos_push_build sets failed state without Task
        License.objects.filter(asset__public_id=art_id).update(commercial=False)
        failed_build = Build.objects.create(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            task=None,
            target_format="wearos_wff_apk",
            signing_mode="platform_push",
            target_region="GLOBAL",
            version_name="1.0.10",
            version_code=10,
        )
        with self.assertRaises(BuildError) as ctx:
            compile_wearos_push_build(failed_build)
        self.assertEqual(ctx.exception.code, "license_validation_failed")
        failed_build.refresh_from_db()
        self.assertIsNotNone(failed_build.finished_at)
        failed_detail = self.clients[self.owner].get(
            f"/api/v1/builds/{failed_build.public_id}"
        ).json()
        self.assertEqual(failed_detail["state"], "failed")

    def test_license_hard_gates_region_commercial_remix_term_and_missing_reference(self):
        # 1. Region mismatch rejected pre-enqueue and inside worker/revalidate_build
        art_cn = self.upload_artwork(commercial=True, remix=True)
        License.objects.filter(asset__public_id=art_cn).update(region="CN")
        rev_cn = self.create_wearos_revision(self._make_image_cff(art_cn))

        # target_region defaults to GLOBAL -> CN license rejected pre-enqueue
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev_cn.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
            },
            expected=400,
        )

        # target_region="CN" succeeds pre-enqueue
        cn_created = self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev_cn.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
                "target_region": "CN",
                "version_name": "2.0.0",
            },
            expected=202,
        )
        self.assertEqual(cn_created["target_region"], "CN")

        # Mutate license region to EU before worker runs -> fails at worker gate
        License.objects.filter(asset__public_id=art_cn).update(region="EU")
        call_command("worker", "--once", "--queue=compile")
        b_cn = Build.objects.get(public_id=cn_created["id"])
        self.assertEqual(b_cn.task.state, "failed")
        self.assertEqual(b_cn.diagnostics.get("error"), "license_validation_failed")
        self.assertTrue(
            any("Region 'CN'" in e for e in b_cn.diagnostics["license_errors"])
        )

        # revalidate_build(..., region="EU") passes when license is EU
        _, errs_eu = revalidate_build(b_cn, region="EU")
        self.assertEqual(errs_eu, [])
        _, errs_us = revalidate_build(b_cn, region="US")
        self.assertTrue(any("Region 'US'" in e for e in errs_us))

        # 2. Remix=False with transformed layer rejected (license flipped after revision saved)
        art_noremix = self.upload_artwork(commercial=True, remix=True)
        rev_remix = self.create_wearos_revision(
            self._make_image_cff(art_noremix, transformed=True)
        )
        License.objects.filter(asset__public_id=art_noremix).update(remix=False)
        self.post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev_remix.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
            },
            expected=400,
        )

        # 3. Missing Reference row still caught via validate_design assets check
        art_ok = self.upload_artwork(commercial=True, remix=True)
        rev_ok = self.create_wearos_revision(self._make_image_cff(art_ok))
        Reference.objects.filter(revision=rev_ok).delete()
        License.objects.filter(asset__public_id=art_ok).delete()
        b_nolicense = Build(
            project=self.project,
            author=self.owner,
            variant=rev_ok.variant,
            revision=rev_ok,
            target_format="wearos_wff_apk",
            signing_mode="platform_push",
            target_region="GLOBAL",
        )
        _, errs_missing_lic = revalidate_build(b_nolicense)
        self.assertTrue(
            any("License not registered" in e for e in errs_missing_lic)
        )

    def test_catalog_batch_recompilation_command_and_staff_api(self):
        sub_global, rev_global, art_global = self._create_live_wearos_submission(
            region="GLOBAL", version="1.0.0", price_minor=199, commercial=True
        )
        # Create second project for CN region + project scoping test
        resp_cn = self.post(self.owner, "projects", {"name": "CN Studio"})
        proj_cn = Project.objects.get(public_id=resp_cn["id"])
        # Upload artwork in CN Studio directly via ORM for clean isolation
        raw_png = make_artwork_png()
        art_cn_key = f"private/art/{uuid.uuid4().hex}"
        storage.put(art_cn_key, raw_png)
        art_cn_obj = Asset.objects.create(
            project=proj_cn,
            author=self.owner,
            kind="artwork",
            state="ready",
            size=len(raw_png),
            object_key=art_cn_key,
            digest=sha(raw_png),
        )
        License.objects.create(
            asset=art_cn_obj,
            author=self.owner,
            region="CN",
            proof="CN license",
            commercial=True,
            remix=True,
            expires=None,
        )
        cn_studio = self.post(
            self.owner, f"projects/{proj_cn.public_id}/studio/wearos"
        )
        cn_cff = self._make_image_cff(str(art_cn_obj.public_id))
        cn_saved = self.post(
            self.owner,
            f"drafts/{cn_studio['draft']['id']}",
            {
                "cff": cn_cff,
                "base": cn_studio["draft"]["base"],
                "source": cn_studio["draft"]["source"],
            },
            put=True,
            etag=cn_studio["draft"]["etag"],
        )
        cn_rev_resp = self.post(
            self.owner,
            f"drafts/{cn_studio['draft']['id']}/revisions",
            {"note": "CN rev"},
            expected=201,
            etag=cn_saved["etag"],
        )
        rev_cn = Revision.objects.get(public_id=cn_rev_resp["id"])
        rel_bytes = b"PK\x03\x04cn-aab"
        rel_key = f"private/rel/{uuid.uuid4().hex}"
        storage.put(rel_key, rel_bytes)
        rel_cn_asset = Asset.objects.create(
            project=proj_cn,
            author=self.owner,
            kind="wearos",
            state="ready",
            size=len(rel_bytes),
            object_key=rel_key,
            digest=sha(rel_bytes),
        )
        rel_cn = Release.objects.create(
            project=proj_cn,
            revision=rev_cn,
            platform="wearos",
            artifact=rel_cn_asset,
            author=self.owner,
            name="CN Studio",
            version="2.0.0",
            publisher="Coowatch",
            region="CN",
        )
        photo_bytes = make_artwork_png(color=(200, 100, 50, 255))
        photo_key = f"private/photo/{uuid.uuid4().hex}"
        storage.put(photo_key, photo_bytes)
        photo_cn = Asset.objects.create(
            project=proj_cn,
            author=self.owner,
            kind="photo",
            state="ready",
            size=len(photo_bytes),
            object_key=photo_key,
            digest=sha(photo_bytes),
        )
        test_cn = DeviceTest.objects.create(
            release=rel_cn,
            author=self.owner,
            photo=photo_cn,
            device="Pixel Watch 4",
            watch_os="Wear OS 6",
            phone_os="Android 16",
            result="pass",
            notes="Pass",
            tested_at=now(),
        )
        chk_cn = Task.objects.create(
            project=proj_cn,
            author=self.owner,
            kind="check",
            state="done",
            payload={"release": uid(rel_cn)},
        )
        insp_cn = Inspection.objects.create(
            task=chk_cn, release=rel_cn, revision=rev_cn
        )
        doc_cn = canonical(
            {
                "release": uid(rel_cn),
                "platform": "wearos",
                "name": "CN Face",
                "version": "2.0.0",
                "publisher": "Coowatch",
                "region": "CN",
                "device": test_cn.device,
                "watch_os": test_cn.watch_os,
                "phone_os": test_cn.phone_os,
                "test": uid(test_cn),
                "photo": photo_cn.digest,
                "artifact": rel_cn_asset.digest,
                "revision": uid(rev_cn),
                "design": rev_cn.digest,
                "base": "",
                "dependencies": "",
                "price_minor": 0,
                "currency": "USD",
                "fee_bps": 0,
                "authors": [{"id": uid(self.owner), "name": "Owner", "bps": 0}],
            }
        )
        snap_cn = Snapshot.objects.create(
            inspection=insp_cn,
            author=self.owner,
            document=doc_cn,
            digest=sha(doc_cn),
            state="ready",
        )
        Signer.objects.create(
            snapshot=snap_cn, user=self.owner, signed_at=now(), digest=snap_cn.digest
        )
        pub_cn = Publisher.objects.create(
            project=proj_cn,
            user=self.owner,
            platform="wearos",
            name="Coowatch",
            enabled=True,
            proof="verified",
        )
        listing_cn = Listing.objects.create(
            variant=rev_cn.variant, region="CN", generation=1
        )
        sub_cn = Submission.objects.create(
            listing=listing_cn,
            snapshot=snap_cn,
            publisher=pub_cn,
            generation=0,
            external_id="com.coowatch.cn_studio.cn",
            evidence="approved",
            state="live",
            reviewer=self.outsider,
            decision="Approved",
            start=now(),
        )
        listing_cn.live = sub_cn
        listing_cn.save(update_fields=["live"])

        # Seed an old-version build on GLOBAL project to test package_name & version_code+1
        old_task = Task.objects.create(
            project=self.project,
            author=self.owner,
            kind="compile",
            state="done",
            payload={},
        )
        old_asset = Asset.objects.create(
            project=self.project,
            author=self.owner,
            kind="wearos",
            state="ready",
            size=10,
            object_key="private/old",
            digest="b" * 64,
        )
        Build.objects.create(
            project=self.project,
            author=self.owner,
            variant=rev_global.variant,
            revision=rev_global,
            task=old_task,
            target_format="wearos_wff_apk",
            signing_mode="platform_push",
            target_region="GLOBAL",
            package_name="com.coowatch.watchface.pinned_pkg",
            version_name="1.0.0",
            version_code=5,
            artifact=old_asset,
            validation_token="tok_old_v0",
            compiler_version="wff-old-v0",
            finished_at=now(),
        )

        # Permission checks on /api/v1/compiler/recompile-catalog
        self.assertEqual(
            self.clients[self.owner].get("/api/v1/compiler/recompile-catalog").status_code,
            403,
        )
        self.outsider.is_staff = True
        self.outsider.save(update_fields=["is_staff"])
        self.assertEqual(
            self.clients[self.outsider].get("/api/v1/compiler/recompile-catalog").status_code,
            403,
        )
        perm = Permission.objects.get(
            codename="verify_submission", content_type__app_label="catalog"
        )
        self.outsider.user_permissions.add(perm)

        # Staff GET (dry-run) lists both stale submissions without creating rows
        preview = self.clients[self.outsider].get(
            "/api/v1/compiler/recompile-catalog?compiler_version=wff-ciq-phase8-v2"
        )
        self.assertEqual(preview.status_code, 200, preview.content)
        pdata = preview.json()
        self.assertTrue(pdata["dry_run"])
        self.assertEqual(pdata["scanned"], 2)
        self.assertEqual(pdata["enqueued"], 2)
        self.assertEqual(Build.objects.count(), 1)

        # CLI --dry-run scoped to --project
        out_buf = io.StringIO()
        call_command(
            "recompile_catalog",
            "--compiler-version",
            "wff-ciq-phase8-v2",
            "--project",
            str(self.project.public_id),
            "--dry-run",
            stdout=out_buf,
        )
        cli_dry = json.loads(out_buf.getvalue())
        self.assertEqual(cli_dry["scanned"], 1)
        self.assertEqual(cli_dry["enqueued"], 1)
        self.assertEqual(Build.objects.count(), 1)

        # Staff POST enqueues both builds
        enq_resp = self.clients[self.outsider].post(
            "/api/v1/compiler/recompile-catalog",
            json.dumps({"compiler_version": "wff-ciq-phase8-v2"}),
            content_type="application/json",
        )
        self.assertEqual(enq_resp.status_code, 202, enq_resp.content)
        edata = enq_resp.json()
        self.assertEqual(edata["enqueued"], 2)
        self.assertEqual(Build.objects.count(), 3)

        b_global_new = Build.objects.get(
            project=self.project, compiler_version="wff-ciq-phase8-v2"
        )
        self.assertEqual(b_global_new.package_name, "com.coowatch.watchface.pinned_pkg")
        self.assertEqual(b_global_new.version_code, 6)
        self.assertEqual(b_global_new.target_region, "GLOBAL")
        self.assertFalse(b_global_new.register_release)
        self.assertEqual(b_global_new.author, self.outsider)

        b_cn_new = Build.objects.get(
            project=proj_cn, compiler_version="wff-ciq-phase8-v2"
        )
        self.assertEqual(b_cn_new.target_region, "CN")
        self.assertEqual(b_cn_new.version_code, 1)

        # Calling again deduplicates queued builds
        dup = enqueue_catalog_recompilation(target_version="wff-ciq-phase8-v2")
        self.assertEqual(dup["already_queued"], 2)
        self.assertEqual(dup["enqueued"], 0)

        # Run worker for both queued builds, preserving explicit compiler_version!
        push_b64 = base64.b64encode(b"CATALOG_PUSH_KS").decode()
        fake = FakeToolchain(
            validator_stdout='{"validationToken":"tok_recompiled_v2"}'
        )
        with (
            override_settings(
                COMPILER_VERSION="wff-phase5-v1",
                WEAROS_PUSH_WF_KEYSTORE_B64=push_b64,
                WEAROS_PUSH_WF_KEYSTORE_PASS="cat-pass",
                WEAROS_PUSH_WF_KEY_ALIAS="cat-alias",
            ),
            patch("apps.compiler.services.subprocess.run", side_effect=fake),
        ):
            call_command("worker", "--once", "--queue=compile")
            call_command("worker", "--once", "--queue=compile")

        b_global_new.refresh_from_db()
        b_cn_new.refresh_from_db()
        self.assertEqual(b_global_new.task.state, "done")
        self.assertEqual(b_global_new.compiler_version, "wff-ciq-phase8-v2")
        self.assertEqual(b_global_new.validation_token, "tok_recompiled_v2")
        self.assertIsNone(b_global_new.release)
        self.assertEqual(b_cn_new.task.state, "done")
        self.assertEqual(b_cn_new.compiler_version, "wff-ciq-phase8-v2")
        self.assertEqual(b_cn_new.validation_token, "tok_recompiled_v2")

        # Re-running now marks both up_to_date
        after = enqueue_catalog_recompilation(target_version="wff-ciq-phase8-v2")
        self.assertEqual(after["up_to_date"], 2)
        self.assertEqual(after["enqueued"], 0)

        # Frozen project & invalid commercial license skipped when targeting v3
        Dispute.objects.create(
            project=self.project, author=self.collab, evidence="Frozen"
        )
        License.objects.filter(asset=art_cn_obj).update(commercial=False)
        v3 = enqueue_catalog_recompilation(target_version="wff-ciq-phase8-v3")
        self.assertEqual(v3["enqueued"], 0)
        self.assertEqual(v3["skipped"], 2)
        reasons = {item["reason"] for item in v3["skipped_items"]}
        self.assertEqual(reasons, {"ineligible", "license_validation_failed"})
