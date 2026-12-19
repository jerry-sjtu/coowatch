import io
import os
import signal
import struct
import tempfile
import threading
import uuid
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from allauth.socialaccount.models import SocialAccount
from django.core.management import call_command
from django.test import Client, SimpleTestCase, TestCase, override_settings

from apps.accounts.models import Admission, User
from apps.finance.models import Dispute
from apps.projects.models import Member, Project

from .management.commands import worker as worker_cmd
from .models import Asset
from .services import MAX_SIZE, process_one, verify
from .storage import upload_url


def make_zip(entries, compression=zipfile.ZIP_DEFLATED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compression) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


def patch_zip_headers(raw, *, file_size=None, corrupt_crc=False):
    buf = bytearray(raw)
    local_idx = buf.index(b"PK\x03\x04")
    central_idx = buf.index(b"PK\x01\x02")
    if file_size is not None:
        packed = struct.pack("<I", file_size)
        buf[local_idx + 22 : local_idx + 26] = packed
        buf[central_idx + 24 : central_idx + 28] = packed
    if corrupt_crc:
        buf[local_idx + 14] ^= 0xFF
        buf[central_idx + 16] ^= 0xFF
    return bytes(buf)


class StorageTests(SimpleTestCase):
    @override_settings(S3_BUCKET="test", S3_ENDPOINT="https://objects.example.org")
    @patch.dict("os.environ", AWS_ACCESS_KEY_ID="dummy", AWS_SECRET_ACCESS_KEY="dummy")
    def test_presign_quarantine_only(self):
        asset = Asset(public_id=uuid.uuid4(), size=180)
        url = urlsplit(upload_url(asset))
        self.assertTrue(url.path.endswith(asset.staging_key))
        params = parse_qs(url.query)
        self.assertEqual(params["X-Amz-Expires"], ["300"])
        self.assertEqual(
            params["X-Amz-SignedHeaders"], ["content-length;content-type;host"]
        )


class ArchiveVerificationTests(SimpleTestCase):
    def test_accepts_valid_huawei_and_apple_packages(self):
        huawei = make_zip({"description.xml": "<watchface/>"})
        apple = make_zip({"face.json": "{}"})
        self.assertEqual(verify("huawei", huawei), huawei)
        self.assertEqual(verify("apple", apple), apple)

    def test_rejects_corrupted_crc(self):
        raw = make_zip({"face.json": '{"name": "tides"}'})
        corrupted = patch_zip_headers(raw, corrupt_crc=True)
        with self.assertRaisesMessage(ValueError, "invalid_archive"):
            verify("apple", corrupted)

    def test_rejects_spoofed_header_zip_bomb(self):
        # Deflate-compress a payload larger than the limit, then spoof the ZIP
        # headers so file_size claims only 16 bytes; verify() must reject it.
        payload = b"{" + b" " * 8192 + b"}"
        raw = make_zip({"face.json": payload}, compression=zipfile.ZIP_DEFLATED)
        spoofed = patch_zip_headers(raw, file_size=16)

        with zipfile.ZipFile(io.BytesIO(spoofed)) as zf:
            self.assertEqual(zf.infolist()[0].file_size, 16)

        with patch("apps.assets.services.MAX_ARCHIVE_BYTES", 1024):
            with self.assertRaises(ValueError):
                verify("apple", spoofed)

    def test_rejects_streamed_decompressed_bytes_over_limit(self):
        # Even when ZIP headers declare tiny file_size (2 bytes), streaming
        # decompression must abort immediately with archive_limits if actual
        # decompressed output exceeds MAX_ARCHIVE_BYTES.
        raw = make_zip({"face.json": "{}"})
        chunks_read = 0

        class BombStream(io.RawIOBase):
            def read(self, size=-1):
                nonlocal chunks_read
                chunks_read += 1
                return b"x" * (size if size and size > 0 else 512)

        with (
            patch("apps.assets.services.MAX_ARCHIVE_BYTES", 1024),
            patch("apps.assets.services.ARCHIVE_CHUNK_SIZE", 512),
            patch.object(zipfile.ZipFile, "open", return_value=BombStream()),
        ):
            with self.assertRaisesMessage(ValueError, "archive_limits"):
                verify("apple", raw)
        # 512 + 512 = 1024 (at limit), 3rd chunk (1536 > 1024) aborts immediately.
        self.assertEqual(chunks_read, 3)

    def test_rejects_declared_size_over_limit(self):
        raw = make_zip({"description.xml": "x" * 2048})
        with patch("apps.assets.services.MAX_ARCHIVE_BYTES", 1024):
            with self.assertRaisesMessage(ValueError, "archive_limits"):
                verify("huawei", raw)

    def test_accepts_and_rejects_wearos_and_garmin_packages(self):
        wearos_apk = make_zip(
            {
                "AndroidManifest.xml": "<manifest/>",
                "res/raw/watchface.xml": "<WatchFace/>",
            }
        )
        wearos_aab = make_zip(
            {
                "base/manifest/AndroidManifest.xml": "<manifest/>",
                "base/res/raw/watchface.xml": "<WatchFace/>",
            }
        )
        garmin_iq = make_zip({"manifest.xml": "<iq:manifest/>"})
        garmin_prg = b"\xd0\x00\xd0\x00" + b"\x00" * 28
        self.assertEqual(verify("wearos", wearos_apk), wearos_apk)
        self.assertEqual(verify("wearos", wearos_aab), wearos_aab)
        self.assertEqual(verify("garmin", garmin_iq), garmin_iq)
        self.assertEqual(verify("garmin", garmin_prg), garmin_prg)

        with self.assertRaisesMessage(ValueError, "invalid_package"):
            verify("wearos", make_zip({"AndroidManifest.xml": "<manifest/>"}))
        with self.assertRaisesMessage(ValueError, "invalid_package"):
            verify("wearos", make_zip({"face.json": "{}"}))
        with self.assertRaisesMessage(ValueError, "invalid_package"):
            verify("garmin", make_zip({"res/raw/watchface.xml": "<WatchFace/>"}))
        with self.assertRaisesMessage(ValueError, "invalid_package"):
            verify("garmin", b"\xd0\x00\xd0\x00" + b"\x00" * 8)
        with self.assertRaisesMessage(ValueError, "invalid_package"):
            verify("garmin", b"\x00\x00\x00\x00" + b"\x00" * 32)
        with patch("apps.assets.services.MAX_SIZE", 24):
            with self.assertRaisesMessage(ValueError, "invalid_package"):
                verify("garmin", b"\xd0\x00\xd0\x00" + b"\x00" * 28)


class WorkerCommandTests(SimpleTestCase):
    def test_worker_once_single_and_all_queues(self):
        calls = []

        def make_take(name):
            def take():
                calls.append(name)
                return False

            return take

        fake_queues = {
            "uploads": make_take("uploads"),
            "generation": make_take("generation"),
            "checks": make_take("checks"),
        }
        with (
            patch.dict(worker_cmd.QUEUES, fake_queues, clear=True),
            patch.object(worker_cmd, "close_old_connections"),
            patch.object(worker_cmd.connections, "close_all"),
        ):
            call_command("worker", "--once", "--queue=uploads")
            self.assertEqual(calls, ["uploads"])

            calls.clear()
            call_command("worker", "--once")
            self.assertEqual(set(calls), {"uploads", "generation", "checks"})

    def test_worker_compile_queue_respects_compiler_enabled(self):
        calls = []

        def make_take(name):
            def take():
                calls.append(name)
                return False

            return take

        fake_queues = {
            "uploads": make_take("uploads"),
            "generation": make_take("generation"),
            "checks": make_take("checks"),
            "compile": make_take("compile"),
        }
        with (
            patch.dict(worker_cmd.QUEUES, fake_queues, clear=True),
            patch.object(worker_cmd, "close_old_connections"),
            patch.object(worker_cmd.connections, "close_all"),
        ):
            with override_settings(COMPILER_ENABLED=False):
                call_command("worker", "--once")
                self.assertEqual(set(calls), {"uploads", "generation", "checks"})

                calls.clear()
                call_command("worker", "--once", "--queue=compile")
                self.assertEqual(calls, ["compile"])

            with override_settings(COMPILER_ENABLED=True):
                calls.clear()
                call_command("worker", "--once")
                self.assertEqual(
                    set(calls), {"uploads", "generation", "checks", "compile"}
                )

    def test_worker_signal_handlers_set_stop_and_restore(self):
        for sig in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(sig=sig):
                orig_term = signal.getsignal(signal.SIGTERM)
                orig_int = signal.getsignal(signal.SIGINT)
                runs = []

                def take():
                    runs.append("started")
                    self.assertIsNot(signal.getsignal(sig), orig_term if sig == signal.SIGTERM else orig_int)
                    os.kill(os.getpid(), sig)
                    runs.append("finished")
                    return True

                with (
                    patch.dict(worker_cmd.QUEUES, {"uploads": take}, clear=True),
                    patch.object(worker_cmd, "close_old_connections"),
                    patch.object(worker_cmd.connections, "close_all"),
                ):
                    call_command("worker", "--queue=uploads")

                self.assertEqual(runs, ["started", "finished"])
                self.assertEqual(signal.getsignal(signal.SIGTERM), orig_term)
                self.assertEqual(signal.getsignal(signal.SIGINT), orig_int)

    def test_worker_all_queues_exits_gracefully_on_sigterm(self):
        orig_term = signal.getsignal(signal.SIGTERM)
        orig_int = signal.getsignal(signal.SIGINT)
        both_in_flight = threading.Barrier(2)
        signaled = threading.Event()
        completed = []

        def trigger_shutdown():
            if not signaled.is_set():
                both_in_flight.wait(timeout=2)
                signaled.set()
                os.kill(os.getpid(), signal.SIGTERM)
            completed.append("uploads")
            return False

        def idle_queue():
            if not signaled.is_set():
                both_in_flight.wait(timeout=2)
            completed.append("idle")
            return False

        with (
            patch.dict(
                worker_cmd.QUEUES,
                {"uploads": trigger_shutdown, "checks": idle_queue},
                clear=True,
            ),
            patch.object(worker_cmd, "close_old_connections"),
            patch.object(worker_cmd.connections, "close_all"),
        ):
            call_command("worker")

        self.assertIn("uploads", completed)
        self.assertIn("idle", completed)
        self.assertEqual(signal.getsignal(signal.SIGTERM), orig_term)
        self.assertEqual(signal.getsignal(signal.SIGINT), orig_int)

    def test_worker_runs_cleanly_in_non_main_thread(self):
        ran = []
        errors = []

        def take():
            ran.append(True)
            return False

        def target():
            try:
                call_command("worker", "--once", "--queue=uploads")
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        with (
            patch.dict(worker_cmd.QUEUES, {"uploads": take}, clear=True),
            patch.object(worker_cmd, "close_old_connections"),
            patch.object(worker_cmd.connections, "close_all"),
        ):
            thread = threading.Thread(target=target)
            thread.start()
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())

        self.assertEqual(errors, [])
        self.assertEqual(ran, [True])


@override_settings(S3_BUCKET="", SECURE_SSL_REDIRECT=False)
class GarminAssetViewTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(override_settings(PRIVATE_ROOT=Path(tmp.name)))

        self.owner = User.objects.create_user(username="garmin_owner", first_name="Owner")
        self.collab = User.objects.create_user(username="garmin_collab", first_name="Collab")
        self.clients = {}
        for u in (self.owner, self.collab):
            ident = SocialAccount.objects.create(user=u, provider="github", uid=str(u.pk))
            Admission.objects.create(
                provider="github", uid=str(u.pk), bound_user=u, display_name=u.first_name
            )
            c = Client()
            c.force_login(u)
            s = c.session
            s["identity"] = ident.pk
            s.save()
            self.clients[u] = c

        resp = self.clients[self.owner].post(
            "/api/v1/projects",
            {"name": "GarminAssets"},
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
        )
        self.assertEqual(resp.status_code, 201, resp.content)
        self.project_id = resp.json()["id"]
        self.project = Project.objects.get(public_id=self.project_id)
        Member.objects.create(project=self.project, user=self.collab, role="creator")

    def _upload_garmin(self, raw):
        init = self.clients[self.owner].post(
            "/api/v1/assets/uploads",
            {"project": self.project_id, "kind": "garmin", "size": len(raw)},
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
        )
        self.assertEqual(init.status_code, 201, init.content)
        data = init.json()
        put_res = self.clients[self.owner].put(
            data["url"], raw, content_type="application/octet-stream"
        )
        self.assertEqual(put_res.status_code, 204)
        comp = self.clients[self.owner].post(
            f"/api/v1/assets/{data['id']}/complete",
            {},
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
        )
        self.assertEqual(comp.status_code, 202)
        self.assertTrue(process_one())
        asset = Asset.objects.get(public_id=data["id"])
        self.assertEqual(asset.state, "ready")
        return asset

    def test_upload_and_download_garmin_iq_and_prg_with_owner_and_frozen_guards(self):
        iq_bytes = make_zip({"manifest.xml": "<iq:manifest/>"})
        prg_bytes = b"\xd0\x00\xd0\x00" + b"\x01" * 28

        iq_asset = self._upload_garmin(iq_bytes)
        prg_asset = self._upload_garmin(prg_bytes)

        # Collaborator cannot download garmin package assets
        self.assertEqual(
            self.clients[self.collab].get(f"/api/v1/assets/{iq_asset.public_id}/file").status_code,
            404,
        )
        self.assertEqual(
            self.clients[self.collab].get(f"/api/v1/assets/{prg_asset.public_id}/file").status_code,
            404,
        )

        # Owner downloads .iq and .prg with proper extension and octet-stream content type
        dl_iq = self.clients[self.owner].get(f"/api/v1/assets/{iq_asset.public_id}/file")
        self.assertEqual(dl_iq.status_code, 200)
        self.assertEqual(dl_iq["Content-Type"], "application/octet-stream")
        self.assertIn(f"{iq_asset.public_id}.iq", dl_iq["Content-Disposition"])
        self.assertEqual(dl_iq.content, iq_bytes)

        dl_prg = self.clients[self.owner].get(f"/api/v1/assets/{prg_asset.public_id}/file")
        self.assertEqual(dl_prg.status_code, 200)
        self.assertEqual(dl_prg["Content-Type"], "application/octet-stream")
        self.assertIn(f"{prg_asset.public_id}.prg", dl_prg["Content-Disposition"])
        self.assertEqual(dl_prg.content, prg_bytes)

        # Frozen project blocks garmin asset downloads even for owner
        Dispute.objects.create(project=self.project, author=self.owner, evidence="freeze-test")
        self.assertEqual(
            self.clients[self.owner].get(f"/api/v1/assets/{iq_asset.public_id}/file").status_code,
            404,
        )
        self.assertEqual(
            self.clients[self.owner].get(f"/api/v1/assets/{prg_asset.public_id}/file").status_code,
            404,
        )
