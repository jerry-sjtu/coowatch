import hashlib
import io
import logging
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
import zlib
from datetime import timedelta

from botocore.exceptions import BotoCoreError, ClientError
from django.db import transaction
from django.utils.timezone import now
from PIL import Image, ImageFont, ImageOps

from . import storage
from .models import Asset, Verification

MAX_SIZE = 32 * 1024 * 1024
MAX_FONT_SIZE = 4 * 1024 * 1024
MAX_SVG_SIZE = 512 * 1024
MAX_ARCHIVE_FILES = 2048
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
ARCHIVE_CHUNK_SIZE = 64 * 1024
logger = logging.getLogger(__name__)

_SVG_ALLOWED_TAGS = frozenset(
    {
        "svg",
        "g",
        "path",
        "rect",
        "circle",
        "ellipse",
        "line",
        "polyline",
        "polygon",
        "defs",
        "lineargradient",
        "radialgradient",
        "stop",
        "clippath",
    }
)
_SVG_UNSAFE_RE = re.compile(
    rb"<!(?:DOCTYPE|ENTITY)|<\s*script\b|<\s*foreignObject\b|javascript\s*:|data\s*:|xlink:href\s*=\s*['\"]\s*https?:",
    re.IGNORECASE,
)


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def verify_svg(data: bytes) -> bytes:
    if not data or len(data) > MAX_SVG_SIZE:
        raise ValueError("invalid_svg")
    if _SVG_UNSAFE_RE.search(data):
        raise ValueError("unsafe_svg")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError("invalid_svg") from exc
    if _strip_ns(root.tag) != "svg":
        raise ValueError("invalid_svg")
    for elem in root.iter():
        tag = _strip_ns(elem.tag)
        if tag not in _SVG_ALLOWED_TAGS:
            raise ValueError("unsafe_svg")
        for attr, val in list(elem.attrib.items()):
            lname = _strip_ns(attr)
            if lname.startswith("on"):
                raise ValueError("unsafe_svg")
            if lname in ("href", "src") and not str(val).strip().startswith("#"):
                raise ValueError("unsafe_svg")
            if "javascript:" in str(val).lower():
                raise ValueError("unsafe_svg")
    return ET.tostring(root, encoding="utf-8", xml_declaration=False)


def verify_font(data: bytes) -> bytes:
    if not data or len(data) > MAX_FONT_SIZE:
        raise ValueError("invalid_font")
    magic = data[:4]
    if magic not in (b"\x00\x01\x00\x00", b"OTTO", b"true", b"ttcf"):
        raise ValueError("invalid_font")
    try:
        ImageFont.truetype(io.BytesIO(data), size=24)
    except OSError as exc:
        raise ValueError("invalid_font") from exc
    return data


def verify(kind, data):
    if kind == "svg":
        return verify_svg(data)
    if kind == "font":
        return verify_font(data)
    if kind in ("photo", "artwork", "preview"):
        try:
            with Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as image:
                if image.width * image.height > 24000000 or getattr(
                    image, "is_animated", False
                ):
                    raise ValueError
                if kind != "photo":
                    clean = ImageOps.exif_transpose(image).convert("RGBA")
                    clean.info.clear()
                    result = io.BytesIO()
                    clean.save(result, "PNG")
                    if result.tell() > MAX_SIZE:
                        raise ValueError
                    return result.getvalue()
                image = ImageOps.exif_transpose(image).convert("RGB")
                image.thumbnail((3000, 3000))
                image.info.clear()
                out = io.BytesIO()
                image.save(out, "JPEG", quality=92)
                return out.getvalue()
        except (Image.DecompressionBombError, OSError, SyntaxError, ValueError) as e:
            raise ValueError("invalid_photo") from e
    if kind == "garmin" and not data.startswith(b"PK\x03\x04"):
        if (
            len(data) >= 16
            and len(data) <= MAX_SIZE
            and data[:4] == b"\xd0\x00\xd0\x00"
        ):
            return data
        raise ValueError("invalid_package")
    # Inspect a bounded archive in memory. Never extract user-controlled paths.
    try:
        if not data.startswith(b"PK\x03\x04"):
            raise ValueError("invalid_archive")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            files = archive.infolist()
            if (
                len(files) > MAX_ARCHIVE_FILES
                or sum(f.file_size for f in files) > MAX_ARCHIVE_BYTES
            ):
                raise ValueError("archive_limits")
            names = {f.filename.lower() for f in files if not f.is_dir()}
            if kind == "wearos":
                apk_ok = {"androidmanifest.xml", "res/raw/watchface.xml"} <= names
                aab_ok = {
                    "base/manifest/androidmanifest.xml",
                    "base/res/raw/watchface.xml",
                } <= names
                if not (apk_ok or aab_ok):
                    raise ValueError("invalid_package")
            elif kind == "garmin":
                if "manifest.xml" not in names:
                    raise ValueError("invalid_package")
            else:
                marker = {"huawei": "description.xml", "apple": "face.json"}[kind]
                if marker not in names:
                    raise ValueError("invalid_package")
            total = 0
            for info in files:
                if info.is_dir():
                    continue
                with archive.open(info) as member:
                    while chunk := member.read(ARCHIVE_CHUNK_SIZE):
                        total += len(chunk)
                        if total > MAX_ARCHIVE_BYTES:
                            raise ValueError("archive_limits")
    except (
        zipfile.BadZipFile,
        RuntimeError,
        NotImplementedError,
        EOFError,
        zlib.error,
    ) as e:
        raise ValueError("invalid_archive") from e
    return data


@transaction.atomic
def claim():
    job = (
        Verification.objects.select_for_update(skip_locked=True)
        .filter(run_after__lte=now())
        .order_by("run_after", "id")
        .first()
    )
    if not job:
        return
    job.attempts += 1
    job.lease = uuid.uuid4()
    job.run_after = now() + timedelta(minutes=3)
    job.save()
    return job


@transaction.atomic
def finish(job, key="", digest="", error="", retry=False):
    current = (
        Verification.objects.select_for_update()
        .filter(pk=job.pk, lease=job.lease, run_after__gt=now())
        .first()
    )
    if not current:
        return False
    if retry and current.attempts < 3:
        current.lease = None
        current.run_after = now() + timedelta(seconds=2**current.attempts)
        current.save()
        return False
    Asset.objects.filter(pk=current.asset_id).update(
        state="failed" if error else "ready",
        object_key=key,
        digest=digest,
        reason=error,
    )
    current.delete()
    return True


def process_one():
    job = claim()
    if not job:
        return False
    asset = job.asset
    key = f"private/{asset.public_id.hex}/{job.lease.hex}"
    try:
        if job.attempts > 3:
            raise ValueError("lease_expired")
        raw = storage.read(asset.staging_key, asset.size)
        if len(raw) != asset.size:
            raise ValueError("size_mismatch")
        data = verify(asset.kind, raw)
        storage.put(key, data)
    except ValueError as exc:
        complete = finish(
            job, error=str(exc)[:64] if str(exc).isidentifier() else "invalid_file"
        )
    except (OSError, BotoCoreError, ClientError) as exc:
        logger.warning("Verification %s failed: %s", job.pk, type(exc).__name__)
        complete = finish(job, error="verification_failed", retry=True)
    else:
        complete = finish(job, key, hashlib.sha256(data).hexdigest())
        if not complete:
            storage.remove(key)
    if complete:
        try:
            storage.remove(asset.staging_key)
        except (OSError, BotoCoreError, ClientError):
            logger.warning("Quarantine cleanup pending for asset %s", asset.public_id)
    return True
