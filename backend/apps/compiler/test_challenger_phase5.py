import base64
import copy
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from allauth.socialaccount.models import SocialAccount
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils.timezone import now
from PIL import Image
from rest_framework.exceptions import ValidationError

from apps.accounts.models import Admission, User
from apps.assets.models import Asset
from apps.assets.services import process_one
from apps.compiler.models import Build
from apps.compiler.wearos import (
    MAX_DRAWABLE_BYTES,
    BuildError,
    WearOsWffEmitter,
)
from apps.finance.models import Dispute
from apps.projects.models import Member, Project
from apps.studio import design, jobs, render
from apps.studio.models import License, Revision, Task, Variant

REPO_ROOT = Path(__file__).resolve().parents[3]
SYNC_SCRIPT = REPO_ROOT / "scripts" / "toolchain-sync.sh"


def _make_png(size=(64, 64), color=(10, 20, 30, 255)):
    buf = io.BytesIO()
    Image.new("RGBA", size, color).save(buf, "PNG")
    return buf.getvalue()


def _make_noisy_png(size=(900, 900)):
    raw = os.urandom(size[0] * size[1] * 4)
    img = Image.frombytes("RGBA", size, raw)
    buf = io.BytesIO()
    img.save(buf, "PNG", compress_level=1)
    return buf.getvalue()


def _base_v2():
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
                "id": "clock",
                "type": "time",
                "anchor": [0.5, 0.35],
                "format": "HH:mm",
                "color": "#FFFFFF",
                "size": 0.15,
                "aodVisible": True,
            }
        ],
    }


@override_settings(
    S3_BUCKET="",
    SECURE_SSL_REDIRECT=False,
    PILOT_ENABLED={"huawei", "apple", "wearos"},
    COMPILER_ENABLED=True,
    COMPILER_VERSION="wff-phase5-v1",
)
class Phase5ChallengerRegressionTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(override_settings(PRIVATE_ROOT=Path(folder.name)))
        self.owner, self.collab, self.outsider = [
            User.objects.create_user(username=name, first_name=name)
            for name in ("OwnerChallenger", "CollabChallenger", "OutsiderChallenger")
        ]
        self.clients = {}
        for u in (self.owner, self.collab, self.outsider):
            identity = SocialAccount.objects.create(
                user=u, provider="github", uid=f"gh-ch-{u.pk}"
            )
            Admission.objects.create(
                provider="github",
                uid=f"gh-ch-{u.pk}",
                bound_user=u,
                display_name=u.first_name,
            )
            client = Client()
            client.force_login(u)
            s = client.session
            s["identity"] = identity.pk
            s.save()
            self.clients[u] = client

        r = self._post(self.owner, "projects", {"name": 'Watch <script>&"Test\''})
        self.project = Project.objects.get(public_id=r["id"])
        Member.objects.create(project=self.project, user=self.collab, role="creator")
        self.base = f"projects/{self.project.public_id}"

    def _post(self, user, path, data=None, *, expected=None, key=None, put=False, etag=None):
        headers = {"HTTP_IDEMPOTENCY_KEY": key or str(uuid.uuid4())}
        if etag is not None:
            headers["HTTP_IF_MATCH"] = f'"{etag}"'
        fn = self.clients[user].put if put else self.clients[user].post
        r = fn("/api/v1/" + path, data or {}, content_type="application/json", **headers)
        if expected is not None:
            self.assertEqual(r.status_code, expected, r.content)
        else:
            self.assertTrue(200 <= r.status_code < 300, r.content)
        return r.json()

    def _upload_artwork(self, raw=None, *, commercial=True):
        raw = raw or _make_png()
        entry = self._post(
            self.owner,
            "assets/uploads",
            {"project": str(self.project.public_id), "kind": "artwork", "size": len(raw)},
        )
        self.assertEqual(
            self.clients[self.owner]
            .put(entry["url"], raw, content_type="application/octet-stream")
            .status_code,
            204,
        )
        self._post(self.owner, f"assets/{entry['id']}/complete", {}, expected=202)
        self.assertTrue(process_one())
        self._post(
            self.owner,
            f"{self.base}/assets/{entry['id']}/license",
            {"commercial": commercial, "remix": True, "proof": "Orig", "region": "*"},
        )
        return entry["id"]

    def _commit_wearos(self, cff=None, *, main=True):
        studio = self._post(self.owner, f"{self.base}/studio/wearos")
        draft = studio["draft"]
        if cff is not None:
            draft = self._post(
                self.owner,
                f"drafts/{draft['id']}",
                {"cff": cff, "base": draft["base"], "source": draft["source"]},
                put=True,
                etag=draft["etag"],
            )
        if not main:
            cs = self._post(self.collab, f"{self.base}/studio/wearos")
            prop_cff = copy.deepcopy(cff or cs["draft"]["cff"])
            prop_cff["theme"] = "dusk" if prop_cff.get("theme") != "dusk" else "jade"
            cd = self._post(
                self.collab,
                f"drafts/{cs['draft']['id']}",
                {"cff": prop_cff, "base": cs["draft"]["base"], "source": None},
                put=True,
                etag=cs["draft"]["etag"],
            )
            res = self._post(
                self.collab,
                f"drafts/{cd['id']}/proposals",
                {"note": "p"},
                expected=201,
                etag=cd["etag"],
            )
            return Revision.objects.get(proposal__public_id=res["id"])
        res = self._post(
            self.owner,
            f"drafts/{draft['id']}/revisions",
            {"note": "rev"},
            expected=201,
            etag=draft["etag"],
        )
        return Revision.objects.get(public_id=res["id"])

    def test_cff_v2_schema_and_design_boundaries(self):
        c16 = _base_v2()
        c16["layers"] = [
            {
                "id": f"m{i}",
                "type": "metric",
                "anchor": [0.5, 0.5],
                "binding": "steps",
                "color": "#FFFFFF",
            }
            for i in range(16)
        ]
        self.assertTrue(design.SCHEMA.is_valid(c16))
        c17 = copy.deepcopy(c16)
        c17["layers"].append(
            {
                "id": "m16",
                "type": "metric",
                "anchor": [0.5, 0.5],
                "binding": "steps",
                "color": "#FFFFFF",
            }
        )
        self.assertFalse(design.SCHEMA.is_valid(c17))

        for bad_type in ("complication", "animation", "script"):
            c = _base_v2()
            c["layers"].append({"id": "x1", "type": bad_type, "anchor": [0.5, 0.5]})
            self.assertFalse(design.SCHEMA.is_valid(c))

        # Cross-type invalid properties
        for bad_layer in (
            {
                "id": "h1",
                "type": "hand",
                "anchor": [0.5, 0.5],
                "unit": "hour",
                "length": 0.3,
                "width": 0.02,
                "color": "#FFFFFF",
                "size": 0.1,
            },
            {
                "id": "a1",
                "type": "arc",
                "anchor": [0.5, 0.5],
                "binding": "battery_pct",
                "radius": 0.3,
                "stroke": 0.02,
                "startAngle": 0,
                "sweepAngle": 90,
                "color": "#FFFFFF",
                "font": "round",
            },
        ):
            c = _base_v2()
            c["layers"].append(bad_layer)
            self.assertFalse(design.SCHEMA.is_valid(c))

        art_1x1 = self._upload_artwork(_make_png((1, 1)))
        variant, _ = Variant.objects.get_or_create(project=self.project, platform="wearos")
        for bad_crop in ([0, 0, 0.0099, 0.5], [0.99, 0.99, 0.010002, 0.01]):
            c = _base_v2()
            c["layers"].insert(
                0,
                {
                    "id": "bg",
                    "type": "image",
                    "anchor": [0.5, 0.5],
                    "asset": art_1x1,
                    "fit": "cover",
                    "crop": bad_crop,
                    "size": 0.5,
                },
            )
            with self.assertRaises(ValidationError):
                design.validate_design(variant, c)

    def test_xml_special_chars_escaped_and_control_chars_sanitized(self):
        # Regression test for Bug #3: ASCII control characters in metric.template / project.name
        # must not emit invalid XML 1.0 tokens into watchface.xml / AndroidManifest.xml, and '%'
        # in metric.template must be escaped as '%%' before '{value}' -> '%s'.
        self.project.name = 'Watch \x00\x0b\x1f<script>&"Test\''
        self.project.save(update_fields=["name"])
        c = _base_v2()
        c["layers"].append(
            {
                "id": "xml_metric",
                "type": "metric",
                "anchor": [0.5, 0.72],
                "binding": "steps",
                "template": "bad\x00\x01\x08\x0b\x0c\x0e\x1f{value} %s%%",
                "size": 0.05,
                "color": "#FFFFFF",
                "aodVisible": False,
            }
        )
        rev = self._commit_wearos(c)
        build = Build(
            project=self.project,
            author=self.owner,
            variant=rev.variant,
            revision=rev,
            target_format="wearos_wff_apk",
            signing_mode="debug",
            version_name="1.0.0\x00\x1f",
            version_code=1,
            package_name="com.coowatch.watchface.test",
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            WearOsWffEmitter().emit(build, rev, {}, out)
            wf_root = ET.parse(out / "res" / "raw" / "watchface.xml").getroot()
            mf_root = ET.parse(out / "AndroidManifest.xml").getroot()
            tpl_nodes = wf_root.findall(".//Template")
            self.assertEqual(len(tpl_nodes), 1)
            self.assertEqual(tpl_nodes[0].text, "bad%s %%s%%%%")
            self.assertIn("Watch <script>", mf_root.find("application").attrib["{http://schemas.android.com/apk/res/android}label"])

    def test_overlapping_keystore_password_and_b64_not_leaked_on_tool_failure(self):
        # Regression test for Bug #2: when COOWATCH_KS_PASS is a prefix of COOWATCH_KEY_PASS
        # (or WEAROS_STORE_KEYSTORE_B64 appears in output), _scrub must not leak the suffix/b64.
        rev = self._commit_wearos()
        ks_secret = "S3cr3tKsPass"
        key_secret_overlapping = "S3cr3tKsPass_ExtraKeyPart"
        store_b64 = base64.b64encode(b"STORE_KEYSTORE_RAW_BYTES").decode()

        created = self._post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_store",
                "version_name": "1.0.leakcheck",
            },
            expected=202,
        )
        seen_sandboxes = []

        def failing_aapt2(argv, **kwargs):
            seen_sandboxes.append(Path(kwargs["cwd"]).parent)
            return subprocess.CompletedProcess(
                argv,
                1,
                f"stdout {ks_secret}",
                f"stderr {key_secret_overlapping} b64={store_b64}",
            )

        with (
            override_settings(
                WEAROS_STORE_KEYSTORE_B64=store_b64 + "\n",
                WEAROS_STORE_KEYSTORE_PASS=ks_secret,
                WEAROS_STORE_KEY_ALIAS="alias",
                WEAROS_STORE_KEY_PASS=key_secret_overlapping,
            ),
            patch("apps.compiler.services.subprocess.run", side_effect=failing_aapt2),
        ):
            call_command("worker", "--once", "--queue=compile")

        b = Build.objects.get(public_id=created["id"])
        self.assertEqual(b.task.state, "failed")
        for sb in seen_sandboxes:
            self.assertFalse(sb.exists())
        blob = json.dumps(b.diagnostics) + json.dumps(b.task.result)
        self.assertNotIn(ks_secret, blob)
        self.assertNotIn(key_secret_overlapping, blob)
        self.assertNotIn("_ExtraKeyPart", blob)
        self.assertNotIn(store_b64, blob)

    def test_stale_worker_lease_loss_does_not_clobber_build(self):
        from apps.compiler.services import execute_build_task

        rev = self._commit_wearos()
        created = self._post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "debug",
                "version_name": "1.0.lease-loss",
            },
            expected=202,
        )
        job = jobs.claim(("compile",))
        self.assertIsNotNone(job)
        build = Build.objects.get(public_id=created["id"])
        private_root = Path(self._get_private_root()) if hasattr(self, "_get_private_root") else None

        def lease_stealing_run(argv, **kwargs):
            exe = Path(argv[0]).name
            if exe == "keytool":
                Path(argv[argv.index("-keystore") + 1]).write_bytes(b"KS")
            elif exe == "aapt2":
                Path(argv[argv.index("-o") + 1]).write_bytes(b"PK\x03\x04apk")
            elif exe == "zipalign":
                Path(argv[-1]).write_bytes(Path(argv[-2]).read_bytes())
            elif exe == "apksigner":
                Path(argv[argv.index("--out") + 1]).write_bytes(b"PK\x03\x04signed")
            elif exe == "java":
                # Another worker steals/re-claims the lease right before persistence
                Task.objects.filter(pk=job.pk).update(lease=uuid.uuid4(), attempts=2)
                return subprocess.CompletedProcess(argv, 0, '{"validationToken":"tok_stale"}', "")
            return subprocess.CompletedProcess(argv, 0, "", "")

        with (
            override_settings(WEAROS_DEBUG_KEYSTORE_B64=""),
            patch("apps.compiler.services.subprocess.run", side_effect=lease_stealing_run),
        ):
            state, result = execute_build_task(job)

        self.assertEqual(state, "failed")
        self.assertEqual(result, {"error": "compile_lease_expired"})
        build.refresh_from_db()
        # Stale worker must NOT clobber Build fields or leave orphaned Asset
        self.assertIsNone(build.finished_at)
        self.assertIsNone(build.artifact)
        self.assertEqual(build.diagnostics, {})
        self.assertEqual(Asset.objects.filter(project=self.project, kind="wearos").count(), 0)

    def test_timeout_cleanup_drawable_budget_and_state_guards(self):
        rev = self._commit_wearos()
        non_main = self._commit_wearos(main=False)

        # Non-owner permission escalations
        self._post(
            self.collab,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "platform_push",
            },
            expected=403,
        )
        self._post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(non_main.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "debug",
                "register_release": True,
            },
            expected=400,
        )

        # Timeout cleanup & never review
        created = self._post(
            self.owner,
            f"{self.base}/builds",
            {
                "revision": str(rev.public_id),
                "target_format": "wearos_wff_apk",
                "signing_mode": "debug",
            },
            expected=202,
        )
        seen = []

        def timeout_run(argv, **kwargs):
            seen.append(Path(kwargs["cwd"]))
            raise subprocess.TimeoutExpired(argv, 90)

        with (
            override_settings(IMAGE_GATEWAY="https://example.invalid", WEAROS_DEBUG_KEYSTORE_B64=""),
            patch("apps.compiler.services.subprocess.run", side_effect=timeout_run),
        ):
            call_command("worker", "--once", "--queue=compile")

        b = Build.objects.get(public_id=created["id"])
        self.assertEqual(b.task.state, "failed")
        self.assertEqual(b.diagnostics.get("error"), "compiler_timeout")
        for sb in seen:
            self.assertFalse(sb.exists())

        # Drawable budget > 16MB rejection
        noisy_art = self._upload_artwork(_make_noisy_png((900, 900)))
        c_big = _base_v2()
        c_big["layers"] = [
            {
                "id": f"img_{i}",
                "type": "image",
                "anchor": [0.5, 0.5],
                "asset": noisy_art,
                "fit": "cover",
                "crop": [0, 0, 1, 1],
                "size": 2,
                "aodVisible": False,
            }
            for i in range(8)
        ] + [
            {
                "id": "clock",
                "type": "time",
                "anchor": [0.5, 0.3],
                "format": "HH:mm",
                "color": "#FFFFFF",
                "aodVisible": True,
            }
        ]
        rev_big = self._commit_wearos(c_big)
        asset_obj = Asset.objects.get(public_id=noisy_art)
        build_big = Build(
            project=self.project,
            author=self.owner,
            variant=rev_big.variant,
            revision=rev_big,
            target_format="wearos_wff_apk",
            signing_mode="debug",
            version_name="1.0.big",
            version_code=1,
            package_name="com.coowatch.watchface.big",
        )
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(BuildError) as ctx:
                WearOsWffEmitter().emit(
                    build_big, rev_big, {f"img_{i}": asset_obj for i in range(8)}, Path(tmp)
                )
            self.assertEqual(ctx.exception.code, "drawable_budget_exceeded")
            self.assertGreater(ctx.exception.diagnostics["drawable_bytes"], MAX_DRAWABLE_BYTES)

        # Frozen project blocks download with 404
        Dispute.objects.create(project=self.project, author=self.collab, evidence="dispute")
        self._post(
            self.owner,
            f"{self.base}/builds",
            {"revision": str(rev.public_id), "target_format": "wearos_wff_apk"},
            expected=409,
        )

    def test_toolchain_sync_blocks_tar_symlink_escape(self):
        # Regression test for Bug #1: scripts/toolchain-sync.sh must reject tarballs
        # containing symlinks that escape staging_dir before writing nested entries.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside = root / "outside"
            outside.mkdir()
            cache_dir = root / "cache"
            cache_dir.mkdir()
            r2_dir = root / "fake_r2"
            r2_dir.mkdir()
            mock_py = root / "mock_py"
            mock_py.mkdir()
            (mock_py / "botocore").mkdir()
            (mock_py / "botocore" / "__init__.py").write_text("")
            (mock_py / "botocore" / "config.py").write_text(
                "class Config:\n def __init__(self, **kw): pass\n"
            )
            (mock_py / "boto3.py").write_text(
                "import os, shutil\nfrom pathlib import Path\n"
                "class _C:\n"
                " def download_file(self, bucket, key, fn):\n"
                "  shutil.copyfile(Path(os.environ['FAKE_R2_DIR'])/bucket/key, fn)\n"
                "def client(*a, **kw): return _C()\n"
            )

            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                sym = tarfile.TarInfo("escape_dir")
                sym.type = tarfile.SYMTYPE
                sym.linkname = str(outside)
                tf.addfile(sym)
                evil = tarfile.TarInfo("escape_dir/pwned.txt")
                evil_bytes = b"PWNED"
                evil.size = len(evil_bytes)
                tf.addfile(evil, io.BytesIO(evil_bytes))
            archive = buf.getvalue()
            sha = hashlib.sha256(archive).hexdigest()
            obj = r2_dir / "bkt" / "evil.tar.gz"
            obj.parent.mkdir(parents=True, exist_ok=True)
            obj.write_bytes(archive)

            env = {
                "PATH": "/usr/bin:/bin:/usr/local/bin",
                "PYTHON_BIN": sys.executable,
                "PYTHONPATH": str(mock_py),
                "TOOLCHAIN_CACHE_DIR": str(cache_dir),
                "TOOLCHAIN_DIR": str(root / "toolchain"),
                "ANDROID_BUNDLETOOL_JAR": str(root / "missing1.jar"),
                "ANDROID_VALIDATOR_PUSH_JAR": str(root / "missing2.jar"),
                "FAKE_R2_DIR": str(r2_dir),
                "S3_BUCKET": "bkt",
                "S3_ENDPOINT": "https://r2.invalid",
                "S3_REGION": "auto",
                "AWS_ACCESS_KEY_ID": "ak",
                "AWS_SECRET_ACCESS_KEY": "sk",
                "GARMIN_ENABLED": "0",
                "WFF_TOOLS_KEY": "evil.tar.gz",
                "WFF_TOOLS_SHA256": sha,
            }
            res = subprocess.run(
                ["bash", str(SYNC_SCRIPT)], env=env, capture_output=True, text=True
            )
            self.assertFalse((outside / "pwned.txt").exists())
            self.assertNotEqual(res.returncode, 0)

            # Relative symlink escape (sub/sym -> ../../outside)
            buf2 = io.BytesIO()
            with tarfile.open(fileobj=buf2, mode="w:gz") as tf:
                sym = tarfile.TarInfo("sub/sym")
                sym.type = tarfile.SYMTYPE
                sym.linkname = "../../outside"
                tf.addfile(sym)
                evil = tarfile.TarInfo("sub/sym/pwned2.txt")
                evil.size = 5
                tf.addfile(evil, io.BytesIO(b"PWNED"))
            arch2 = buf2.getvalue()
            (r2_dir / "bkt" / "rel_sym.tar.gz").write_bytes(arch2)
            res2 = subprocess.run(
                ["bash", str(SYNC_SCRIPT)],
                env={
                    **env,
                    "WFF_TOOLS_KEY": "rel_sym.tar.gz",
                    "WFF_TOOLS_SHA256": hashlib.sha256(arch2).hexdigest(),
                },
                capture_output=True,
                text=True,
            )
            self.assertFalse((outside / "pwned2.txt").exists())
            self.assertNotEqual(res2.returncode, 0)

            # Hardlink escape
            buf3 = io.BytesIO()
            with tarfile.open(fileobj=buf3, mode="w:gz") as tf:
                hl = tarfile.TarInfo("hl")
                hl.type = tarfile.LNKTYPE
                hl.linkname = "../outside/target.txt"
                tf.addfile(hl)
            arch3 = buf3.getvalue()
            (r2_dir / "bkt" / "hl.tar.gz").write_bytes(arch3)
            res3 = subprocess.run(
                ["bash", str(SYNC_SCRIPT)],
                env={
                    **env,
                    "WFF_TOOLS_KEY": "hl.tar.gz",
                    "WFF_TOOLS_SHA256": hashlib.sha256(arch3).hexdigest(),
                },
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(res3.returncode, 0)

            # Zip symlink rejection
            buf4 = io.BytesIO()
            with zipfile.ZipFile(buf4, "w") as zf:
                zi = zipfile.ZipInfo("sym")
                zi.create_system = 3
                zi.external_attr = 0o120777 << 16
                zf.writestr(zi, str(outside))
            arch4 = buf4.getvalue()
            (r2_dir / "bkt" / "sym.zip").write_bytes(arch4)
            res4 = subprocess.run(
                ["bash", str(SYNC_SCRIPT)],
                env={
                    **env,
                    "WFF_TOOLS_KEY": "sym.zip",
                    "WFF_TOOLS_SHA256": hashlib.sha256(arch4).hexdigest(),
                },
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(res4.returncode, 0)
