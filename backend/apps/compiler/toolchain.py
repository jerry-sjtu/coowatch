import hashlib
import io
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from django.conf import settings


def _resolve_bin(configured: str) -> str | None:
    if not configured:
        return None
    if os.sep in configured or "/" in configured:
        p = Path(configured)
        return str(p) if p.is_file() else None
    return shutil.which(configured)


def _resolve_file(configured: str) -> str | None:
    if not configured:
        return None
    p = Path(configured)
    return str(p) if p.is_file() else None


def detect_toolchains() -> dict:
    wearos_bins = {
        "aapt2": _resolve_bin(getattr(settings, "ANDROID_AAPT2_BIN", "aapt2")),
        "zipalign": _resolve_bin(getattr(settings, "ANDROID_ZIPALIGN_BIN", "zipalign")),
        "apksigner": _resolve_bin(getattr(settings, "ANDROID_APKSIGNER_BIN", "apksigner")),
        "jarsigner": _resolve_bin(getattr(settings, "ANDROID_JARSIGNER_BIN", "jarsigner")),
        "keytool": _resolve_bin(getattr(settings, "ANDROID_KEYTOOL_BIN", "keytool")),
    }
    wearos_files = {
        "android_jar": _resolve_file(getattr(settings, "ANDROID_JAR_PATH", "")),
        "bundletool_jar": _resolve_file(getattr(settings, "ANDROID_BUNDLETOOL_JAR", "")),
        "validator_push_jar": _resolve_file(
            getattr(settings, "ANDROID_VALIDATOR_PUSH_JAR", "")
        ),
    }
    wearos_tools = {
        name: {"available": bool(resolved), "path": resolved}
        for name, resolved in {**wearos_bins, **wearos_files}.items()
    }
    garmin_jar = _resolve_file(getattr(settings, "GARMIN_MONKEYBRAINS_JAR", ""))
    garmin_tools = {
        "monkeybrains_jar": {"available": bool(garmin_jar), "path": garmin_jar}
    }
    return {
        "wearos": {
            "available": all(t["available"] for t in wearos_tools.values()),
            "tools": wearos_tools,
        },
        "garmin": {
            "available": bool(garmin_jar),
            "tools": garmin_tools,
        },
        "test_doubles_enabled": bool(getattr(settings, "COMPILER_TEST_DOUBLES", False)),
    }


def _write_deterministic_zip(dest: Path, entries: dict[str, bytes]) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(entries):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, entries[name])
    dest.write_bytes(buf.getvalue())


class MockWearOsSubprocess:
    def __call__(self, argv, **kwargs):
        exe = Path(argv[0]).name

        if exe == "keytool":
            ks = Path(argv[argv.index("-keystore") + 1])
            ks.write_bytes(b"MOCK_PKCS12_KEYSTORE")
            return subprocess.CompletedProcess(argv, 0, "Generated mock keystore", "")

        if exe == "aapt2":
            sub = argv[1]
            if sub == "compile":
                res_dir = Path(argv[argv.index("--dir") + 1])
                out = Path(argv[argv.index("-o") + 1])
                wf_xml = res_dir / "raw" / "watchface.xml"
                if not wf_xml.is_file():
                    return subprocess.CompletedProcess(
                        argv, 1, "", "error: missing res/raw/watchface.xml"
                    )
                ET.parse(wf_xml)
                backdrop_png = res_dir / "drawable-nodpi" / "theme_backdrop.png"
                if not backdrop_png.is_file():
                    return subprocess.CompletedProcess(
                        argv, 1, "", "error: missing theme_backdrop.png"
                    )
                entries = {
                    "raw_watchface.xml.flat": wf_xml.read_bytes(),
                }
                drawable_dir = res_dir / "drawable-nodpi"
                for p in sorted(drawable_dir.glob("*.png")):
                    entries[f"drawable-nodpi_{p.name}.flat"] = p.read_bytes()
                _write_deterministic_zip(out, entries)
                return subprocess.CompletedProcess(argv, 0, "", "")

            if sub == "link":
                out = Path(argv[argv.index("-o") + 1])
                manifest = Path(argv[argv.index("--manifest") + 1])
                compiled = Path(argv[-1])
                if not manifest.is_file() or not compiled.is_file():
                    return subprocess.CompletedProcess(
                        argv, 1, "", "error: missing manifest or compiled resources"
                    )
                ET.parse(manifest)
                with zipfile.ZipFile(compiled, "r") as zf:
                    wf_bytes = zf.read("raw_watchface.xml.flat")
                entries = {
                    "AndroidManifest.xml": manifest.read_bytes(),
                    "res/raw/watchface.xml": wf_bytes,
                }
                if "--proto-format" in argv:
                    entries["resources.pb"] = b"MOCK_PROTO_RESOURCES"
                _write_deterministic_zip(out, entries)
                return subprocess.CompletedProcess(argv, 0, "", "")

        if exe == "zipalign":
            src = Path(argv[-2])
            dst = Path(argv[-1])
            dst.write_bytes(src.read_bytes())
            return subprocess.CompletedProcess(argv, 0, "", "")

        if exe == "apksigner":
            ks = Path(argv[argv.index("--ks") + 1])
            out = Path(argv[argv.index("--out") + 1])
            src = Path(argv[-1])
            if not ks.is_file() or not src.is_file():
                return subprocess.CompletedProcess(
                    argv, 1, "", "error: missing keystore or input apk"
                )
            with zipfile.ZipFile(src, "r") as src_zf:
                entries = {
                    info.filename: src_zf.read(info.filename)
                    for info in src_zf.infolist()
                    if not info.is_dir()
                }
            entries["META-INF/MOCK_CERT.RSA"] = hashlib.sha256(
                ks.read_bytes()
            ).digest()
            _write_deterministic_zip(out, entries)
            return subprocess.CompletedProcess(argv, 0, "Signed", "")

        if exe == "jarsigner":
            ks = Path(argv[argv.index("-keystore") + 1])
            aab = Path(argv[-2])
            if not ks.is_file() or not aab.is_file():
                return subprocess.CompletedProcess(
                    argv, 1, "", "error: missing keystore or aab"
                )
            return subprocess.CompletedProcess(argv, 0, "jar signed.", "")

        if exe == "java":
            jar = argv[argv.index("-jar") + 1]
            if "bundletool" in jar:
                mod = Path(
                    next(a.split("=", 1)[1] for a in argv if a.startswith("--modules="))
                )
                out = Path(
                    next(a.split("=", 1)[1] for a in argv if a.startswith("--output="))
                )
                with zipfile.ZipFile(mod, "r") as zf:
                    names = set(zf.namelist())
                    if "manifest/AndroidManifest.xml" not in names or "resources.pb" not in names:
                        return subprocess.CompletedProcess(
                            argv, 1, "", "error: invalid bundle module"
                        )
                    entries = {
                        f"base/{name}": zf.read(name)
                        for name in names
                        if not name.endswith("/")
                    }
                _write_deterministic_zip(out, entries)
                return subprocess.CompletedProcess(argv, 0, "", "")

            if "validator-push" in jar:
                apk_path = Path(
                    next(a.split("=", 1)[1] for a in argv if a.startswith("--apk_path="))
                )
                if not apk_path.is_file():
                    return subprocess.CompletedProcess(
                        argv, 1, "", "error: missing apk for validation"
                    )
                with zipfile.ZipFile(apk_path, "r") as zf:
                    names = set(zf.namelist())
                    if "AndroidManifest.xml" not in names or "res/raw/watchface.xml" not in names:
                        return subprocess.CompletedProcess(
                            argv, 1, "", "error: invalid WFF APK structure"
                        )
                    wf_digest = hashlib.sha256(
                        zf.read("res/raw/watchface.xml")
                    ).hexdigest()[:12]
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    f'{{"validationToken":"tok_mock_{wf_digest}"}}',
                    "",
                )

        raise FileNotFoundError(f"Unsupported mock Wear OS tool: {argv}")


class MockGarminSubprocess:
    def _validate_project(self, jungle_path: Path):
        if not jungle_path.is_file():
            return None, "error: missing monkey.jungle"
        proj_dir = jungle_path.parent
        manifest_path = proj_dir / "manifest.xml"
        if not manifest_path.is_file():
            return None, "error: missing manifest.xml"
        manifest_root = ET.parse(manifest_path).getroot()
        iq_ns = "http://www.garmin.com/xml/connectiq"
        products = [
            el.attrib["id"]
            for el in manifest_root.findall(f"{{{iq_ns}}}application/{{{iq_ns}}}products/{{{iq_ns}}}product")
        ]

        base_src = ["source"]
        base_res = ["resources"]
        dev_src: dict[str, list[str]] = {}
        dev_res: dict[str, list[str]] = {}

        for raw_line in jungle_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or "=" not in line:
                continue
            key, val = [part.strip() for part in line.split("=", 1)]
            if key == "base.sourcePath":
                base_src = [p for p in val.split(";") if p]
            elif key == "base.resourcePath":
                base_res = [p for p in val.split(";") if p]
            elif key.endswith(".sourcePath"):
                dev_id = key[: -len(".sourcePath")]
                parts = []
                for p in val.split(";"):
                    if p == f"$({dev_id}.sourcePath)":
                        parts.extend(base_src)
                    elif p:
                        parts.append(p)
                dev_src[dev_id] = parts
            elif key.endswith(".resourcePath"):
                dev_id = key[: -len(".resourcePath")]
                parts = []
                for p in val.split(";"):
                    if p == f"$({dev_id}.resourcePath)":
                        parts.extend(base_res)
                    elif p:
                        parts.append(p)
                dev_res[dev_id] = parts

        for dev_id in products:
            src_dirs = dev_src.get(dev_id, base_src)
            helper_count = 0
            for sdir in src_dirs:
                p = proj_dir / sdir
                if not p.is_dir():
                    return None, f"error: missing sourcePath {sdir} for {dev_id}"
                for mc in p.glob("*.mc"):
                    if "class CoowatchLayerHelper" in mc.read_text(encoding="utf-8"):
                        helper_count += 1
            if helper_count > 1:
                return None, f"error: duplicate CoowatchLayerHelper symbol on {dev_id}"
            res_dirs = dev_res.get(dev_id, base_res)
            for rdir in res_dirs:
                if not (proj_dir / rdir).is_dir():
                    return None, f"error: missing resourcePath {rdir} for {dev_id}"

        return (manifest_path, products), None

    def __call__(self, argv, **kwargs):
        jungle_path = Path(argv[argv.index("-f") + 1])
        key_path = Path(argv[argv.index("-y") + 1])
        out_path = Path(argv[argv.index("-o") + 1])
        if not key_path.is_file():
            return subprocess.CompletedProcess(
                argv, 1, "", "error: missing developer key"
            )
        parsed, err = self._validate_project(jungle_path)
        if err:
            return subprocess.CompletedProcess(argv, 1, "", err)
        manifest_path, products = parsed
        manifest_bytes = manifest_path.read_bytes()
        digest = hashlib.sha256(manifest_bytes + jungle_path.read_bytes()).hexdigest()[:12]

        if "-e" in argv:
            entries = {"manifest.xml": manifest_bytes}
            for dev_id in products:
                entries[f"{dev_id}/watchface.prg"] = (
                    b"\xd0\x00\xd0\x00IQ_MOCK_" + dev_id.encode("ascii") + b"_" + digest.encode("ascii")
                )
            _write_deterministic_zip(out_path, entries)
        else:
            dev_id = argv[argv.index("-d") + 1]
            out_path.write_bytes(
                b"\xd0\x00\xd0\x00PRG_MOCK_" + dev_id.encode("ascii") + b"_" + digest.encode("ascii")
            )
        return subprocess.CompletedProcess(argv, 0, "BUILD SUCCESSFUL", "")


class MockCompilerToolchain:
    def __init__(self):
        self.wearos = MockWearOsSubprocess()
        self.garmin = MockGarminSubprocess()

    def __call__(self, argv, **kwargs):
        exe = Path(argv[0]).name
        if exe == "java":
            for arg in argv[1:]:
                if "monkeybrains" in arg:
                    return self.garmin(argv, **kwargs)
        return self.wearos(argv, **kwargs)
