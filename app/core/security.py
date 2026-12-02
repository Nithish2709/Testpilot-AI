"""Authentication (Argon2id + JWT) and URL/SSRF security validation."""

import ipaddress
import socket
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from urllib.parse import urlparse
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from app.core.cache import get_cache_backend
from app.core.config import get_settings
from app.core.exceptions import AuthenticationError, SSRFBlockedError

# Argon2id is the default Type.ID in argon2-cffi PasswordHasher
_password_hasher = PasswordHasher()

DISALLOWED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
    "169.254.169.254",
}


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored Argon2id hash."""
    try:
        return _password_hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def create_access_token(user_id: str, role: str) -> str:
    """Create a short-lived signed JWT access token."""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expires = now + timedelta(minutes=settings.access_token_expire_minutes)
    payload: Dict[str, Any] = {
        "sub": str(user_id),
        "role": role,
        "type": "access",
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": int(expires.timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def create_refresh_token(user_id: str, role: str) -> str:
    """Create a refresh JWT and register its JTI in the shared cache store."""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    ttl_seconds = settings.refresh_token_expire_days * 86400
    expires = now + timedelta(seconds=ttl_seconds)
    jti = str(uuid.uuid4())
    payload: Dict[str, Any] = {
        "sub": str(user_id),
        "role": role,
        "type": "refresh",
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int(expires.timestamp()),
    }
    token = jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    get_cache_backend().set(f"refresh_token:{jti}", str(user_id), ttl_seconds=ttl_seconds)
    return token


def decode_token(token: str, expected_type: str = "access") -> Dict[str, Any]:
    """Decode and validate a JWT token, checking expiry, type, and revocation status."""
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
    except jwt.ExpiredSignatureError as exc:
        raise AuthenticationError(code="TOKEN_EXPIRED", message="Token has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthenticationError(code="INVALID_TOKEN", message="Invalid authentication token.") from exc

    if payload.get("type") != expected_type:
        raise AuthenticationError(code="INVALID_TOKEN_TYPE", message="Invalid token type.")

    jti = payload.get("jti")
    if not jti:
        raise AuthenticationError(code="INVALID_TOKEN", message="Token missing identifier.")

    cache = get_cache_backend()
    if cache.exists(f"revoked_token:{jti}"):
        raise AuthenticationError(code="TOKEN_REVOKED", message="Token has been revoked.")

    if expected_type == "refresh" and not cache.exists(f"refresh_token:{jti}"):
        raise AuthenticationError(code="TOKEN_REVOKED", message="Refresh token is invalid or revoked.")

    return payload


def revoke_token(token: str) -> None:
    """Revoke an access or refresh token by adding its JTI to the blocklist."""
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={"verify_exp": False},
        )
    except jwt.InvalidTokenError:
        return

    jti = payload.get("jti")
    exp = payload.get("exp")
    if not jti:
        return

    cache = get_cache_backend()
    now_ts = int(datetime.now(timezone.utc).timestamp())
    ttl = max(60, int(exp - now_ts)) if exp else 3600
    cache.set(f"revoked_token:{jti}", "1", ttl_seconds=ttl)
    if payload.get("type") == "refresh":
        cache.delete(f"refresh_token:{jti}")


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_target_url(raw_url: str, resolve_dns: bool = True) -> str:
    """Validate that a target application URL is safe against SSRF (IPv4/IPv6 private, localhost, DNS rebinding)."""
    settings = get_settings()
    url = raw_url.strip()
    parsed = urlparse(url)

    if parsed.scheme.lower() not in {"http", "https"}:
        raise SSRFBlockedError("Only http and https URLs are allowed.")

    if not parsed.netloc or not parsed.hostname:
        raise SSRFBlockedError("Target URL must include a valid hostname.")

    if parsed.username or parsed.password:
        raise SSRFBlockedError("Embedded credentials in URLs are not permitted.")

    hostname = parsed.hostname.lower().rstrip(".")
    if not settings.ssrf_allow_private_in_tests:
        if hostname in DISALLOWED_HOSTNAMES or hostname.endswith(".localhost") or hostname.endswith(".local") or hostname.endswith(".internal"):
            raise SSRFBlockedError(f"Hostname '{hostname}' is restricted by SSRF policy.")

        # Direct IP literal check
        try:
            ip_obj = ipaddress.ip_address(hostname)
            if _is_disallowed_ip(ip_obj):
                raise SSRFBlockedError("Target IP address falls within a restricted or private network range.")
            return url
        except ValueError:
            pass

        # DNS resolution check (guards against DNS rebinding to internal IPs)
        if resolve_dns:
            try:
                addr_infos = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
                for info in addr_infos:
                    resolved_ip_str = info[4][0].split("%")[0]
                    try:
                        resolved_ip = ipaddress.ip_address(resolved_ip_str)
                        if _is_disallowed_ip(resolved_ip):
                            raise SSRFBlockedError(
                                "Resolved target IP address falls within a restricted network range."
                            )
                    except ValueError:
                        continue
            except socket.gaierror:
                # Allow syntactic public domains when running in offline environments; runtime fetcher also checks resolved IPs.
                pass

    return url


def validate_redirect_url(redirect_url: str) -> str:
    """Validate HTTP redirect destinations using the same SSRF rules."""
    return validate_target_url(redirect_url, resolve_dns=True)
