"""Knowledge-base schemas.

These models are the contract for every YAML file under `knowledge/`. Adding a
dealership or a manufacturer means adding a file that satisfies these schemas — never
changing application code. `extra="forbid"` throughout means a typo in a key is a
loud validation failure at load time rather than a silently ignored field that makes
the engine answer "unsupported" for reasons nobody can see.

Provenance is mandatory on every record-bearing structure. The engine's trust model
depends on knowing *where* a fact came from and *whether anyone signed off on it*.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.enums import TrustLevel

SCHEMA_VERSION = 1


class KBModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# ---------------------------------------------------------------------------
# Shared building blocks
# ---------------------------------------------------------------------------


class Provenance(KBModel):
    """Where a record came from and who vouched for it.

    `trust_level` is the single most consequential field in the knowledge base: it
    determines the ceiling on both the verdict and the confidence any claim backed by
    this record can reach.
    """

    source: str = Field(description="Human description, e.g. 'Nissan USA press kit 2026-03-11'.")
    trust_level: TrustLevel
    url: Optional[str] = None
    captured_at: Optional[date] = None
    verified_by: Optional[str] = Field(
        default=None, description="Person or system that confirmed this record."
    )
    verified_at: Optional[date] = None
    notes: Optional[str] = None

    @model_validator(mode="after")
    def _verified_records_name_a_verifier(self) -> "Provenance":
        if self.trust_level is TrustLevel.CLIENT_VERIFIED and not self.verified_by:
            raise ValueError(
                "trust_level 'client_verified' requires 'verified_by' — a record cannot "
                "claim sign-off without naming who signed off."
            )
        return self


class EffectiveWindow(KBModel):
    """Validity period for time-bound records (offers, incentives, pricing)."""

    start: Optional[date] = None
    end: Optional[date] = None

    def covers(self, when: date) -> bool:
        if self.start and when < self.start:
            return False
        if self.end and when > self.end:
            return False
        return True


class Address(KBModel):
    street: Optional[str] = None
    street2: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    postal_code: Optional[str] = None
    country: str = "US"

    def as_text(self) -> str:
        parts = [self.street, self.street2, self.city, self.state, self.postal_code]
        return ", ".join(p for p in parts if p)


class PhoneSet(KBModel):
    main: Optional[str] = None
    sales: Optional[str] = None
    service: Optional[str] = None
    parts: Optional[str] = None
    finance: Optional[str] = None
    collision: Optional[str] = None
    fax: Optional[str] = None

    def as_pairs(self) -> list[tuple[str, str]]:
        return [(k, v) for k, v in self.model_dump().items() if v]


class HoursEntry(KBModel):
    day: str = Field(description="monday … sunday, or 'monday-friday'.")
    open: Optional[str] = Field(default=None, description="24h 'HH:MM', or null if closed.")
    close: Optional[str] = None
    closed: bool = False

    @model_validator(mode="after")
    def _open_or_closed(self) -> "HoursEntry":
        if not self.closed and not (self.open and self.close):
            raise ValueError(
                f"Hours for '{self.day}' must supply both open and close, or set closed: true."
            )
        return self

    def as_text(self) -> str:
        return f"{self.day.title()}: {'Closed' if self.closed else f'{self.open} - {self.close}'}"


class DepartmentHours(KBModel):
    sales: list[HoursEntry] = Field(default_factory=list)
    service: list[HoursEntry] = Field(default_factory=list)
    parts: list[HoursEntry] = Field(default_factory=list)
    finance: list[HoursEntry] = Field(default_factory=list)


class Department(KBModel):
    name: str
    phone: Optional[str] = None
    email: Optional[str] = None
    manager: Optional[str] = None
    description: Optional[str] = None
    services: list[str] = Field(default_factory=list)


class Location(KBModel):
    label: str = "Main"
    address: Address = Field(default_factory=Address)
    phones: PhoneSet = Field(default_factory=PhoneSet)
    hours: DepartmentHours = Field(default_factory=DepartmentHours)


# ---------------------------------------------------------------------------
# Client: commercial records
# ---------------------------------------------------------------------------


class InventoryItem(KBModel):
    """A vehicle the dealer actually has or can order.

    Availability claims ("in stock now", "available today") are checked against this
    collection, which is why `as_of` is required — inventory truth decays in hours.
    """

    stock_number: Optional[str] = None
    vin: Optional[str] = None
    year: int
    make: str
    model: str
    trim: Optional[str] = None
    exterior_color: Optional[str] = None
    interior_color: Optional[str] = None
    status: str = Field(default="in_stock", description="in_stock | in_transit | on_order | sold")
    quantity: int = 1
    msrp: Optional[float] = None
    dealer_price: Optional[float] = None
    packages: list[str] = Field(default_factory=list)
    as_of: date
    provenance: Provenance


class LeaseOffer(KBModel):
    year: int
    make: str
    model: str
    trim: Optional[str] = None
    monthly_payment: float
    term_months: int
    due_at_signing: float
    annual_mileage: int
    residual_value: Optional[float] = None
    money_factor: Optional[float] = None
    security_deposit: Optional[float] = None
    tier_requirement: Optional[str] = Field(
        default=None, description="e.g. 'Tier 1 credit approval through NMAC'."
    )
    stock_restriction: Optional[str] = None
    effective: EffectiveWindow
    disclaimer_ids: list[str] = Field(default_factory=list)
    provenance: Provenance

    def as_text(self) -> str:
        vehicle = " ".join(str(p) for p in (self.year, self.make, self.model, self.trim) if p)
        return (
            f"{vehicle} lease: ${self.monthly_payment:,.0f} per month for {self.term_months} "
            f"months, ${self.due_at_signing:,.0f} due at signing, {self.annual_mileage:,} "
            f"miles per year."
        )


class FinanceOffer(KBModel):
    year: int
    make: str
    model: str
    trim: Optional[str] = None
    apr: float = Field(description="Annual percentage rate, e.g. 1.9 for 1.9% APR.")
    term_months: int
    cash_back: Optional[float] = None
    down_payment: Optional[float] = None
    tier_requirement: Optional[str] = None
    effective: EffectiveWindow
    disclaimer_ids: list[str] = Field(default_factory=list)
    provenance: Provenance

    def as_text(self) -> str:
        vehicle = " ".join(str(p) for p in (self.year, self.make, self.model, self.trim) if p)
        cash = f", ${self.cash_back:,.0f} cash back" if self.cash_back else ""
        return f"{vehicle} finance: {self.apr}% APR for {self.term_months} months{cash}."


class DealerPackage(KBModel):
    """A dealer-installed accessory package.

    Kept separate from OEM packages so the engine can tell a fabricated factory option
    from a legitimate dealer add-on.
    """

    name: str
    price: Optional[float] = None
    contents: list[str] = Field(default_factory=list)
    applies_to: list[str] = Field(default_factory=list, description="Model names, or empty for all.")
    description: Optional[str] = None
    provenance: Provenance


class Disclaimer(KBModel):
    """Legally required text that must appear when a trigger condition is met."""

    id: str
    text: str
    applies_to: list[str] = Field(
        default_factory=list,
        description="Categories requiring it: lease_offer, finance_offer, pricing, mpg, towing.",
    )
    mandatory: bool = True
    provenance: Provenance


class StyleGuide(KBModel):
    tone: Optional[str] = None
    reading_level: Optional[str] = None
    preferred_terms: dict[str, str] = Field(
        default_factory=dict, description="{'pre-owned': 'used'} → prefer the value over the key."
    )
    prohibited_terms: list[str] = Field(default_factory=list)
    capitalization_rules: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class QARule(KBModel):
    """An internal QA rule expressed declaratively.

    `trigger` is a regular expression evaluated against the content; when it matches
    and `requires` is absent from the document, a finding is raised. This is how the
    agency encodes house rules without shipping code.
    """

    id: str
    description: str
    severity: str = Field(default="MEDIUM", description="CRITICAL | HIGH | MEDIUM | LOW")
    applies_to_content_types: list[str] = Field(default_factory=list)
    trigger: Optional[str] = Field(default=None, description="Regex that arms the rule.")
    requires: Optional[str] = Field(default=None, description="Regex that must also be present.")
    forbids: Optional[str] = Field(default=None, description="Regex that must NOT be present.")
    recommendation: str

    @field_validator("severity")
    @classmethod
    def _known_severity(cls, v: str) -> str:
        allowed = {"CRITICAL", "HIGH", "MEDIUM", "LOW"}
        if v.upper() not in allowed:
            raise ValueError(f"severity must be one of {sorted(allowed)}")
        return v.upper()

    @model_validator(mode="after")
    def _actionable(self) -> "QARule":
        if not (self.requires or self.forbids):
            raise ValueError(f"QA rule '{self.id}' must define either 'requires' or 'forbids'.")
        return self


class ClientProfile(KBModel):
    """One dealership. The tenant boundary of the entire platform."""

    schema_version: int = SCHEMA_VERSION
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,63}$")
    name: str
    brand: str
    dealer_group: Optional[str] = None
    website: Optional[str] = None
    status: str = Field(
        default="active", description="active | pending_intake | archived"
    )
    provenance: Provenance

    locations: list[Location] = Field(default_factory=list)
    departments: list[Department] = Field(default_factory=list)

    inventory: list[InventoryItem] = Field(default_factory=list)
    lease_offers: list[LeaseOffer] = Field(default_factory=list)
    finance_offers: list[FinanceOffer] = Field(default_factory=list)
    dealer_installed_packages: list[DealerPackage] = Field(default_factory=list)

    approved_marketing_language: list[str] = Field(default_factory=list)
    prohibited_language: list[str] = Field(default_factory=list)
    required_disclaimers: list[Disclaimer] = Field(default_factory=list)
    approved_ctas: list[str] = Field(default_factory=list)
    style_guide: StyleGuide = Field(default_factory=StyleGuide)
    qa_rules: list[QARule] = Field(default_factory=list)

    intake_gaps: list[str] = Field(
        default_factory=list,
        description="Fields known to be missing. Surfaced verbatim in UNSUPPORTED verdicts.",
    )

    @property
    def primary_location(self) -> Optional[Location]:
        return self.locations[0] if self.locations else None

    @property
    def is_populated(self) -> bool:
        """Whether this profile holds enough data to verify dealer-level claims."""
        return bool(self.locations and self.locations[0].address.city)


# ---------------------------------------------------------------------------
# OEM
# ---------------------------------------------------------------------------


class SpecValue(KBModel):
    """A single specification datum with its own provenance and units.

    Per-attribute provenance matters: a spec sheet may be official for horsepower and
    provisional for towing, and the engine must not launder the former's authority
    onto the latter.
    """

    value: Any
    unit: Optional[str] = None
    note: Optional[str] = None
    source: Optional[str] = None

    def as_text(self) -> str:
        unit = f" {self.unit}" if self.unit else ""
        note = f" ({self.note})" if self.note else ""
        return f"{self.value}{unit}{note}"


class TrimSpec(KBModel):
    """Specifications for one trim level of one model year."""

    name: str
    engine: Optional[str] = None
    horsepower: Optional[SpecValue] = None
    torque: Optional[SpecValue] = None
    transmission: Optional[str] = None
    drivetrain: Optional[list[str]] = Field(
        default=None, description="Available drivetrains, e.g. ['FWD', 'AWD']."
    )
    fuel_type: Optional[str] = None
    fuel_economy_city: Optional[SpecValue] = None
    fuel_economy_highway: Optional[SpecValue] = None
    fuel_economy_combined: Optional[SpecValue] = None
    battery_capacity: Optional[SpecValue] = None
    electric_range: Optional[SpecValue] = None
    towing_capacity: Optional[SpecValue] = None
    payload: Optional[SpecValue] = None
    seating_capacity: Optional[SpecValue] = None
    cargo_capacity: Optional[SpecValue] = None
    wheelbase: Optional[SpecValue] = None
    length: Optional[SpecValue] = None
    width: Optional[SpecValue] = None
    height: Optional[SpecValue] = None
    curb_weight: Optional[SpecValue] = None
    starting_msrp: Optional[SpecValue] = None
    exterior_colors: list[str] = Field(default_factory=list)
    interior_colors: list[str] = Field(default_factory=list)
    packages: list[str] = Field(default_factory=list)
    standard_features: list[str] = Field(default_factory=list)
    optional_features: list[str] = Field(default_factory=list)
    driver_assistance: list[str] = Field(default_factory=list)
    safety_features: list[str] = Field(default_factory=list)
    infotainment: list[str] = Field(default_factory=list)

    def spec_pairs(self) -> list[tuple[str, SpecValue]]:
        """Every populated `SpecValue`, as `(attribute, value)`."""
        pairs: list[tuple[str, SpecValue]] = []
        for name, value in self.model_dump(exclude_none=True).items():
            attr = getattr(self, name)
            if isinstance(attr, SpecValue):
                pairs.append((name, attr))
        return pairs


class WarrantyTerm(KBModel):
    name: str
    years: Optional[int] = None
    miles: Optional[int] = None
    description: Optional[str] = None

    def as_text(self) -> str:
        span = "/".join(
            part
            for part in (
                f"{self.years} years" if self.years else "",
                f"{self.miles:,} miles" if self.miles else "",
            )
            if part
        )
        return f"{self.name}: {span}".strip(": ")


class VehicleSpecPack(KBModel):
    """All official specifications for one year/make/model."""

    schema_version: int = SCHEMA_VERSION
    year: int
    make: str
    model: str
    body_style: Optional[str] = None
    status: str = Field(default="current", description="current | discontinued | upcoming")
    discontinued_after: Optional[int] = None
    trims: list[TrimSpec]
    warranty: list[WarrantyTerm] = Field(default_factory=list)
    provenance: Provenance

    @property
    def key(self) -> str:
        return f"{self.year} {self.make} {self.model}"

    def trim(self, name: Optional[str]) -> Optional[TrimSpec]:
        if not name:
            return None
        target = name.strip().lower()
        return next((t for t in self.trims if t.name.strip().lower() == target), None)

    def all_trim_names(self) -> list[str]:
        return [t.name for t in self.trims]

    def all_exterior_colors(self) -> set[str]:
        return {c for t in self.trims for c in t.exterior_colors}

    def all_packages(self) -> set[str]:
        return {p for t in self.trims for p in t.packages}


class TerminologyEntry(KBModel):
    """Official OEM naming. Used to catch trademark and terminology violations."""

    official: str
    incorrect_variants: list[str] = Field(default_factory=list)
    category: str = Field(
        default="feature", description="feature | technology | trim | package | brand"
    )
    trademark: Optional[str] = Field(default=None, description="e.g. '®' or '™'.")
    usage_note: Optional[str] = None


class OEMBrandPack(KBModel):
    """Brand-level OEM knowledge: terminology, disclaimers, awards, warranty defaults."""

    schema_version: int = SCHEMA_VERSION
    brand: str
    legal_name: Optional[str] = None
    terminology: list[TerminologyEntry] = Field(default_factory=list)
    required_disclaimers: list[Disclaimer] = Field(default_factory=list)
    default_warranty: list[WarrantyTerm] = Field(default_factory=list)
    approved_awards: list[str] = Field(
        default_factory=list, description="Awards the OEM has published and dated."
    )
    provenance: Provenance


# ---------------------------------------------------------------------------
# Internal rule packs
# ---------------------------------------------------------------------------


class QARulePack(KBModel):
    schema_version: int = SCHEMA_VERSION
    id: str
    name: str
    description: Optional[str] = None
    rules: list[QARule]
    provenance: Provenance


class StyleGuidePack(KBModel):
    schema_version: int = SCHEMA_VERSION
    id: str
    name: str
    guide: StyleGuide
    provenance: Provenance
