"""Text utilities and the automotive lexicon.

Deterministic language handling shared by ingestion, extraction, and analysis:
sentence segmentation that survives "5.7L" and "Inc.", numeric/unit extraction that
normalizes "225 hp", "225-horsepower" and "225 horses" onto one canonical attribute,
and the vocabularies used to spot marketing superlatives and OEM terminology.

Everything here is pure and dependency-free so it can be unit-tested in isolation and
reused by the rule-based path when no language model is available.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable, Iterator, Optional

# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

_SMART_QUOTES = {
    "‘": "'",
    "’": "'",
    "“": '"',
    "”": '"',
    "–": "-",
    "—": "-",
    "…": "...",
    " ": " ",
}


def normalize_text(text: str) -> str:
    """Canonicalize unicode, quotes, dashes, and whitespace without losing structure.

    Newlines are preserved (block boundaries matter); only intra-line runs of
    whitespace collapse.
    """
    text = unicodedata.normalize("NFKC", text)
    for bad, good in _SMART_QUOTES.items():
        text = text.replace(bad, good)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def slugify(value: str) -> str:
    """Lowercase, hyphenated key suitable for a knowledge-base filename."""
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    return re.sub(r"-{2,}", "-", value)


# ---------------------------------------------------------------------------
# Sentence segmentation
# ---------------------------------------------------------------------------

#: Abbreviations after which a period does NOT end a sentence.
_ABBREVIATIONS = {
    "inc",
    "ltd",
    "llc",
    "co",
    "corp",
    "mr",
    "mrs",
    "ms",
    "dr",
    "st",
    "ave",
    "blvd",
    "rd",
    "hwy",
    "no",
    "vs",
    "est",
    "approx",
    "u.s",
    "e.g",
    "i.e",
    "etc",
    "mpg",
    "lb",
    "lbs",
    "ft",
    "in",
    "cu",
    "hp",
}

_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])[\"')\]]*\s+")


def split_sentences(text: str) -> list[str]:
    """Split a block of prose into sentences.

    Naive `re.split(r'[.!?]')` destroys "5.7L V8" and "3.5 seconds"; this guards
    decimals, known abbreviations, and single initials.

    Abbreviations only suppress a break when what follows actually continues the
    sentence. "400 hp. It reaches 60 mph" is two sentences even though "hp" is a
    known abbreviation, because the next word starts a new one — automotive copy is
    full of sentences ending in a unit.
    """
    text = text.strip()
    if not text:
        return []

    candidates = _SENTENCE_BOUNDARY.split(text)
    sentences: list[str] = []
    buffer = ""

    for index, candidate in enumerate(candidates):
        buffer = f"{buffer} {candidate}".strip() if buffer else candidate
        following = candidates[index + 1] if index + 1 < len(candidates) else ""
        if _ends_mid_sentence(buffer, following):
            continue
        sentences.append(buffer.strip())
        buffer = ""

    if buffer.strip():
        sentences.append(buffer.strip())
    return [s for s in sentences if s]


def _continues_sentence(following: str) -> bool:
    """Whether the next chunk reads as a continuation rather than a new sentence."""
    head = following.lstrip()[:1]
    return bool(head) and (head.islower() or head.isdigit())


def _ends_mid_sentence(chunk: str, following: str = "") -> bool:
    """Whether a candidate sentence clearly continues past its trailing period."""
    stripped = chunk.rstrip("\"')]")
    if not stripped.endswith("."):
        return False
    tokens = stripped[:-1].split()
    tail = tokens[-1].lower() if tokens else ""

    if re.fullmatch(r"[a-z]", tail):  # single initial, e.g. "J."
        return True
    if re.fullmatch(r"\d+", tail):  # decimal split, e.g. "5." + "7L"
        return True
    if tail in _ABBREVIATIONS:
        # Only a continuation if the following text does not start a new sentence.
        return not following or _continues_sentence(following)
    return False


# ---------------------------------------------------------------------------
# Numeric attribute extraction
# ---------------------------------------------------------------------------

_NUM = r"(?P<value>\d{1,3}(?:,\d{3})*(?:\.\d+)?)"

#: (canonical attribute, unit, compiled pattern). Order matters: more specific first.
_ATTRIBUTE_PATTERNS: list[tuple[str, Optional[str], re.Pattern[str]]] = [
    ("horsepower", "hp", re.compile(rf"{_NUM}\s*(?:-|\s)?\s*(?:horsepower|hp|bhp)\b", re.I)),
    ("torque", "lb-ft", re.compile(rf"{_NUM}\s*(?:lb\.?-?ft|lb\s*ft|pound-feet|ft-lbs?)\b", re.I)),
    ("torque", "nm", re.compile(rf"{_NUM}\s*(?:nm|newton-me?ters?)\b", re.I)),
    ("fuel_economy_combined", "mpg", re.compile(rf"{_NUM}\s*mpg\s*combined\b", re.I)),
    ("fuel_economy_combined", "mpg", re.compile(rf"combined\s*(?:fuel\s*economy\s*(?:of|is)?\s*)?{_NUM}\s*mpg\b", re.I)),
    ("fuel_economy_city", "mpg", re.compile(rf"{_NUM}\s*mpg\s*(?:in\s*the\s*)?city\b", re.I)),
    ("fuel_economy_city", "mpg", re.compile(rf"city\s*(?:fuel\s*economy\s*(?:of|is)?\s*)?{_NUM}\s*mpg\b", re.I)),
    ("fuel_economy_highway", "mpg", re.compile(rf"{_NUM}\s*mpg\s*(?:on\s*the\s*)?highway\b", re.I)),
    ("fuel_economy_highway", "mpg", re.compile(rf"highway\s*(?:fuel\s*economy\s*(?:of|is)?\s*)?{_NUM}\s*mpg\b", re.I)),
    ("fuel_economy", "mpg", re.compile(rf"{_NUM}\s*mpg\b", re.I)),
    ("fuel_economy_equivalent", "mpge", re.compile(rf"{_NUM}\s*mpge\b", re.I)),
    ("towing_capacity", "lb", re.compile(rf"(?:tow|towing)[^.]{{0,40}}?{_NUM}\s*(?:lbs?|pounds)\b", re.I)),
    ("towing_capacity", "lb", re.compile(rf"{_NUM}\s*(?:lbs?|pounds)\s*(?:of\s*)?towing\b", re.I)),
    ("payload", "lb", re.compile(rf"payload[^.]{{0,30}}?{_NUM}\s*(?:lbs?|pounds)\b", re.I)),
    ("curb_weight", "lb", re.compile(rf"curb weight[^.]{{0,30}}?{_NUM}\s*(?:lbs?|pounds)\b", re.I)),
    ("electric_range", "mi", re.compile(rf"{_NUM}\s*miles?\s*of\s*(?:all-?electric\s*)?range\b", re.I)),
    ("electric_range", "mi", re.compile(rf"(?:electric\s*)?range\s*of\s*{_NUM}\s*miles\b", re.I)),
    ("battery_capacity", "kwh", re.compile(rf"{_NUM}\s*-?\s*kwh\b", re.I)),
    ("seating_capacity", "seats", re.compile(rf"seats?\s*(?:up\s*to\s*)?{_NUM}\b", re.I)),
    ("seating_capacity", "seats", re.compile(rf"{_NUM}\s*-?\s*(?:passenger|seat)(?:er)?\b", re.I)),
    ("cargo_capacity", "cu-ft", re.compile(rf"{_NUM}\s*(?:cu\.?\s*ft\.?|cubic feet)\b", re.I)),
    ("wheelbase", "in", re.compile(rf"wheelbase[^.]{{0,25}}?{_NUM}\s*(?:in\.?|inches)\b", re.I)),
    ("engine_displacement", "L", re.compile(rf"{_NUM}\s*-?\s*(?:liter|litre|L)\b(?=\s|$|,|\.)")),
    ("acceleration_0_60", "s", re.compile(rf"0\s*(?:-|to)\s*60[^.]{{0,25}}?{_NUM}\s*seconds?\b", re.I)),
    # Money is only meaningful once you know *which* money. A monthly payment and an
    # amount due at signing are both dollar figures and are not remotely the same
    # fact; collapsing them into one "price" attribute makes every lease paragraph
    # look self-contradictory. Specific patterns run before the generic one.
    ("monthly_payment", "usd", re.compile(rf"\$\s*{_NUM}\s*(?:per\s*month|/\s*mo\b|a\s*month|monthly)", re.I)),
    ("due_at_signing", "usd", re.compile(rf"\$\s*{_NUM}[^.$]{{0,40}}?due at signing", re.I)),
    ("due_at_signing", "usd", re.compile(rf"due at signing[^.$]{{0,20}}?\$\s*{_NUM}", re.I)),
    ("cash_back", "usd", re.compile(rf"\$\s*{_NUM}[^.$]{{0,30}}?(?:cash back|rebate)", re.I)),
    ("cash_back", "usd", re.compile(rf"(?:cash back|rebate)[^.$]{{0,25}}?\$\s*{_NUM}", re.I)),
    ("msrp", "usd", re.compile(rf"(?:msrp|starting at|starts at|priced from)[^.$]{{0,25}}?\$\s*{_NUM}", re.I)),
    ("msrp", "usd", re.compile(rf"\$\s*{_NUM}[^.$]{{0,15}}?msrp", re.I)),
    ("price", "usd", re.compile(rf"\$\s*{_NUM}\b")),
    ("apr", "%", re.compile(rf"{_NUM}\s*%\s*apr\b", re.I)),
    ("percentage", "%", re.compile(rf"{_NUM}\s*%")),
    ("term_months", "months", re.compile(rf"{_NUM}\s*-?\s*months?\b", re.I)),
    ("warranty_years", "years", re.compile(rf"{_NUM}\s*-?\s*years?\b", re.I)),
    ("mileage_allowance", "mi", re.compile(rf"{_NUM}\s*miles?\s*(?:per\s*year|/\s*year|annually)\b", re.I)),
]


def parse_number(raw: str) -> float:
    return float(raw.replace(",", ""))


def extract_numeric_assertions(text: str) -> list[tuple[str, float, Optional[str], str]]:
    """Find every quantity in `text` and map it onto a canonical attribute.

    Returns `(attribute, value, unit, verbatim)` tuples. Overlapping matches are
    resolved by keeping the first (most specific) pattern that claims a span, so
    "25 mpg city" yields `fuel_economy_city` rather than the generic `fuel_economy`.
    """
    results: list[tuple[str, float, Optional[str], str]] = []
    claimed_spans: list[tuple[int, int]] = []

    for attribute, unit, pattern in _ATTRIBUTE_PATTERNS:
        for match in pattern.finditer(text):
            span = match.span()
            if any(_overlaps(span, taken) for taken in claimed_spans):
                continue
            raw_value = match.groupdict().get("value")
            if raw_value is None:
                # Alternation groups can leave `value` unset; recover the first numeric group.
                raw_value = next((g for g in match.groups() if g and g[0].isdigit()), None)
            if raw_value is None:
                continue
            claimed_spans.append(span)
            results.append(
                (
                    _refine_attribute(attribute, text),
                    parse_number(raw_value),
                    unit,
                    match.group(0).strip(),
                )
            )

    return results


_LEASE_CONTEXT = re.compile(r"\blease|due at signing|\bleasing\b", re.I)
_FINANCE_CONTEXT = re.compile(r"\bapr\b|\bfinanc|\bloan\b|\bcash back\b", re.I)


def _refine_attribute(attribute: str, sentence: str) -> str:
    """Disambiguate an attribute using the surrounding sentence.

    A term in months means something different in a lease than in a finance offer,
    and both routinely appear in the same paragraph. Splitting them here stops the
    contradiction detector reporting "36 months vs 60 months" as an inconsistency
    when the document is simply describing two different products.
    """
    if attribute != "term_months":
        return attribute
    if _LEASE_CONTEXT.search(sentence):
        return "lease_term_months"
    if _FINANCE_CONTEXT.search(sentence):
        return "finance_term_months"
    return attribute


def _overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


# ---------------------------------------------------------------------------
# Vehicle references
# ---------------------------------------------------------------------------

_YEAR = r"(?P<year>19[89]\d|20[0-4]\d)"
_MODEL = r"(?P<model>(?:[A-Z][\w-]*|[A-Z]\d+|\d\d\d)(?:\s+(?:[A-Z][\w-]*|\d+))?)"

#: Bootstrap manufacturer list, used only when no knowledge base is available
#: (unit tests of this module, and the very first parse before the KB loads).
#: The real vocabulary is built from the knowledge tree — see `VehicleVocabulary`.
BOOTSTRAP_MAKES: dict[str, str] = {
    "nissan": "Nissan",
    "bmw": "BMW",
    "mercedes-benz": "Mercedes-Benz",
    "mercedes benz": "Mercedes-Benz",
    "mercedes": "Mercedes-Benz",
    "toyota": "Toyota",
    "subaru": "Subaru",
    "hyundai": "Hyundai",
    "lincoln": "Lincoln",
}


class VehicleVocabulary:
    """Manufacturer and model names the engine can recognise in prose.

    Built from the knowledge base at runtime, so adding a manufacturer is a matter of
    dropping a directory into `knowledge/oem/` — no pattern in this module changes.

    Knowing the real model list is also what makes trim resolution correct: "2026
    Aurora Vertex Sport" splits into model "Vertex" and trim "Sport" only because
    "Vertex" is a known model. Trim matters enormously — horsepower, fuel economy and
    towing all differ by trim, so a claim checked against the wrong trim gets the wrong
    verdict. Without the vocabulary the compound stays as the model and the trim is
    left unset rather than guessed.
    """

    def __init__(
        self,
        makes: Optional[dict[str, str]] = None,
        models: Optional[Iterable[str]] = None,
        trims: Optional[dict[str, Iterable[str]]] = None,
    ) -> None:
        self._makes = dict(makes) if makes else dict(BOOTSTRAP_MAKES)
        self._models = {m.strip().lower() for m in (models or ())}
        self._trims: dict[str, list[str]] = {
            model.strip().lower(): sorted(set(names), key=len, reverse=True)
            for model, names in (trims or {}).items()
        }
        self._patterns = self._compile(self._makes)

    def _compile(self, makes: dict[str, str]) -> list["re.Pattern[str]"]:
        """Build the recognition patterns, most specific first.

        When the knowledge base supplies a model list, two extra patterns match a
        **model on its own** ("the 2026 Vertex", "the Vertex Sport"). Real automotive
        copy names the manufacturer once and then drops it, so requiring a make on
        every mention would leave most of an article's claims with no vehicle attached
        — and a claim with no vehicle cannot be checked against a specification.
        """
        # Longest first so "Mercedes-Benz" wins over "Mercedes".
        make_alt = "|".join(
            re.escape(name).replace(r"\ ", r"\s+")
            for name in sorted(makes, key=len, reverse=True)
        )
        make_group = rf"(?P<make>{make_alt})"

        patterns = [
            re.compile(rf"\b{_YEAR}\s+{make_group}\s+{_MODEL}", re.I),
            re.compile(rf"\b{make_group}\s+{_MODEL}", re.I),
        ]

        if self._models:
            model_alt = "|".join(
                re.escape(name).replace(r"\ ", r"\s+")
                for name in sorted(self._models, key=len, reverse=True)
            )
            known_model = rf"(?P<model>{model_alt})"
            trim_names = sorted(
                {t for names in self._trims.values() for t in names}, key=len, reverse=True
            )
            trim_group = (
                rf"(?:\s+(?P<trim>{'|'.join(re.escape(t) for t in trim_names)}))?"
                if trim_names
                else ""
            )
            patterns.extend(
                [
                    re.compile(rf"\b{_YEAR}\s+{known_model}{trim_group}\b", re.I),
                    re.compile(rf"\b{known_model}{trim_group}\b", re.I),
                ]
            )
        return patterns

    @property
    def makes(self) -> dict[str, str]:
        return dict(self._makes)

    @property
    def models(self) -> set[str]:
        return set(self._models)

    def trims_for(self, model: str) -> list[str]:
        return list(self._trims.get(model.strip().lower(), ()))

    def find_trim(self, text: str, model: str) -> Optional[str]:
        """The trim named in `text` for `model`, if any.

        Longest first, so "Wilderness Premium" is not truncated to "Premium". Only
        real trim names from the specification pack are considered — the function
        never invents a trim from a capitalised word.
        """
        for trim in self._trims.get(model.strip().lower(), ()):
            if re.search(rf"\b{re.escape(trim)}\b", text, re.I):
                return trim
        return None

    def extract(self, text: str) -> Optional[dict[str, object]]:
        """Pull `{year, make, model, trim}` from a sentence, or `None`.

        Returns `None` when no known manufacturer appears — the engine reports
        "no vehicle identified" rather than guessing which car a sentence is about.
        """
        default_make = self._sole_make()

        for pattern in self._patterns:
            match = pattern.search(text)
            if not match:
                continue
            groups = match.groupdict()

            raw_make = (groups.get("make") or "").strip().lower()
            make = self._makes.get(raw_make) if raw_make else default_make
            if not make:
                continue

            model = _strip_trailing_stopwords((groups.get("model") or "").strip())
            if not model:
                continue

            trim: Optional[str] = (groups.get("trim") or "").strip() or None
            if self._models:
                model, split_trim = self._split_model_and_trim(model)
                trim = trim or split_trim
                # The knowledge base holds the complete model list for this brand, so
                # anything outside it is not a vehicle. This is what stops a product
                # name like "Aurora SafeGuard 360" being read as a model called
                # "SafeGuard 360" and then checked against specifications that cannot
                # exist.
                if model.lower() not in self._models:
                    continue

            year = groups.get("year")
            return {
                "year": int(year) if year else None,
                "make": make,
                "model": model,
                "trim": trim,
            }
        return None

    def _sole_make(self) -> Optional[str]:
        """The single canonical manufacturer, when this vocabulary covers exactly one.

        A dealership vocabulary is scoped to one franchise, so a bare model mention
        unambiguously belongs to that brand.
        """
        canonical = {name for name in self._makes.values()}
        return next(iter(canonical)) if len(canonical) == 1 else None

    def _split_model_and_trim(self, phrase: str) -> tuple[str, Optional[str]]:
        """Split "Vertex Sport" into ("Vertex", "Sport") using the real model list.

        Prefers the longest known model that prefixes the phrase, so a two-word model
        ("Grand Cherokee") is never mistaken for a one-word model plus a trim.

        The remainder only becomes a trim if it is a **real trim of that model**.
        "Vertex remains a strong used buy" must yield model "Vertex" with no trim, not
        a trim called "remains" — a fabricated trim would send the adjudicator looking
        for a specification that cannot exist.
        """
        tokens = phrase.split()
        for size in range(len(tokens), 0, -1):
            candidate = " ".join(tokens[:size])
            if candidate.lower() not in self._models:
                continue
            remainder = " ".join(tokens[size:]).strip()
            if not remainder:
                return candidate, None
            known = {t.lower() for t in self._trims.get(candidate.lower(), ())}
            return candidate, (remainder if remainder.lower() in known else None)
        return phrase, None


#: Vocabulary used when no knowledge base has been supplied.
DEFAULT_VOCABULARY = VehicleVocabulary()


def extract_vehicle_reference(
    text: str, vocabulary: Optional[VehicleVocabulary] = None
) -> Optional[dict[str, object]]:
    """Convenience wrapper over `VehicleVocabulary.extract`."""
    return (vocabulary or DEFAULT_VOCABULARY).extract(text)


_MODEL_STOPWORDS = {
    "is",
    "are",
    "has",
    "have",
    "offers",
    "comes",
    "delivers",
    "produces",
    "includes",
    "features",
    "seats",
    "starts",
    "gets",
    "and",
    "the",
    "with",
    "at",
    "in",
    "for",
    "that",
    "which",
    "also",
    "now",
    "can",
    "will",
}


def _strip_trailing_stopwords(model: str) -> str:
    tokens = model.split()
    while tokens and tokens[-1].lower() in _MODEL_STOPWORDS:
        tokens.pop()
    return " ".join(tokens)


# ---------------------------------------------------------------------------
# Marketing lexicon
# ---------------------------------------------------------------------------

#: Absolute superlatives that require substantiation under FTC advertising guidance.
SUPERLATIVE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("best-in-class", re.compile(r"\bbest[- ]in[- ]class\b", re.I)),
    ("best", re.compile(r"\bthe\s+best\b|\bbest\s+(?:suv|truck|sedan|car|crossover|value|deal)\b", re.I)),
    ("most reliable", re.compile(r"\bmost\s+reliable\b", re.I)),
    ("safest", re.compile(r"\bsafest\b", re.I)),
    ("industry leading", re.compile(r"\bindustry[- ]leading\b", re.I)),
    ("number one", re.compile(r"\b(?:number\s*one|no\.?\s*1|#\s*1)\b", re.I)),
    ("unbeatable", re.compile(r"\bunbeatable\b", re.I)),
    ("lowest price", re.compile(r"\blowest\s+price(?:s|d)?\b", re.I)),
    ("guaranteed", re.compile(r"\bguarantee(?:d|s)?\b", re.I)),
    ("first ever", re.compile(r"\bfirst[- ]ever\b", re.I)),
    ("only", re.compile(r"\bthe\s+only\s+(?:suv|truck|sedan|car|crossover|dealer)\b", re.I)),
    ("most awarded", re.compile(r"\bmost\s+awarded\b", re.I)),
    ("longest lasting", re.compile(r"\blongest[- ]lasting\b", re.I)),
    ("fastest", re.compile(r"\bfastest\b", re.I)),
    ("largest", re.compile(r"\blargest\s+(?:selection|inventory|dealer)\b", re.I)),
]

#: Comparative constructions that name a rival and therefore need substantiation.
COMPARISON_PATTERNS = [
    re.compile(r"\bcompared\s+to\b", re.I),
    re.compile(r"\bbetter\s+than\b", re.I),
    re.compile(r"\bmore\s+\w+\s+than\b", re.I),
    re.compile(r"\bout(?:performs|classes|sells)\b", re.I),
    re.compile(r"\bbeats\s+the\b", re.I),
    re.compile(r"\bvs\.?\b|\bversus\b", re.I),
]

#: Award and rating claims — always require a citable, dated source.
AWARD_PATTERNS = [
    re.compile(r"\biihs\b[^.]{0,40}\b(?:top safety pick\+?|award)\b", re.I),
    re.compile(r"\bnhtsa\b[^.]{0,30}\b\d\s*-?\s*star\b", re.I),
    re.compile(r"\b(?:j\.?d\.?\s*power|kelley blue book|kbb|edmunds|motor trend|car and driver)\b", re.I),
    re.compile(r"\b(?:award|awarded|winner|named)\b[^.]{0,40}\b(?:of the year|best)\b", re.I),
]

#: Legally-loaded finance/lease language that must be paired with a disclaimer.
DISCLAIMER_TRIGGERS = [
    re.compile(r"\$\s*\d[\d,]*\s*(?:per\s*month|/\s*mo|a\s*month)", re.I),
    re.compile(r"\b\d+(?:\.\d+)?\s*%\s*apr\b", re.I),
    re.compile(r"\blease\b", re.I),
    re.compile(r"\b(?:0|zero)\s*(?:%|percent)\s*financing\b", re.I),
    re.compile(r"\bcash\s*back\b|\brebate\b", re.I),
    re.compile(r"\bmsrp\b", re.I),
]


def find_patterns(text: str, patterns: Iterable[re.Pattern[str]]) -> list[str]:
    """Return every verbatim match of any pattern in `text`."""
    hits: list[str] = []
    for pattern in patterns:
        hits.extend(m.group(0) for m in pattern.finditer(text))
    return hits


def find_superlatives(text: str) -> list[tuple[str, str]]:
    """Return `(label, verbatim)` for each unsupported-superlative candidate."""
    return [
        (label, match.group(0))
        for label, pattern in SUPERLATIVE_PATTERNS
        for match in pattern.finditer(text)
    ]


# ---------------------------------------------------------------------------
# Lightweight lexical helpers (used by BM25 retrieval)
# ---------------------------------------------------------------------------

_TOKEN = re.compile(r"[a-z0-9][a-z0-9.\-/]*")

_STOPWORDS = {
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "with", "is", "are",
    "was", "were", "be", "been", "it", "its", "this", "that", "these", "those", "as",
    "at", "by", "from", "has", "have", "had", "you", "your", "we", "our", "can", "will",
}


def tokenize(text: str) -> list[str]:
    """Lowercase alphanumeric tokens with stopwords removed.

    Retains dots, hyphens and slashes inside tokens so "5.7l", "lb-ft" and "awd/4wd"
    survive as single terms — they are exactly the discriminating tokens in spec text.
    """
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOPWORDS and len(t) > 1]


def ngrams(tokens: list[str], n: int = 2) -> Iterator[str]:
    for i in range(len(tokens) - n + 1):
        yield " ".join(tokens[i : i + n])
