"""Document-classification taxonomy — a swappable, domain-neutral registry.

The lit-studio spec (design rule #5) requires a domain-neutral, open registry of
document types: a property dispute, a contract dispute and an arbitration must all
classify into the same skeleton without hardcoding a dispute type. So the taxonomy
is plain data (not enums) and is chosen per case, then injected into the
enrichment prompt at runtime via :func:`TaxonomyProfile.to_prompt_text`.

Ships one profile: ``general`` (covers civil, criminal, property, contract,
commercial, arbitration, family). Add more profiles to ``_REGISTRY`` without
touching agent code.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class TaxonomyProfile:
    """A named classification scheme: categories → {sub_key: description}."""

    name: str
    # Ordered category key -> (human label, {sub_key: one-line description})
    categories: "dict[str, tuple[str, dict[str, str]]]"

    def category_keys(self) -> list[str]:
        return list(self.categories.keys())

    def sub_keys(self) -> list[str]:
        return [sub for _, subs in self.categories.values() for sub in subs]

    def sub_to_category(self, sub_key: str) -> Optional[str]:
        for cat, (_, subs) in self.categories.items():
            if sub_key in subs:
                return cat
        return None

    def is_valid_pair(self, category: str, sub_category: str) -> bool:
        """True iff `sub_category` belongs to `category` in this profile."""
        entry = self.categories.get(category)
        return entry is not None and sub_category in entry[1]

    def to_prompt_text(self) -> str:
        """Render the taxonomy for LLM prompt injection (key + label + desc)."""
        lines: list[str] = []
        for cat, (label, subs) in self.categories.items():
            lines.append(f"Category: {label} ({cat})")
            for sub_key, desc in subs.items():
                lines.append(f"  - {sub_key}: {desc}")
        return "\n".join(lines)


# ── The general, domain-neutral legal taxonomy ───────────────────────────────
_GENERAL = TaxonomyProfile(
    name="general",
    categories={
        "pleadings": (
            "Pleadings & Court Filings",
            {
                "plaint": "Plaint / suit document initiating a civil case.",
                "written_statement": "Defendant's written statement / defence.",
                "petition": "Petition (writ, SLP, review, company, etc.).",
                "counter_claim": "Counter-claim filed by a defendant.",
                "rejoinder": "Rejoinder replying to a written statement/reply.",
                "affidavit": "Sworn affidavit / verification.",
                "vakalatnama": "Vakalatnama / authority appointing an advocate.",
                "interlocutory_application": "Interlocutory application (I.A.) / interim request.",
                "memo": "Memo, index, synopsis, or list of dates filed with the court.",
                "written_submission": "Written arguments / submissions.",
            },
        ),
        "orders_and_judgments": (
            "Orders & Judgments",
            {
                "court_order": "Order passed by a court or tribunal.",
                "judgment": "Final judgment of a court.",
                "decree": "Decree drawn up following a judgment.",
                "arbitral_award": "Award rendered by an arbitral tribunal.",
                "interim_order": "Interim / interlocutory order or injunction.",
                "summons": "Summons or notice to appear.",
                "warrant": "Warrant issued by a court.",
            },
        ),
        "contracts_and_instruments": (
            "Contracts & Legal Instruments",
            {
                "agreement": "General contract / agreement between parties.",
                "deed": "A formal signed deed (general).",
                "sale_deed": "Deed transferring ownership of property by sale.",
                "lease_agreement": "Lease / rent / tenancy agreement.",
                "gift_deed": "Deed gifting property without consideration.",
                "mortgage_deed": "Deed creating a mortgage / charge over property.",
                "power_of_attorney": "Power of attorney authorising another to act.",
                "will": "Will / testament disposing of an estate.",
                "memorandum_of_understanding": "MoU / letter of intent recording understanding.",
                "guarantee": "Guarantee or surety undertaking (e.g. bank guarantee).",
                "bond": "Bond / security instrument.",
                "promissory_note": "Promissory note / acknowledgement of debt.",
                "undertaking": "Formal undertaking / declaration.",
                "indemnity": "Indemnity instrument.",
            },
        ),
        "correspondence": (
            "Correspondence",
            {
                "legal_notice": "Statutory or pre-litigation legal notice.",
                "reply_notice": "Reply to a legal notice.",
                "demand_letter": "Letter demanding payment or performance.",
                "letter": "General letter / correspondence.",
                "email": "Email correspondence.",
                "reminder": "Reminder / follow-up communication.",
            },
        ),
        "financial_records": (
            "Financial Records",
            {
                "invoice": "Invoice / tax invoice / bill for goods or services.",
                "receipt": "Receipt / acknowledgement of payment.",
                "bank_statement": "Bank account statement.",
                "ledger": "Ledger / account book / statement of account.",
                "cheque": "Cheque or demand draft.",
                "tax_record": "Tax return, assessment, or related record.",
            },
        ),
        "statutory_and_government": (
            "Statutory & Government Records",
            {
                "gazette_notification": "Government gazette notification.",
                "license_or_permit": "Licence, permit, or approval.",
                "registration_certificate": "Registration certificate (property, company, etc.).",
                "revenue_record": "Land-revenue record (RTC, Pahani, record of rights).",
                "mutation_record": "Mutation / change-of-ownership record.",
                "encumbrance_certificate": "Encumbrance certificate.",
                "fir": "First Information Report (criminal).",
                "charge_sheet": "Charge sheet / final report (criminal).",
                "government_order": "Government order / official memorandum.",
            },
        ),
        "evidence_and_exhibits": (
            "Evidence & Exhibits",
            {
                "photograph": "Photograph submitted as evidence.",
                "map_or_survey": "Map, plan, or survey record.",
                "expert_report": "Expert / specialist report.",
                "witness_statement": "Witness statement / deposition / evidence affidavit.",
                "medical_report": "Medical report / certificate.",
                "certificate": "Certificate offered as evidence (general).",
                "inspection_report": "Inspection / site report.",
            },
        ),
        "corporate_and_authority": (
            "Corporate & Authority",
            {
                "board_resolution": "Board / company resolution.",
                "authorization_letter": "Letter authorising a person to act for an entity.",
                "incorporation_document": "Incorporation / constitution documents.",
                "partnership_deed": "Partnership deed.",
                "shareholding_record": "Shareholding / register record.",
            },
        ),
        "identity_and_kyc": (
            "Identity & KYC",
            {
                "identity_proof": "Government identity proof (PAN, Aadhaar, passport, etc.).",
                "address_proof": "Proof of address.",
                "kyc_document": "Other KYC / verification document.",
            },
        ),
        "meeting_and_internal": (
            "Meetings & Internal",
            {
                "minutes_of_meeting": "Minutes of a meeting.",
                "internal_memo": "Internal memo / note / file noting.",
            },
        ),
    },
)


_REGISTRY: dict[str, TaxonomyProfile] = {
    _GENERAL.name: _GENERAL,
}

DEFAULT_TAXONOMY = "general"


def get_taxonomy(name: str = DEFAULT_TAXONOMY) -> TaxonomyProfile:
    """Return a taxonomy profile by name (defaults to the general legal one)."""
    try:
        return _REGISTRY[name]
    except KeyError as exc:
        raise KeyError(
            f"Unknown taxonomy {name!r}; available: {sorted(_REGISTRY)}"
        ) from exc


def register_taxonomy(profile: TaxonomyProfile) -> None:
    """Register an additional taxonomy profile (e.g. a domain-specific one)."""
    _REGISTRY[profile.name] = profile
