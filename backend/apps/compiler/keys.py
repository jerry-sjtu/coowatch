import base64
import hashlib
import inspect
import os
import threading
import time

from django.conf import settings
from django.utils.module_loading import import_string

from .wearos import BuildError

WEAROS_DEBUG_SECRET_NAMES = (
    "WEAROS_DEBUG_KEYSTORE_B64",
    "WEAROS_DEBUG_KEYSTORE_PASS",
    "WEAROS_DEBUG_KEY_ALIAS",
    "WEAROS_DEBUG_KEY_PASS",
)

WEAROS_STORE_SECRET_NAMES = (
    "WEAROS_STORE_KEYSTORE_B64",
    "WEAROS_STORE_KEYSTORE_PASS",
    "WEAROS_STORE_KEY_ALIAS",
    "WEAROS_STORE_KEY_PASS",
)

WEAROS_PUSH_SECRET_NAMES = (
    "WEAROS_PUSH_WF_KEYSTORE_B64",
    "WEAROS_PUSH_WF_KEYSTORE_PASS",
    "WEAROS_PUSH_WF_KEY_ALIAS",
    "WEAROS_PUSH_WF_KEY_PASS",
)

GARMIN_DEBUG_SECRET_NAMES = ("GARMIN_DEBUG_KEY_DER_B64",)
GARMIN_STORE_SECRET_NAMES = ("GARMIN_DEVELOPER_KEY_DER_B64",)

PRODUCTION_KEY_MATERIAL_NAMES = (
    "WEAROS_PUSH_WF_KEYSTORE_B64",
    "WEAROS_STORE_KEYSTORE_B64",
    "GARMIN_DEVELOPER_KEY_DER_B64",
)

ALL_SIGNING_SECRET_NAMES = (
    *WEAROS_DEBUG_SECRET_NAMES,
    *WEAROS_STORE_SECRET_NAMES,
    *WEAROS_PUSH_SECRET_NAMES,
    *GARMIN_DEBUG_SECRET_NAMES,
    *GARMIN_STORE_SECRET_NAMES,
)


def _read_setting_or_env(name: str) -> str:
    val = getattr(settings, name, None)
    if isinstance(val, str):
        return val
    if val is not None:
        return str(val)
    return os.environ.get(name, "")


def _read_ciphertext_b64(name: str) -> str:
    candidates = [f"{name}_KMS_CIPHERTEXT_B64"]
    if name.endswith("_B64"):
        candidates.append(f"{name[:-4]}_KMS_CIPHERTEXT_B64")
    for env_name in candidates:
        val = _read_setting_or_env(env_name)
        if val:
            return val
    return ""


def _coerce_plaintext(value, name: str) -> str:
    if isinstance(value, dict) and "Plaintext" in value:
        value = value["Plaintext"]
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray)):
        try:
            return bytes(value).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise BuildError(
                "signing_secret_resolution_failed",
                {"error": "signing_secret_resolution_failed", "secret": name},
            ) from exc
    return str(value)


def _decrypt_with_kms(name: str, ciphertext_b64: str) -> str:
    try:
        raw_cipher = base64.b64decode(ciphertext_b64.strip(), validate=True)
    except Exception as exc:
        raise BuildError(
            "signing_secret_resolution_failed",
            {"error": "signing_secret_resolution_failed", "secret": name},
        ) from exc

    provider_path = (_read_setting_or_env("SIGNING_SECRET_PROVIDER") or "").strip()
    if provider_path:
        try:
            provider = import_string(provider_path)
            if isinstance(provider, type):
                provider = provider()
            if hasattr(provider, "decrypt"):
                res = provider.decrypt(CiphertextBlob=raw_cipher)
            elif hasattr(provider, "resolve"):
                res = provider.resolve(name)
            elif callable(provider):
                params = list(inspect.signature(provider).parameters.values())
                positional = [
                    p
                    for p in params
                    if p.kind
                    in (
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    )
                ]
                if len(positional) == 0:
                    client = provider()
                    res = client.decrypt(CiphertextBlob=raw_cipher)
                elif len(positional) >= 2:
                    res = provider(name, ciphertext_b64)
                elif positional[0].name in ("name", "secret_name", "key"):
                    res = provider(name)
                else:
                    res = provider(ciphertext_b64)
            else:
                raise TypeError("Unsupported SIGNING_SECRET_PROVIDER")
            return _coerce_plaintext(res, name)
        except BuildError:
            raise
        except Exception as exc:
            raise BuildError(
                "signing_secret_resolution_failed",
                {"error": "signing_secret_resolution_failed", "secret": name},
            ) from exc

    try:
        import boto3

        region = _read_setting_or_env("AWS_DEFAULT_REGION") or os.environ.get(
            "AWS_REGION"
        )
        client = (
            boto3.client("kms", region_name=region)
            if region
            else boto3.client("kms")
        )
        resp = client.decrypt(CiphertextBlob=raw_cipher)
        return _coerce_plaintext(resp, name)
    except BuildError:
        raise
    except Exception as exc:
        raise BuildError(
            "signing_secret_resolution_failed",
            {"error": "signing_secret_resolution_failed", "secret": name},
        ) from exc


def _resolve_via_provider_without_ciphertext(name: str) -> str:
    provider_path = (_read_setting_or_env("SIGNING_SECRET_PROVIDER") or "").strip()
    if not provider_path:
        return ""
    try:
        provider = import_string(provider_path)
        if isinstance(provider, type):
            provider = provider()
        if hasattr(provider, "resolve"):
            return _coerce_plaintext(provider.resolve(name), name)
        if callable(provider):
            params = list(inspect.signature(provider).parameters.values())
            positional = [
                p
                for p in params
                if p.kind
                in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                )
            ]
            if len(positional) == 1 and positional[0].name in (
                "name",
                "secret_name",
                "key",
            ):
                return _coerce_plaintext(provider(name), name)
        return ""
    except BuildError:
        raise
    except Exception as exc:
        raise BuildError(
            "signing_secret_resolution_failed",
            {"error": "signing_secret_resolution_failed", "secret": name},
        ) from exc


def resolve_signing_secret(name: str) -> str:
    backend = (_read_setting_or_env("SIGNING_SECRET_BACKEND") or "env").strip().lower()
    if backend == "env":
        return _read_setting_or_env(name)
    if backend == "kms":
        ciphertext_b64 = _read_ciphertext_b64(name)
        if ciphertext_b64:
            return _decrypt_with_kms(name, ciphertext_b64)
        via_provider = _resolve_via_provider_without_ciphertext(name)
        if via_provider:
            return via_provider
        return ""
    raise BuildError(
        "invalid_signing_secret_backend",
        {"error": "invalid_signing_secret_backend", "backend": backend},
    )


def _key_material_digest(b64_value: str) -> str:
    cleaned = "".join((b64_value or "").split())
    if not cleaned:
        return ""
    try:
        raw = base64.b64decode(cleaned, validate=True)
    except Exception as exc:
        raise BuildError(
            "invalid_keystore_encoding",
            {"error": "invalid_keystore_encoding"},
        ) from exc
    return hashlib.sha256(raw).hexdigest()


def enforce_key_separation() -> dict[str, str]:
    seen_digests: dict[str, str] = {}
    resolved_digests: dict[str, str] = {}
    for key_name in (*PRODUCTION_KEY_MATERIAL_NAMES, "WEAROS_DEBUG_KEYSTORE_B64", "GARMIN_DEBUG_KEY_DER_B64"):
        val = resolve_signing_secret(key_name)
        if not val or not val.strip():
            continue
        is_prod = key_name in PRODUCTION_KEY_MATERIAL_NAMES
        if is_prod:
            digest = _key_material_digest(val)
        else:
            try:
                digest = _key_material_digest(val)
            except BuildError:
                continue
        if not digest:
            continue
        if digest in seen_digests:
            other = seen_digests[digest]
            if is_prod or other in PRODUCTION_KEY_MATERIAL_NAMES:
                raise BuildError(
                    "keystore_separation_violation",
                    {
                        "error": "keystore_separation_violation",
                        "conflicting_keys": sorted([other, key_name]),
                    },
                )
        seen_digests[digest] = key_name
        if is_prod:
            resolved_digests[key_name] = digest
    return resolved_digests


def resolve_wearos_signing_material(signing_mode: str) -> tuple[str, str, str, str]:
    if signing_mode == "platform_store":
        enforce_key_separation()
        b64 = resolve_signing_secret("WEAROS_STORE_KEYSTORE_B64")
        ks_pass = resolve_signing_secret("WEAROS_STORE_KEYSTORE_PASS")
        alias = resolve_signing_secret("WEAROS_STORE_KEY_ALIAS")
        key_pass = resolve_signing_secret("WEAROS_STORE_KEY_PASS") or ks_pass
        if not (b64 and ks_pass and alias):
            raise BuildError(
                "missing_platform_store_keystore",
                {"error": "missing_platform_store_keystore"},
            )
        return b64, ks_pass, alias, key_pass

    if signing_mode == "platform_push":
        enforce_key_separation()
        b64 = resolve_signing_secret("WEAROS_PUSH_WF_KEYSTORE_B64")
        ks_pass = resolve_signing_secret("WEAROS_PUSH_WF_KEYSTORE_PASS")
        alias = resolve_signing_secret("WEAROS_PUSH_WF_KEY_ALIAS")
        key_pass = resolve_signing_secret("WEAROS_PUSH_WF_KEY_PASS") or ks_pass
        if not (b64 and ks_pass and alias):
            raise BuildError(
                "missing_platform_push_keystore",
                {"error": "missing_platform_push_keystore"},
            )
        return b64, ks_pass, alias, key_pass

    if signing_mode == "debug":
        b64 = resolve_signing_secret("WEAROS_DEBUG_KEYSTORE_B64")
        if not b64:
            return "", "", "", ""
        ks_pass = resolve_signing_secret("WEAROS_DEBUG_KEYSTORE_PASS")
        alias = resolve_signing_secret("WEAROS_DEBUG_KEY_ALIAS")
        key_pass = resolve_signing_secret("WEAROS_DEBUG_KEY_PASS") or ks_pass
        if not (ks_pass and alias):
            raise BuildError(
                "invalid_debug_keystore_config",
                {"error": "invalid_debug_keystore_config"},
            )
        return b64, ks_pass, alias, key_pass

    raise BuildError("invalid_signing_mode", {"error": "invalid_signing_mode"})


def resolve_garmin_signing_material(signing_mode: str) -> str:
    if signing_mode == "platform_store":
        enforce_key_separation()
        b64 = resolve_signing_secret("GARMIN_DEVELOPER_KEY_DER_B64")
        if not b64:
            raise BuildError(
                "missing_garmin_developer_key",
                {"error": "missing_garmin_developer_key"},
            )
        return b64

    if signing_mode == "debug":
        return resolve_signing_secret("GARMIN_DEBUG_KEY_DER_B64")

    raise BuildError("invalid_signing_mode", {"error": "invalid_signing_mode"})


_ALL_SECRETS_CACHE_LOCK = threading.Lock()
_ALL_SECRETS_CACHE: dict[tuple, tuple[float, tuple[str, ...]]] = {}
_ALL_SECRETS_TTL_SECONDS = 30.0


def _all_secrets_cache_key() -> tuple:
    backend = (_read_setting_or_env("SIGNING_SECRET_BACKEND") or "env").strip().lower()
    provider_path = (_read_setting_or_env("SIGNING_SECRET_PROVIDER") or "").strip()
    raw_items = tuple(
        (name, _read_setting_or_env(name), _read_ciphertext_b64(name))
        for name in ALL_SIGNING_SECRET_NAMES
    )
    return (backend, provider_path, raw_items)


def all_configured_signing_secrets() -> tuple[str, ...]:
    cache_key = _all_secrets_cache_key()
    now_mono = time.monotonic()
    with _ALL_SECRETS_CACHE_LOCK:
        cached = _ALL_SECRETS_CACHE.get(cache_key)
        if cached and now_mono - cached[0] < _ALL_SECRETS_TTL_SECONDS:
            return cached[1]

    collected: set[str] = set()
    backend = cache_key[0]
    provider_path = cache_key[1]
    for name, raw_env, cipher in cache_key[2]:
        if raw_env and len(raw_env) >= 4:
            collected.add(raw_env)
            if raw_env.strip() and len(raw_env.strip()) >= 4:
                collected.add(raw_env.strip())
        if cipher and len(cipher) >= 4:
            collected.add(cipher)
        if backend == "kms" and (cipher or provider_path):
            try:
                resolved = resolve_signing_secret(name)
            except Exception:
                resolved = ""
            if resolved and len(resolved) >= 4:
                collected.add(resolved)
                if resolved.strip() and len(resolved.strip()) >= 4:
                    collected.add(resolved.strip())
    result = tuple(sorted(collected, key=len, reverse=True))
    with _ALL_SECRETS_CACHE_LOCK:
        if len(_ALL_SECRETS_CACHE) >= 32:
            _ALL_SECRETS_CACHE.clear()
        _ALL_SECRETS_CACHE[cache_key] = (now_mono, result)
    return result
