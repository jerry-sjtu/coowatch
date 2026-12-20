import hashlib

from django.utils.timezone import now
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed

from .models import MemberToken


class MemberTokenAuthentication(BaseAuthentication):
    keyword = "Bearer"

    def authenticate_header(self, request):
        return self.keyword

    def authenticate(self, request):
        auth = get_authorization_header(request).split()
        if not auth or auth[0].lower() != b"bearer":
            return None
        if len(auth) != 2:
            raise AuthenticationFailed("Invalid bearer authorization header")
        try:
            raw_token = auth[1].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AuthenticationFailed("Invalid bearer token encoding") from exc
        if not raw_token:
            raise AuthenticationFailed("Empty bearer token")
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        token = (
            MemberToken.objects.select_related("user")
            .filter(token_hash=token_hash, revoked=False, expires_at__gt=now())
            .first()
        )
        if not token:
            raise AuthenticationFailed("Invalid or expired token")
        if not token.user.is_active:
            raise AuthenticationFailed("User account is inactive")
        return token.user, token
