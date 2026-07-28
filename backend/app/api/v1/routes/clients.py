"""Dealership (client) routes.

Every response is filtered by the caller's dealer scopes, so a client-side account
cannot even enumerate the other dealerships the agency serves.
"""

from __future__ import annotations

from typing import Annotated, Optional

from fastapi import APIRouter, Depends

from app.api.v1.deps import AuditDep, ContainerDep, require, resolve_scope
from app.core.security import Permission, Principal
from app.schemas.api import DealerDetail, DealerSummary

router = APIRouter(prefix="/clients", tags=["clients"])

ReadPrincipal = Annotated[Principal, Depends(require(Permission.CLIENT_READ))]


@router.get("", response_model=list[DealerSummary], summary="List dealerships in scope")
def list_clients(
    principal: ReadPrincipal,
    container: ContainerDep,
) -> list[DealerSummary]:
    summaries: list[DealerSummary] = []
    for profile in container.repository.list_dealers():
        if not principal.can_access_dealer(profile.slug):
            continue
        scope = container.repository.scope_for(profile.slug)
        summaries.append(
            DealerSummary(
                slug=profile.slug,
                name=profile.name,
                brand=profile.brand,
                dealer_group=profile.dealer_group,
                website=profile.website,
                status=profile.status,
                trust_level=profile.provenance.trust_level.value,
                is_populated=profile.is_populated,
                intake_gaps=list(profile.intake_gaps),
                record_count=len(container.repository.records_in_scope(scope)),
            )
        )
    return summaries


@router.get("/{dealer_slug}", response_model=DealerDetail, summary="Dealership detail")
def get_client(
    dealer_slug: str,
    principal: ReadPrincipal,
    container: ContainerDep,
    audit: AuditDep,
) -> DealerDetail:
    scope = resolve_scope(dealer_slug, principal, container, audit)
    profile = container.repository.profile(scope)
    location = profile.primary_location
    packs = [
        p.key
        for p in container.knowledge_base.spec_packs
        if p.make.lower() == profile.brand.lower()
    ]

    return DealerDetail(
        slug=profile.slug,
        name=profile.name,
        brand=profile.brand,
        dealer_group=profile.dealer_group,
        website=profile.website,
        status=profile.status,
        trust_level=profile.provenance.trust_level.value,
        is_populated=profile.is_populated,
        intake_gaps=list(profile.intake_gaps),
        record_count=len(container.repository.records_in_scope(scope)),
        city=location.address.city if location else None,
        state=location.address.state if location else None,
        phones=(
            {k: v for k, v in location.phones.as_pairs()} if location else {}
        ),
        departments=[d.name for d in profile.departments],
        inventory_count=len(profile.inventory),
        lease_offer_count=len(profile.lease_offers),
        finance_offer_count=len(profile.finance_offers),
        approved_ctas=list(profile.approved_ctas),
        qa_rule_count=len(container.repository.qa_rules(scope)),
        spec_packs=sorted(packs),
    )


@router.get(
    "/{dealer_slug}/knowledge",
    summary="Knowledge records available to this dealership",
)
def list_knowledge(
    dealer_slug: str,
    principal: ReadPrincipal,
    container: ContainerDep,
    audit: AuditDep,
    collection: Optional[str] = None,
    limit: int = 200,
) -> dict:
    """Backs the source viewer. Scoped, so it can never surface another tenant's data."""
    scope = resolve_scope(dealer_slug, principal, container, audit)
    records = container.repository.records_in_scope(
        scope, collections=[collection] if collection else None
    )
    return {
        "dealer_slug": dealer_slug,
        "total": len(records),
        "collections": sorted({r.collection for r in records}),
        "records": [
            {
                "id": r.id,
                "collection": r.collection,
                "title": r.title,
                "text": r.text,
                "locator": r.locator,
                "source_type": r.source_type.value,
                "trust_level": r.trust_level.value,
                "can_substantiate": r.trust_level.permits_verified_status,
                "vehicle_key": r.vehicle_key,
                "effective_from": r.effective_from.isoformat() if r.effective_from else None,
                "effective_to": r.effective_to.isoformat() if r.effective_to else None,
            }
            for r in records[:limit]
        ],
    }
