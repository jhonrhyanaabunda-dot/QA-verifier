"""Audit log.

Records every consequential action — and, critically, every *denied* one. An audit
trail that only contains successful operations cannot answer "who tried to read
another dealership's report?", which is the question it would most need to answer.

Writes never raise into the caller: a failed audit write is logged loudly but must not
roll back the operation the user was performing. Losing an audit row is bad; losing a
user's verification run because the audit table was briefly unavailable is worse.
"""

from __future__ import annotations

import logging
from typing import Any, Optional, Sequence

from app.core.security import Principal

logger = logging.getLogger(__name__)


class AuditAction:
    """Canonical action names. Strings, so the log stays readable in a SQL console."""

    LOGIN_SUCCEEDED = "auth.login.succeeded"
    LOGIN_FAILED = "auth.login.failed"
    TOKEN_REFRESHED = "auth.token.refreshed"

    CONTENT_UPLOADED = "content.uploaded"
    VERIFICATION_STARTED = "verification.started"
    VERIFICATION_COMPLETED = "verification.completed"
    VERIFICATION_FAILED = "verification.failed"

    REPORT_VIEWED = "report.viewed"
    REPORT_EXPORTED = "report.exported"
    REVIEW_TRANSITIONED = "review.transitioned"

    KNOWLEDGE_REINDEXED = "knowledge.reindexed"
    USER_CREATED = "user.created"
    USER_UPDATED = "user.updated"

    ACCESS_DENIED = "access.denied"
    CROSS_TENANT_BLOCKED = "access.cross_tenant_blocked"


class AuditService:
    """Append-only audit writer."""

    def __init__(self, session_factory: Optional[Any] = None) -> None:
        self._session_factory = session_factory

    def record(
        self,
        *,
        action: str,
        principal: Optional[Principal] = None,
        resource_type: str = "",
        resource_id: str = "",
        dealer_slug: Optional[str] = None,
        outcome: str = "allowed",
        detail: Optional[dict[str, Any]] = None,
        ip_address: Optional[str] = None,
    ) -> None:
        entry = {
            "action": action,
            # An actor with no user row — the open console, a background job — is
            # recorded as absent rather than as an empty string, so "who did this"
            # has one answer shape instead of two.
            "actor_id": (principal.user_id or None) if principal else None,
            "actor_email": principal.email if principal else "",
            "actor_role": principal.role.value if principal else "",
            "resource_type": resource_type,
            "resource_id": resource_id,
            "dealer_slug": dealer_slug,
            "outcome": outcome,
            "detail": detail or {},
            "ip_address": ip_address,
        }

        # Always emit to the application log, so the trail survives even when the
        # database is unreachable.
        logger.info("AUDIT %s", entry)

        if self._session_factory is None:
            return

        try:
            from app.db.models import AuditLog

            session = self._session_factory()
            try:
                session.add(AuditLog(**entry))
                session.commit()
            finally:
                session.close()
        except Exception:  # noqa: BLE001
            logger.exception("Failed to persist audit entry for action '%s'", action)

    def denied(
        self,
        *,
        principal: Optional[Principal],
        permission: str,
        resource_type: str = "",
        resource_id: str = "",
        dealer_slug: Optional[str] = None,
    ) -> None:
        self.record(
            action=AuditAction.ACCESS_DENIED,
            principal=principal,
            resource_type=resource_type,
            resource_id=resource_id,
            dealer_slug=dealer_slug,
            outcome="denied",
            detail={"required_permission": permission},
        )

    def cross_tenant_blocked(
        self, *, principal: Optional[Principal], requested_dealer: str
    ) -> None:
        self.record(
            action=AuditAction.CROSS_TENANT_BLOCKED,
            principal=principal,
            resource_type="dealer",
            resource_id=requested_dealer,
            dealer_slug=requested_dealer,
            outcome="denied",
            detail={
                "note": "A request attempted to reach a dealership outside the caller's scope."
            },
        )

    def query(
        self,
        *,
        limit: int = 100,
        actor_id: Optional[str] = None,
        dealer_slug: Optional[str] = None,
        action: Optional[str] = None,
    ) -> Sequence[Any]:
        if self._session_factory is None:
            return []
        from sqlalchemy import select

        from app.db.models import AuditLog

        session = self._session_factory()
        try:
            statement = select(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit)
            if actor_id:
                statement = statement.where(AuditLog.actor_id == actor_id)
            if dealer_slug:
                statement = statement.where(AuditLog.dealer_slug == dealer_slug)
            if action:
                statement = statement.where(AuditLog.action == action)
            return list(session.execute(statement).scalars())
        finally:
            session.close()
