"""Tenant-scoped access to the knowledge base.

Nothing in the pipeline touches `KnowledgeBase` directly. Every read goes through
`KnowledgeRepository`, and every read that could return client data requires a
`TenantScope`. The repository filters to:

* records belonging to **this** dealer (`tenant == scope.dealer_slug`), plus
* records belonging to **this dealer's brand** (`tenant is None and brand == scope.brand`), plus
* global internal records (QA rules, style guides — `tenant is None and brand is None`).

A record for another dealership is never returned, so no downstream component — not
retrieval, not the prompt builder, not the report — can leak one client's numbers into
another client's review.
"""

from __future__ import annotations

from typing import Iterable, Optional

from app.core.errors import DealerNotFoundError
from app.domain.enums import ClaimCategory
from app.domain.models import TenantScope
from app.modules.knowledge.loader import KnowledgeBase
from app.modules.knowledge.records import KnowledgeRecord
from app.modules.knowledge.schema import (
    ClientProfile,
    OEMBrandPack,
    QARule,
    StyleGuide,
    VehicleSpecPack,
)


class KnowledgeRepository:
    """Read-only, tenancy-enforcing façade over a loaded `KnowledgeBase`."""

    def __init__(self, knowledge_base: KnowledgeBase) -> None:
        self._kb = knowledge_base
        self._by_tenant: dict[Optional[str], list[KnowledgeRecord]] = {}
        for record in knowledge_base.records:
            self._by_tenant.setdefault(record.tenant, []).append(record)

    # -- tenancy -----------------------------------------------------------

    def scope_for(self, dealer_slug: str) -> TenantScope:
        """Build the isolation boundary for a dealership. Raises if unknown."""
        profile = self._kb.clients.get(dealer_slug)
        if profile is None:
            raise DealerNotFoundError(
                f"No dealership '{dealer_slug}' in the knowledge base.",
                details={"known_dealers": sorted(self._kb.clients)},
            )
        return TenantScope(
            dealer_slug=profile.slug,
            dealer_name=profile.name,
            brand=profile.brand,
            dealer_group=profile.dealer_group,
        )

    def list_dealers(self) -> list[ClientProfile]:
        return sorted(self._kb.clients.values(), key=lambda c: c.name)

    def profile(self, scope: TenantScope) -> ClientProfile:
        scope.assert_allows(scope.dealer_slug)
        profile = self._kb.clients.get(scope.dealer_slug)
        if profile is None:  # pragma: no cover - scope is built from a profile
            raise DealerNotFoundError(f"No dealership '{scope.dealer_slug}'.")
        return profile

    # -- records -----------------------------------------------------------

    def records_in_scope(
        self,
        scope: TenantScope,
        *,
        category: Optional[ClaimCategory] = None,
        collections: Optional[Iterable[str]] = None,
    ) -> list[KnowledgeRecord]:
        """Every record this scope is permitted to see, optionally narrowed.

        `collections` accepts prefixes: `'oem.spec'` matches `'oem.spec.horsepower'`.
        """
        brand = scope.brand.lower()
        allowed: list[KnowledgeRecord] = []

        allowed.extend(self._by_tenant.get(scope.dealer_slug, []))
        for record in self._by_tenant.get(None, []):
            if record.brand is None or record.brand.lower() == brand:
                allowed.append(record)

        if category is not None:
            allowed = [r for r in allowed if r.serves_category(category)]

        if collections is not None:
            prefixes = tuple(collections)
            allowed = [r for r in allowed if r.collection.startswith(prefixes)]

        return allowed

    def record(self, scope: TenantScope, record_id: str) -> Optional[KnowledgeRecord]:
        return next((r for r in self.records_in_scope(scope) if r.id == record_id), None)

    # -- structured lookups ------------------------------------------------

    def spec_pack(
        self, scope: TenantScope, *, year: Optional[int], make: str, model: str
    ) -> Optional[VehicleSpecPack]:
        """Specification pack lookup, refused outright for a foreign brand.

        A Toyota dealer's content is never checked against Subaru specs — the request
        raises rather than quietly returning nothing, so the mistake surfaces in logs.
        """
        scope.assert_brand(make)
        return self._kb.spec_pack(year, make, model)

    def spec_packs_for_model(
        self, scope: TenantScope, *, make: str, model: str
    ) -> list[VehicleSpecPack]:
        scope.assert_brand(make)
        return self._kb.spec_packs_for_model(make, model)

    def brand_pack(self, scope: TenantScope) -> Optional[OEMBrandPack]:
        return next(
            (p for b, p in self._kb.brand_packs.items() if b.lower() == scope.brand.lower()),
            None,
        )

    def qa_rules(self, scope: TenantScope) -> list[QARule]:
        """Internal rule packs plus this client's own rules, client rules last.

        Ordering matters: a client-specific rule with the same id overrides the agency
        default, and callers apply them in order.
        """
        rules: list[QARule] = []
        for pack in self._kb.qa_packs:
            rules.extend(pack.rules)
        rules.extend(self.profile(scope).qa_rules)

        deduped: dict[str, QARule] = {}
        for rule in rules:
            deduped[rule.id] = rule
        return list(deduped.values())

    def style_guides(self, scope: TenantScope) -> list[StyleGuide]:
        guides = [p.guide for p in self._kb.style_packs]
        guides.append(self.profile(scope).style_guide)
        return guides

    def vocabulary(self, scope: TenantScope) -> "VehicleVocabulary":
        """The make/model/trim vocabulary this scope may recognise in prose.

        Built from the knowledge tree rather than a hard-coded list, so adding a
        manufacturer or a model is a data change. Scoped to the dealership's own
        brand: content for a Toyota store is never parsed as naming a Subaru.
        """
        from app.domain.text import BOOTSTRAP_MAKES, VehicleVocabulary

        brand = scope.brand
        makes = {brand.lower(): brand}
        # Keep well-known aliases that resolve to this brand (e.g. "Mercedes").
        for alias, canonical in BOOTSTRAP_MAKES.items():
            if canonical.lower() == brand.lower():
                makes[alias] = brand

        models: set[str] = set()
        trims: dict[str, set[str]] = {}
        for pack in self._kb.spec_packs:
            if pack.make.lower() != brand.lower():
                continue
            models.add(pack.model)
            trims.setdefault(pack.model.lower(), set()).update(pack.all_trim_names())

        return VehicleVocabulary(makes=makes, models=models, trims=trims)

    def known_trims(self, scope: TenantScope, *, make: str, model: str) -> set[str]:
        return {
            trim
            for pack in self.spec_packs_for_model(scope, make=make, model=model)
            for trim in pack.all_trim_names()
        }

    def known_colors(self, scope: TenantScope, *, make: str, model: str) -> set[str]:
        return {
            color
            for pack in self.spec_packs_for_model(scope, make=make, model=model)
            for color in pack.all_exterior_colors()
        }

    def known_packages(self, scope: TenantScope, *, make: str, model: str) -> set[str]:
        oem = {
            pkg
            for pack in self.spec_packs_for_model(scope, make=make, model=model)
            for pkg in pack.all_packages()
        }
        dealer = {p.name for p in self.profile(scope).dealer_installed_packages}
        return oem | dealer

    # -- diagnostics -------------------------------------------------------

    @property
    def knowledge_base(self) -> KnowledgeBase:
        """Escape hatch for admin/diagnostic endpoints. Not for pipeline use."""
        return self._kb
