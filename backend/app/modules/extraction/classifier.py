"""Claim classification.

Assigns a `ClaimCategory` to a statement. The category is load-bearing: it selects
which knowledge-base collections retrieval searches, which validators run, and the
baseline severity of a failure. A misclassified claim gets checked against the wrong
evidence, so classification favours precision — an unmatched statement lands in the
broad `VEHICLE_SPECIFICATION` or `MARKETING_CLAIM` bucket rather than being forced
into a narrow one.

Two signals are combined: the canonical attribute names produced by numeric
extraction (strongest — "225 hp" is unambiguously a horsepower claim) and keyword
patterns over the sentence.
"""

from __future__ import annotations

import re
from typing import Optional, Sequence

from app.domain.enums import ClaimCategory as C
from app.domain.models import NumericAssertion

#: Canonical numeric attribute → category. Highest-precision signal available.
_ATTRIBUTE_CATEGORY: dict[str, C] = {
    "horsepower": C.HORSEPOWER,
    "torque": C.TORQUE,
    "fuel_economy": C.FUEL_ECONOMY,
    "fuel_economy_city": C.FUEL_ECONOMY,
    "fuel_economy_highway": C.FUEL_ECONOMY,
    "fuel_economy_combined": C.FUEL_ECONOMY,
    "fuel_economy_equivalent": C.FUEL_ECONOMY,
    "towing_capacity": C.TOWING,
    "payload": C.TOWING,
    "electric_range": C.VEHICLE_SPECIFICATION,
    "battery_capacity": C.VEHICLE_SPECIFICATION,
    "engine_displacement": C.ENGINE,
    "seating_capacity": C.INTERIOR,
    "cargo_capacity": C.DIMENSIONS,
    "wheelbase": C.DIMENSIONS,
    "curb_weight": C.DIMENSIONS,
    "acceleration_0_60": C.VEHICLE_SPECIFICATION,
    "apr": C.FINANCE_OFFER,
    "cash_back": C.FINANCE_OFFER,
    "finance_term_months": C.FINANCE_OFFER,
    "monthly_payment": C.LEASE_OFFER,
    "due_at_signing": C.LEASE_OFFER,
    "lease_term_months": C.LEASE_OFFER,
    "mileage_allowance": C.LEASE_OFFER,
    "msrp": C.PRICING,
    "warranty_years": C.WARRANTY,
}

#: Ordered keyword rules. First match wins, so the most specific patterns come first.
_KEYWORD_RULES: list[tuple[C, re.Pattern[str]]] = [
    # --- Commercial (checked first: money language outranks everything) ---
    (C.LEASE_OFFER, re.compile(r"\blease[sd]?\b|\bleasing\b|\bdue at signing\b|\bper month\b|\b/\s*mo\b", re.I)),
    (C.FINANCE_OFFER, re.compile(r"\bapr\b|\bfinanc(?:e|ing)\b|\bcash back\b|\brebate\b|\bmonthly payment\b|\bloan\b|\bcredit\b", re.I)),
    (C.PRICING, re.compile(r"\bmsrp\b|\bstarting at\b|\bpriced? (?:at|from)\b|\binvoice\b|\bsticker price\b|\$\s*\d", re.I)),

    # --- Legal / editorial ---
    (C.LEGAL_STATEMENT, re.compile(r"\bdisclaimer\b|\bterms and conditions\b|\bexcludes tax\b|\bsubject to\b|\bsee dealer for (?:complete )?details\b|\boffer ends\b|\bapproved credit\b", re.I)),
    (C.COMPARISON, re.compile(r"\bcompared (?:to|with)\b|\bbetter than\b|\bmore \w+ than\b|\bout(?:performs|classes|sells)\b|\bversus\b|\bvs\.?\b|\brival\b|\bcompetitor\b", re.I)),

    # --- Dealer ---
    (C.BUSINESS_HOURS, re.compile(r"\bopen (?:from|until|at|on)\b|\bhours?\b(?:[^.]{0,20}\b(?:are|of operation)\b)|\bclosed on\b|\bmonday|\btuesday|\bwednesday|\bthursday|\bfriday|\bsaturday|\bsunday", re.I)),
    (C.CONTACT_INFORMATION, re.compile(r"\bcall (?:us )?(?:at|on)\b|\(\d{3}\)\s*\d{3}-\d{4}|\b\d{3}-\d{3}-\d{4}\b|\bemail us\b|@[\w.-]+\.\w{2,}|\blocated at\b|\baddress\b", re.I)),
    (C.AVAILABILITY, re.compile(r"\bin stock\b|\bavailable now\b|\bon the lot\b|\bcurrently (?:have|offer)\b|\barriving\b|\bin transit\b|\ball \d+ (?:units|vehicles)\b|\binventory\b", re.I)),
    (C.DEALER_INFORMATION, re.compile(r"\bour (?:dealership|showroom|store|team|service center)\b|\bfamily[- ]owned\b|\bserving\b[^.]{0,40}\bsince\b|\bauthorized \w+ dealer\b|\bdealer group\b", re.I)),

    # --- Vehicle: safety & tech ---
    (C.SAFETY, re.compile(r"\bsafety\b|\bairbag\b|\bcrash test\b|\biihs\b|\bnhtsa\b|\btop safety pick\b|\bcollision (?:warning|braking|avoidance)\b|\bblind[- ]spot\b|\blane (?:keep|departure)\b|\bpedestrian detection\b|\beyesight\b|\bpro ?pilot\b|\bco-?pilot ?360\b|\bsafety sense\b|\bsafety shield\b|\bsmartsense\b|\bdriver assist", re.I)),
    (C.TECHNOLOGY, re.compile(r"\binfotainment\b|\btouchscreen\b|\bapple carplay\b|\bandroid auto\b|\bnavigation\b|\bwireless charg\w*\b|\bbluetooth\b|\bapp\b|\bconnected services\b|\bhead-?up display\b|\bmbux\b|\bidrive\b|\bstarlink\b|\bbluelink\b|\bnissanconnect\b|\baudio system\b|\bspeakers?\b", re.I)),

    # --- Vehicle: powertrain ---
    (C.TRANSMISSION, re.compile(r"\btransmission\b|\bcvt\b|\bautomatic\b|\bmanual gearbox\b|\bdual[- ]clutch\b|\bspeed automatic\b|\blineartronic\b|\bxtronic\b", re.I)),
    (C.DRIVETRAIN, re.compile(r"\ball[- ]wheel drive\b|\bawd\b|\bfour[- ]wheel drive\b|\b4wd\b|\bfront[- ]wheel drive\b|\bfwd\b|\brear[- ]wheel drive\b|\brwd\b|\bxdrive\b|\b4matic\b|\bhtrac\b|\bsymmetrical\b|\bdrivetrain\b", re.I)),
    (C.ENGINE, re.compile(r"\bengine\b|\bv6\b|\bv8\b|\bfour[- ]cylinder\b|\bturbo\w*\b|\bhybrid\b|\belectric motor\b|\bboxer\b|\bcylinder\b|\bliter\b|\bpowertrain\b|\bfuel type\b|\bgasoline\b|\bdiesel\b", re.I)),

    # --- Vehicle: body & cabin ---
    (C.WARRANTY, re.compile(r"\bwarrant(?:y|ies)\b|\bbumper[- ]to[- ]bumper\b|\bpowertrain coverage\b|\broadside assistance\b|\bcovered for\b|\blimited warranty\b|\bmaintenance plan\b", re.I)),
    (C.EXTERIOR, re.compile(r"\bexterior color\b|\bpaint\b|\bwheels?\b|\bheadlights?\b|\bsunroof\b|\bmoonroof\b|\broof rails?\b|\bgrille\b|\bavailable in\b[^.]{0,30}\b(?:pearl|metallic|black|white|blue|red|silver|gray|grey)\b", re.I)),
    (C.INTERIOR, re.compile(r"\binterior\b|\bseats?\b|\bseating\b|\bupholstery\b|\bleather\b|\bcabin\b|\blegroom\b|\bheated (?:front |rear )?seats\b|\bventilated seats\b|\bcargo (?:space|area)\b", re.I)),
    (C.DIMENSIONS, re.compile(r"\bwheelbase\b|\bground clearance\b|\bcargo (?:capacity|volume)\b|\boverall length\b|\bcurb weight\b|\bcubic feet\b|\binches (?:long|wide|tall)\b", re.I)),
    (C.TOWING, re.compile(r"\btow(?:ing|s)?\b|\bpayload\b|\btrailer\b|\bhaul\b", re.I)),
    (C.FUEL_ECONOMY, re.compile(r"\bmpg\b|\bfuel economy\b|\bfuel efficien\w*\b|\bmiles per gallon\b|\bepa[- ]estimated\b|\bgas mileage\b", re.I)),

    # --- Trim and package references -------------------------------------
    # Placed before the marketing fallback: "Ask about the Alpine Adventure Package"
    # is a product-existence claim first and copy second, and routing it to the
    # editorial family would search the wrong knowledge collections entirely.
    (C.VEHICLE_SPECIFICATION, re.compile(r"\b[A-Z][\w-]*(?:\s+[A-Z][\w-]*)*\s+Package\b")),
    (C.VEHICLE_SPECIFICATION, re.compile(r"\btrim(?:s|\s+level)?\b|\bgrade\b|\bedition\b", re.I)),

    # --- Editorial fallback ---
    (C.MARKETING_CLAIM, re.compile(r"\bbest\b|\bfinest\b|\bleading\b|\bunbeatable\b|\bnumber one\b|\b#\s*1\b|\bmost \w+\b|\bsafest\b|\baward\b|\bwinner\b|\bvoted\b|\btop[- ]rated\b|\bpremier\b|\bunmatched\b", re.I)),
]

_TRIM_HINT = re.compile(r"\btrim (?:level)?s?\b|\bavailable in (?:the )?\w+ trim\b|\bXSE\b|\bLimited\b|\bWilderness\b|\bPremium\b|\bTouring\b", re.I)


def classify(
    text: str,
    numerics: Sequence[NumericAssertion] = (),
    *,
    has_vehicle: bool = False,
) -> C:
    """Assign a category to a statement.

    Numeric attributes win over keywords because they are unambiguous: "$329 per
    month" is a lease claim regardless of the surrounding prose, and "225 hp" is a
    horsepower claim even inside a marketing sentence.
    """
    attribute_hit = _classify_by_attribute(text, numerics)
    if attribute_hit is not None:
        return attribute_hit

    for category, pattern in _KEYWORD_RULES:
        if pattern.search(text):
            return category

    if _TRIM_HINT.search(text):
        return C.VEHICLE_SPECIFICATION
    if has_vehicle:
        return C.VEHICLE_SPECIFICATION
    return C.MARKETING_CLAIM


def _classify_by_attribute(
    text: str, numerics: Sequence[NumericAssertion]
) -> Optional[C]:
    if not numerics:
        return None

    attributes = {n.attribute for n in numerics}

    # A price figure means different things depending on the surrounding contract.
    if "price" in attributes:
        if re.search(r"\bper month\b|/\s*mo\b|\bdue at signing\b|\blease\b", text, re.I):
            return C.LEASE_OFFER
        if re.search(r"\bapr\b|\bfinanc|\bcash back\b|\brebate\b", text, re.I):
            return C.FINANCE_OFFER
        return C.PRICING

    if "warranty_years" in attributes and re.search(r"\bwarrant|\bcoverage\b", text, re.I):
        return C.WARRANTY

    if "term_months" in attributes:
        if re.search(r"\blease\b|\bdue at signing\b", text, re.I):
            return C.LEASE_OFFER
        if re.search(r"\bapr\b|\bfinanc", text, re.I):
            return C.FINANCE_OFFER
        return C.PRICING

    for attribute in attributes:
        category = _ATTRIBUTE_CATEGORY.get(attribute)
        if category is not None:
            return category
    return None
