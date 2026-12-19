#!/usr/bin/env bash
set -euo pipefail

PYTHON_BIN="${PYTHON_BIN:-python3}"
TOOLCHAIN_CACHE_DIR="${TOOLCHAIN_CACHE_DIR:-/var/cache/coowatch-toolchain}"
TOOLCHAIN_DIR="${TOOLCHAIN_DIR:-/opt/toolchain}"
TOOLCHAIN_R2_PREFIX="${TOOLCHAIN_R2_PREFIX:-}"
ANDROID_BUNDLETOOL_JAR="${ANDROID_BUNDLETOOL_JAR:-${TOOLCHAIN_DIR}/bundletool.jar}"
ANDROID_VALIDATOR_PUSH_JAR="${ANDROID_VALIDATOR_PUSH_JAR:-${TOOLCHAIN_DIR}/validator-push-cli.jar}"
GARMIN_ENABLED="${GARMIN_ENABLED:-0}"

WFF_TOOLS_KEY="${WFF_TOOLS_KEY:-}"
WFF_TOOLS_SHA256="${WFF_TOOLS_SHA256:-}"
CIQ_SDK_KEY="${CIQ_SDK_KEY:-}"
CIQ_SDK_SHA256="${CIQ_SDK_SHA256:-}"

_CLEANUP_PATHS=()
_ROLLBACK_DEST=""
_ROLLBACK_BACKUP=""

cleanup_all() {
  if [[ -n "${_ROLLBACK_BACKUP}" ]] && [[ -n "${_ROLLBACK_DEST}" ]] && [[ -e "${_ROLLBACK_BACKUP}" ]] && [[ ! -e "${_ROLLBACK_DEST}" ]]; then
    mv "${_ROLLBACK_BACKUP}" "${_ROLLBACK_DEST}" || true
  fi
  local p
  for p in "${_CLEANUP_PATHS[@]+"${_CLEANUP_PATHS[@]}"}"; do
    if [[ -n "${p}" ]] && [[ -e "${p}" ]]; then
      rm -rf "${p}"
    fi
  done
}
trap cleanup_all EXIT

log() {
  printf '[toolchain-sync] %s\n' "$*"
}

err() {
  printf '[toolchain-sync] ERROR: %s\n' "$*" >&2
}

validate_sha256() {
  local value="$1"
  local label="$2"
  if [[ ! "${value}" =~ ^[0-9a-fA-F]{64}$ ]]; then
    err "${label} must be a 64-character hex SHA-256 digest."
    return 1
  fi
}

baked_wff_tools_present() {
  command -v aapt2 >/dev/null 2>&1 &&
    command -v zipalign >/dev/null 2>&1 &&
    command -v apksigner >/dev/null 2>&1 &&
    [[ -f "${ANDROID_BUNDLETOOL_JAR}" ]] &&
    [[ -f "${ANDROID_VALIDATOR_PUSH_JAR}" ]]
}

sync_archive() {
  local name="$1"
  local key="$2"
  local expected_sha_raw="$3"
  local dest_dir="$4"
  local stamp_file="$5"

  validate_sha256 "${expected_sha_raw}" "${name} SHA-256"
  local expected_sha
  expected_sha="$(printf '%s' "${expected_sha_raw}" | tr '[:upper:]' '[:lower:]')"

  mkdir -p "${TOOLCHAIN_CACHE_DIR}"

  if [[ -f "${stamp_file}" ]] && [[ -d "${dest_dir}" ]]; then
    local cached_sha
    cached_sha="$(tr -d '[:space:]' < "${stamp_file}" | tr '[:upper:]' '[:lower:]')"
    if [[ "${cached_sha}" == "${expected_sha}" ]] && [[ -n "$(find "${dest_dir}" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null)" ]]; then
      log "${name}: cache hit (${expected_sha}); skipping download."
      return 0
    fi
  fi

  local missing_r2=()
  [[ -n "${S3_BUCKET:-}" ]] || missing_r2+=("S3_BUCKET")
  [[ -n "${S3_ENDPOINT:-}" ]] || missing_r2+=("S3_ENDPOINT")
  [[ -n "${AWS_ACCESS_KEY_ID:-}" ]] || missing_r2+=("AWS_ACCESS_KEY_ID")
  [[ -n "${AWS_SECRET_ACCESS_KEY:-}" ]] || missing_r2+=("AWS_SECRET_ACCESS_KEY")
  if (( ${#missing_r2[@]} > 0 )); then
    err "${name}: missing required R2 environment variable(s): ${missing_r2[*]}"
    return 1
  fi

  local pid="$$"
  local staging_dir="${TOOLCHAIN_CACHE_DIR}/.${name}.staging.${pid}"
  local tmp_archive="${TOOLCHAIN_CACHE_DIR}/.${name}.archive.${pid}"
  local stamp_tmp="${stamp_file}.tmp.${pid}"
  local backup_dir="${dest_dir}.old.${pid}"

  _CLEANUP_PATHS+=("${staging_dir}" "${tmp_archive}" "${stamp_tmp}" "${backup_dir}")
  rm -rf "${staging_dir}" "${tmp_archive}" "${stamp_tmp}" "${backup_dir}"
  mkdir -p "${staging_dir}"

  log "${name}: downloading ${key} from R2 bucket ${S3_BUCKET}..."

  "${PYTHON_BIN}" - "${key}" "${expected_sha}" "${tmp_archive}" "${staging_dir}" "${TOOLCHAIN_R2_PREFIX}" <<'PY'
import hashlib
import hmac
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import zipfile

key, expected_sha, tmp_archive, staging_dir, r2_prefix = sys.argv[1:6]

prefix = r2_prefix.strip("/")
s3_key = key if (not prefix or key.startswith(prefix + "/")) else f"{prefix}/{key.lstrip('/')}"

import boto3
try:
    from botocore.config import Config
    client_config = Config(
        signature_version="s3v4",
        connect_timeout=10,
        read_timeout=120,
        retries={"max_attempts": 3},
    )
except ImportError:
    client_config = None

client_kwargs = {
    "endpoint_url": os.environ["S3_ENDPOINT"],
    "region_name": os.environ.get("S3_REGION") or "auto",
    "aws_access_key_id": os.environ["AWS_ACCESS_KEY_ID"],
    "aws_secret_access_key": os.environ["AWS_SECRET_ACCESS_KEY"],
}
if client_config is not None:
    client_kwargs["config"] = client_config

client = boto3.client("s3", **client_kwargs)
client.download_file(os.environ["S3_BUCKET"], s3_key, tmp_archive)

hasher = hashlib.sha256()
with open(tmp_archive, "rb") as fh:
    while True:
        chunk = fh.read(65536)
        if not chunk:
            break
        hasher.update(chunk)
actual_sha = hasher.hexdigest().lower()

if not hmac.compare_digest(actual_sha, expected_sha):
    print(
        f"SHA-256 verification failed for {s3_key}: expected {expected_sha}, got {actual_sha}",
        file=sys.stderr,
    )
    sys.exit(1)


def ensure_within(root: str, target: str) -> None:
    root_real = os.path.realpath(root)
    target_real = os.path.realpath(target)
    if target_real != root_real and not target_real.startswith(root_real + os.sep):
        raise ValueError(f"Unsafe archive entry path: {target}")


def validate_rel_path(rel_path: str) -> None:
    if not rel_path or os.path.isabs(rel_path) or rel_path.startswith(("/", "\\")):
        raise ValueError(f"Absolute archive entry path rejected: {rel_path}")
    norm = os.path.normpath(rel_path)
    if norm == ".." or norm.startswith(".." + os.sep) or (".." in rel_path.replace("\\", "/").split("/")):
        raise ValueError(f"Path traversal entry rejected: {rel_path}")


def validate_tar_member(root: str, member: tarfile.TarInfo) -> None:
    validate_rel_path(member.name)
    dest = os.path.join(root, member.name)
    ensure_within(root, dest)

    if member.ischr() or member.isblk() or member.isfifo() or member.isdev():
        raise ValueError(f"Unsupported special tar member rejected: {member.name}")

    if member.issym():
        if not member.linkname or os.path.isabs(member.linkname) or member.linkname.startswith(("/", "\\")):
            raise ValueError(f"Unsafe symlink target rejected: {member.name} -> {member.linkname}")
        member_dir = os.path.dirname(member.name.rstrip("/"))
        joined_rel = os.path.normpath(os.path.join(member_dir, member.linkname))
        if joined_rel == ".." or joined_rel.startswith(".." + os.sep):
            raise ValueError(f"Symlink escapes staging root: {member.name} -> {member.linkname}")
        member_parent_real = os.path.realpath(os.path.join(root, member_dir))
        ensure_within(root, member_parent_real)
        ensure_within(root, os.path.join(member_parent_real, member.linkname))
        ensure_within(root, os.path.join(root, joined_rel))

    if member.islnk():
        if not member.linkname or os.path.isabs(member.linkname) or member.linkname.startswith(("/", "\\")):
            raise ValueError(f"Unsafe hardlink target rejected: {member.name} -> {member.linkname}")
        validate_rel_path(member.linkname)
        ensure_within(root, os.path.join(root, member.linkname))


tar_extract_kwargs = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}

lower_key = key.lower()
if lower_key.endswith((".tar.zst", ".tzst")):
    zstd_proc = subprocess.Popen(["zstd", "-dc", tmp_archive], stdout=subprocess.PIPE)
    assert zstd_proc.stdout is not None
    with tarfile.open(fileobj=zstd_proc.stdout, mode="r|") as tf:
        for member in tf:
            validate_tar_member(staging_dir, member)
            tf.extract(member, staging_dir, **tar_extract_kwargs)
    rc = zstd_proc.wait()
    if rc != 0:
        raise RuntimeError(f"zstd decompression failed with exit code {rc}")
elif lower_key.endswith(".zip"):
    with zipfile.ZipFile(tmp_archive, "r") as zf:
        for info in zf.infolist():
            validate_rel_path(info.filename)
            mode = (info.external_attr >> 16) & 0o170000
            if stat.S_ISLNK(mode):
                raise ValueError(f"Symlink entry in zip rejected: {info.filename}")
            dest = os.path.join(staging_dir, info.filename)
            ensure_within(staging_dir, dest)
            if info.is_dir():
                os.makedirs(dest, exist_ok=True)
            else:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with zf.open(info, "r") as src, open(dest, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                perm = (info.external_attr >> 16) & 0o777
                if perm:
                    os.chmod(dest, perm)
elif lower_key.endswith((".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar")):
    with tarfile.open(tmp_archive, "r:*") as tf:
        for member in tf.getmembers():
            validate_tar_member(staging_dir, member)
        tf.extractall(staging_dir, **tar_extract_kwargs)
else:
    raise ValueError(f"Unsupported toolchain archive extension for key: {key}")
PY

  mkdir -p "$(dirname "${dest_dir}")"
  if [[ -e "${dest_dir}" ]]; then
    mv "${dest_dir}" "${backup_dir}"
    _ROLLBACK_DEST="${dest_dir}"
    _ROLLBACK_BACKUP="${backup_dir}"
  fi
  if ! mv "${staging_dir}" "${dest_dir}"; then
    if [[ -n "${_ROLLBACK_BACKUP}" ]] && [[ -e "${_ROLLBACK_BACKUP}" ]] && [[ ! -e "${dest_dir}" ]]; then
      mv "${_ROLLBACK_BACKUP}" "${dest_dir}" || true
    fi
    _ROLLBACK_DEST=""
    _ROLLBACK_BACKUP=""
    err "${name}: failed to move staged toolchain into ${dest_dir}."
    return 1
  fi
  _ROLLBACK_DEST=""
  _ROLLBACK_BACKUP=""
  rm -rf "${backup_dir}"

  printf '%s\n' "${expected_sha}" > "${stamp_tmp}"
  mv "${stamp_tmp}" "${stamp_file}"
  rm -f "${tmp_archive}"

  log "${name}: verified SHA-256 and extracted atomically to ${dest_dir}."
}

sync_wff_tools() {
  if [[ -z "${WFF_TOOLS_KEY}" ]] && [[ -z "${WFF_TOOLS_SHA256}" ]]; then
    if baked_wff_tools_present; then
      log "wff-tools: WFF_TOOLS_KEY/WFF_TOOLS_SHA256 unset and baked-in tools present; skipping sync."
      return 0
    fi
    err "wff-tools: baked-in tools missing and WFF_TOOLS_KEY/WFF_TOOLS_SHA256 are unset."
    return 1
  fi

  if [[ -z "${WFF_TOOLS_KEY}" ]] || [[ -z "${WFF_TOOLS_SHA256}" ]]; then
    err "wff-tools: both WFF_TOOLS_KEY and WFF_TOOLS_SHA256 must be set together."
    return 1
  fi

  local dest_dir="${WFF_TOOLS_DEST:-${TOOLCHAIN_CACHE_DIR}/wff-tools}"
  local stamp_file="${TOOLCHAIN_CACHE_DIR}/wff-tools.sha256"
  sync_archive "wff-tools" "${WFF_TOOLS_KEY}" "${WFF_TOOLS_SHA256}" "${dest_dir}" "${stamp_file}"
}

sync_ciq_sdk() {
  if [[ -z "${CIQ_SDK_KEY}" ]] && [[ -z "${CIQ_SDK_SHA256}" ]]; then
    if [[ "${GARMIN_ENABLED}" != "1" ]]; then
      log "ciq-sdk: GARMIN_ENABLED=${GARMIN_ENABLED} and CIQ_SDK_KEY unset; skipping Garmin CIQ sync."
      return 0
    fi
    local dest_dir="${CIQ_SDK_DIR:-${TOOLCHAIN_CACHE_DIR}/ciq-sdk}"
    if [[ -f "${dest_dir}/bin/monkeybrains.jar" ]] || command -v monkeyc >/dev/null 2>&1; then
      log "ciq-sdk: Connect IQ SDK already present; skipping sync."
      return 0
    fi
    err "ciq-sdk: GARMIN_ENABLED=1 requires CIQ_SDK_KEY and CIQ_SDK_SHA256 or pre-installed Connect IQ SDK."
    return 1
  fi

  if [[ -z "${CIQ_SDK_KEY}" ]] || [[ -z "${CIQ_SDK_SHA256}" ]]; then
    err "ciq-sdk: both CIQ_SDK_KEY and CIQ_SDK_SHA256 must be set together."
    return 1
  fi

  local dest_dir="${CIQ_SDK_DIR:-${TOOLCHAIN_CACHE_DIR}/ciq-sdk}"
  local stamp_file="${TOOLCHAIN_CACHE_DIR}/ciq-sdk.sha256"
  sync_archive "ciq-sdk" "${CIQ_SDK_KEY}" "${CIQ_SDK_SHA256}" "${dest_dir}" "${stamp_file}"
  if [[ "${GARMIN_ENABLED}" == "1" ]]; then
    if [[ ! -f "${dest_dir}/bin/monkeybrains.jar" ]]; then
      err "ciq-sdk: missing ${dest_dir}/bin/monkeybrains.jar after extraction."
      return 1
    fi
    log "ciq-sdk: verified ${dest_dir}/bin/monkeybrains.jar."
  else
    log "ciq-sdk: resolved SDK path ${dest_dir}."
  fi
}

sync_wff_tools
sync_ciq_sdk
