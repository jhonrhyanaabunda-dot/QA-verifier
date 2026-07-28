"""Authentication and role-based access control.

JWT (HS256) and password hashing are implemented on the standard library —
`hmac`/`hashlib` for signing and `hashlib.scrypt` for password derivation. HS256 is
exactly HMAC-SHA256 over two base64url segments, and scrypt is a first-class stdlib
KDF, so this adds no dependency while remaining standards-compliant and constant-time
where it matters. Swap in PyJWT and passlib by replacing `TokenService` and
`PasswordHasher`; nothing else in the application touches these primitives.

The permission matrix is the interesting part. Roles are coarse on purpose — four of
them, with the boundary drawn where the business risk actually is:

* Only a QA specialist or admin can **approve** content. Approval is the moment the
  agency accepts liability for what gets published.
* Only an admin can **edit the knowledge base**, because knowledge-base records are
  what every verdict rests on. Someone who can silently edit a spec record can make
  any claim verify.
* Editors can upload and run verifications but cannot approve their own work.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any, Optional

from app.core.errors import AuthenticationError, AuthorizationError
from app.domain.enums import UserRole

# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------


class Permission:
    """Named capabilities. Strings so they serialize into tokens cleanly."""

    CONTENT_UPLOAD = "content:upload"
    CONTENT_READ = "content:read"
    VERIFICATION_RUN = "verification:run"
    VERIFICATION_READ = "verification:read"
    REPORT_READ = "report:read"
    REPORT_EXPORT = "report:export"
    REVIEW_COMMENT = "review:comment"
    REVIEW_APPROVE = "review:approve"
    REVIEW_PUBLISH = "review:publish"
    KNOWLEDGE_READ = "knowledge:read"
    KNOWLEDGE_WRITE = "knowledge:write"
    CLIENT_READ = "client:read"
    CLIENT_WRITE = "client:write"
    USER_MANAGE = "user:manage"
    AUDIT_READ = "audit:read"
    ADMIN = "admin:*"


_VIEWER = frozenset(
    {
        Permission.CONTENT_READ,
        Permission.VERIFICATION_READ,
        Permission.REPORT_READ,
        Permission.KNOWLEDGE_READ,
        Permission.CLIENT_READ,
    }
)

_EDITOR = _VIEWER | {
    Permission.CONTENT_UPLOAD,
    Permission.VERIFICATION_RUN,
    Permission.REPORT_EXPORT,
    Permission.REVIEW_COMMENT,
}

_QA_SPECIALIST = _EDITOR | {
    Permission.REVIEW_APPROVE,
    Permission.REVIEW_PUBLISH,
    Permission.AUDIT_READ,
}

_ADMIN = _QA_SPECIALIST | {
    Permission.KNOWLEDGE_WRITE,
    Permission.CLIENT_WRITE,
    Permission.USER_MANAGE,
    Permission.ADMIN,
}

ROLE_PERMISSIONS: dict[UserRole, frozenset[str]] = {
    UserRole.VIEWER: _VIEWER,
    UserRole.EDITOR: frozenset(_EDITOR),
    UserRole.QA_SPECIALIST: frozenset(_QA_SPECIALIST),
    UserRole.ADMIN: frozenset(_ADMIN),
}


def permissions_for(role: UserRole) -> frozenset[str]:
    return ROLE_PERMISSIONS.get(role, _VIEWER)


# ---------------------------------------------------------------------------
# Principal
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Principal:
    """The authenticated caller.

    `dealer_scopes` optionally restricts a user to specific dealerships — the same
    tenancy boundary the verification pipeline enforces, applied at the API edge so a
    client-side account cannot even request another dealer's reports. An empty set
    means "all dealerships this user's role allows".
    """

    user_id: str
    email: str
    role: UserRole
    dealer_scopes: frozenset[str] = frozenset()
    display_name: str = ""

    @property
    def permissions(self) -> frozenset[str]:
        return permissions_for(self.role)

    def has(self, permission: str) -> bool:
        granted = self.permissions
        return permission in granted or Permission.ADMIN in granted

    def require(self, permission: str) -> None:
        if not self.has(permission):
            raise AuthorizationError(
                f"Role '{self.role.value}' does not grant '{permission}'.",
                details={"required": permission, "role": self.role.value},
            )

    def can_access_dealer(self, dealer_slug: str) -> bool:
        return not self.dealer_scopes or dealer_slug in self.dealer_scopes

    def require_dealer(self, dealer_slug: str) -> None:
        if not self.can_access_dealer(dealer_slug):
            raise AuthorizationError(
                f"This account is not scoped to dealership '{dealer_slug}'.",
                details={"dealer": dealer_slug},
            )


#: Identity used when the console runs without a sign-in step (`ATE_OPEN_CONSOLE`).
#:
#: It is a real `Principal` rather than an auth bypass: permissions, tenancy checks, and
#: the audit log all keep working, and every action is attributed to this account. The
#: `user_id` is `None`-safe for the database because it is never written as a foreign key
#: — `console_principal()` returns an id that matches no `users` row, and the store treats
#: an unknown actor id as null.
#:
#: The trade-off is stated plainly: with no sign-in, everyone who can reach the URL acts
#: as this account. That is fine on a laptop or a private network; on a public URL it
#: means client content is public. Set `ATE_OPEN_CONSOLE=false` to restore sign-in.
OPEN_CONSOLE_EMAIL = "console@local"


def console_principal() -> Principal:
    """The full-access identity for a console with no sign-in step."""
    return Principal(
        user_id="",
        email=OPEN_CONSOLE_EMAIL,
        role=UserRole.ADMIN,
        dealer_scopes=frozenset(),  # every dealership
        display_name="Console",
    )


# ---------------------------------------------------------------------------
# Passwords
# ---------------------------------------------------------------------------


#: `hashlib.scrypt` requires a build linked against OpenSSL 1.1+. Some distributions
#: and the macOS system Python ship without it, so the hasher detects availability
#: once at import and falls back to PBKDF2-HMAC-SHA256, which is always present.
_SCRYPT_AVAILABLE = hasattr(hashlib, "scrypt")


class PasswordHasher:
    """Password hashing with a self-describing stored format.

    Preferred scheme is scrypt (memory-hard, interactive profile N=2^15). Where the
    interpreter has no scrypt, PBKDF2-HMAC-SHA256 at 600,000 iterations is used
    instead — weaker against dedicated hardware, but universally available and far
    better than the alternative of failing to start.

    Stored formats carry every parameter:
        scrypt$N$r$p$salt$hash
        pbkdf2$sha256$iterations$salt$hash

    Because parameters are embedded, they can be raised later without invalidating
    existing hashes, and a host that gains scrypt support verifies old PBKDF2 hashes
    correctly.
    """

    SCRYPT_N = 2**15
    SCRYPT_R = 8
    SCRYPT_P = 1
    PBKDF2_ITERATIONS = 600_000
    DK_LEN = 32
    SALT_BYTES = 16

    def __init__(self, *, prefer_scrypt: bool = True) -> None:
        self._use_scrypt = prefer_scrypt and _SCRYPT_AVAILABLE

    @property
    def scheme(self) -> str:
        return "scrypt" if self._use_scrypt else "pbkdf2"

    def hash(self, password: str) -> str:
        salt = secrets.token_bytes(self.SALT_BYTES)
        if self._use_scrypt:
            derived = self._scrypt(password, salt, self.SCRYPT_N, self.SCRYPT_R, self.SCRYPT_P)
            return "$".join(
                [
                    "scrypt",
                    str(self.SCRYPT_N),
                    str(self.SCRYPT_R),
                    str(self.SCRYPT_P),
                    _b64encode(salt),
                    _b64encode(derived),
                ]
            )
        derived = self._pbkdf2(password, salt, self.PBKDF2_ITERATIONS)
        return "$".join(
            ["pbkdf2", "sha256", str(self.PBKDF2_ITERATIONS), _b64encode(salt), _b64encode(derived)]
        )

    def verify(self, password: str, stored: str) -> bool:
        try:
            parts = stored.split("$")
            if parts[0] == "scrypt":
                _, n, r, p, salt_b64, hash_b64 = parts
                if not _SCRYPT_AVAILABLE:
                    return False
                derived = self._scrypt(password, _b64decode(salt_b64), int(n), int(r), int(p))
            elif parts[0] == "pbkdf2":
                _, algorithm, iterations, salt_b64, hash_b64 = parts
                derived = self._pbkdf2(
                    password, _b64decode(salt_b64), int(iterations), algorithm=algorithm
                )
            else:
                return False
        except (ValueError, TypeError):
            return False
        return hmac.compare_digest(derived, _b64decode(hash_b64))

    def _scrypt(self, password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
        return hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=self.DK_LEN
        )

    def _pbkdf2(
        self, password: str, salt: bytes, iterations: int, *, algorithm: str = "sha256"
    ) -> bytes:
        return hashlib.pbkdf2_hmac(
            algorithm, password.encode("utf-8"), salt, iterations, dklen=self.DK_LEN
        )


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------


class TokenService:
    """HS256 JWT issue and verify."""

    def __init__(
        self,
        *,
        secret: str,
        algorithm: str = "HS256",
        access_ttl_minutes: int = 30,
        refresh_ttl_days: int = 14,
        issuer: str = "automotive-truth-engine",
    ) -> None:
        if algorithm != "HS256":
            raise ValueError("Only HS256 is supported by the built-in token service.")
        self._secret = secret.encode("utf-8")
        self._access_ttl = access_ttl_minutes * 60
        self._refresh_ttl = refresh_ttl_days * 86400
        self._issuer = issuer

    # -- issue ---------------------------------------------------------

    def issue_access_token(self, principal: Principal) -> str:
        return self._encode(
            {
                "sub": principal.user_id,
                "email": principal.email,
                "role": principal.role.value,
                "scopes": sorted(principal.dealer_scopes),
                "name": principal.display_name,
                "typ": "access",
            },
            self._access_ttl,
        )

    def issue_refresh_token(self, principal: Principal) -> str:
        return self._encode({"sub": principal.user_id, "typ": "refresh"}, self._refresh_ttl)

    # -- verify --------------------------------------------------------

    def verify(self, token: str, *, expected_type: str = "access") -> dict[str, Any]:
        try:
            header_b64, payload_b64, signature_b64 = token.split(".")
        except ValueError:
            raise AuthenticationError("Malformed token.") from None

        expected = self._sign(f"{header_b64}.{payload_b64}")
        if not hmac.compare_digest(expected, _b64decode(signature_b64)):
            raise AuthenticationError("Token signature is invalid.")

        try:
            payload = json.loads(_b64decode(payload_b64))
        except (ValueError, TypeError):
            raise AuthenticationError("Token payload is not readable.") from None

        if payload.get("iss") != self._issuer:
            raise AuthenticationError("Token was issued by an unknown party.")
        if payload.get("typ") != expected_type:
            raise AuthenticationError(
                f"Expected a {expected_type} token, received '{payload.get('typ')}'."
            )
        if int(payload.get("exp", 0)) < int(time.time()):
            raise AuthenticationError("Token has expired.")

        return payload

    def principal_from_token(self, token: str) -> Principal:
        payload = self.verify(token, expected_type="access")
        try:
            role = UserRole(payload["role"])
        except (KeyError, ValueError):
            raise AuthenticationError("Token carries an unknown role.") from None
        return Principal(
            user_id=payload["sub"],
            email=payload.get("email", ""),
            role=role,
            dealer_scopes=frozenset(payload.get("scopes") or ()),
            display_name=payload.get("name", ""),
        )

    # -- internals -----------------------------------------------------

    def _encode(self, claims: dict[str, Any], ttl_seconds: int) -> str:
        now = int(time.time())
        payload = {
            **claims,
            "iss": self._issuer,
            "iat": now,
            "nbf": now,
            "exp": now + ttl_seconds,
            "jti": secrets.token_urlsafe(12),
        }
        header_b64 = _b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
        payload_b64 = _b64encode(json.dumps(payload, separators=(",", ":")).encode())
        signature = self._sign(f"{header_b64}.{payload_b64}")
        return f"{header_b64}.{payload_b64}.{_b64encode(signature)}"

    def _sign(self, message: str) -> bytes:
        return hmac.new(self._secret, message.encode("utf-8"), hashlib.sha256).digest()


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)
