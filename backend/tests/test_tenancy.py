"""Tenant isolation.

The highest-stakes property in the platform: one dealership's data must never reach
another dealership's review. These tests assert it at every layer that could leak —
the scope object, the repository, retrieval, and the OEM brand boundary.
"""

from __future__ import annotations

from app.core.errors import CrossTenantAccessError, DealerNotFoundError
from app.domain.models import Claim, TenantScope, VehicleReference
from app.domain.enums import ClaimCategory
from tests.conftest import build_container


def test_scope_refuses_a_foreign_dealer_slug() -> None:
    scope = TenantScope(dealer_slug="example-motors", dealer_name="Example", brand="Aurora")
    try:
        scope.assert_allows("some-other-dealer")
    except CrossTenantAccessError as exc:
        assert "refusing access" in str(exc)
    else:
        raise AssertionError("Scope allowed access to another dealership's data.")


def test_scope_refuses_a_foreign_brand() -> None:
    scope = TenantScope(dealer_slug="example-motors", dealer_name="Example", brand="Aurora")
    try:
        scope.assert_brand("Toyota")
    except CrossTenantAccessError:
        return
    raise AssertionError("Scope allowed OEM data from a brand this dealer does not sell.")


def test_unknown_dealer_is_rejected_rather_than_defaulted() -> None:
    container = build_container()
    try:
        container.repository.scope_for("not-a-real-dealer")
    except DealerNotFoundError as exc:
        assert "known_dealers" in exc.details
        return
    raise AssertionError("Repository invented a scope for an unknown dealership.")


def test_records_in_scope_exclude_other_tenants() -> None:
    container = build_container()
    scope = container.repository.scope_for("example-motors")
    records = container.repository.records_in_scope(scope)

    assert records, "Expected the fixture dealer to have records."
    for record in records:
        assert record.tenant in (None, "example-motors"), (
            f"Record {record.id} belongs to tenant {record.tenant!r} but was returned "
            "for example-motors."
        )
        if record.brand is not None:
            assert record.brand.lower() == "aurora", (
                f"Record {record.id} is branded {record.brand!r}, outside this scope."
            )


def test_retrieval_never_returns_out_of_scope_evidence() -> None:
    container = build_container()
    scope = container.repository.scope_for("example-motors")
    claim = Claim(
        document_id="doc_test",
        text="The 2026 Aurora Vertex Base produces 201 horsepower.",
        verbatim="The 2026 Aurora Vertex Base produces 201 horsepower.",
        block_index=0,
        locator="Paragraph #1",
        category=ClaimCategory.HORSEPOWER,
        vehicle=VehicleReference(year=2026, make="Aurora", model="Vertex", trim="Base"),
    )
    evidence = container.retrieval.retrieve_evidence(claim, scope)

    assert evidence, "Expected evidence for a claim the knowledge base can settle."
    allowed_ids = {r.id for r in container.repository.records_in_scope(scope)}
    for item in evidence:
        assert item.record_id in allowed_ids, (
            f"Retrieval returned {item.record_id}, which is outside the tenant scope."
        )


def test_spec_lookup_for_a_foreign_brand_raises() -> None:
    container = build_container()
    scope = container.repository.scope_for("example-motors")
    try:
        container.repository.spec_pack(scope, year=2026, make="Toyota", model="Camry")
    except CrossTenantAccessError:
        return
    raise AssertionError("Repository served Toyota specs to an Aurora dealer.")
