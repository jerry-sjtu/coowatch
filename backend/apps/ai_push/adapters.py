import base64
import hashlib
import io
import math
import random
from abc import ABC, abstractmethod

import requests
from django.conf import settings
from django.utils.timezone import now
from PIL import Image, ImageColor, ImageDraw, ImageOps

from apps.assets.services import verify
from apps.studio.render import PALETTES, backdrop, png


def scrub_secret(text: str) -> str:
    if not text:
        return ""
    cleaned = str(text)
    for name in ("IMAGE_API_KEY", "PUSH_DELIVERY_API_KEY"):
        secret = getattr(settings, name, "")
        if isinstance(secret, str) and len(secret) >= 4 and secret in cleaned:
            cleaned = cleaned.replace(secret, "***")
    return cleaned


class AiImageError(Exception):
    def __init__(self, code: str, detail: str = ""):
        clean_detail = scrub_secret(detail or code)
        super().__init__(clean_detail)
        self.code = code
        self.detail = clean_detail


class PushDeliveryError(Exception):
    def __init__(self, code: str, detail: str = ""):
        clean_detail = scrub_secret(detail or code)
        super().__init__(clean_detail)
        self.code = code
        self.detail = clean_detail


class AiImageAdapter(ABC):
    @abstractmethod
    def generate(self, *, prompt: str, style: str, idempotency_key: str) -> bytes:
        raise NotImplementedError


class LocalAiImageAdapter(AiImageAdapter):
    CANVAS_SIZE = 450

    def generate(self, *, prompt: str, style: str, idempotency_key: str) -> bytes:
        theme = style if style in PALETTES else "tide"
        seed = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        image = backdrop(theme, self.CANVAS_SIZE, self.CANVAS_SIZE, seed=seed)
        rng = random.Random(seed)
        _, mid_hex, light_hex = PALETTES[theme]
        mid_rgb = ImageColor.getrgb(mid_hex)
        light_rgb = ImageColor.getrgb(light_hex)

        draw = ImageDraw.Draw(image, "RGBA")
        cx = cy = self.CANVAS_SIZE / 2.0

        # Concentric geometric rings + faceted radial polygon seeded by sha256(prompt).
        for idx in range(3):
            radius = self.CANVAS_SIZE * (0.18 + idx * 0.09 + rng.uniform(-0.02, 0.02))
            alpha = 42 + idx * 14
            color = (*light_rgb, alpha) if idx % 2 == 0 else (*mid_rgb, alpha)
            draw.ellipse(
                (cx - radius, cy - radius, cx + radius, cy + radius),
                outline=color,
                width=2,
            )

        sides = rng.choice((5, 6, 8))
        poly_r = self.CANVAS_SIZE * rng.uniform(0.14, 0.24)
        rot = rng.uniform(0, math.tau)
        pts = [
            (
                cx + poly_r * math.cos(rot + (math.tau * i / sides)),
                cy + poly_r * math.sin(rot + (math.tau * i / sides)),
            )
            for i in range(sides)
        ]
        draw.polygon(pts, fill=(*mid_rgb, 48), outline=(*light_rgb, 110), width=2)

        return verify("artwork", png(image))


class GatewayAiImageAdapter(AiImageAdapter):
    CANVAS_SIZE = 450

    def generate(self, *, prompt: str, style: str, idempotency_key: str) -> bytes:
        gateway = getattr(settings, "IMAGE_GATEWAY", "")
        api_key = getattr(settings, "IMAGE_API_KEY", "")
        if not gateway or not api_key:
            raise AiImageError("image_gateway_unconfigured", "AI image gateway is not configured")

        timeout_read = int(getattr(settings, "AI_PUSH_IMAGE_TIMEOUT_SECONDS", 4))
        body = {
            "model": getattr(settings, "IMAGE_MODEL", "coowatch-pilot"),
            "stage": "ai_push",
            "prompt": prompt,
            "style": style,
            "width": self.CANVAS_SIZE,
            "height": self.CANVAS_SIZE,
            "count": 1,
        }
        try:
            response = requests.post(
                gateway,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Idempotency-Key": idempotency_key,
                },
                json=body,
                timeout=(2, max(1, timeout_read)),
                allow_redirects=False,
            )
        except requests.Timeout as exc:
            raise AiImageError("ai_image_timeout", "AI image generation timed out") from exc
        except requests.RequestException as exc:
            raise AiImageError("ai_image_gateway_error", type(exc).__name__) from exc

        if response.status_code in (400, 401, 403, 422):
            raise AiImageError(
                "ai_image_rejected",
                f"Gateway rejected prompt ({response.status_code})",
            )
        if response.status_code >= 300:
            raise AiImageError(
                "ai_image_gateway_error",
                f"Gateway returned HTTP {response.status_code}",
            )

        content_length = response.headers.get("Content-Length") if hasattr(response, "headers") else None
        if content_length:
            try:
                if int(content_length) > 16 * 1024 * 1024:
                    raise AiImageError("ai_image_invalid", "Gateway image response too large")
            except ValueError:
                pass

        try:
            payload = response.json()
            images = payload["images"]
            if not isinstance(images, list) or not images or not isinstance(images[0], str):
                raise ValueError("empty images list")
            if len(images[0]) > 16 * 1024 * 1024:
                raise ValueError("encoded image too large")
            raw = base64.b64decode(images[0], validate=True)
        except AiImageError:
            raise
        except Exception as exc:
            raise AiImageError("ai_image_invalid", "Malformed gateway image response") from exc

        try:
            verified = verify("artwork", raw)
            with Image.open(io.BytesIO(verified)) as img:
                if img.size != (self.CANVAS_SIZE, self.CANVAS_SIZE):
                    fitted = ImageOps.fit(
                        img.convert("RGBA"), (self.CANVAS_SIZE, self.CANVAS_SIZE)
                    )
                    verified = verify("artwork", png(fitted))
        except ValueError as exc:
            raise AiImageError("ai_image_invalid", "Invalid artwork bytes") from exc
        return verified


class PushDeliveryAdapter(ABC):
    @abstractmethod
    def dispatch(
        self,
        *,
        job_id: str,
        user_id: str,
        device_id: str,
        build_id: str,
        package_name: str,
        validation_token: str,
        download_url: str,
    ) -> dict:
        raise NotImplementedError


class LocalPushDeliveryAdapter(PushDeliveryAdapter):
    def dispatch(
        self,
        *,
        job_id: str,
        user_id: str,
        device_id: str,
        build_id: str,
        package_name: str,
        validation_token: str,
        download_url: str,
    ) -> dict:
        digest = hashlib.sha256(
            f"{job_id}:{device_id}:{build_id}:{package_name}".encode("utf-8")
        ).hexdigest()
        return {
            "adapter": "local",
            "delivery_id": f"local_{digest[:16]}",
            "device_id": device_id,
            "package_name": package_name,
            "build_id": build_id,
            "download_url": download_url,
            "validation_token_present": bool(validation_token),
            "dispatched_at": now().isoformat(),
        }


class WebhookPushDeliveryAdapter(PushDeliveryAdapter):
    def dispatch(
        self,
        *,
        job_id: str,
        user_id: str,
        device_id: str,
        build_id: str,
        package_name: str,
        validation_token: str,
        download_url: str,
    ) -> dict:
        endpoint = getattr(settings, "PUSH_DELIVERY_ENDPOINT", "")
        api_key = getattr(settings, "PUSH_DELIVERY_API_KEY", "")
        if not endpoint:
            raise PushDeliveryError(
                "push_endpoint_unconfigured",
                "Push delivery endpoint is not configured",
            )
        headers = {"Idempotency-Key": job_id}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        timeout_read = int(getattr(settings, "AI_PUSH_DISPATCH_TIMEOUT_SECONDS", 2))
        payload = {
            "job_id": job_id,
            "user_id": user_id,
            "device_id": device_id,
            "build_id": build_id,
            "package_name": package_name,
            "validation_token": validation_token,
            "download_url": download_url,
        }
        try:
            response = requests.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=(1, max(1, timeout_read)),
                allow_redirects=False,
            )
        except requests.Timeout as exc:
            raise PushDeliveryError(
                "push_dispatch_timeout", "Push delivery webhook timed out"
            ) from exc
        except requests.RequestException as exc:
            raise PushDeliveryError("push_dispatch_error", type(exc).__name__) from exc

        if response.status_code >= 300:
            raise PushDeliveryError(
                "push_dispatch_error",
                f"Push webhook returned HTTP {response.status_code}",
            )

        body = {}
        try:
            parsed = response.json()
            if isinstance(parsed, dict):
                body = parsed
        except ValueError:
            body = {}

        return {
            "adapter": "webhook",
            "delivery_id": str(body.get("delivery_id") or f"wh_{job_id[:16]}"),
            "device_id": device_id,
            "package_name": package_name,
            "build_id": build_id,
            "download_url": download_url,
            "validation_token_present": bool(validation_token),
            "dispatched_at": str(body.get("dispatched_at") or now().isoformat()),
        }


def get_image_adapter() -> AiImageAdapter:
    if getattr(settings, "IMAGE_GATEWAY", ""):
        return GatewayAiImageAdapter()
    return LocalAiImageAdapter()


def get_push_adapter() -> PushDeliveryAdapter:
    backend = getattr(settings, "PUSH_DELIVERY_BACKEND", "local")
    if backend == "local":
        return LocalPushDeliveryAdapter()
    return WebhookPushDeliveryAdapter()
