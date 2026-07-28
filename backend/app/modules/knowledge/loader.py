"""Load and validate the YAML knowledge tree.

Directory contract (everything is discovered, nothing is hard-coded):

    knowledge/
      clients/<slug>.yaml            → ClientProfile
      oem/<brand>/brand.yaml         → OEMBrandPack
      oem/<brand>/specs/*.yaml       → VehicleSpecPack
      qa_rules/*.yaml                → QARulePack
      style_guides/*.yaml            → StyleGuidePack

Files or directories whose name begins with `_` are treated as templates/examples and
are loaded only when `include_templates=True`. Supported brands are the set of
directories under `oem/` — adding a manufacturer is a `mkdir`, not a code change.

Validation is strict and fails loudly: a malformed knowledge file must never degrade
into a silently empty index, because an empty index makes every claim look
"unsupported" for a reason that has nothing to do with the content under review.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml
from pydantic import ValidationError as PydanticValidationError

from app.core.errors import KnowledgeValidationError
from app.modules.knowledge.indexer import (
    index_client_profile,
    index_oem_brand_pack,
    index_qa_rule_pack,
    index_style_guide_pack,
    index_vehicle_spec_pack,
)
from app.modules.knowledge.records import KnowledgeRecord
from app.modules.knowledge.schema import (
    ClientProfile,
    OEMBrandPack,
    QARulePack,
    StyleGuidePack,
    VehicleSpecPack,
)

logger = logging.getLogger(__name__)


@dataclass
class LoadIssue:
    """A problem found while loading a knowledge file."""

    path: str
    message: str
    fatal: bool = True

    def __str__(self) -> str:  # pragma: no cover - display helper
        kind = "ERROR" if self.fatal else "WARN "
        return f"[{kind}] {self.path}: {self.message}"


@dataclass
class KnowledgeBase:
    """The fully loaded, validated knowledge tree plus its flattened record index."""

    root: Path
    clients: dict[str, ClientProfile] = field(default_factory=dict)
    brand_packs: dict[str, OEMBrandPack] = field(default_factory=dict)
    spec_packs: list[VehicleSpecPack] = field(default_factory=list)
    qa_packs: list[QARulePack] = field(default_factory=list)
    style_packs: list[StyleGuidePack] = field(default_factory=list)
    records: list[KnowledgeRecord] = field(default_factory=list)
    issues: list[LoadIssue] = field(default_factory=list)

    @property
    def supported_brands(self) -> set[str]:
        """Manufacturers present in the tree, normalized to lowercase."""
        brands = {b.lower() for b in self.brand_packs}
        brands |= {p.make.lower() for p in self.spec_packs}
        brands |= {c.brand.lower() for c in self.clients.values()}
        return brands

    @property
    def fatal_issues(self) -> list[LoadIssue]:
        return [i for i in self.issues if i.fatal]

    def spec_pack(self, year: Optional[int], make: str, model: str) -> Optional[VehicleSpecPack]:
        """Exact year/make/model lookup; falls back to the newest year for that model."""
        make_l, model_l = make.strip().lower(), model.strip().lower()
        candidates = [
            p
            for p in self.spec_packs
            if p.make.lower() == make_l and p.model.lower() == model_l
        ]
        if not candidates:
            return None
        if year is not None:
            exact = next((p for p in candidates if p.year == year), None)
            if exact:
                return exact
            return None  # a different year is a different vehicle; do not substitute
        return max(candidates, key=lambda p: p.year)

    def spec_packs_for_model(self, make: str, model: str) -> list[VehicleSpecPack]:
        make_l, model_l = make.strip().lower(), model.strip().lower()
        return sorted(
            (p for p in self.spec_packs if p.make.lower() == make_l and p.model.lower() == model_l),
            key=lambda p: p.year,
        )

    def stats(self) -> dict[str, int]:
        return {
            "clients": len(self.clients),
            "brands": len(self.supported_brands),
            "brand_packs": len(self.brand_packs),
            "spec_packs": len(self.spec_packs),
            "qa_packs": len(self.qa_packs),
            "style_packs": len(self.style_packs),
            "records": len(self.records),
            "issues": len(self.issues),
        }


class KnowledgeLoader:
    """Reads `knowledge/` from disk into a `KnowledgeBase`."""

    def __init__(self, root: Path, *, include_templates: bool = False) -> None:
        self.root = Path(root)
        self.include_templates = include_templates

    # -- public ------------------------------------------------------------

    def load(self, *, strict: bool = True) -> KnowledgeBase:
        """Load the whole tree.

        `strict=True` raises on the first fatal problem. `strict=False` collects every
        issue into `KnowledgeBase.issues`, which is what the validation CLI uses so an
        operator sees all problems in one pass instead of fixing them one at a time.
        """
        if not self.root.exists():
            raise KnowledgeValidationError(
                f"Knowledge root '{self.root}' does not exist. Set ATE_KNOWLEDGE_ROOT."
            )

        kb = KnowledgeBase(root=self.root)
        self._load_clients(kb)
        self._load_oem(kb)
        self._load_qa_rules(kb)
        self._load_style_guides(kb)
        self._cross_check(kb)

        if strict and kb.fatal_issues:
            raise KnowledgeValidationError(
                f"{len(kb.fatal_issues)} knowledge file(s) failed validation.",
                details={"issues": [str(i) for i in kb.fatal_issues]},
            )

        logger.info("Knowledge base loaded: %s", kb.stats())
        return kb

    # -- loaders -----------------------------------------------------------

    def _load_clients(self, kb: KnowledgeBase) -> None:
        for path in self._yaml_files(self.root / "clients"):
            data = self._read(path, kb)
            if data is None:
                continue
            profile = self._parse(ClientProfile, data, path, kb)
            if profile is None:
                continue
            if profile.slug in kb.clients:
                kb.issues.append(
                    LoadIssue(
                        str(path),
                        f"Duplicate dealer slug '{profile.slug}' (already defined by another file).",
                    )
                )
                continue
            kb.clients[profile.slug] = profile
            kb.records.extend(index_client_profile(profile, self._rel(path)))

    def _load_oem(self, kb: KnowledgeBase) -> None:
        oem_root = self.root / "oem"
        if not oem_root.exists():
            return
        for brand_dir in sorted(p for p in oem_root.iterdir() if p.is_dir()):
            if brand_dir.name.startswith("_") and not self.include_templates:
                continue

            brand_file = brand_dir / "brand.yaml"
            if brand_file.exists():
                data = self._read(brand_file, kb)
                if data is not None:
                    pack = self._parse(OEMBrandPack, data, brand_file, kb)
                    if pack is not None:
                        kb.brand_packs[pack.brand] = pack
                        kb.records.extend(index_oem_brand_pack(pack, self._rel(brand_file)))

            for spec_file in self._yaml_files(brand_dir / "specs"):
                data = self._read(spec_file, kb)
                if data is None:
                    continue
                pack = self._parse(VehicleSpecPack, data, spec_file, kb)
                if pack is None:
                    continue
                if pack.make.lower() != brand_dir.name.lower().replace("-", " ").replace(
                    " ", "-"
                ) and _norm_brand(pack.make) != _norm_brand(brand_dir.name):
                    kb.issues.append(
                        LoadIssue(
                            str(spec_file),
                            f"Spec pack make '{pack.make}' does not match its directory "
                            f"'{brand_dir.name}'. A spec must live under its own brand.",
                        )
                    )
                    continue
                kb.spec_packs.append(pack)
                kb.records.extend(index_vehicle_spec_pack(pack, self._rel(spec_file)))

    def _load_qa_rules(self, kb: KnowledgeBase) -> None:
        for path in self._yaml_files(self.root / "qa_rules"):
            data = self._read(path, kb)
            if data is None:
                continue
            pack = self._parse(QARulePack, data, path, kb)
            if pack is None:
                continue
            kb.qa_packs.append(pack)
            kb.records.extend(index_qa_rule_pack(pack, self._rel(path)))

    def _load_style_guides(self, kb: KnowledgeBase) -> None:
        for path in self._yaml_files(self.root / "style_guides"):
            data = self._read(path, kb)
            if data is None:
                continue
            pack = self._parse(StyleGuidePack, data, path, kb)
            if pack is None:
                continue
            kb.style_packs.append(pack)
            kb.records.extend(index_style_guide_pack(pack, self._rel(path)))

    # -- integrity ---------------------------------------------------------

    def _cross_check(self, kb: KnowledgeBase) -> None:
        """Non-fatal consistency warnings an operator should see."""
        brands_with_data = {p.make.lower() for p in kb.spec_packs}
        for slug, profile in kb.clients.items():
            if profile.brand.lower() not in brands_with_data:
                kb.issues.append(
                    LoadIssue(
                        f"clients/{slug}.yaml",
                        f"No OEM specification packs exist for brand '{profile.brand}'. "
                        "Vehicle claims for this dealer will resolve to UNSUPPORTED.",
                        fatal=False,
                    )
                )
            if not profile.is_populated:
                kb.issues.append(
                    LoadIssue(
                        f"clients/{slug}.yaml",
                        "Profile has no populated address. Dealer-level claims will resolve "
                        "to UNSUPPORTED until intake is completed.",
                        fatal=False,
                    )
                )

        seen_ids: dict[str, str] = {}
        for record in kb.records:
            if record.id in seen_ids:
                kb.issues.append(
                    LoadIssue(
                        record.locator,
                        f"Duplicate record id '{record.id}' (also produced by "
                        f"{seen_ids[record.id]}).",
                        fatal=False,
                    )
                )
            else:
                seen_ids[record.id] = record.locator

    # -- helpers -----------------------------------------------------------

    def _yaml_files(self, directory: Path) -> list[Path]:
        if not directory.exists():
            return []
        return sorted(
            p
            for p in directory.rglob("*.y*ml")
            if p.is_file() and (self.include_templates or not p.name.startswith("_"))
        )

    def _read(self, path: Path, kb: KnowledgeBase) -> Optional[dict[str, Any]]:
        try:
            with path.open("r", encoding="utf-8") as handle:
                data = yaml.safe_load(handle)
        except yaml.YAMLError as exc:
            kb.issues.append(LoadIssue(str(path), f"Invalid YAML: {exc}"))
            return None
        if data is None:
            kb.issues.append(LoadIssue(str(path), "File is empty.", fatal=False))
            return None
        if not isinstance(data, dict):
            kb.issues.append(LoadIssue(str(path), "Top level must be a mapping."))
            return None
        return data

    def _parse(self, model: type, data: dict[str, Any], path: Path, kb: KnowledgeBase):
        try:
            return model(**data)
        except PydanticValidationError as exc:
            for error in exc.errors():
                location = ".".join(str(p) for p in error["loc"])
                kb.issues.append(
                    LoadIssue(str(path), f"{location or '<root>'}: {error['msg']}")
                )
            return None

    def _rel(self, path: Path) -> str:
        try:
            return str(path.relative_to(self.root.parent))
        except ValueError:
            return str(path)


def _norm_brand(value: str) -> str:
    return value.strip().lower().replace("-", "").replace(" ", "")
