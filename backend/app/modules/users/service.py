"""User management.

Backed by the database when one is available and by an in-process directory when it
is not, so the API can be exercised before Postgres is provisioned.

Bootstrap behaviour is deliberate: if no users exist, one admin is created from
`ATE_BOOTSTRAP_ADMIN_EMAIL` / `ATE_BOOTSTRAP_ADMIN_PASSWORD`. When no password is
supplied a strong one is generated and written to the log **once**. There is no
default password — a shipped default credential is the most reliable way to hand an
attacker an admin account.
"""

from __future__ import annotations

import logging
import os
import secrets
from typing import Any, Optional

from app.core.errors import AuthenticationError, ConflictError, NotFoundError
from app.core.security import PasswordHasher, Principal
from app.domain.enums import UserRole

logger = logging.getLogger(__name__)


class _Account:
    __slots__ = ("id", "email", "display_name", "password_hash", "role", "scopes", "active")

    def __init__(
        self,
        *,
        id: str,
        email: str,
        display_name: str,
        password_hash: str,
        role: UserRole,
        scopes: frozenset[str],
        active: bool = True,
    ) -> None:
        self.id = id
        self.email = email
        self.display_name = display_name
        self.password_hash = password_hash
        self.role = role
        self.scopes = scopes
        self.active = active

    def to_principal(self) -> Principal:
        return Principal(
            user_id=self.id,
            email=self.email,
            role=self.role,
            dealer_scopes=self.scopes,
            display_name=self.display_name,
        )


class UserService:
    """Authentication and account administration."""

    def __init__(
        self,
        *,
        hasher: Optional[PasswordHasher] = None,
        session_factory: Optional[Any] = None,
    ) -> None:
        self._hasher = hasher or PasswordHasher()
        self._sessions = session_factory
        self._memory: dict[str, _Account] = {}
        self._bootstrapped = False

    # -- authentication ------------------------------------------------

    def authenticate(self, email: str, password: str) -> Principal:
        self._ensure_bootstrap()
        account = self._find_by_email(email.strip().lower())

        # Always run a hash comparison, even for an unknown account, so response time
        # does not reveal whether the email exists.
        stored = account.password_hash if account else _DUMMY_HASH
        matched = self._hasher.verify(password, stored)

        if account is None or not matched or not account.active:
            raise AuthenticationError("Email or password is incorrect.")
        return account.to_principal()

    def by_id(self, user_id: str) -> Optional[Principal]:
        self._ensure_bootstrap()
        account = self._find_by_id(user_id)
        return account.to_principal() if account else None

    # -- administration ------------------------------------------------

    def create(
        self,
        *,
        email: str,
        password: str,
        display_name: str = "",
        role: UserRole = UserRole.VIEWER,
        dealer_scopes: Optional[list[str]] = None,
    ) -> Principal:
        self._ensure_bootstrap()
        email = email.strip().lower()
        # The API layer serializes enums to strings, so accept either form here rather
        # than making every caller remember which it holds.
        role = role if isinstance(role, UserRole) else UserRole(str(role))
        if self._find_by_email(email) is not None:
            raise ConflictError(f"An account already exists for {email}.")
        if len(password) < 12:
            raise ConflictError("Passwords must be at least 12 characters.")

        account = _Account(
            id=secrets.token_hex(16),
            email=email,
            display_name=display_name or email.split("@")[0],
            password_hash=self._hasher.hash(password),
            role=role,
            scopes=frozenset(dealer_scopes or ()),
        )
        self._persist(account)
        logger.info("Created user %s with role %s", email, role.value)
        return account.to_principal()

    def list_users(self) -> list[Principal]:
        self._ensure_bootstrap()
        if self._sessions is None:
            return [a.to_principal() for a in self._memory.values()]
        from sqlalchemy import select

        from app.db.models import User

        session = self._sessions()
        try:
            return [
                self._from_row(row).to_principal()
                for row in session.execute(select(User)).scalars()
            ]
        finally:
            session.close()

    def set_role(self, user_id: str, role: UserRole) -> Principal:
        account = self._find_by_id(user_id)
        if account is None:
            raise NotFoundError(f"No user '{user_id}'.")
        account.role = role if isinstance(role, UserRole) else UserRole(str(role))
        self._persist(account, update=True)
        return account.to_principal()

    # -- storage -------------------------------------------------------

    def _find_by_email(self, email: str) -> Optional[_Account]:
        if self._sessions is None:
            return next((a for a in self._memory.values() if a.email == email), None)
        from sqlalchemy import select

        from app.db.models import User

        session = self._sessions()
        try:
            row = session.execute(select(User).where(User.email == email)).scalar_one_or_none()
            return self._from_row(row) if row else None
        finally:
            session.close()

    def _find_by_id(self, user_id: str) -> Optional[_Account]:
        if self._sessions is None:
            return self._memory.get(user_id)
        from app.db.models import User

        session = self._sessions()
        try:
            row = session.get(User, user_id)
            return self._from_row(row) if row else None
        finally:
            session.close()

    def _persist(self, account: _Account, *, update: bool = False) -> None:
        if self._sessions is None:
            self._memory[account.id] = account
            return
        from app.db.models import User

        session = self._sessions()
        try:
            row = session.get(User, account.id)
            if row is None:
                row = User(id=account.id)
                session.add(row)
            row.email = account.email
            row.display_name = account.display_name
            row.password_hash = account.password_hash
            row.role = account.role
            row.dealer_scopes = sorted(account.scopes)
            row.is_active = account.active
            session.commit()
        finally:
            session.close()

    @staticmethod
    def _from_row(row: Any) -> _Account:
        return _Account(
            id=row.id,
            email=row.email,
            display_name=row.display_name,
            password_hash=row.password_hash,
            role=row.role if isinstance(row.role, UserRole) else UserRole(row.role),
            scopes=frozenset(row.dealer_scopes or ()),
            active=row.is_active,
        )

    # -- bootstrap -----------------------------------------------------

    def _ensure_bootstrap(self) -> None:
        if self._bootstrapped:
            return
        self._bootstrapped = True

        if self._has_any_user():
            return

        email = (os.environ.get("ATE_BOOTSTRAP_ADMIN_EMAIL") or "admin@localhost").lower()
        password = os.environ.get("ATE_BOOTSTRAP_ADMIN_PASSWORD")
        generated = password is None
        if generated:
            password = secrets.token_urlsafe(24)

        account = _Account(
            id=secrets.token_hex(16),
            email=email,
            display_name="Bootstrap Administrator",
            password_hash=self._hasher.hash(password),
            role=UserRole.ADMIN,
            scopes=frozenset(),
        )
        self._persist(account)

        if generated:
            logger.warning(
                "No users existed. Created bootstrap administrator '%s' with a generated "
                "password: %s  — record it now; it is not stored anywhere in plaintext "
                "and will not be shown again. Change it after first login.",
                email,
                password,
            )
        else:
            logger.info("Created bootstrap administrator '%s' from the environment.", email)

    def _has_any_user(self) -> bool:
        if self._sessions is None:
            return bool(self._memory)
        try:
            from sqlalchemy import func, select

            from app.db.models import User

            session = self._sessions()
            try:
                return bool(session.execute(select(func.count(User.id))).scalar_one())
            finally:
                session.close()
        except Exception:  # noqa: BLE001
            return False


#: A valid hash of a random value, compared against when the account is unknown so the
#: work factor — and therefore the response time — matches the real path.
_DUMMY_HASH = PasswordHasher().hash(secrets.token_urlsafe(32))
