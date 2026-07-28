"""Authentication routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.v1.deps import AuditDep, ContainerDep, PrincipalDep, client_ip
from app.core.errors import AuthenticationError
from app.modules.audit.service import AuditAction
from app.schemas.api import (
    LoginRequest,
    RefreshRequest,
    TokenResponse,
    UserSummary,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def _to_summary(principal) -> UserSummary:  # noqa: ANN001
    return UserSummary(
        id=principal.user_id,
        email=principal.email,
        display_name=principal.display_name,
        role=principal.role,
        dealer_scopes=sorted(principal.dealer_scopes),
        permissions=sorted(principal.permissions),
    )


@router.post("/login", response_model=TokenResponse, summary="Exchange credentials for tokens")
def login(
    payload: LoginRequest,
    container: ContainerDep,
    audit: AuditDep,
    request: Request,
) -> TokenResponse:
    try:
        principal = container.users.authenticate(payload.email, payload.password)
    except AuthenticationError:
        # Audit the failure without echoing whether the account exists — the response
        # must not become an account-enumeration oracle.
        audit.record(
            action=AuditAction.LOGIN_FAILED,
            outcome="denied",
            detail={"email": payload.email},
            ip_address=client_ip(request),
        )
        raise

    audit.record(
        action=AuditAction.LOGIN_SUCCEEDED,
        principal=principal,
        ip_address=client_ip(request),
    )
    return TokenResponse(
        access_token=container.tokens.issue_access_token(principal),
        refresh_token=container.tokens.issue_refresh_token(principal),
        expires_in_seconds=container.settings.access_token_ttl_minutes * 60,
        user=_to_summary(principal),
    )


@router.post("/refresh", response_model=TokenResponse, summary="Rotate an access token")
def refresh(
    payload: RefreshRequest,
    container: ContainerDep,
    audit: AuditDep,
) -> TokenResponse:
    claims = container.tokens.verify(payload.refresh_token, expected_type="refresh")
    principal = container.users.by_id(claims["sub"])
    if principal is None:
        raise AuthenticationError("The account for this token no longer exists.")

    audit.record(action=AuditAction.TOKEN_REFRESHED, principal=principal)
    return TokenResponse(
        access_token=container.tokens.issue_access_token(principal),
        refresh_token=container.tokens.issue_refresh_token(principal),
        expires_in_seconds=container.settings.access_token_ttl_minutes * 60,
        user=_to_summary(principal),
    )


@router.get("/me", response_model=UserSummary, summary="The authenticated caller")
def me(principal: PrincipalDep) -> UserSummary:
    return _to_summary(principal)
