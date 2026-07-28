"""Flatten validated knowledge-base packs into searchable `KnowledgeRecord`s.

One function per pack type. Each emits records whose `text` reads as a complete
sentence, because that text is quoted verbatim as evidence in reports — a reviewer
should be able to read the excerpt and immediately see whether it settles the claim.

Adding a new fact type means adding an emitter here; nothing downstream changes.
"""

from __future__ import annotations

from typing import Iterable, Iterator, Optional

from app.domain.enums import ClaimCategory as C
from app.domain.enums import SourceType, TrustLevel
from app.modules.knowledge.records import KnowledgeRecord
from app.modules.knowledge.schema import (
    ClientProfile,
    Disclaimer,
    OEMBrandPack,
    QARulePack,
    StyleGuidePack,
    VehicleSpecPack,
)

#: Which claim categories each specification attribute is competent to decide.
SPEC_ATTRIBUTE_CATEGORIES: dict[str, list] = {
    "horsepower": [C.HORSEPOWER, C.ENGINE, C.VEHICLE_SPECIFICATION],
    "torque": [C.TORQUE, C.ENGINE, C.VEHICLE_SPECIFICATION],
    "fuel_economy_city": [C.FUEL_ECONOMY],
    "fuel_economy_highway": [C.FUEL_ECONOMY],
    "fuel_economy_combined": [C.FUEL_ECONOMY],
    "battery_capacity": [C.ENGINE, C.TECHNOLOGY, C.VEHICLE_SPECIFICATION],
    "electric_range": [C.VEHICLE_SPECIFICATION, C.TECHNOLOGY],
    "towing_capacity": [C.TOWING],
    "payload": [C.TOWING, C.VEHICLE_SPECIFICATION],
    "seating_capacity": [C.INTERIOR, C.VEHICLE_SPECIFICATION, C.DIMENSIONS],
    "cargo_capacity": [C.DIMENSIONS, C.INTERIOR],
    "wheelbase": [C.DIMENSIONS],
    "length": [C.DIMENSIONS],
    "width": [C.DIMENSIONS],
    "height": [C.DIMENSIONS],
    "curb_weight": [C.DIMENSIONS, C.VEHICLE_SPECIFICATION],
    "starting_msrp": [C.PRICING],
}

#: Spec attribute → the canonical numeric attribute a claim would use for it.
#: Keeps the knowledge base's field names and the extractor's vocabulary aligned so
#: comparison is exact rather than fuzzy.
SPEC_ATTRIBUTE_ALIASES: dict[str, str] = {
    "starting_msrp": "msrp",
    "length": "length",
    "width": "width",
    "height": "height",
}

_SPEC_LABELS = {
    "horsepower": "horsepower",
    "torque": "torque",
    "fuel_economy_city": "EPA city fuel economy",
    "fuel_economy_highway": "EPA highway fuel economy",
    "fuel_economy_combined": "EPA combined fuel economy",
    "battery_capacity": "battery capacity",
    "electric_range": "EPA-estimated electric range",
    "towing_capacity": "maximum towing capacity",
    "payload": "maximum payload",
    "seating_capacity": "seating capacity",
    "cargo_capacity": "cargo capacity",
    "wheelbase": "wheelbase",
    "length": "overall length",
    "width": "overall width",
    "height": "overall height",
    "curb_weight": "curb weight",
    "starting_msrp": "starting MSRP",
}


def _rid(*parts: object) -> str:
    return ":".join(str(p).strip().lower().replace(" ", "-") for p in parts if p is not None)


# ---------------------------------------------------------------------------
# Client profile
# ---------------------------------------------------------------------------


def index_client_profile(profile: ClientProfile, file_path: str) -> list[KnowledgeRecord]:
    """Emit every verifiable fact held in a dealership profile."""
    records: list[KnowledgeRecord] = []
    tenant = profile.slug
    trust = profile.provenance.trust_level

    def add(
        *,
        rid: str,
        collection: str,
        title: str,
        text: str,
        path: str,
        categories: list,
        source: SourceType = SourceType.CLIENT_KNOWLEDGE_BASE,
        record_trust: Optional[TrustLevel] = None,
        **kwargs: object,
    ) -> None:
        records.append(
            KnowledgeRecord(
                id=rid,
                collection=collection,
                source_type=source,
                trust_level=record_trust or trust,
                title=title,
                text=text,
                locator=f"{file_path}#{path}",
                tenant=tenant,
                brand=profile.brand,
                categories=categories,
                **kwargs,  # type: ignore[arg-type]
            )
        )

    # --- Identity -----------------------------------------------------------
    add(
        rid=_rid(tenant, "identity"),
        collection="client.identity",
        title=f"{profile.name} — dealership identity",
        text=(
            f"{profile.name} is an authorized {profile.brand} dealership"
            + (f" and part of the {profile.dealer_group}." if profile.dealer_group else ".")
            + (f" Its official website is {profile.website}." if profile.website else "")
        ),
        path="identity",
        categories=[C.DEALER_INFORMATION],
        attributes={
            "name": profile.name,
            "brand": profile.brand,
            "dealer_group": profile.dealer_group,
            "website": profile.website,
        },
    )

    # --- Locations, contact, hours -----------------------------------------
    for li, location in enumerate(profile.locations):
        base = f"locations[{li}]"
        if location.address.as_text():
            add(
                rid=_rid(tenant, "address", li),
                collection="client.address",
                title=f"{profile.name} — {location.label} address",
                text=f"The {location.label} location of {profile.name} is at {location.address.as_text()}.",
                path=f"{base}.address",
                categories=[C.DEALER_INFORMATION, C.CONTACT_INFORMATION],
                attributes=location.address.model_dump(),
            )

        for kind, number in location.phones.as_pairs():
            add(
                rid=_rid(tenant, "phone", li, kind),
                collection="client.phone",
                title=f"{profile.name} — {kind} phone",
                text=f"The {kind} phone number for {profile.name} is {number}.",
                path=f"{base}.phones.{kind}",
                categories=[C.CONTACT_INFORMATION, C.DEALER_INFORMATION],
                attributes={"department": kind, "phone": number},
            )

        for dept in ("sales", "service", "parts", "finance"):
            entries = getattr(location.hours, dept)
            if not entries:
                continue
            add(
                rid=_rid(tenant, "hours", li, dept),
                collection="client.hours",
                title=f"{profile.name} — {dept} hours",
                text=(
                    f"{profile.name} {dept} department hours: "
                    + "; ".join(e.as_text() for e in entries)
                    + "."
                ),
                path=f"{base}.hours.{dept}",
                categories=[C.BUSINESS_HOURS, C.DEALER_INFORMATION],
                attributes={"department": dept, "entries": [e.model_dump() for e in entries]},
            )

    # --- Departments --------------------------------------------------------
    for di, dept in enumerate(profile.departments):
        detail = dept.description or ", ".join(dept.services) or "no published detail"
        add(
            rid=_rid(tenant, "department", dept.name),
            collection="client.department",
            title=f"{profile.name} — {dept.name} department",
            text=f"{profile.name} {dept.name} department: {detail}.",
            path=f"departments[{di}]",
            categories=[C.DEALER_INFORMATION, C.CONTACT_INFORMATION],
            attributes=dept.model_dump(),
        )

    # --- Inventory ----------------------------------------------------------
    for ii, item in enumerate(profile.inventory):
        vehicle = " ".join(str(p) for p in (item.year, item.make, item.model, item.trim) if p)
        add(
            rid=_rid(tenant, "inventory", item.stock_number or item.vin or ii),
            collection="client.inventory",
            title=f"{profile.name} — inventory: {vehicle}",
            text=(
                f"{profile.name} inventory as of {item.as_of.isoformat()}: {item.quantity} × "
                f"{vehicle}"
                + (f" in {item.exterior_color}" if item.exterior_color else "")
                + f", status {item.status}."
            ),
            path=f"inventory[{ii}]",
            categories=[C.AVAILABILITY, C.PRICING],
            record_trust=item.provenance.trust_level,
            vehicle_key=f"{item.year} {item.make} {item.model}",
            published_at=item.as_of,
            attributes=item.model_dump(mode="json"),
        )

    # --- Offers -------------------------------------------------------------
    # Each offer emits a narrative record plus one record per advertised term. The
    # per-term records are what let the deterministic adjudicator compare "$319 per
    # month" against a stored number — and, because each carries the offer's effective
    # window, what lets the policy resolve an expired offer to OUTDATED instead of
    # quietly verifying terms the dealership can no longer honour.
    for oi, lease in enumerate(profile.lease_offers):
        vehicle_key = f"{lease.year} {lease.make} {lease.model}"
        add(
            rid=_rid(tenant, "lease", oi),
            collection="client.lease_offer",
            title=f"{profile.name} — lease offer: {vehicle_key}",
            text=f"{profile.name} advertised offer. {lease.as_text()}"
            + (f" Requires {lease.tier_requirement}." if lease.tier_requirement else ""),
            path=f"lease_offers[{oi}]",
            categories=[C.LEASE_OFFER, C.PRICING],
            record_trust=lease.provenance.trust_level,
            vehicle_key=vehicle_key,
            effective_from=lease.effective.start,
            effective_to=lease.effective.end,
            attributes=lease.model_dump(mode="json"),
        )
        for attribute, value, unit, label in (
            ("monthly_payment", lease.monthly_payment, "usd", "monthly lease payment"),
            ("lease_term_months", float(lease.term_months), "months", "lease term"),
            ("due_at_signing", lease.due_at_signing, "usd", "amount due at signing"),
            ("mileage_allowance", float(lease.annual_mileage), "mi", "annual mileage allowance"),
        ):
            add(
                rid=_rid(tenant, "lease", oi, label),
                collection="client.lease_offer.term",
                title=f"{profile.name} — {vehicle_key} {label}",
                text=(
                    f"The advertised {label} for the {vehicle_key} at {profile.name} is "
                    f"{value:,.0f} {unit}."
                ),
                path=f"lease_offers[{oi}]",
                categories=[C.LEASE_OFFER, C.PRICING],
                record_trust=lease.provenance.trust_level,
                vehicle_key=vehicle_key,
                effective_from=lease.effective.start,
                effective_to=lease.effective.end,
                attributes={
                    "attribute": attribute,
                    "value": value,
                    "unit": unit,
                    "term": label,
                    "trim": lease.trim,
                },
            )

    for oi, finance in enumerate(profile.finance_offers):
        vehicle_key = f"{finance.year} {finance.make} {finance.model}"
        add(
            rid=_rid(tenant, "finance", oi),
            collection="client.finance_offer",
            title=f"{profile.name} — finance offer: {vehicle_key}",
            text=f"{profile.name} advertised offer. {finance.as_text()}"
            + (f" Requires {finance.tier_requirement}." if finance.tier_requirement else ""),
            path=f"finance_offers[{oi}]",
            categories=[C.FINANCE_OFFER, C.PRICING],
            record_trust=finance.provenance.trust_level,
            vehicle_key=vehicle_key,
            effective_from=finance.effective.start,
            effective_to=finance.effective.end,
            attributes=finance.model_dump(mode="json"),
        )
        terms: list[tuple[str, Optional[float], str, str]] = [
            ("apr", finance.apr, "%", "APR"),
            ("finance_term_months", float(finance.term_months), "months", "finance term"),
            ("cash_back", finance.cash_back, "usd", "cash back allowance"),
        ]
        for attribute, value, unit, label in terms:
            if value is None:
                continue
            add(
                rid=_rid(tenant, "finance", oi, label),
                collection="client.finance_offer.term",
                title=f"{profile.name} — {vehicle_key} {label}",
                text=(
                    f"The advertised {label} for the {vehicle_key} at {profile.name} is "
                    f"{value:,.1f} {unit}."
                ),
                path=f"finance_offers[{oi}]",
                categories=[C.FINANCE_OFFER, C.PRICING],
                record_trust=finance.provenance.trust_level,
                vehicle_key=vehicle_key,
                effective_from=finance.effective.start,
                effective_to=finance.effective.end,
                attributes={
                    "attribute": attribute,
                    "value": value,
                    "unit": unit,
                    "term": label,
                    "trim": finance.trim,
                },
            )

    # --- Dealer-installed packages -----------------------------------------
    for pi, pkg in enumerate(profile.dealer_installed_packages):
        contents = ", ".join(pkg.contents) if pkg.contents else pkg.description or "unspecified"
        price = f" Priced at ${pkg.price:,.0f}." if pkg.price else ""
        add(
            rid=_rid(tenant, "package", pkg.name),
            collection="client.package",
            title=f"{profile.name} — dealer-installed package: {pkg.name}",
            text=(
                f"{pkg.name} is a dealer-installed package offered by {profile.name}, "
                f"not a factory option. Contents: {contents}.{price}"
            ),
            path=f"dealer_installed_packages[{pi}]",
            categories=[C.VEHICLE_SPECIFICATION, C.PRICING, C.EXTERIOR, C.INTERIOR],
            record_trust=pkg.provenance.trust_level,
            attributes=pkg.model_dump(mode="json"),
        )

    # --- Editorial policy ---------------------------------------------------
    if profile.approved_marketing_language:
        add(
            rid=_rid(tenant, "approved-language"),
            collection="client.approved_language",
            title=f"{profile.name} — approved marketing language",
            text="Client-approved marketing phrases: " + "; ".join(profile.approved_marketing_language) + ".",
            path="approved_marketing_language",
            categories=[C.MARKETING_CLAIM],
            attributes={"phrases": profile.approved_marketing_language},
        )
    if profile.prohibited_language:
        add(
            rid=_rid(tenant, "prohibited-language"),
            collection="client.prohibited_language",
            title=f"{profile.name} — prohibited language",
            text="Language this client prohibits: " + "; ".join(profile.prohibited_language) + ".",
            path="prohibited_language",
            categories=[C.MARKETING_CLAIM, C.LEGAL_STATEMENT],
            attributes={"phrases": profile.prohibited_language},
        )
    if profile.approved_ctas:
        add(
            rid=_rid(tenant, "approved-ctas"),
            collection="client.approved_cta",
            title=f"{profile.name} — approved calls to action",
            text="Approved calls to action: " + "; ".join(profile.approved_ctas) + ".",
            path="approved_ctas",
            categories=[C.MARKETING_CLAIM],
            attributes={"ctas": profile.approved_ctas},
        )

    records.extend(
        _index_disclaimers(
            profile.required_disclaimers,
            file_path=file_path,
            path_prefix="required_disclaimers",
            owner=profile.name,
            tenant=tenant,
            brand=profile.brand,
            source=SourceType.CLIENT_KNOWLEDGE_BASE,
        )
    )

    for ri, rule in enumerate(profile.qa_rules):
        add(
            rid=_rid(tenant, "qa-rule", rule.id),
            collection="client.qa_rule",
            title=f"{profile.name} — QA rule {rule.id}",
            text=f"Client QA rule {rule.id}: {rule.description} Remedy: {rule.recommendation}",
            path=f"qa_rules[{ri}]",
            categories=[],
            source=SourceType.INTERNAL_QA_RULE,
            attributes=rule.model_dump(),
        )

    return records


# ---------------------------------------------------------------------------
# OEM
# ---------------------------------------------------------------------------


def index_vehicle_spec_pack(pack: VehicleSpecPack, file_path: str) -> list[KnowledgeRecord]:
    """Emit one record per specification attribute per trim, plus feature lists."""
    records: list[KnowledgeRecord] = []
    vehicle_key = pack.key
    trust = pack.provenance.trust_level
    published = pack.provenance.captured_at

    def add(
        *,
        rid: str,
        collection: str,
        title: str,
        text: str,
        path: str,
        categories: list,
        **attrs: object,
    ) -> None:
        records.append(
            KnowledgeRecord(
                id=rid,
                collection=collection,
                source_type=SourceType.OEM_SPECIFICATION,
                trust_level=trust,
                title=title,
                text=text,
                locator=f"{file_path}#{path}",
                tenant=None,
                brand=pack.make,
                categories=categories,
                vehicle_key=vehicle_key,
                published_at=published,
                attributes=dict(attrs),
            )
        )

    for ti, trim in enumerate(pack.trims):
        label = f"{vehicle_key} {trim.name}"
        base = f"trims[{ti}]"

        for attribute, spec in trim.spec_pairs():
            add(
                rid=_rid(vehicle_key, trim.name, attribute),
                collection=f"oem.spec.{attribute}",
                title=f"{label} — {_SPEC_LABELS.get(attribute, attribute)}",
                text=(
                    f"The {label} has a {_SPEC_LABELS.get(attribute, attribute)} of "
                    f"{spec.as_text()}."
                ),
                path=f"{base}.{attribute}",
                categories=SPEC_ATTRIBUTE_CATEGORIES.get(attribute, [C.VEHICLE_SPECIFICATION]),
                attribute=SPEC_ATTRIBUTE_ALIASES.get(attribute, attribute),
                value=spec.value,
                unit=spec.unit,
                trim=trim.name,
            )

        if trim.engine:
            add(
                rid=_rid(vehicle_key, trim.name, "engine"),
                collection="oem.spec.engine",
                title=f"{label} — engine",
                text=f"The {label} is equipped with a {trim.engine}.",
                path=f"{base}.engine",
                categories=[C.ENGINE, C.VEHICLE_SPECIFICATION],
                trim=trim.name,
                engine=trim.engine,
            )
        if trim.transmission:
            add(
                rid=_rid(vehicle_key, trim.name, "transmission"),
                collection="oem.spec.transmission",
                title=f"{label} — transmission",
                text=f"The {label} uses a {trim.transmission}.",
                path=f"{base}.transmission",
                categories=[C.TRANSMISSION, C.VEHICLE_SPECIFICATION],
                trim=trim.name,
            )
        if trim.drivetrain:
            add(
                rid=_rid(vehicle_key, trim.name, "drivetrain"),
                collection="oem.spec.drivetrain",
                title=f"{label} — drivetrain",
                text=f"The {label} is available with {', '.join(trim.drivetrain)}.",
                path=f"{base}.drivetrain",
                categories=[C.DRIVETRAIN, C.VEHICLE_SPECIFICATION],
                trim=trim.name,
                drivetrain=trim.drivetrain,
            )
        if trim.fuel_type:
            add(
                rid=_rid(vehicle_key, trim.name, "fuel-type"),
                collection="oem.spec.fuel_type",
                title=f"{label} — fuel type",
                text=f"The {label} runs on {trim.fuel_type}.",
                path=f"{base}.fuel_type",
                categories=[C.ENGINE, C.VEHICLE_SPECIFICATION],
                trim=trim.name,
            )

        for field, categories, phrase in (
            ("standard_features", [C.VEHICLE_SPECIFICATION, C.TECHNOLOGY], "includes as standard"),
            ("optional_features", [C.VEHICLE_SPECIFICATION, C.TECHNOLOGY], "offers as options"),
            ("driver_assistance", [C.SAFETY, C.TECHNOLOGY], "offers driver assistance systems"),
            ("safety_features", [C.SAFETY], "includes safety features"),
            ("infotainment", [C.TECHNOLOGY, C.INTERIOR], "includes infotainment features"),
            ("packages", [C.VEHICLE_SPECIFICATION], "offers factory packages"),
            ("exterior_colors", [C.EXTERIOR], "is available in exterior colors"),
            ("interior_colors", [C.INTERIOR], "is available in interior colors"),
        ):
            values = getattr(trim, field)
            if not values:
                continue
            add(
                rid=_rid(vehicle_key, trim.name, field),
                collection=f"oem.spec.{field}",
                title=f"{label} — {field.replace('_', ' ')}",
                text=f"The {label} {phrase}: {', '.join(values)}.",
                path=f"{base}.{field}",
                categories=categories,
                trim=trim.name,
                field=field,
                values=values,
            )

    add(
        rid=_rid(vehicle_key, "trim-lineup"),
        collection="oem.spec.trim_lineup",
        title=f"{vehicle_key} — trim lineup",
        text=f"The {vehicle_key} is offered in these trims: {', '.join(pack.all_trim_names())}.",
        path="trims",
        categories=[C.VEHICLE_SPECIFICATION],
        trims=pack.all_trim_names(),
    )

    for wi, term in enumerate(pack.warranty):
        add(
            rid=_rid(vehicle_key, "warranty", term.name),
            collection="oem.warranty",
            title=f"{vehicle_key} — {term.name}",
            text=f"The {vehicle_key} carries a {term.as_text()}."
            + (f" {term.description}" if term.description else ""),
            path=f"warranty[{wi}]",
            categories=[C.WARRANTY],
            **term.model_dump(),
        )

    if pack.status == "discontinued":
        add(
            rid=_rid(vehicle_key, "status"),
            collection="oem.spec.status",
            title=f"{vehicle_key} — model status",
            text=(
                f"The {vehicle_key} is discontinued"
                + (f" after the {pack.discontinued_after} model year." if pack.discontinued_after else ".")
            ),
            path="status",
            categories=[C.VEHICLE_SPECIFICATION, C.AVAILABILITY],
            status=pack.status,
        )

    return records


def index_oem_brand_pack(pack: OEMBrandPack, file_path: str) -> list[KnowledgeRecord]:
    records: list[KnowledgeRecord] = []
    trust = pack.provenance.trust_level

    for ti, term in enumerate(pack.terminology):
        wrong = (
            " Do not write: " + ", ".join(f'"{v}"' for v in term.incorrect_variants) + "."
            if term.incorrect_variants
            else ""
        )
        records.append(
            KnowledgeRecord(
                id=_rid(pack.brand, "term", term.official),
                collection="oem.terminology",
                source_type=SourceType.OEM_MEDIA_RESOURCE,
                trust_level=trust,
                title=f"{pack.brand} terminology — {term.official}",
                text=(
                    f'{pack.brand} official {term.category} name is "{term.official}'
                    f'{term.trademark or ""}".{wrong}'
                    + (f" {term.usage_note}" if term.usage_note else "")
                ),
                locator=f"{file_path}#terminology[{ti}]",
                brand=pack.brand,
                categories=[],
                attributes=term.model_dump(),
            )
        )

    if pack.approved_awards:
        records.append(
            KnowledgeRecord(
                id=_rid(pack.brand, "awards"),
                collection="oem.awards",
                source_type=SourceType.OEM_PRESS_RELEASE,
                trust_level=trust,
                title=f"{pack.brand} — published awards",
                text=f"{pack.brand} awards published by the manufacturer: "
                + "; ".join(pack.approved_awards)
                + ".",
                locator=f"{file_path}#approved_awards",
                brand=pack.brand,
                categories=[C.MARKETING_CLAIM, C.COMPARISON],
                attributes={"awards": pack.approved_awards},
            )
        )

    for wi, term in enumerate(pack.default_warranty):
        records.append(
            KnowledgeRecord(
                id=_rid(pack.brand, "default-warranty", term.name),
                collection="oem.warranty",
                source_type=SourceType.OEM_SPECIFICATION,
                trust_level=trust,
                title=f"{pack.brand} — {term.name}",
                text=f"{pack.brand} standard coverage — {term.as_text()}."
                + (f" {term.description}" if term.description else ""),
                locator=f"{file_path}#default_warranty[{wi}]",
                brand=pack.brand,
                categories=[C.WARRANTY],
                attributes=term.model_dump(),
            )
        )

    records.extend(
        _index_disclaimers(
            pack.required_disclaimers,
            file_path=file_path,
            path_prefix="required_disclaimers",
            owner=pack.brand,
            tenant=None,
            brand=pack.brand,
            source=SourceType.OEM_MEDIA_RESOURCE,
        )
    )
    return records


# ---------------------------------------------------------------------------
# Internal packs
# ---------------------------------------------------------------------------


def index_qa_rule_pack(pack: QARulePack, file_path: str) -> list[KnowledgeRecord]:
    return [
        KnowledgeRecord(
            id=_rid("qa", pack.id, rule.id),
            collection="internal.qa_rule",
            source_type=SourceType.INTERNAL_QA_RULE,
            trust_level=pack.provenance.trust_level,
            title=f"QA rule {rule.id} — {pack.name}",
            text=f"Internal QA rule {rule.id}: {rule.description} Remedy: {rule.recommendation}",
            locator=f"{file_path}#rules[{i}]",
            categories=[],
            attributes=rule.model_dump(),
        )
        for i, rule in enumerate(pack.rules)
    ]


def index_style_guide_pack(pack: StyleGuidePack, file_path: str) -> list[KnowledgeRecord]:
    guide = pack.guide
    lines: list[str] = []
    if guide.tone:
        lines.append(f"Tone: {guide.tone}.")
    if guide.reading_level:
        lines.append(f"Target reading level: {guide.reading_level}.")
    if guide.preferred_terms:
        lines.append(
            "Preferred terms: "
            + "; ".join(f'use "{v}" rather than "{k}"' for k, v in guide.preferred_terms.items())
            + "."
        )
    if guide.prohibited_terms:
        lines.append("Prohibited terms: " + ", ".join(guide.prohibited_terms) + ".")
    lines.extend(guide.capitalization_rules)
    lines.extend(guide.notes)

    return [
        KnowledgeRecord(
            id=_rid("style", pack.id),
            collection="internal.style_guide",
            source_type=SourceType.INTERNAL_STYLE_GUIDE,
            trust_level=pack.provenance.trust_level,
            title=f"Style guide — {pack.name}",
            text=" ".join(lines) or "No style rules defined.",
            locator=f"{file_path}#guide",
            categories=[],
            attributes=guide.model_dump(),
        )
    ]


# ---------------------------------------------------------------------------
# Shared
# ---------------------------------------------------------------------------


def _index_disclaimers(
    disclaimers: Iterable[Disclaimer],
    *,
    file_path: str,
    path_prefix: str,
    owner: str,
    tenant: Optional[str],
    brand: Optional[str],
    source: SourceType,
) -> Iterator[KnowledgeRecord]:
    for di, disclaimer in enumerate(disclaimers):
        applies = ", ".join(disclaimer.applies_to) or "all content"
        yield KnowledgeRecord(
            id=_rid(tenant or brand or "global", "disclaimer", disclaimer.id),
            collection="disclaimer",
            source_type=source,
            trust_level=disclaimer.provenance.trust_level,
            title=f"{owner} — required disclaimer {disclaimer.id}",
            text=(
                f"Required disclaimer '{disclaimer.id}' (applies to {applies}): "
                f"{disclaimer.text}"
            ),
            locator=f"{file_path}#{path_prefix}[{di}]",
            tenant=tenant,
            brand=brand,
            categories=[C.LEGAL_STATEMENT],
            attributes=disclaimer.model_dump(),
        )
