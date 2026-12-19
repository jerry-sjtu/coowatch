import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SYNC_SCRIPT = REPO_ROOT / "scripts" / "toolchain-sync.sh"
ENTRYPOINT_SCRIPT = REPO_ROOT / "scripts" / "compiler-entrypoint.sh"


def make_tar_gz(files: dict[str, bytes]) -> tuple[bytes, str]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = 0o755 if name.startswith("bin/") else 0o644
            tf.addfile(info, io.BytesIO(data))
    raw = buf.getvalue()
    return raw, hashlib.sha256(raw).hexdigest()


def make_zip(files: dict[str, bytes]) -> tuple[bytes, str]:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            info = zipfile.ZipInfo(name)
            if name.startswith("bin/"):
                info.external_attr = 0o100755 << 16
            else:
                info.external_attr = 0o100644 << 16
            zf.writestr(info, data)
    raw = buf.getvalue()
    return raw, hashlib.sha256(raw).hexdigest()


class ToolchainSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cache_dir = self.root / "cache"
        self.cache_dir.mkdir()
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.toolchain_dir = self.root / "toolchain"
        self.toolchain_dir.mkdir()
        self.r2_dir = self.root / "fake_r2"
        self.r2_dir.mkdir()
        self.mock_py = self.root / "mock_py"
        self.mock_py.mkdir()
        self.call_log = self.root / "boto3_calls.jsonl"

        self._install_mock_boto3()
        self._install_baked_wff_stubs()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _install_mock_boto3(self) -> None:
        botocore_dir = self.mock_py / "botocore"
        botocore_dir.mkdir()
        (botocore_dir / "__init__.py").write_text("", encoding="utf-8")
        (botocore_dir / "config.py").write_text(
            "class Config:\n"
            "    def __init__(self, **kwargs):\n"
            "        self.kwargs = kwargs\n",
            encoding="utf-8",
        )
        (self.mock_py / "boto3.py").write_text(
            "import json\n"
            "import os\n"
            "import shutil\n"
            "from pathlib import Path\n\n"
            "class _FakeS3Client:\n"
            "    def __init__(self, **kwargs):\n"
            "        self.kwargs = kwargs\n\n"
            "    def download_file(self, bucket, key, filename):\n"
            "        log_path = Path(os.environ['FAKE_R2_LOG'])\n"
            "        with log_path.open('a', encoding='utf-8') as fh:\n"
            "            fh.write(json.dumps({'bucket': bucket, 'key': key}) + '\\n')\n"
            "        src = Path(os.environ['FAKE_R2_DIR']) / bucket / key\n"
            "        if not src.is_file():\n"
            "            raise FileNotFoundError(f'Missing fake R2 object: {bucket}/{key}')\n"
            "        shutil.copyfile(src, filename)\n\n"
            "def client(service_name, **kwargs):\n"
            "    assert service_name == 's3'\n"
            "    return _FakeS3Client(**kwargs)\n",
            encoding="utf-8",
        )

    def _install_baked_wff_stubs(self) -> None:
        for tool in ("aapt2", "zipalign", "apksigner"):
            p = self.bin_dir / tool
            p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            p.chmod(p.stat().st_mode | stat.S_IXUSR)
        (self.toolchain_dir / "bundletool.jar").write_bytes(b"fake-bundletool")
        (self.toolchain_dir / "validator-push-cli.jar").write_bytes(b"fake-validator")

    def _put_r2_object(self, bucket: str, key: str, data: bytes) -> None:
        target = self.r2_dir / bucket / key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def _read_calls(self) -> list[dict]:
        if not self.call_log.exists():
            return []
        lines = [line for line in self.call_log.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [json.loads(line) for line in lines]

    def _base_env(self, include_baked_bin: bool = True) -> dict[str, str]:
        path_parts = [str(self.bin_dir)] if include_baked_bin else []
        path_parts.extend(["/usr/bin", "/bin", "/usr/local/bin"])
        return {
            "PATH": os.pathsep.join(path_parts),
            "PYTHON_BIN": sys.executable,
            "PYTHONPATH": str(self.mock_py),
            "TOOLCHAIN_CACHE_DIR": str(self.cache_dir),
            "TOOLCHAIN_DIR": str(self.toolchain_dir),
            "ANDROID_BUNDLETOOL_JAR": str(self.toolchain_dir / "bundletool.jar"),
            "ANDROID_VALIDATOR_PUSH_JAR": str(self.toolchain_dir / "validator-push-cli.jar"),
            "FAKE_R2_DIR": str(self.r2_dir),
            "FAKE_R2_LOG": str(self.call_log),
            "S3_BUCKET": "coowatch-private",
            "S3_ENDPOINT": "https://r2.example.invalid",
            "S3_REGION": "auto",
            "AWS_ACCESS_KEY_ID": "test-access-key",
            "AWS_SECRET_ACCESS_KEY": "test-secret-key",
        }

    def _run_sync(self, extra_env: dict[str, str], include_baked_bin: bool = True) -> subprocess.CompletedProcess:
        env = self._base_env(include_baked_bin=include_baked_bin)
        env.update(extra_env)
        return subprocess.run(
            ["bash", str(SYNC_SCRIPT)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_scripts_pass_bash_syntax_check(self) -> None:
        res = subprocess.run(
            ["bash", "-n", str(SYNC_SCRIPT), str(ENTRYPOINT_SCRIPT)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(os.access(SYNC_SCRIPT, os.X_OK))
        self.assertTrue(os.access(ENTRYPOINT_SCRIPT, os.X_OK))

    def test_graceful_noop_when_baked_tools_exist_and_r2_unset(self) -> None:
        res = self._run_sync(
            {
                "S3_BUCKET": "",
                "S3_ENDPOINT": "",
                "AWS_ACCESS_KEY_ID": "",
                "AWS_SECRET_ACCESS_KEY": "",
                "GARMIN_ENABLED": "0",
            }
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("skipping sync", res.stdout)
        self.assertIn("skipping Garmin CIQ sync", res.stdout)
        self.assertEqual(self._read_calls(), [])

    def test_missing_baked_tools_and_unset_r2_fails(self) -> None:
        res = self._run_sync(
            {
                "ANDROID_BUNDLETOOL_JAR": str(self.root / "missing.jar"),
            },
            include_baked_bin=False,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("baked-in tools missing", res.stderr)
        self.assertEqual(self._read_calls(), [])

    def test_cache_miss_downloads_verifies_and_extracts_wff_and_ciq(self) -> None:
        wff_bytes, wff_sha = make_tar_gz(
            {
                "bin/aapt2": b"binary-aapt2",
                "bundletool.jar": b"jar-bytes",
            }
        )
        ciq_bytes, ciq_sha = make_zip(
            {
                "bin/monkeybrains.jar": b"ciq-compiler",
                "Devices/fenix847mm/compiler.json": b'{"id":"fenix847mm"}',
            }
        )
        self._put_r2_object("coowatch-private", "toolchain/wff-tools-v1.tar.gz", wff_bytes)
        self._put_r2_object("coowatch-private", "toolchain/ciq-sdk-7.4.zip", ciq_bytes)

        res = self._run_sync(
            {
                "TOOLCHAIN_R2_PREFIX": "toolchain",
                "WFF_TOOLS_KEY": "wff-tools-v1.tar.gz",
                "WFF_TOOLS_SHA256": wff_sha,
                "GARMIN_ENABLED": "1",
                "CIQ_SDK_KEY": "ciq-sdk-7.4.zip",
                "CIQ_SDK_SHA256": ciq_sha,
            }
        )
        self.assertEqual(res.returncode, 0, res.stderr)

        calls = self._read_calls()
        self.assertEqual(
            calls,
            [
                {"bucket": "coowatch-private", "key": "toolchain/wff-tools-v1.tar.gz"},
                {"bucket": "coowatch-private", "key": "toolchain/ciq-sdk-7.4.zip"},
            ],
        )

        self.assertEqual((self.cache_dir / "wff-tools.sha256").read_text(encoding="utf-8").strip(), wff_sha)
        self.assertEqual((self.cache_dir / "wff-tools" / "bin" / "aapt2").read_bytes(), b"binary-aapt2")
        self.assertEqual((self.cache_dir / "ciq-sdk.sha256").read_text(encoding="utf-8").strip(), ciq_sha)
        self.assertEqual(
            (self.cache_dir / "ciq-sdk" / "Devices" / "fenix847mm" / "compiler.json").read_bytes(),
            b'{"id":"fenix847mm"}',
        )

    def test_cache_hit_skips_download(self) -> None:
        wff_bytes, wff_sha = make_tar_gz({"bundletool.jar": b"cached-jar"})
        self._put_r2_object("coowatch-private", "toolchain/wff-tools-v1.tar.gz", wff_bytes)

        env = {
            "TOOLCHAIN_R2_PREFIX": "toolchain",
            "WFF_TOOLS_KEY": "toolchain/wff-tools-v1.tar.gz",
            "WFF_TOOLS_SHA256": wff_sha.upper(),
            "GARMIN_ENABLED": "0",
        }
        first = self._run_sync(env)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(len(self._read_calls()), 1)

        second = self._run_sync(env)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("cache hit", second.stdout)
        self.assertEqual(len(self._read_calls()), 1)

    def test_sha256_mismatch_fails_without_writing_stamp_or_corrupting_cache(self) -> None:
        good_bytes, good_sha = make_tar_gz({"bundletool.jar": b"good-jar"})
        bad_bytes, _ = make_tar_gz({"bundletool.jar": b"tampered-jar"})

        self._put_r2_object("coowatch-private", "toolchain/wff-good.tar.gz", good_bytes)
        self._put_r2_object("coowatch-private", "toolchain/wff-bad.tar.gz", bad_bytes)

        first = self._run_sync(
            {
                "WFF_TOOLS_KEY": "toolchain/wff-good.tar.gz",
                "WFF_TOOLS_SHA256": good_sha,
            }
        )
        self.assertEqual(first.returncode, 0, first.stderr)

        wrong_sha = "0" * 64
        second = self._run_sync(
            {
                "WFF_TOOLS_KEY": "toolchain/wff-bad.tar.gz",
                "WFF_TOOLS_SHA256": wrong_sha,
            }
        )
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("SHA-256 verification failed", second.stderr)
        self.assertEqual((self.cache_dir / "wff-tools.sha256").read_text(encoding="utf-8").strip(), good_sha)
        self.assertEqual((self.cache_dir / "wff-tools" / "bundletool.jar").read_bytes(), b"good-jar")

    def test_garmin_ciq_skipped_when_disabled_and_unset(self) -> None:
        res = self._run_sync({"GARMIN_ENABLED": "0"})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("skipping Garmin CIQ sync", res.stdout)
        self.assertFalse((self.cache_dir / "ciq-sdk").exists())
        self.assertFalse((self.cache_dir / "ciq-sdk.sha256").exists())
        self.assertEqual(self._read_calls(), [])

    def test_garmin_ciq_fails_when_enabled_without_key_or_sdk(self) -> None:
        res = self._run_sync({"GARMIN_ENABLED": "1"})
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("GARMIN_ENABLED=1 requires CIQ_SDK_KEY", res.stderr)

    def test_garmin_ciq_fails_when_enabled_and_monkeybrains_missing_in_archive(self) -> None:
        bad_ciq, bad_sha = make_zip({"Devices/fenix847mm/compiler.json": b'{"id":"fenix847mm"}'})
        self._put_r2_object("coowatch-private", "toolchain/ciq-bad.zip", bad_ciq)
        res = self._run_sync(
            {
                "TOOLCHAIN_R2_PREFIX": "toolchain",
                "GARMIN_ENABLED": "1",
                "CIQ_SDK_KEY": "ciq-bad.zip",
                "CIQ_SDK_SHA256": bad_sha,
            }
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("bin/monkeybrains.jar", res.stderr)

    def test_garmin_ciq_uses_preinstalled_ciq_sdk_dir_without_r2_key(self) -> None:
        custom_sdk = self.root / "custom-ciq-sdk"
        (custom_sdk / "bin").mkdir(parents=True)
        (custom_sdk / "bin" / "monkeybrains.jar").write_bytes(b"preinstalled")
        res = self._run_sync(
            {
                "GARMIN_ENABLED": "1",
                "CIQ_SDK_DIR": str(custom_sdk),
            }
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Connect IQ SDK already present", res.stdout)
        self.assertEqual(self._read_calls(), [])

    def test_tar_symlink_and_hardlink_escapes_blocked(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_bytes(b"SECRET")

        # 1. Absolute symlink + nested write
        buf1 = io.BytesIO()
        with tarfile.open(fileobj=buf1, mode="w:gz") as tf:
            sym = tarfile.TarInfo("escape_dir")
            sym.type = tarfile.SYMTYPE
            sym.linkname = str(outside)
            tf.addfile(sym)
            evil = tarfile.TarInfo("escape_dir/pwned.txt")
            evil_bytes = b"PWNED"
            evil.size = len(evil_bytes)
            tf.addfile(evil, io.BytesIO(evil_bytes))
        raw1 = buf1.getvalue()
        sha1 = hashlib.sha256(raw1).hexdigest()
        self._put_r2_object("coowatch-private", "toolchain/evil-abs-sym.tar.gz", raw1)

        res1 = self._run_sync(
            {
                "WFF_TOOLS_KEY": "toolchain/evil-abs-sym.tar.gz",
                "WFF_TOOLS_SHA256": sha1,
            }
        )
        self.assertNotEqual(res1.returncode, 0)
        self.assertFalse((outside / "pwned.txt").exists())

        # 2. Relative symlink escape + nested write
        buf2 = io.BytesIO()
        with tarfile.open(fileobj=buf2, mode="w:gz") as tf:
            sym = tarfile.TarInfo("sub/escape_rel")
            sym.type = tarfile.SYMTYPE
            sym.linkname = "../../../outside"
            tf.addfile(sym)
            evil = tarfile.TarInfo("sub/escape_rel/pwned_rel.txt")
            evil_bytes = b"PWNED_REL"
            evil.size = len(evil_bytes)
            tf.addfile(evil, io.BytesIO(evil_bytes))
        raw2 = buf2.getvalue()
        sha2 = hashlib.sha256(raw2).hexdigest()
        self._put_r2_object("coowatch-private", "toolchain/evil-rel-sym.tar.gz", raw2)

        res2 = self._run_sync(
            {
                "WFF_TOOLS_KEY": "toolchain/evil-rel-sym.tar.gz",
                "WFF_TOOLS_SHA256": sha2,
            }
        )
        self.assertNotEqual(res2.returncode, 0)
        self.assertFalse((outside / "pwned_rel.txt").exists())

        # 3. Hardlink escape
        buf3 = io.BytesIO()
        with tarfile.open(fileobj=buf3, mode="w:gz") as tf:
            lnk = tarfile.TarInfo("hard_secret")
            lnk.type = tarfile.LNKTYPE
            lnk.linkname = "../../outside/secret.txt"
            tf.addfile(lnk)
        raw3 = buf3.getvalue()
        sha3 = hashlib.sha256(raw3).hexdigest()
        self._put_r2_object("coowatch-private", "toolchain/evil-hardlink.tar.gz", raw3)

        res3 = self._run_sync(
            {
                "WFF_TOOLS_KEY": "toolchain/evil-hardlink.tar.gz",
                "WFF_TOOLS_SHA256": sha3,
            }
        )
        self.assertNotEqual(res3.returncode, 0)

    def test_nested_dest_dir_created_and_swap_failure_restores_backup(self):
        # 1. Nested non-existent parent directory for WFF_TOOLS_DEST
        raw_v1, sha_v1 = make_tar_gz({"bin/tool": b"v1"})
        self._put_r2_object("coowatch-private", "toolchain/nested-v1.tar.gz", raw_v1)

        nested_dest = self.cache_dir / "deep" / "nested" / "wff-tools"
        res1 = self._run_sync(
            {
                "WFF_TOOLS_KEY": "toolchain/nested-v1.tar.gz",
                "WFF_TOOLS_SHA256": sha_v1,
                "WFF_TOOLS_DEST": str(nested_dest),
            }
        )
        self.assertEqual(res1.returncode, 0, msg=res1.stderr)
        self.assertEqual((nested_dest / "bin" / "tool").read_bytes(), b"v1")

        # 2. If second mv (staging -> dest) fails, previous dest_dir is restored
        raw_v2, sha_v2 = make_tar_gz({"bin/tool": b"v2"})
        self._put_r2_object("coowatch-private", "toolchain/nested-v2.tar.gz", raw_v2)

        wrapper_bin = self.root / "fail_mv_bin"
        wrapper_bin.mkdir(exist_ok=True)
        real_mv = shutil.which("mv")
        mv_wrapper = wrapper_bin / "mv"
        mv_wrapper.write_text(
            "#!/usr/bin/env bash\n"
            'if [[ "$1" == *".staging."* ]]; then exit 1; fi\n'
            f'exec "{real_mv}" "$@"\n',
            encoding="utf-8",
        )
        mv_wrapper.chmod(0o755)

        res2 = self._run_sync(
            {
                "WFF_TOOLS_KEY": "toolchain/nested-v2.tar.gz",
                "WFF_TOOLS_SHA256": sha_v2,
                "WFF_TOOLS_DEST": str(nested_dest),
                "PATH": f"{wrapper_bin}:{self.bin_dir}:/usr/bin:/bin:/usr/local/bin",
            }
        )
        self.assertNotEqual(res2.returncode, 0)
        # Existing v1 cache must be rolled back intact
        self.assertTrue((nested_dest / "bin" / "tool").exists())
        self.assertEqual((nested_dest / "bin" / "tool").read_bytes(), b"v1")


if __name__ == "__main__":
    unittest.main()
