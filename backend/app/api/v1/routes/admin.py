"""Administration: health, knowledge-base status, users, and the audit log."""

from __future__ import annotations

from typing import Annotated, Optional

from fastapi import APIRouter, Depends

from app.api.v1.deps import AuditDep, ContainerDep, require
from app.core.security import Permission, Principal
from app.domain.enums import UserRole
from app.modules.audit.service import AuditAction
from app.schemas.api import (
    AuditEntryOut,
    CreateUserRequest,
    HealthResponse,
    KnowledgeIssueOut,
    UserSummary,
)

router = APIRouter(prefix="/admin", tags=["admin"])

AdminPrincipal = Annotated[Principal, Depends(require(Permission.USER_MANAGE))]
KnowledgePrincipal = Annotated[Principal, Depends(require(Permission.KNOWLEDGE_READ))]
AuditPrincipal = Annotated[Principal, Depends(require(Permission.AUDIT_READ))]
ReindexPrincipal = Annotated[Principal, Depends(require(Permission.KNOWLEDGE_WRITE))]


@router.get("/health", response_model=HealthResponse, summary="Platform health")
def health(container: ContainerDep, principal: KnowledgePrincipal) -> HealthResponse:
    data = container.health()
    return HealthResponse(
        status="ok" if not container.knowledge_base.fatal_issues else "degraded",
        environment=str(data["environment"]),
        engine_version=str(data["engine_version"]),
        knowledge=data["knowledge"],  # type: ignore[arg-type]
        retrieval=data["retrieval"],  # type: ignore[arg-type]
        llm=data["llm"],  # type: ignore[arg-type]
        storage_persistent=container.store.persistent,
    )


@router.get(
    "/knowledge/issues",
    response_model=list[KnowledgeIssueOut],
    summary="Knowledge-base validation issues",
)
def knowledge_issues(
    container: ContainerDep, principal: KnowledgePrincipal
) -> list[KnowledgeIssueOut]:
    """Surfaces exactly why a dealership's claims may be resolving to UNSUPPORTED."""
    return [
        KnowledgeIssueOut(path=i.path, message=i.message, fatal=i.fatal)
        for i in container.knowledge_base.issues
    ]


@router.post("/knowledge/reindex", summary="Reload the knowledge base from disk")
def reindex(
    container: ContainerDep,
    principal: ReindexPrincipal,
    audit: AuditDep,
) -> dict:
    """Re-reads `knowledge/` and rebuilds both retrieval channels.

    Rebuilding in place rather than restarting the process means an operator can
    correct a spec pack and have the next verification use it immediately.
    """
    stats = container.reload_knowledge()
    audit.record(
        action=AuditAction.KNOWLEDGE_REINDEXED,
        principal=principal,
        resource_type="knowledge",
        detail=stats,
    )
    return {"status": "reindexed", **stats}


@router.get("/users", response_model=list[UserSummary], summary="List accounts")
def list_users(container: ContainerDep, principal: AdminPrincipal) -> list[UserSummary]:
    return [
        UserSummary(
            id=p.user_id,
            email=p.email,
            display_name=p.display_name,
            role=p.role,
            dealer_scopes=sorted(p.dealer_scopes),
            permissions=sorted(p.permissions),
        )
        for p in container.users.list_users()
    ]


@router.post("/users", response_model=UserSummary, status_code=201, summary="Create an account")
def create_user(
    payload: CreateUserRequest,
    container: ContainerDep,
    principal: AdminPrincipal,
    audit: AuditDep,
) -> UserSummary:
    created = container.users.create(
        email=payload.email,
        password=payload.password,
        display_name=payload.display_name,
        role=payload.role,
        dealer_scopes=payload.dealer_scopes,
    )
    audit.record(
        action=AuditAction.USER_CREATED,
        principal=principal,
        resource_type="user",
        resource_id=created.user_id,
        detail={"email": created.email, "role": created.role.value},
    )
    return UserSummary(
        id=created.user_id,
        email=created.email,
        display_name=created.display_name,
        role=created.role,
        dealer_scopes=sorted(created.dealer_scopes),
        permissions=sorted(created.permissions),
    )


@router.patch("/users/{user_id}/role", response_model=UserSummary, summary="Change a role")
def set_role(
    user_id: str,
    role: UserRole,
    container: ContainerDep,
    principal: AdminPrincipal,
    audit: AuditDep,
) -> UserSummary:
    updated = container.users.set_role(user_id, role)
    audit.record(
        action=AuditAction.USER_UPDATED,
        principal=principal,
        resource_type="user",
        resource_id=user_id,
        detail={"role": role.value},
    )
    return UserSummary(
        id=updated.user_id,
        email=updated.email,
        display_name=updated.display_name,
        role=updated.role,
        dealer_scopes=sorted(updated.dealer_scopes),
        permissions=sorted(updated.permissions),
    )


@router.get("/audit", response_model=list[AuditEntryOut], summary="Audit log")
def audit_log(
    container: ContainerDep,
    principal: AuditPrincipal,
    audit: AuditDep,
    limit: int = 100,
    actor_id: Optional[str] = None,
    dealer_slug: Optional[str] = None,
    action: Optional[str] = None,
) -> list[AuditEntryOut]:
    entries = audit.query(
        limit=limit, actor_id=actor_id, dealer_slug=dealer_slug, action=action
    )
    return [
        AuditEntryOut(
            created_at=e.created_at,
            actor_email=e.actor_email,
            actor_role=e.actor_role,
            action=e.action,
            resource_type=e.resource_type,
            resource_id=e.resource_id,
            dealer_slug=e.dealer_slug,
            outcome=e.outcome,
            detail=e.detail or {},
        )
        for e in entries
    ]
