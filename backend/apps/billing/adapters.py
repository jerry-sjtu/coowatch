import base64
import hashlib
import json
import re
import secrets
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import jwt
import requests
from django.conf import settings
from django.utils.timezone import now

from apps.accounts import providers

ANDROID_PUBLISHER_BASE = "https://androidpublisher.googleapis.com/androidpublisher/v3"
ANDROID_PUBLISHER_SCOPE = "https://www.googleapis.com/auth/androidpublisher"
GOOGLE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"

_LOCAL_TOKEN_RE = re.compile(r"^[A-Za-z0-9._:-]{1,200}$")
_LOCAL_TEST_PURCHASES: dict[str, dict] = {}
_LOCAL_ACKNOWLEDGED: set[str] = set()


class PlayBillingError(Exception):
    def __init__(self, message: str, *, code: str = "play_billing_error"):
        super().__init__(message)
        self.message = message
        self.code = code


class PlayBillingVerificationError(PlayBillingError):
    def __init__(self, message: str, *, code: str = "invalid_purchase_token"):
        super().__init__(message, code=code)


class PlayBillingAuthError(PlayBillingError):
    def __init__(self, message: str, *, code: str = "rtdn_unauthorized"):
        super().__init__(message, code=code)


@dataclass(frozen=True)
class VerifiedProductPurchase:
    order_id: str
    product_id: str
    package_name: str
    purchase_token: str
    state: str  # confirmed | pending | canceled | refunded | revoked
    gross_minor: int
    currency: str
    region: str
    purchased_at: datetime
    acknowledged: bool = False
    store_fee_minor: int | None = None
    raw_payload: dict = field(default_factory=dict)


@dataclass(frozen=True)
class VerifiedSubscriptionPurchase:
    order_id: str
    product_id: str
    plan_interval: str  # monthly | yearly
    package_name: str
    purchase_token: str
    state: str  # active | grace | canceled | on_hold | paused | expired | revoked
    started_at: datetime
    expires_at: datetime
    auto_renewing: bool
    acknowledged: bool
    gross_minor: int
    currency: str
    region: str
    purchased_at: datetime
    store_fee_minor: int | None = None
    raw_payload: dict = field(default_factory=dict)


@dataclass(frozen=True)
class RtdnEvent:
    message_id: str
    package_name: str
    event_kind: str  # subscription | one_time | voided | test
    notification_type: int | str
    purchase_token: str
    product_id: str
    order_id: str = ""
    event_time: datetime = field(default_factory=now)
    raw_payload: dict = field(default_factory=dict)


def register_test_purchase(purchase_token: str, payload: dict) -> None:
    _LOCAL_TEST_PURCHASES[purchase_token] = dict(payload)


def clear_test_purchases() -> None:
    _LOCAL_TEST_PURCHASES.clear()
    _LOCAL_ACKNOWLEDGED.clear()


_ZERO_DECIMAL_CURRENCIES = frozenset({
    "BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW",
    "PYG", "RWF", "UGX", "VND", "VUV", "XAF", "XOF", "XPF",
})
_THREE_DECIMAL_CURRENCIES = frozenset({
    "BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND",
})


def _micros_to_minor(micros, currency: str) -> int:
    if not micros:
        return 0
    val = int(micros)
    cur = (currency or "USD").upper()
    if cur in _ZERO_DECIMAL_CURRENCIES:
        return val // 1_000_000
    if cur in _THREE_DECIMAL_CURRENCIES:
        return val // 1_000
    return val // 10_000


def _parse_datetime(value, default: datetime) -> datetime:
    if value is None:
        return default
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        # Handle milliseconds vs seconds
        try:
            ts = float(value) / 1000.0 if float(value) > 1e11 else float(value)
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (ValueError, OverflowError, OSError) as exc:
            raise PlayBillingVerificationError("Invalid timestamp in billing payload", code="invalid_rtdn") from exc
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return default
        if re.fullmatch(r"-?\d+(?:\.\d+)?", stripped):
            try:
                num = float(stripped)
                ts = num / 1000.0 if abs(num) > 1e11 else num
                return datetime.fromtimestamp(ts, tz=timezone.utc)
            except (ValueError, OverflowError, OSError) as exc:
                raise PlayBillingVerificationError("Invalid timestamp in billing payload", code="invalid_rtdn") from exc
        try:
            parsed = datetime.fromisoformat(stripped.replace("Z", "+00:00"))
        except ValueError as exc:
            raise PlayBillingVerificationError("Invalid ISO datetime in billing payload", code="invalid_rtdn") from exc
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return default


def _parse_rtdn_envelope(request) -> list[RtdnEvent]:
    try:
        if hasattr(request, "data") and isinstance(request.data, dict):
            body = request.data
        else:
            raw_body = request.body.decode("utf-8") if request.body else "{}"
            body = json.loads(raw_body)
    except (UnicodeDecodeError, ValueError, TypeError) as exc:
        raise PlayBillingVerificationError("Invalid RTDN JSON body", code="invalid_rtdn") from exc

    if not isinstance(body, dict):
        raise PlayBillingVerificationError("RTDN payload must be a JSON object", code="invalid_rtdn")

    message_id = ""
    payload = body
    if "message" in body and isinstance(body["message"], dict):
        msg = body["message"]
        message_id = str(msg.get("messageId") or msg.get("message_id") or "")
        data_b64 = msg.get("data", "")
        if not isinstance(data_b64, str) or not data_b64:
            raise PlayBillingVerificationError("Missing Pub/Sub message.data", code="invalid_rtdn")
        try:
            decoded = base64.b64decode(data_b64, validate=True).decode("utf-8")
            payload = json.loads(decoded)
        except (ValueError, UnicodeDecodeError) as exc:
            raise PlayBillingVerificationError("Invalid base64 Pub/Sub message.data", code="invalid_rtdn") from exc
    if not isinstance(payload, dict):
        raise PlayBillingVerificationError("Decoded RTDN payload must be an object", code="invalid_rtdn")

    package_name = str(payload.get("packageName") or settings.GOOGLE_PLAY_PACKAGE_NAME)
    event_time = _parse_datetime(payload.get("eventTimeMillis"), now())
    if not message_id:
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:24]
        message_id = str(payload.get("messageId") or f"rtdn-{digest}")

    events: list[RtdnEvent] = []
    if isinstance(payload.get("subscriptionNotification"), dict):
        sub_n = payload["subscriptionNotification"]
        events.append(
            RtdnEvent(
                message_id=message_id,
                package_name=package_name,
                event_kind="subscription",
                notification_type=sub_n.get("notificationType", 0),
                purchase_token=str(sub_n.get("purchaseToken") or ""),
                product_id=str(sub_n.get("subscriptionId") or ""),
                order_id=str(sub_n.get("orderId") or ""),
                event_time=event_time,
                raw_payload=payload,
            )
        )
    if isinstance(payload.get("oneTimeProductNotification"), dict):
        otp_n = payload["oneTimeProductNotification"]
        events.append(
            RtdnEvent(
                message_id=message_id,
                package_name=package_name,
                event_kind="one_time",
                notification_type=otp_n.get("notificationType", 0),
                purchase_token=str(otp_n.get("purchaseToken") or ""),
                product_id=str(otp_n.get("sku") or ""),
                order_id=str(otp_n.get("orderId") or ""),
                event_time=event_time,
                raw_payload=payload,
            )
        )
    if isinstance(payload.get("voidedPurchaseNotification"), dict):
        vp_n = payload["voidedPurchaseNotification"]
        events.append(
            RtdnEvent(
                message_id=message_id,
                package_name=package_name,
                event_kind="voided",
                notification_type=vp_n.get("refundType", "voided"),
                purchase_token=str(vp_n.get("purchaseToken") or ""),
                product_id=str(vp_n.get("sku") or ""),
                order_id=str(vp_n.get("orderId") or ""),
                event_time=event_time,
                raw_payload=payload,
            )
        )
    if isinstance(payload.get("testNotification"), dict):
        events.append(
            RtdnEvent(
                message_id=message_id,
                package_name=package_name,
                event_kind="test",
                notification_type="test",
                purchase_token="",
                product_id="",
                order_id="",
                event_time=event_time,
                raw_payload=payload,
            )
        )
    if not events:
        raise PlayBillingVerificationError("Unrecognized RTDN notification payload", code="invalid_rtdn")
    if len(events) > 1:
        events = [
            RtdnEvent(
                message_id=f"{ev.message_id}:{ev.event_kind}",
                package_name=ev.package_name,
                event_kind=ev.event_kind,
                notification_type=ev.notification_type,
                purchase_token=ev.purchase_token,
                product_id=ev.product_id,
                order_id=ev.order_id,
                event_time=ev.event_time,
                raw_payload=ev.raw_payload,
            )
            for ev in events
        ]
    return events


class PlayBillingAdapter(ABC):
    @abstractmethod
    def verify_product_purchase(
        self, package_name: str, product_id: str, purchase_token: str
    ) -> VerifiedProductPurchase:
        ...

    @abstractmethod
    def verify_subscription_purchase(
        self, package_name: str, subscription_id: str, purchase_token: str
    ) -> VerifiedSubscriptionPurchase:
        ...

    @abstractmethod
    def acknowledge_product(
        self, package_name: str, product_id: str, purchase_token: str
    ) -> None:
        ...

    @abstractmethod
    def acknowledge_subscription(
        self, package_name: str, subscription_id: str, purchase_token: str
    ) -> None:
        ...

    @abstractmethod
    def verify_rtdn_message(self, request) -> list[RtdnEvent]:
        ...


class LocalPlayBillingAdapter(PlayBillingAdapter):
    def _load_settings_fixtures(self) -> dict[str, dict]:
        raw = getattr(settings, "GOOGLE_PLAY_LOCAL_FIXTURES", "")
        if not raw:
            return {}
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str):
            stripped = raw.strip()
            if not stripped:
                return {}
            if stripped.startswith("{"):
                data = json.loads(stripped)
                return data if isinstance(data, dict) else {}
            path = Path(stripped)
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
        return {}

    def _validate_token_format(self, purchase_token: str) -> str:
        if not isinstance(purchase_token, str):
            raise PlayBillingVerificationError("Invalid purchase token")
        token = purchase_token.strip()
        if (
            not token
            or not _LOCAL_TOKEN_RE.fullmatch(token)
            or token.startswith(("invalid", "bad", "tampered"))
            or "tampered" in token.lower()
        ):
            raise PlayBillingVerificationError("Invalid or tampered purchase token")
        return token

    def _fixture_for(self, token: str) -> dict | None:
        if token in _LOCAL_TEST_PURCHASES:
            return _LOCAL_TEST_PURCHASES[token]
        fixtures = self._load_settings_fixtures()
        if token in fixtures and isinstance(fixtures[token], dict):
            return fixtures[token]
        return None

    @staticmethod
    def _deterministic_order_id(prefix: str, token: str) -> str:
        digest = hashlib.sha256(token.encode()).hexdigest()[:16].upper()
        return f"GPA.LOCAL.{prefix}.{digest}"

    def verify_product_purchase(
        self, package_name: str, product_id: str, purchase_token: str
    ) -> VerifiedProductPurchase:
        token = self._validate_token_format(purchase_token)
        fixture = self._fixture_for(token)
        current_time = now()

        if fixture is not None:
            if fixture.get("valid") is False:
                raise PlayBillingVerificationError("Invalid purchase token in fixture")
            state = str(fixture.get("state", "confirmed"))
            if state == "canceled":
                raise PlayBillingVerificationError(
                    "Canceled purchase token cannot be verified",
                    code="purchase_canceled",
                )
            return VerifiedProductPurchase(
                order_id=str(
                    fixture.get("order_id")
                    or self._deterministic_order_id("ITEM", token)
                ),
                product_id=str(fixture.get("product_id") or product_id),
                package_name=str(fixture.get("package_name") or package_name),
                purchase_token=token,
                state=state,
                gross_minor=int(fixture.get("gross_minor", 199)),
                currency=str(fixture.get("currency", "USD")),
                region=str(fixture.get("region", "GLOBAL")),
                purchased_at=_parse_datetime(fixture.get("purchased_at"), current_time),
                acknowledged=bool(
                    fixture.get("acknowledged", token in _LOCAL_ACKNOWLEDGED)
                ),
                store_fee_minor=(
                    int(fixture["store_fee_minor"])
                    if fixture.get("store_fee_minor") is not None
                    else None
                ),
                raw_payload={"adapter": "local", **fixture},
            )

        if token.startswith("local-item-"):
            suffix = token[len("local-item-") :]
            if not suffix:
                raise PlayBillingVerificationError("Invalid purchase token")
            order_id = self._deterministic_order_id("ITEM", token)
            state = "confirmed"
        elif token.startswith("local-refund-"):
            suffix = token[len("local-refund-") :]
            if not suffix:
                raise PlayBillingVerificationError("Invalid purchase token")
            if suffix.startswith("item-"):
                order_id = self._deterministic_order_id("ITEM", f"local-{suffix}")
            else:
                order_id = self._deterministic_order_id("REF", token)
            state = "refunded"
        elif token.startswith("local-revoked-"):
            suffix = token[len("local-revoked-") :]
            if not suffix:
                raise PlayBillingVerificationError("Invalid purchase token")
            if suffix.startswith("item-"):
                order_id = self._deterministic_order_id("ITEM", f"local-{suffix}")
            else:
                order_id = self._deterministic_order_id("REV", token)
            state = "revoked"
        else:
            raise PlayBillingVerificationError("Unknown or invalid local purchase token")

        return VerifiedProductPurchase(
            order_id=order_id,
            product_id=product_id,
            package_name=package_name,
            purchase_token=token,
            state=state,
            gross_minor=199,
            currency="USD",
            region="GLOBAL",
            purchased_at=current_time,
            acknowledged=token in _LOCAL_ACKNOWLEDGED,
            raw_payload={"adapter": "local", "token": token, "state": state},
        )

    def verify_subscription_purchase(
        self, package_name: str, subscription_id: str, purchase_token: str
    ) -> VerifiedSubscriptionPurchase:
        token = self._validate_token_format(purchase_token)
        fixture = self._fixture_for(token)
        current_time = now()

        if fixture is not None:
            if fixture.get("valid") is False:
                raise PlayBillingVerificationError("Invalid subscription token in fixture")
            plan_interval = str(
                fixture.get("plan_interval")
                or (
                    "yearly"
                    if ("yearly" in token or "yearly" in subscription_id)
                    else "monthly"
                )
            )
            default_days = 365 if plan_interval == "yearly" else 30
            default_gross = 3999 if plan_interval == "yearly" else 499
            state = str(fixture.get("state", "active"))
            return VerifiedSubscriptionPurchase(
                order_id=str(
                    fixture.get("order_id")
                    or self._deterministic_order_id("SUB", token)
                ),
                product_id=str(fixture.get("product_id") or subscription_id),
                plan_interval=plan_interval,
                package_name=str(fixture.get("package_name") or package_name),
                purchase_token=token,
                state=state,
                started_at=_parse_datetime(fixture.get("started_at"), current_time),
                expires_at=_parse_datetime(
                    fixture.get("expires_at"),
                    current_time + timedelta(days=default_days),
                ),
                auto_renewing=bool(
                    fixture.get("auto_renewing", state in ("active", "grace"))
                ),
                acknowledged=bool(
                    fixture.get("acknowledged", token in _LOCAL_ACKNOWLEDGED)
                ),
                gross_minor=int(fixture.get("gross_minor", default_gross)),
                currency=str(fixture.get("currency", "USD")),
                region=str(fixture.get("region", "GLOBAL")),
                purchased_at=_parse_datetime(fixture.get("purchased_at"), current_time),
                store_fee_minor=(
                    int(fixture["store_fee_minor"])
                    if fixture.get("store_fee_minor") is not None
                    else None
                ),
                raw_payload={"adapter": "local", **fixture},
            )

        plan_interval = (
            "yearly" if ("-yearly-" in token or "yearly" in subscription_id) else "monthly"
        )
        default_days = 365 if plan_interval == "yearly" else 30
        default_gross = 3999 if plan_interval == "yearly" else 499
        auto_renewing = True
        expires_at = current_time + timedelta(days=default_days)

        if token.startswith("local-sub-monthly-"):
            if not token[len("local-sub-monthly-") :]:
                raise PlayBillingVerificationError("Invalid subscription token")
            state = "active"
            plan_interval = "monthly"
            default_gross = 499
            expires_at = current_time + timedelta(days=30)
            order_id = self._deterministic_order_id("SUB", token)
        elif token.startswith("local-sub-yearly-"):
            if not token[len("local-sub-yearly-") :]:
                raise PlayBillingVerificationError("Invalid subscription token")
            state = "active"
            plan_interval = "yearly"
            default_gross = 3999
            expires_at = current_time + timedelta(days=365)
            order_id = self._deterministic_order_id("SUB", token)
        elif token.startswith("local-sub-canceled-"):
            if not token[len("local-sub-canceled-") :]:
                raise PlayBillingVerificationError("Invalid subscription token")
            state = "canceled"
            auto_renewing = False
            expires_at = current_time + timedelta(days=15)
            order_id = self._deterministic_order_id("SUB", token)
        elif token.startswith("local-sub-grace-"):
            if not token[len("local-sub-grace-") :]:
                raise PlayBillingVerificationError("Invalid subscription token")
            state = "grace"
            auto_renewing = True
            expires_at = current_time + timedelta(days=3)
            order_id = self._deterministic_order_id("SUB", token)
        elif token.startswith("local-sub-expired-"):
            if not token[len("local-sub-expired-") :]:
                raise PlayBillingVerificationError("Invalid subscription token")
            state = "expired"
            auto_renewing = False
            expires_at = current_time - timedelta(days=1)
            order_id = self._deterministic_order_id("SUB", token)
        elif token.startswith("local-sub-onhold-"):
            if not token[len("local-sub-onhold-") :]:
                raise PlayBillingVerificationError("Invalid subscription token")
            state = "on_hold"
            auto_renewing = False
            expires_at = current_time - timedelta(hours=1)
            order_id = self._deterministic_order_id("SUB", token)
        elif token.startswith("local-refund-"):
            suffix = token[len("local-refund-") :]
            if not suffix:
                raise PlayBillingVerificationError("Invalid subscription token")
            state = "refunded"
            auto_renewing = False
            expires_at = current_time
            order_id = (
                self._deterministic_order_id("SUB", f"local-{suffix}")
                if suffix.startswith("sub-")
                else self._deterministic_order_id("REF", token)
            )
        elif token.startswith("local-revoked-"):
            suffix = token[len("local-revoked-") :]
            if not suffix:
                raise PlayBillingVerificationError("Invalid subscription token")
            state = "revoked"
            auto_renewing = False
            expires_at = current_time
            order_id = (
                self._deterministic_order_id("SUB", f"local-{suffix}")
                if suffix.startswith("sub-")
                else self._deterministic_order_id("REV", token)
            )
        else:
            raise PlayBillingVerificationError("Unknown or invalid subscription token")

        return VerifiedSubscriptionPurchase(
            order_id=order_id,
            product_id=subscription_id,
            plan_interval=plan_interval,
            package_name=package_name,
            purchase_token=token,
            state=state,
            started_at=current_time,
            expires_at=expires_at,
            auto_renewing=auto_renewing,
            acknowledged=token in _LOCAL_ACKNOWLEDGED,
            gross_minor=default_gross,
            currency="USD",
            region="GLOBAL",
            purchased_at=current_time,
            raw_payload={"adapter": "local", "token": token, "state": state},
        )

    def acknowledge_product(
        self, package_name: str, product_id: str, purchase_token: str
    ) -> None:
        _LOCAL_ACKNOWLEDGED.add(purchase_token)

    def acknowledge_subscription(
        self, package_name: str, subscription_id: str, purchase_token: str
    ) -> None:
        _LOCAL_ACKNOWLEDGED.add(purchase_token)

    def verify_rtdn_message(self, request) -> list[RtdnEvent]:
        expected = getattr(settings, "GOOGLE_PLAY_RTDN_TOKEN", "") or ""
        if not expected:
            raise PlayBillingAuthError("RTDN verification token is not configured")
        auth_header = request.META.get("HTTP_AUTHORIZATION", "")
        provided = ""
        if auth_header.lower().startswith("bearer "):
            provided = auth_header[7:].strip()
        elif "HTTP_X_RTDN_TOKEN" in request.META:
            provided = request.META["HTTP_X_RTDN_TOKEN"].strip()
        if not provided or not secrets.compare_digest(
            provided.encode("utf-8"), expected.encode("utf-8")
        ):
            raise PlayBillingAuthError("Invalid or missing RTDN authorization token")
        return _parse_rtdn_envelope(request)


class GooglePlayApiAdapter(PlayBillingAdapter):
    def _load_service_account(self) -> dict:
        b64 = getattr(settings, "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_B64", "") or ""
        if not b64:
            raise PlayBillingError(
                "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_B64 is not configured",
                code="play_credentials_missing",
            )
        try:
            raw = base64.b64decode(b64, validate=True).decode("utf-8")
            info = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise PlayBillingError(
                "Invalid GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_B64",
                code="play_credentials_invalid",
            ) from exc
        if not info.get("client_email") or not info.get("private_key"):
            raise PlayBillingError(
                "Service account JSON missing client_email or private_key",
                code="play_credentials_invalid",
            )
        return info

    def _access_token(self) -> str:
        info = self._load_service_account()
        issued = int(now().timestamp())
        token_uri = info.get("token_uri") or GOOGLE_OAUTH_TOKEN_URL
        if token_uri != GOOGLE_OAUTH_TOKEN_URL:
            raise PlayBillingError(
                "Untrusted token_uri in service account JSON",
                code="play_credentials_invalid",
            )
        assertion = jwt.encode(
            {
                "iss": info["client_email"],
                "sub": info["client_email"],
                "aud": token_uri,
                "scope": ANDROID_PUBLISHER_SCOPE,
                "iat": issued,
                "exp": issued + 300,
            },
            info["private_key"],
            algorithm="RS256",
        )
        try:
            resp = requests.post(
                token_uri,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                },
                timeout=(3, 5),
                allow_redirects=False,
            )
            resp.raise_for_status()
            token = resp.json().get("access_token")
        except (requests.RequestException, ValueError) as exc:
            raise PlayBillingVerificationError(
                "Failed to obtain Google Play OAuth token",
                code="play_oauth_failed",
            ) from exc
        if not token:
            raise PlayBillingVerificationError(
                "Empty access_token from Google OAuth",
                code="play_oauth_failed",
            )
        return token

    def _api_request(self, method: str, path: str, *, json_body=None) -> dict:
        token = self._access_token()
        url = f"{ANDROID_PUBLISHER_BASE}/{path.lstrip('/')}"
        try:
            resp = requests.request(
                method,
                url,
                headers={"Authorization": f"Bearer {token}"},
                json=json_body,
                timeout=(3, 8),
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise PlayBillingVerificationError(
                "Google Play API request failed",
                code="play_api_unavailable",
            ) from exc
        if resp.status_code in (400, 404, 410):
            raise PlayBillingVerificationError(
                "Google Play rejected purchase token",
                code="invalid_purchase_token",
            )
        if resp.status_code >= 400:
            raise PlayBillingVerificationError(
                f"Google Play API error ({resp.status_code})",
                code="play_api_error",
            )
        if not resp.content:
            return {}
        try:
            return resp.json()
        except ValueError:
            return {}

    def verify_product_purchase(
        self, package_name: str, product_id: str, purchase_token: str
    ) -> VerifiedProductPurchase:
        pkg = quote(package_name, safe="")
        pid = quote(product_id, safe="")
        tok = quote(purchase_token, safe="")
        data = self._api_request(
            "GET",
            f"applications/{pkg}/purchases/products/{pid}/tokens/{tok}",
        )
        purchase_state = data.get("purchaseState")
        if purchase_state == 0:
            state = "confirmed"
        elif purchase_state == 2:
            state = "pending"
        else:
            raise PlayBillingVerificationError(
                "Product purchase is canceled or invalid",
                code="purchase_canceled",
            )
        order_id = str(data.get("orderId") or "")
        if not order_id:
            raise PlayBillingVerificationError("Missing orderId from Google Play")
        purchased_at = _parse_datetime(data.get("purchaseTimeMillis"), now())
        currency = str(data.get("priceCurrencyCode") or "USD")
        return VerifiedProductPurchase(
            order_id=order_id,
            product_id=product_id,
            package_name=package_name,
            purchase_token=purchase_token,
            state=state,
            gross_minor=_micros_to_minor(data.get("priceAmountMicros"), currency),
            currency=currency,
            region=str(data.get("regionCode") or "GLOBAL"),
            purchased_at=purchased_at,
            acknowledged=data.get("acknowledgementState") == 1,
            raw_payload=data,
        )

    def verify_subscription_purchase(
        self, package_name: str, subscription_id: str, purchase_token: str
    ) -> VerifiedSubscriptionPurchase:
        pkg = quote(package_name, safe="")
        tok = quote(purchase_token, safe="")
        data = self._api_request(
            "GET",
            f"applications/{pkg}/purchases/subscriptionsv2/tokens/{tok}",
        )
        state_map = {
            "SUBSCRIPTION_STATE_ACTIVE": "active",
            "SUBSCRIPTION_STATE_IN_GRACE_PERIOD": "grace",
            "SUBSCRIPTION_STATE_CANCELED": "canceled",
            "SUBSCRIPTION_STATE_ON_HOLD": "on_hold",
            "SUBSCRIPTION_STATE_PAUSED": "paused",
            "SUBSCRIPTION_STATE_EXPIRED": "expired",
            "SUBSCRIPTION_STATE_PENDING": "pending",
        }
        state = state_map.get(str(data.get("subscriptionState") or ""), "")
        if not state:
            raise PlayBillingVerificationError("Invalid subscriptionState from Google Play")
        line_items = data.get("lineItems") or []
        item = line_items[0] if line_items else {}
        product_id = str(item.get("productId") or subscription_id)
        plan_interval = "yearly" if "year" in product_id.lower() else "monthly"
        auto_renewing = bool(
            (item.get("autoRenewingPlan") or {}).get("autoRenewEnabled", False)
        )
        current_time = now()
        started_at = _parse_datetime(data.get("startTime"), current_time)
        expires_at = _parse_datetime(item.get("expiryTime"), current_time)
        order_id = str(data.get("latestOrderId") or "")
        if not order_id:
            raise PlayBillingVerificationError("Missing latestOrderId from Google Play")
        ack_state = str(data.get("acknowledgementState") or "")
        return VerifiedSubscriptionPurchase(
            order_id=order_id,
            product_id=product_id,
            plan_interval=plan_interval,
            package_name=package_name,
            purchase_token=purchase_token,
            state=state,
            started_at=started_at,
            expires_at=expires_at,
            auto_renewing=auto_renewing,
            acknowledged=ack_state == "ACKNOWLEDGEMENT_STATE_ACKNOWLEDGED",
            gross_minor=0,
            currency="USD",
            region=str(data.get("regionCode") or "GLOBAL"),
            purchased_at=started_at,
            raw_payload=data,
        )

    def acknowledge_product(
        self, package_name: str, product_id: str, purchase_token: str
    ) -> None:
        pkg = quote(package_name, safe="")
        pid = quote(product_id, safe="")
        tok = quote(purchase_token, safe="")
        self._api_request(
            "POST",
            f"applications/{pkg}/purchases/products/{pid}/tokens/{tok}:acknowledge",
            json_body={},
        )

    def acknowledge_subscription(
        self, package_name: str, subscription_id: str, purchase_token: str
    ) -> None:
        pkg = quote(package_name, safe="")
        sid = quote(subscription_id, safe="")
        tok = quote(purchase_token, safe="")
        self._api_request(
            "POST",
            f"applications/{pkg}/purchases/subscriptions/{sid}/tokens/{tok}:acknowledge",
            json_body={},
        )

    def verify_rtdn_message(self, request) -> list[RtdnEvent]:
        audience = getattr(settings, "GOOGLE_PLAY_RTDN_AUDIENCE", "") or ""
        service_account = getattr(settings, "GOOGLE_PLAY_RTDN_SERVICE_ACCOUNT", "") or ""
        if not audience or not service_account:
            raise PlayBillingAuthError("RTDN OIDC verification is not configured")
        auth_header = request.META.get("HTTP_AUTHORIZATION", "")
        if not auth_header.lower().startswith("bearer "):
            raise PlayBillingAuthError("Missing Bearer OIDC token")
        token = auth_header[7:].strip()
        if not token:
            raise PlayBillingAuthError("Empty Bearer OIDC token")
        try:
            key = providers.KEYS["google"].get_signing_key_from_jwt(token).key
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=audience,
                issuer=["https://accounts.google.com", "accounts.google.com"],
                options={"require": ["exp", "iat", "email", "email_verified"]},
            )
        except (ValueError, KeyError, TypeError, jwt.PyJWTError) as exc:
            raise PlayBillingAuthError("Invalid OIDC JWT token") from exc
        if (
            claims.get("email") != service_account
            or claims.get("email_verified") is not True
        ):
            raise PlayBillingAuthError("OIDC service account email mismatch")
        return _parse_rtdn_envelope(request)


def get_play_billing_adapter() -> PlayBillingAdapter:
    backend = getattr(settings, "GOOGLE_PLAY_BILLING_BACKEND", "local")
    if backend == "local":
        return LocalPlayBillingAdapter()
    if backend == "google_play":
        return GooglePlayApiAdapter()
    raise PlayBillingError(
        f"Unsupported Google Play billing backend: {backend}",
        code="unsupported_billing_backend",
    )
