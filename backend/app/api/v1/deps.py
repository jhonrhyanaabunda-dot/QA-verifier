"""FastAPI dependencies.

Authentication, authorization, and tenancy live here so no route has to remember to
apply them. `require(permission)` and `dealer_scope(...)` are the two the routes use;
between them they cover both halves of access control — what a caller may *do* and
which dealership they may do it *to*.
"""

from __future__ import annotations

from typing import Annotated, Callable, Optional

from fastapi import Depends, Header, Request

from app.core.di import Container, get_container
from app.core.errors import AuthenticationError
from app.core.security import Principal, TokenService
from app.domain.models import TenantScope
from app.modules.audit.service import AuditService


def container_dep() -> Container:
    return get_container()


ContainerDep = Annotated[Container, Depends(container_dep)]


def token_service(container: ContainerDep) -> TokenService:
    return container.tokens


def audit_service(container: ContainerDep) -> AuditService:
    return container.audit


AuditDep = Annotated[AuditService, Depends(audit_service)]


def current_principal(
    container: ContainerDep,
    authorization: Annotated[Optional[str], Header()] = None,
) -> Principal:
    """Resolve the caller from the bearer token."""
    if not authorization:
        raise AuthenticationError("Missing Authorization header.")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise AuthenticationError("Authorization header must be 'Bearer <token>'.")
    return container.tokens.principal_from_token(token.strip())


PrincipalDep = Annotated[Principal, Depends(current_principal)]


def require(permission: str) -> Callable[..., Principal]:
    """Dependency factory enforcing a permission, recording denials in the audit log."""

    def dependency(
        principal: PrincipalDep,
        audit: AuditDep,
        request: Request,
    ) -> Principal:
        if not principal.has(permission):
            audit.denied(
                principal=principal,
                permission=permission,
                resource_type=request.url.path,
            )
            principal.require(permission)  # raises AuthorizationError
        return principal

    return dependency


def resolve_scope(
    dealer_slug: str,
    principal: Principal,
    container: Container,
    audit: AuditService,
) -> TenantScope:
    """Build the tenant scope for a request, enforcing the caller's dealer restriction.

    Two checks, both necessary: the caller must be permitted to see this dealership,
    and the dealership must exist in the knowledge base. Failing the first is a
    security event and is audited as one.
    """
    if not principal.can_access_dealer(dealer_slug):
        audit.cross_tenant_blocked(principal=principal, requested_dealer=dealer_slug)
        principal.require_dealer(dealer_slug)
    return container.repository.scope_for(dealer_slug)


def client_ip(request: Request) -> Optional[str]:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None
