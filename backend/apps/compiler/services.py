import base64
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Max, Q
from django.utils.timezone import now
from rest_framework.exceptions import ValidationError

from apps.assets import storage
from apps.assets.models import Asset
from apps.releases.models import Release
from apps.studio.design import forbidden_remix, sha, uid, validate_design
from apps.studio.models import Task, Variant

from . import keys
from .garmin import GarminCiqEmitter
from .garmin_v3 import GarminCiqEmitterV3
from .models import Build
from .toolchain import MockCompilerToolchain
from .wearos import BuildError, WearOsWffEmitter, sanitize_package_name
from .wearos_v3 import WearOsWffEmitterV3

log = logging.getLogger(__name__)

TOKEN_RE = re.compile(
    r"(?:validationToken|validation_token)\s*[:=]\s*([A-Za-z0-9._+/=-]+)"
)


class ToolError(BuildError):
    def __init__(self, tool, returncode, lines):
        super().__init__(
            f"{tool}_failed",
            {
                "error": f"{tool}_failed",
                "tool": tool,
                "returncode": returncode,
                "errors": lines[:20],
            },
        )
        self.tool = tool
        self.returncode = returncode
        self.lines = lines


def _scrub(text, secrets_list=(), *, extra_secrets=None):
    if not text:
        return ""
    cleaned = str(text)
    candidates = {s for s in (secrets_list or ()) if s}
    resolved_extra = (
        keys.all_configured_signing_secrets()
        if extra_secrets is None
        else extra_secrets
    )
    for sec in resolved_extra:
        if len(sec) >= 4:
            candidates.add(sec)
    for sec in sorted(candidates, key=len, reverse=True):
        cleaned = cleaned.replace(sec, "***")
    return cleaned


def _scrub_diagnostics(obj, secrets_list=(), *, extra_secrets=None):
    if extra_secrets is None:
        extra_secrets = keys.all_configured_signing_secrets()
    if isinstance(obj, str):
        return _scrub(obj, secrets_list, extra_secrets=extra_secrets)
    if isinstance(obj, list):
        return [
            _scrub_diagnostics(item, secrets_list, extra_secrets=extra_secrets)
            for item in obj
        ]
    if isinstance(obj, tuple):
        return [
            _scrub_diagnostics(item, secrets_list, extra_secrets=extra_secrets)
            for item in obj
        ]
    if isinstance(obj, dict):
        return {
            k: _scrub_diagnostics(v, secrets_list, extra_secrets=extra_secrets)
            for k, v in obj.items()
        }
    return obj


def _extract_lines(stdout, stderr, secrets_list=()):
    combined = _scrub((stderr or "") + "\n" + (stdout or ""), secrets_list)
    return [line.strip() for line in combined.splitlines() if line.strip()]


def _run(argv, cwd, *, env_extra=None, secrets_list=()):
    tool = Path(argv[0]).name
    if tool == "java":
        for arg in argv[1:]:
            if arg.endswith(".jar"):
                tool = Path(arg).stem
                break
    run_env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }
    if "JAVA_HOME" in os.environ:
        run_env["JAVA_HOME"] = os.environ["JAVA_HOME"]
    if env_extra:
        run_env.update(env_extra)

    def _fallback_or_missing():
        if getattr(settings, "COMPILER_TEST_DOUBLES", False):
            return MockCompilerToolchain()(
                argv,
                cwd=str(cwd),
                timeout=settings.COMPILER_TIMEOUT_SECONDS,
                capture_output=True,
                text=True,
                env=run_env,
            )
        raise BuildError(
            "missing_toolchain",
            {"error": "missing_toolchain", "tool": tool},
        )

    try:
        proc = subprocess.run(
            argv,
            shell=False,
            cwd=str(cwd),
            timeout=settings.COMPILER_TIMEOUT_SECONDS,
            capture_output=True,
            text=True,
            env=run_env,
        )
    except FileNotFoundError:
        proc = _fallback_or_missing()
    except subprocess.TimeoutExpired as exc:
        raise BuildError(
            "compiler_timeout",
            {
                "error": "compiler_timeout",
                "tool": tool,
                "timeout": settings.COMPILER_TIMEOUT_SECONDS,
            },
        ) from exc

    combined_output = (proc.stderr or "") + (proc.stdout or "")
    if (
        proc.returncode != 0
        and Path(argv[0]).name == "java"
        and "-jar" in argv
        and (
            "Unable to access jarfile" in combined_output
            or "Unable to locate a Java Runtime" in combined_output
        )
    ):
        jar_idx = argv.index("-jar") + 1
        if jar_idx < len(argv) and not Path(argv[jar_idx]).is_file():
            proc = _fallback_or_missing()

    if proc.returncode != 0:
        raise ToolError(
            tool,
            proc.returncode,
            _extract_lines(proc.stdout, proc.stderr, secrets_list),
        )
    return proc


def _write_secret_file(path: Path, raw_bytes: bytes, mode: int = 0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.fchmod(fd, mode)
        handle = os.fdopen(fd, "wb")
    except Exception:
        os.close(fd)
        raise
    with handle:
        handle.write(raw_bytes)


def _prepare_keystore(signing_mode, tmp_path: Path):
    ks_path = tmp_path / "signing.keystore"
    b64, ks_pass, alias, key_pass = keys.resolve_wearos_signing_material(signing_mode)
    if signing_mode == "debug" and not b64:
        pwd = secrets.token_hex(16)
        alias = "coowatchdebug"
        _run(
            [
                settings.ANDROID_KEYTOOL_BIN,
                "-genkeypair",
                "-keystore",
                str(ks_path),
                "-storetype",
                "PKCS12",
                "-alias",
                alias,
                "-keyalg",
                "RSA",
                "-keysize",
                "2048",
                "-validity",
                "30",
                "-dname",
                "CN=Coowatch Debug",
                "-storepass:env",
                "COOWATCH_KS_PASS",
                "-keypass:env",
                "COOWATCH_KEY_PASS",
            ],
            tmp_path,
            env_extra={"COOWATCH_KS_PASS": pwd, "COOWATCH_KEY_PASS": pwd},
            secrets_list=(pwd,),
        )
        if ks_path.exists():
            os.chmod(ks_path, 0o600)
        return ks_path, alias, pwd, pwd, ""

    try:
        raw_ks = base64.b64decode("".join((b64 or "").split()), validate=True)
    except Exception as exc:
        raise BuildError(
            "invalid_keystore_encoding", {"error": "invalid_keystore_encoding"}
        ) from exc
    file_mode = 0o400 if signing_mode == "platform_push" else 0o600
    _write_secret_file(ks_path, raw_ks, mode=file_mode)
    return ks_path, alias, ks_pass, key_pass, b64


def _prepare_garmin_key(signing_mode, tmp_path: Path):
    key_path = tmp_path / "garmin_developer_key.der"
    b64 = keys.resolve_garmin_signing_material(signing_mode)
    if signing_mode == "debug" and not b64:
        private_key = rsa.generate_private_key(
            public_exponent=65537, key_size=4096
        )
        raw_key = private_key.private_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        _write_secret_file(key_path, raw_key, mode=0o600)
        return key_path, ""

    try:
        raw_key = base64.b64decode("".join((b64 or "").split()), validate=True)
    except Exception as exc:
        raise BuildError(
            "invalid_garmin_key_encoding",
            {"error": "invalid_garmin_key_encoding"},
        ) from exc
    _write_secret_file(key_path, raw_key, mode=0o600)
    return key_path, b64


def _package_bundle_module(base_apk: Path, base_zip: Path):
    with zipfile.ZipFile(base_apk, "r") as src, zipfile.ZipFile(
        base_zip, "w", compression=zipfile.ZIP_DEFLATED
    ) as dst:
        for info in src.infolist():
            if info.is_dir():
                continue
            target_name = (
                "manifest/AndroidManifest.xml"
                if info.filename == "AndroidManifest.xml"
                else info.filename
            )
            dst.writestr(target_name, src.read(info.filename))


def _find_token_in_json(obj):
    if isinstance(obj, dict):
        for key in ("validationToken", "validation_token", "token"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        for val in obj.values():
            found = _find_token_in_json(val)
            if found:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _find_token_in_json(item)
            if found:
                return found
    return ""


def parse_validation_token(stdout, stderr):
    combined = "\n".join(part for part in (stdout, stderr) if part).strip()
    if not combined:
        return ""
    for candidate in (stdout, combined, *combined.splitlines()):
        text = (candidate or "").strip()
        if not text or not (text.startswith("{") or text.startswith("[")):
            continue
        try:
            parsed = json.loads(text)
        except ValueError:
            continue
        token = _find_token_in_json(parsed)
        if token:
            return token
    match = TOKEN_RE.search(combined)
    if match:
        return match.group(1).strip()
    lines = [line.strip() for line in combined.splitlines() if line.strip()]
    if len(lines) == 1 and re.fullmatch(r"[A-Za-z0-9._+/=-]{8,}", lines[0]):
        return lines[0]
    return ""


def check_build_licenses(
    variant,
    revision,
    signing_mode,
    *,
    target_region="GLOBAL",
    check_region=True,
):
    errors = []
    try:
        assets = validate_design(variant, revision.cff)
    except ValidationError as exc:
        errors.append(str(exc.detail if hasattr(exc, "detail") else exc))
        return {}, errors
    if forbidden_remix(revision):
        errors.append("Contains unpermitted remixed asset")

    effective_region = (target_region or "GLOBAL").strip() or "GLOBAL"
    enforce_region = (
        signing_mode in ("platform_store", "platform_push") or check_region
    )

    checked_entries = []
    seen = set()
    for layer_key, asset in assets.items():
        marker = (layer_key, asset.pk)
        if marker not in seen:
            seen.add(marker)
            checked_entries.append((layer_key, asset))
    for ref in revision.reference_set.select_related("asset__license"):
        marker = (ref.layer, ref.asset_id)
        if marker not in seen:
            seen.add(marker)
            checked_entries.append((ref.layer, ref.asset))

    current_time = now()
    for layer_name, asset in checked_entries:
        if asset.state != "ready":
            errors.append(f"{layer_name}: Asset unavailable")
        elif not hasattr(asset, "license"):
            errors.append(f"{layer_name}: License not registered")
        else:
            lic = asset.license
            if lic.expires and lic.expires <= current_time:
                errors.append(f"{layer_name}: License expired")
            if (
                signing_mode in ("platform_store", "platform_push")
                and not lic.commercial
            ):
                errors.append(f"{layer_name}: Commercial use not permitted")
            if enforce_region and lic.region not in ("*", effective_region):
                errors.append(
                    f"{layer_name}: Region '{effective_region}' not permitted"
                )
    return assets, errors


def revalidate_build(build, *, region=None):
    errors = []
    if build.project.frozen:
        errors.append("Project is frozen due to an open dispute")
    raw_target = getattr(build, "target_region", "")
    effective_region = (region or raw_target or "GLOBAL").strip() or "GLOBAL"
    assets, license_errors = check_build_licenses(
        build.variant,
        build.revision,
        build.signing_mode,
        target_region=effective_region,
        check_region=(
            build.signing_mode in ("platform_store", "platform_push")
            or region is not None
            or bool(raw_target)
        ),
    )
    errors.extend(license_errors)
    return assets, errors


def _fail_build(job, build, diagnostics, error_code, secrets_list=()):
    clean_diag = _scrub_diagnostics(diagnostics, secrets_list)
    with transaction.atomic():
        current = (
            Task.objects.select_for_update()
            .filter(pk=job.pk, state="running", lease=job.lease, due__gt=now())
            .first()
        )
        if not current:
            return "failed", {"error": "compile_lease_expired"}
        build.diagnostics = clean_diag
        build.compiler_version = build.compiler_version or settings.COMPILER_VERSION
        build.finished_at = now()
        build.save(update_fields=["diagnostics", "compiler_version", "finished_at"])
        current.state = "failed"
        current.result = {"error": error_code}
        current.lease = None
        current.save(update_fields=["state", "result", "lease"])
    return "failed", {"error": error_code}


def _compile_wearos_artifact(build, assets):
    package_name = build.package_name or sanitize_package_name(build.project)
    build.package_name = package_name
    diagnostics = {}
    ks_path = None
    secrets_list = ()
    validation_token = ""

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        work_dir = tmp_path / "out"
        work_dir.mkdir(parents=True, exist_ok=True)
        project_dir = tmp_path / "wff"
        project_dir.mkdir(parents=True, exist_ok=True)
        try:
            emitter = (
                WearOsWffEmitterV3()
                if build.revision.cff.get("schemaVersion") == 3
                else WearOsWffEmitter()
            )
            diagnostics = emitter.emit(build, build.revision, assets, project_dir)
            ks_path, alias, ks_pass, key_pass, ks_b64 = _prepare_keystore(
                build.signing_mode, tmp_path
            )
            secrets_list = tuple(
                s for s in (ks_pass, key_pass, ks_b64, ks_b64.strip()) if s
            )
            sign_env = {
                "COOWATCH_KS_PASS": ks_pass,
                "COOWATCH_KEY_PASS": key_pass,
            }

            compiled_zip = work_dir / "compiled.zip"
            manifest_path = project_dir / "AndroidManifest.xml"
            _run(
                [
                    settings.ANDROID_AAPT2_BIN,
                    "compile",
                    "--dir",
                    str(project_dir / "res"),
                    "-o",
                    str(compiled_zip),
                ],
                work_dir,
                secrets_list=secrets_list,
            )

            if build.target_format == "wearos_wff_apk":
                unaligned_apk = work_dir / "unaligned.apk"
                aligned_apk = work_dir / "aligned.apk"
                signed_apk = work_dir / "signed.apk"
                _run(
                    [
                        settings.ANDROID_AAPT2_BIN,
                        "link",
                        "-o",
                        str(unaligned_apk),
                        "-I",
                        settings.ANDROID_JAR_PATH,
                        "--manifest",
                        str(manifest_path),
                        str(compiled_zip),
                    ],
                    work_dir,
                    secrets_list=secrets_list,
                )
                _run(
                    [
                        settings.ANDROID_ZIPALIGN_BIN,
                        "-p",
                        "4",
                        str(unaligned_apk),
                        str(aligned_apk),
                    ],
                    work_dir,
                    secrets_list=secrets_list,
                )
                _run(
                    [
                        settings.ANDROID_APKSIGNER_BIN,
                        "sign",
                        "--ks",
                        str(ks_path),
                        "--ks-key-alias",
                        alias,
                        "--ks-pass",
                        "env:COOWATCH_KS_PASS",
                        "--key-pass",
                        "env:COOWATCH_KEY_PASS",
                        "--out",
                        str(signed_apk),
                        str(aligned_apk),
                    ],
                    work_dir,
                    env_extra=sign_env,
                    secrets_list=secrets_list,
                )
                validation_apk = signed_apk
                output_artifact = signed_apk
            else:
                base_apk = work_dir / "base.apk"
                base_zip = work_dir / "base.zip"
                unsigned_aab = work_dir / "unsigned.aab"
                signed_aab = work_dir / "signed.aab"
                _run(
                    [
                        settings.ANDROID_AAPT2_BIN,
                        "link",
                        "--proto-format",
                        "-o",
                        str(base_apk),
                        "-I",
                        settings.ANDROID_JAR_PATH,
                        "--manifest",
                        str(manifest_path),
                        str(compiled_zip),
                    ],
                    work_dir,
                    secrets_list=secrets_list,
                )
                _package_bundle_module(base_apk, base_zip)
                _run(
                    [
                        "java",
                        f"-Xmx{settings.COMPILER_JAVA_XMX}",
                        "-jar",
                        settings.ANDROID_BUNDLETOOL_JAR,
                        "build-bundle",
                        f"--modules={base_zip}",
                        f"--output={unsigned_aab}",
                    ],
                    work_dir,
                    secrets_list=secrets_list,
                )
                shutil.copyfile(unsigned_aab, signed_aab)
                _run(
                    [
                        settings.ANDROID_JARSIGNER_BIN,
                        "-keystore",
                        str(ks_path),
                        "-storepass:env",
                        "COOWATCH_KS_PASS",
                        "-keypass:env",
                        "COOWATCH_KEY_PASS",
                        str(signed_aab),
                        alias,
                    ],
                    work_dir,
                    env_extra=sign_env,
                    secrets_list=secrets_list,
                )
                comp_unaligned = work_dir / "companion-unaligned.apk"
                comp_aligned = work_dir / "companion-aligned.apk"
                comp_signed = work_dir / "companion-signed.apk"
                _run(
                    [
                        settings.ANDROID_AAPT2_BIN,
                        "link",
                        "-o",
                        str(comp_unaligned),
                        "-I",
                        settings.ANDROID_JAR_PATH,
                        "--manifest",
                        str(manifest_path),
                        str(compiled_zip),
                    ],
                    work_dir,
                    secrets_list=secrets_list,
                )
                _run(
                    [
                        settings.ANDROID_ZIPALIGN_BIN,
                        "-p",
                        "4",
                        str(comp_unaligned),
                        str(comp_aligned),
                    ],
                    work_dir,
                    secrets_list=secrets_list,
                )
                _run(
                    [
                        settings.ANDROID_APKSIGNER_BIN,
                        "sign",
                        "--ks",
                        str(ks_path),
                        "--ks-key-alias",
                        alias,
                        "--ks-pass",
                        "env:COOWATCH_KS_PASS",
                        "--key-pass",
                        "env:COOWATCH_KEY_PASS",
                        "--out",
                        str(comp_signed),
                        str(comp_aligned),
                    ],
                    work_dir,
                    env_extra=sign_env,
                    secrets_list=secrets_list,
                )
                validation_apk = comp_signed
                output_artifact = signed_aab

            try:
                val_proc = _run(
                    [
                        "java",
                        f"-Xmx{settings.COMPILER_JAVA_XMX}",
                        "-jar",
                        settings.ANDROID_VALIDATOR_PUSH_JAR,
                        f"--apk_path={validation_apk}",
                        f"--package_name={settings.WEAROS_HOST_PACKAGE}",
                    ],
                    work_dir,
                    secrets_list=secrets_list,
                )
            except ToolError as exc:
                diagnostics["error"] = "validator_failed"
                diagnostics["validator_errors"] = exc.lines
                raise BuildError(
                    "validator_failed",
                    _scrub_diagnostics(diagnostics, secrets_list),
                ) from exc

            validation_token = parse_validation_token(val_proc.stdout, val_proc.stderr)
            if build.signing_mode == "platform_push" and not validation_token:
                diagnostics["error"] = "missing_validation_token"
                diagnostics["validator_errors"] = [
                    "validator-push-cli succeeded without returning a validationToken"
                ]
                raise BuildError(
                    "missing_validation_token",
                    _scrub_diagnostics(diagnostics, secrets_list),
                )
            final_bytes = output_artifact.read_bytes()
        except BuildError as exc:
            merged_diag = _scrub_diagnostics(
                {**diagnostics, **exc.diagnostics}, secrets_list
            )
            raise BuildError(exc.code, merged_diag) from exc
        finally:
            if ks_path is not None:
                ks_path.unlink(missing_ok=True)

    return package_name, _scrub_diagnostics(diagnostics, secrets_list), validation_token, final_bytes, secrets_list


def compile_wearos_push_build(build: Build) -> Build:
    if (
        build.variant.platform != "wearos"
        or build.target_format != "wearos_wff_apk"
        or build.signing_mode != "platform_push"
    ):
        raise BuildError(
            "invalid_build_configuration", {"error": "invalid_build_configuration"}
        )

    if build.pk is None:
        build.save()

    assets, license_errors = revalidate_build(build)
    if license_errors:
        diag = _scrub_diagnostics(
            {"error": "license_validation_failed", "license_errors": license_errors}
        )
        build.diagnostics = diag
        build.compiler_version = build.compiler_version or settings.COMPILER_VERSION
        build.finished_at = now()
        build.save(update_fields=["diagnostics", "compiler_version", "finished_at"])
        raise BuildError("license_validation_failed", diag)

    try:
        package_name, diagnostics, validation_token, final_bytes, secrets_list = (
            _compile_wearos_artifact(build, assets)
        )
    except BuildError as exc:
        clean_diag = _scrub_diagnostics(exc.diagnostics)
        build.diagnostics = clean_diag
        build.compiler_version = build.compiler_version or settings.COMPILER_VERSION
        build.finished_at = now()
        build.save(update_fields=["diagnostics", "compiler_version", "finished_at"])
        raise BuildError(exc.code, clean_diag) from exc

    storage_key = f"private/builds/{build.public_id.hex}/{uuid.uuid4().hex}"
    storage.put(storage_key, final_bytes)
    cleanup_storage = True
    try:
        with transaction.atomic():
            asset = Asset.objects.create(
                project=build.project,
                author=build.author,
                kind="wearos",
                state="ready",
                size=len(final_bytes),
                object_key=storage_key,
                digest=sha(final_bytes),
            )
            build.package_name = package_name
            build.artifact = asset
            build.validation_token = validation_token
            build.diagnostics = _scrub_diagnostics(diagnostics, secrets_list)
            build.compiler_version = build.compiler_version or settings.COMPILER_VERSION
            build.finished_at = now()
            build.save(
                update_fields=[
                    "package_name",
                    "artifact",
                    "validation_token",
                    "diagnostics",
                    "compiler_version",
                    "finished_at",
                ]
            )
            cleanup_storage = False
    finally:
        if cleanup_storage:
            storage.remove(storage_key)
    return build


def execute_build_task(job):
    build = Build.objects.select_related(
        "project", "variant", "revision", "author"
    ).get(task=job)

    platform = build.variant.platform
    if not (
        (platform == "wearos" and build.target_format.startswith("wearos_"))
        or (platform == "garmin" and build.target_format.startswith("garmin_"))
    ):
        return _fail_build(
            job,
            build,
            {"error": "unsupported_platform", "platform": platform},
            "unsupported_platform",
        )

    if platform == "garmin":
        if build.signing_mode == "platform_push":
            return _fail_build(
                job,
                build,
                {"error": "invalid_signing_mode"},
                "invalid_signing_mode",
            )
        if build.target_format == "garmin_prg" and (
            build.signing_mode != "debug" or build.register_release
        ):
            return _fail_build(
                job,
                build,
                {"error": "invalid_build_configuration"},
                "invalid_build_configuration",
            )

    assets, license_errors = revalidate_build(build)
    if license_errors:
        return _fail_build(
            job,
            build,
            {"error": "license_validation_failed", "license_errors": license_errors},
            "license_validation_failed",
        )

    if build.register_release and Release.objects.filter(
        project=build.project,
        platform=build.variant.platform,
        version=build.version_name,
    ).exists():
        return _fail_build(
            job,
            build,
            {
                "error": "release_conflict",
                "release_error": "Release version already exists",
            },
            "release_conflict",
        )

    package_name = build.package_name or sanitize_package_name(build.project)
    build.package_name = package_name

    diagnostics = {}
    ks_path = None
    secrets_list = ()
    validation_token = ""

    if platform == "garmin":
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            work_dir = tmp_path / "out"
            work_dir.mkdir(parents=True, exist_ok=True)
            try:
                project_dir = tmp_path / "ciq"
                project_dir.mkdir(parents=True, exist_ok=True)
                garmin_emitter = (
                    GarminCiqEmitterV3()
                    if build.revision.cff.get("schemaVersion") == 3
                    else GarminCiqEmitter()
                )
                diagnostics = garmin_emitter.emit(
                    build, build.revision, assets, project_dir
                )
                ks_path, key_b64 = _prepare_garmin_key(build.signing_mode, tmp_path)
                secrets_list = tuple(s for s in (key_b64, key_b64.strip()) if s)
                jungle_path = project_dir / "monkey.jungle"
                if build.target_format == "garmin_prg":
                    device_id = (build.target_devices or ["fenix847mm"])[0]
                    output_artifact = work_dir / "watchface.prg"
                    argv = [
                        "java",
                        f"-Xmx{settings.COMPILER_JAVA_XMX}",
                        "-jar",
                        settings.GARMIN_MONKEYBRAINS_JAR,
                        "-o",
                        str(output_artifact),
                        "-f",
                        str(jungle_path),
                        "-d",
                        device_id,
                        "-y",
                        str(ks_path),
                        "-w",
                    ]
                else:
                    output_artifact = work_dir / "watchface.iq"
                    argv = [
                        "java",
                        f"-Xmx{settings.COMPILER_JAVA_XMX}",
                        "-jar",
                        settings.GARMIN_MONKEYBRAINS_JAR,
                        "-e",
                        "-o",
                        str(output_artifact),
                        "-f",
                        str(jungle_path),
                        "-y",
                        str(ks_path),
                        "-w",
                    ]
                _run(argv, work_dir, secrets_list=secrets_list)
                final_bytes = output_artifact.read_bytes()
            except BuildError as exc:
                merged_diag = {**diagnostics, **exc.diagnostics}
                return _fail_build(
                    job, build, merged_diag, exc.code, secrets_list=secrets_list
                )
            finally:
                if ks_path is not None:
                    ks_path.unlink(missing_ok=True)
    else:
        try:
            package_name, diagnostics, validation_token, final_bytes, secrets_list = (
                _compile_wearos_artifact(build, assets)
            )
        except BuildError as exc:
            return _fail_build(
                job, build, exc.diagnostics, exc.code, secrets_list=secrets_list
            )

    clean_diag = _scrub_diagnostics(diagnostics, secrets_list)
    storage_key = f"private/builds/{build.public_id.hex}/{uuid.uuid4().hex}"
    storage.put(storage_key, final_bytes)
    cleanup_storage = True
    try:
        with transaction.atomic():
            current = (
                Task.objects.select_for_update()
                .filter(pk=job.pk, state="running", lease=job.lease, due__gt=now())
                .first()
            )
            if not current:
                return "failed", {"error": "compile_lease_expired"}
            try:
                with transaction.atomic():
                    asset = Asset.objects.create(
                        project=build.project,
                        author=build.author,
                        kind=platform,
                        state="ready",
                        size=len(final_bytes),
                        object_key=storage_key,
                        digest=sha(final_bytes),
                    )
                    release = None
                    should_register = build.register_release and (
                        (
                            platform == "wearos"
                            and build.signing_mode in ("platform_store", "platform_push")
                        )
                        or (
                            platform == "garmin"
                            and build.signing_mode == "platform_store"
                        )
                    )
                    if should_register:
                        release = Release.objects.create(
                            project=build.project,
                            revision=build.revision,
                            platform=platform,
                            artifact=asset,
                            author=build.author,
                            name=build.project.name,
                            version=build.version_name,
                            publisher="Coowatch",
                            region=build.target_region or "GLOBAL",
                        )
            except IntegrityError:
                clean_diag["error"] = "release_conflict"
                clean_diag["release_error"] = "Release version already exists"
                build.diagnostics = clean_diag
                build.compiler_version = (
                    build.compiler_version or settings.COMPILER_VERSION
                )
                build.finished_at = now()
                build.save(
                    update_fields=["diagnostics", "compiler_version", "finished_at"]
                )
                current.state = "failed"
                current.result = {"error": "release_conflict"}
                current.lease = None
                current.save(update_fields=["state", "result", "lease"])
                return "failed", {"error": "release_conflict"}

            build.package_name = package_name
            build.artifact = asset
            build.release = release
            build.validation_token = validation_token
            build.diagnostics = clean_diag
            build.compiler_version = (
                build.compiler_version or settings.COMPILER_VERSION
            )
            build.finished_at = now()
            build.save(
                update_fields=[
                    "package_name",
                    "artifact",
                    "release",
                    "validation_token",
                    "diagnostics",
                    "compiler_version",
                    "finished_at",
                ]
            )
            result = {
                "build": uid(build),
                "artifact": uid(build.artifact),
                "release": uid(build.release),
                "validation_token": bool(validation_token),
            }
            current.state = "done"
            current.result = result
            current.lease = None
            current.save(update_fields=["state", "result", "lease"])
            cleanup_storage = False
    finally:
        if cleanup_storage:
            storage.remove(storage_key)

    return "done", result


def enqueue_catalog_recompilation(
    target_version=None,
    project_id=None,
    dry_run=False,
    actor=None,
):
    from apps.catalog.models import Submission
    from apps.catalog.publishing import eligible

    resolved_version = (
        str(target_version).strip()
        if target_version is not None and str(target_version).strip()
        else settings.COMPILER_VERSION
    )

    subs = (
        Submission.objects.filter(
            state="live",
            end__isnull=True,
            listing__live_id=F("pk"),
            publisher__platform="wearos",
        )
        .select_related(
            "listing__variant__project",
            "snapshot__inspection__revision__variant__project",
            "snapshot__inspection__release__artifact",
            "publisher__project",
            "publisher__user",
        )
        .order_by("id")
    )
    if project_id is not None:
        proj_uuid = (
            project_id
            if isinstance(project_id, uuid.UUID)
            else uuid.UUID(str(project_id))
        )
        subs = subs.filter(publisher__project__public_id=proj_uuid)

    scanned = 0
    up_to_date = 0
    already_queued = 0
    enqueued_items = []
    skipped_items = []

    for sub in subs:
        scanned += 1
        if not eligible(sub.snapshot, sub.publisher):
            skipped_items.append(
                {
                    "submission_id": uid(sub),
                    "reason": "ineligible",
                }
            )
            continue

        listing = sub.listing
        variant = listing.variant
        project = variant.project
        revision = sub.snapshot.inspection.revision
        region = (listing.region or "GLOBAL").strip() or "GLOBAL"

        has_current = (
            Build.objects.filter(
                project=project,
                variant=variant,
                revision=revision,
                target_format="wearos_wff_apk",
                signing_mode="platform_push",
                compiler_version=resolved_version,
                artifact__state="ready",
            )
            .filter(
                Q(task__isnull=True, finished_at__isnull=False) | Q(task__state="done")
            )
            .exclude(validation_token="")
            .exists()
        )
        if has_current:
            up_to_date += 1
            continue

        in_flight = Build.objects.filter(
            project=project,
            variant=variant,
            revision=revision,
            target_format="wearos_wff_apk",
            signing_mode="platform_push",
            compiler_version=resolved_version,
            task__state__in=("queued", "running"),
        ).exists()
        if in_flight:
            already_queued += 1
            continue

        _, license_errors = check_build_licenses(
            variant,
            revision,
            "platform_push",
            target_region=region,
            check_region=True,
        )
        if license_errors:
            skipped_items.append(
                {
                    "submission_id": uid(sub),
                    "reason": "license_validation_failed",
                    "errors": license_errors,
                }
            )
            continue

        existing_pkg = (
            Build.objects.filter(
                project=project,
                variant=variant,
                target_format="wearos_wff_apk",
            )
            .exclude(package_name="")
            .order_by("-id")
            .values_list("package_name", flat=True)
            .first()
        )
        package_name = existing_pkg or sanitize_package_name(project)
        max_vc = (
            Build.objects.filter(project=project, variant=variant).aggregate(
                m=Max("version_code")
            )["m"]
            or 0
        )
        version_code = max_vc + 1
        version_name = sub.snapshot.inspection.release.version or f"1.0.{revision.seq}"
        build_author = (
            actor
            if actor is not None and getattr(actor, "is_authenticated", True)
            else sub.publisher.user
        )

        if dry_run:
            enqueued_items.append(
                {
                    "build_id": None,
                    "task_id": None,
                    "submission_id": uid(sub),
                    "project_id": uid(project),
                    "revision_id": uid(revision),
                    "target_region": region,
                    "package_name": package_name,
                    "version_name": version_name,
                    "version_code": version_code,
                    "compiler_version": resolved_version,
                }
            )
            continue

        with transaction.atomic():
            # Lock the Variant row first so READ COMMITTED transactions cannot
            # enqueue duplicate (revision, target_version) builds or collide on version_code.
            Variant.objects.select_for_update().get(pk=variant.pk)
            has_current_locked = (
                Build.objects.filter(
                    project=project,
                    variant=variant,
                    revision=revision,
                    target_format="wearos_wff_apk",
                    signing_mode="platform_push",
                    compiler_version=resolved_version,
                    artifact__state="ready",
                )
                .filter(
                    Q(task__isnull=True, finished_at__isnull=False)
                    | Q(task__state="done")
                )
                .exclude(validation_token="")
                .exists()
            )
            if has_current_locked:
                up_to_date += 1
                continue

            in_flight_locked = (
                Build.objects.filter(
                    project=project,
                    variant=variant,
                    revision=revision,
                    target_format="wearos_wff_apk",
                    signing_mode="platform_push",
                    compiler_version=resolved_version,
                    task__state__in=("queued", "running"),
                ).exists()
            )
            if in_flight_locked:
                already_queued += 1
                continue

            max_vc_locked = (
                Build.objects.filter(project=project, variant=variant).aggregate(
                    m=Max("version_code")
                )["m"]
                or 0
            )
            version_code = max_vc_locked + 1

            task = Task.objects.create(
                project=project,
                author=build_author,
                kind="compile",
                payload={
                    "revision": uid(revision),
                    "target_format": "wearos_wff_apk",
                    "signing_mode": "platform_push",
                    "version_name": version_name,
                    "version_code": version_code,
                    "target_region": region,
                    "compiler_version": resolved_version,
                    "catalog_recompilation": True,
                    "submission": uid(sub),
                },
            )
            build = Build.objects.create(
                project=project,
                author=build_author,
                variant=variant,
                revision=revision,
                task=task,
                target_format="wearos_wff_apk",
                signing_mode="platform_push",
                target_devices=["wearos-round-450"],
                target_region=region,
                package_name=package_name,
                version_name=version_name,
                version_code=version_code,
                register_release=False,
                compiler_version=resolved_version,
            )
            enqueued_items.append(
                {
                    "build_id": uid(build),
                    "task_id": uid(task),
                    "submission_id": uid(sub),
                    "project_id": uid(project),
                    "revision_id": uid(revision),
                    "target_region": region,
                    "package_name": package_name,
                    "version_name": version_name,
                    "version_code": version_code,
                    "compiler_version": resolved_version,
                }
            )

    return {
        "target_version": resolved_version,
        "dry_run": dry_run,
        "scanned": scanned,
        "up_to_date": up_to_date,
        "already_queued": already_queued,
        "enqueued": len(enqueued_items),
        "skipped": len(skipped_items),
        "builds": enqueued_items,
        "skipped_items": skipped_items,
    }
