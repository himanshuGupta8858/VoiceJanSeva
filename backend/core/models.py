"""Pydantic v2 domain models, strict SewaSetu MCP input schemas, and PII safeguards."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

SEWASETU_BLOCKS: tuple[str, ...] = (
    "Sonari",
    "Rajapara",
    "Dhemaji Pathar",
    "Borgaon",
    "Namti",
    "Khelua",
)

_SEWASETU_BLOCK_BY_LOWER: dict[str, str] = {b.lower(): b for b in SEWASETU_BLOCKS}
_AADHAAR_REGEX = re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b")
_IFSC_REGEX = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
_MOBILE_REGEX = re.compile(r"^\d{10}$")
_DOB_SLASH_REGEX = re.compile(r"^\d{2}/\d{2}/\d{4}$")
_DOB_COMPACT_REGEX = re.compile(r"^\d{8}$")


def mask_bank_account(account_number: str) -> str:
    """Return strictly masked account representation keeping only the last 4 digits."""
    digits = re.sub(r"\D", "", account_number or "")
    if len(digits) < 4:
        return "XXXX"
    return f"XXXX-XXXX-{digits[-4:]}"


def sanitize_ekyc_reference(value: str | None) -> str | None:
    """Replace any government ID or raw text with the mandatory redaction marker."""
    if value is None or not str(value).strip():
        return None
    return "[Aadhaar Redacted]"


class FSMState(str, Enum):
    """Strict 7-state server-side conversation state machine."""

    CONSENT = "CONSENT"
    INTENT_ROUTING = "INTENT_ROUTING"
    PROFILE_GATHERING = "PROFILE_GATHERING"
    SCHEME_MATCHING = "SCHEME_MATCHING"
    FIELD_COLLECTION = "FIELD_COLLECTION"
    VERBAL_CONFIRMATION = "VERBAL_CONFIRMATION"
    SUBMISSION_AND_PDF = "SUBMISSION_AND_PDF"


class MatchStatus(str, Enum):
    """Tri-state + post-exclusion scheme evaluation outcome."""

    ELIGIBLE = "ELIGIBLE"
    INELIGIBLE = "INELIGIBLE"
    NEEDS_INFO = "NEEDS_INFO"
    EXCLUDED = "EXCLUDED"


class CitizenProfile(BaseModel):
    """Structured citizen profile extracted and normalized from voice/text turns."""

    # Identity & Demographics
    name: str | None = None
    mobile: str | None = None
    age: int | None = Field(default=None, ge=0, le=125)
    age_estimated: bool = False
    dob: str | None = None  # DD/MM/YYYY format aligned with SewaSetu MCP
    gender: Literal["female", "male", "other", "unknown"] = "unknown"
    caste_category: Literal["SC", "ST", "OBC", "EWS", "General", "unknown"] = "unknown"

    # Location
    state: str | None = None
    district: str | None = None
    block: str | None = None
    village: str | None = None

    # Household & Socioeconomic
    marital_status: Literal[
        "widow", "widower", "married", "single", "divorced", "unknown"
    ] = "unknown"
    husband_name: str | None = None
    family_status: list[str] = Field(default_factory=list)
    dependents_count: int | None = Field(default=None, ge=0)
    annual_income_inr: int | None = Field(default=None, ge=0)
    occupation: Literal[
        "farmer",
        "daily_wage",
        "homemaker",
        "student",
        "unemployed",
        "senior_citizen",
        "artisan",
        "unknown",
    ] = "unknown"

    # Assets & Readiness
    owns_agricultural_land: bool | None = None
    land_hectares: float | None = Field(default=None, ge=0.0)
    has_ration_card: bool | None = None
    available_docs: list[str] = Field(default_factory=list)

    # Banking & Verification (Form-Filling Only; PII strictly masked)
    bank_name: str | None = None
    branch_hint: str | None = None
    ifsc: str | None = None
    bank_account_masked: str | None = None
    ekyc_verified: bool = False
    ekyc_reference: str | None = None

    @field_validator("bank_account_masked", mode="before")
    @classmethod
    def _enforce_masked_bank_account(cls, value: str | None) -> str | None:
        if value is None or not str(value).strip():
            return None
        raw = str(value).strip()
        # Prevent accidental storage of unmasked 5+ consecutive digits in telemetry profile
        digits_only = re.sub(r"\D", "", raw)
        if raw.startswith("XXXX-XXXX-") and len(digits_only) == 4:
            return raw
        return mask_bank_account(raw)

    @field_validator("ekyc_reference", mode="before")
    @classmethod
    def _enforce_redacted_ekyc(cls, value: str | None) -> str | None:
        return sanitize_ekyc_reference(value)

    @field_validator("mobile", mode="before")
    @classmethod
    def _normalize_mobile(cls, value: str | None) -> str | None:
        if value is None or not str(value).strip():
            return None
        digits = re.sub(r"\D", "", str(value))
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        return digits

    @field_validator("ifsc", mode="before")
    @classmethod
    def _normalize_ifsc(cls, value: str | None) -> str | None:
        if value is None or not str(value).strip():
            return None
        return str(value).strip().upper()


class RuleCondition(BaseModel):
    """Single deterministic eligibility condition on a CitizenProfile field."""

    field: str
    op: Literal["gte", "lte", "eq", "in", "bool", "contains"]
    value: Any
    label_en: str = ""
    label_hi: str = ""


class RequiredDoc(BaseModel):
    """Document required to submit or support a welfare scheme."""

    id: str
    name_en: str
    name_hi: str


class SchemeDefinition(BaseModel):
    """Curated Central or State welfare scheme definition from schemes.json."""

    id: str
    name_en: str
    name_hi: str
    category: str
    level: Literal["central", "state"]
    state: str  # "ALL" or exact state name
    benefit_display_hi: str
    annual_benefit_inr: int = Field(ge=0)
    rules: list[RuleCondition]
    excludes: list[str] = Field(default_factory=list)
    priority: int = Field(default=50, ge=0)
    required_docs: list[RequiredDoc]
    submission_mode: Literal["sewasetu_mcp", "csc_pdf", "guided_link"]


class SchemeMatchResult(BaseModel):
    """Deterministic evaluation output for one scheme."""

    scheme_id: str
    name_en: str
    name_hi: str
    category: str
    level: Literal["central", "state"]
    state: str
    status: MatchStatus
    annual_benefit_inr: int
    benefit_display_hi: str
    submission_mode: Literal["sewasetu_mcp", "csc_pdf", "guided_link"]
    priority: int
    matched_reasons: list[str] = Field(default_factory=list)
    failed_reasons: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    missing_prompts_hi: list[str] = Field(default_factory=list)
    excluded_by: str | None = None
    exclusion_reason_en: str | None = None
    exclusion_reason_hi: str | None = None
    required_docs: list[RequiredDoc] = Field(default_factory=list)


class DocumentReadinessItem(BaseModel):
    """Color-coded readiness status for an individual required document."""

    doc_id: str
    name_en: str
    name_hi: str
    available: bool
    status_color: Literal["green", "red"]
    required_for_schemes: list[str] = Field(default_factory=list)


class EligibilityReport(BaseModel):
    """Aggregated tri-state rule engine evaluation across all schemes."""

    eligible: list[SchemeMatchResult] = Field(default_factory=list)
    needs_info: list[SchemeMatchResult] = Field(default_factory=list)
    excluded: list[SchemeMatchResult] = Field(default_factory=list)
    ineligible: list[SchemeMatchResult] = Field(default_factory=list)
    total_annual_benefit_inr: int = 0
    primary_mcp_scheme_id: str | None = None
    secondary_pdf_scheme_id: str | None = None
    recommended_followup_fields: list[str] = Field(default_factory=list)
    document_readiness: list[DocumentReadinessItem] = Field(default_factory=list)


class NormalizationEvent(BaseModel):
    """Audit badge showing how colloquial speech/units were normalized."""

    field: str
    raw_phrase: str
    normalized_value: Any
    badge_text: str
    kind: Literal[
        "income",
        "age",
        "land",
        "trait",
        "location",
        "ifsc",
        "correction",
        "pii_redacted",
    ] = "trait"


class ApplyPensionInput(BaseModel):
    """Strict input contract matching live SewaSetu Citizen MCP `apply_for_pension`."""

    mobile: str
    name: str
    dob: str
    block: Literal[
        "Sonari",
        "Rajapara",
        "Dhemaji Pathar",
        "Borgaon",
        "Namti",
        "Khelua",
    ]
    village: str
    gender: Literal["MALE", "FEMALE", "OTHER"]
    marital_status: Literal["MARRIED", "WIDOW", "WIDOWER", "UNMARRIED"]
    bank_account: str
    ifsc: str
    husband_name: str = ""

    @field_validator("mobile", mode="before")
    @classmethod
    def _validate_mobile(cls, value: str) -> str:
        digits = re.sub(r"\D", "", str(value or ""))
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        if not _MOBILE_REGEX.match(digits):
            raise ValueError("mobile must be an exact 10-digit Indian mobile number")
        return digits

    @field_validator("name", "village", mode="before")
    @classmethod
    def _validate_non_empty(cls, value: str) -> str:
        cleaned = str(value or "").strip()
        if len(cleaned) < 2:
            raise ValueError("must be at least 2 characters")
        return cleaned

    @field_validator("dob", mode="before")
    @classmethod
    def _validate_dob(cls, value: str) -> str:
        cleaned = str(value or "").strip()
        if not _DOB_SLASH_REGEX.match(cleaned):
            raise ValueError("dob must strictly match DD/MM/YYYY format")
        try:
            dt = datetime.strptime(cleaned, "%d/%m/%Y")
        except ValueError as exc:
            raise ValueError("dob must be a valid calendar date in DD/MM/YYYY") from exc
        if dt.year < 1900 or dt.year > datetime.now().year:
            raise ValueError("dob year out of valid range")
        return cleaned

    @field_validator("block", mode="before")
    @classmethod
    def _validate_block(cls, value: str) -> str:
        cleaned = str(value or "").strip()
        canonical = _SEWASETU_BLOCK_BY_LOWER.get(cleaned.lower())
        if canonical is None:
            raise ValueError(
                f"block must be one of {list(SEWASETU_BLOCKS)}, got {cleaned!r}"
            )
        return canonical

    @field_validator("gender", mode="before")
    @classmethod
    def _validate_gender(cls, value: str) -> str:
        upper = str(value or "").strip().upper()
        if upper not in {"MALE", "FEMALE", "OTHER"}:
            raise ValueError("gender must be MALE, FEMALE, or OTHER")
        return upper

    @field_validator("marital_status", mode="before")
    @classmethod
    def _validate_marital_status(cls, value: str) -> str:
        upper = str(value or "").strip().upper()
        if upper in {"WIDOWED", "VIDHWA", "VIDHVA", "विधवा"}:
            upper = "WIDOW"
        elif upper == "SINGLE":
            upper = "UNMARRIED"
        if upper not in {"MARRIED", "WIDOW", "WIDOWER", "UNMARRIED"}:
            raise ValueError(
                "marital_status must be MARRIED, WIDOW, WIDOWER, or UNMARRIED"
            )
        return upper

    @field_validator("bank_account", mode="before")
    @classmethod
    def _validate_bank_account(cls, value: str) -> str:
        digits = re.sub(r"[\s-]", "", str(value or ""))
        if not re.match(r"^\d{9,18}$", digits):
            raise ValueError("bank_account must be 9 to 18 digits")
        return digits

    @field_validator("ifsc", mode="before")
    @classmethod
    def _validate_ifsc(cls, value: str) -> str:
        cleaned = str(value or "").strip().upper()
        if not _IFSC_REGEX.match(cleaned):
            raise ValueError("ifsc must be an 11-character valid uppercase IFSC code")
        return cleaned

    @field_validator("husband_name", mode="before")
    @classmethod
    def _clean_husband_name(cls, value: str | None) -> str:
        return str(value or "").strip()

    def derive_password(self) -> str:
        """Derive Citizen MCP `password` (`DDMMYYYY`) from `DD/MM/YYYY` DOB."""
        return self.dob.replace("/", "")

    def to_mcp_payload(self) -> dict[str, str]:
        """Exact payload dictionary expected by SewaSetu Citizen MCP `apply_for_pension`."""
        return {
            "mobile": self.mobile,
            "name": self.name,
            "dob": self.dob,
            "block": self.block,
            "village": self.village,
            "gender": self.gender,
            "marital_status": self.marital_status,
            "bank_account": self.bank_account,
            "ifsc": self.ifsc,
            "husband_name": self.husband_name,
        }

    def to_masked_payload(self) -> dict[str, str]:
        """PII-safe payload dictionary for UI MCP Inspector and persistent trace logs."""
        payload = self.to_mcp_payload()
        payload["bank_account"] = mask_bank_account(self.bank_account)
        return payload


class CheckStatusInput(BaseModel):
    """Input contract matching live SewaSetu Citizen MCP `check_status` & `list_my_applications`."""

    mobile: str
    password: str  # DDMMYYYY derived from DOB

    @field_validator("mobile", mode="before")
    @classmethod
    def _validate_mobile(cls, value: str) -> str:
        digits = re.sub(r"\D", "", str(value or ""))
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        if not _MOBILE_REGEX.match(digits):
            raise ValueError("mobile must be an exact 10-digit Indian mobile number")
        return digits

    @field_validator("password", mode="before")
    @classmethod
    def _validate_password(cls, value: str) -> str:
        cleaned = str(value or "").strip()
        if _DOB_SLASH_REGEX.match(cleaned):
            cleaned = cleaned.replace("/", "")
        if not _DOB_COMPACT_REGEX.match(cleaned):
            raise ValueError("password must be DDMMYYYY date-of-birth digits")
        try:
            datetime.strptime(cleaned, "%d%m%Y")
        except ValueError as exc:
            raise ValueError("password must represent a valid DDMMYYYY date") from exc
        return cleaned

    @classmethod
    def from_dob(cls, mobile: str, dob: str) -> CheckStatusInput:
        """Construct CheckStatusInput directly from mobile and DD/MM/YYYY dob."""
        return cls(mobile=mobile, password=dob.replace("/", ""))


class McpCallTrace(BaseModel):
    """JSON tool call and response record shown in the Judge MCP Inspector."""

    id: int | None = None
    session_id: str
    tool_name: Literal[
        "apply_for_pension",
        "check_status",
        "list_my_applications",
        "withdraw_application",
        "list_pending_applications",
        "get_application_details",
    ]
    mode: Literal["live_mcp", "sqlite_simulator"]
    request_payload: dict[str, Any]
    response_payload: dict[str, Any]
    success: bool = True
    latency_ms: int = 0
    created_at: str


class ConversationTurn(BaseModel):
    """Single message turn stored in SQLite."""

    id: int | None = None
    session_id: str
    turn_index: int
    speaker: Literal["citizen", "assistant", "system"]
    source_type: Literal["voice", "whatsapp_audio", "text", "preset", "action"]
    fsm_state_before: FSMState
    fsm_state_after: FSMState
    text_original: str
    text_hi: str | None = None
    text_en: str | None = None
    created_at: str


class SewaSetuApplication(BaseModel):
    """Application record persisted in the local SewaSetu simulator table."""

    application_id: str
    session_id: str | None = None
    mobile: str
    scheme_id: str
    scheme_name_en: str
    applicant_name: str
    dob: str
    gender: Literal["MALE", "FEMALE", "OTHER"]
    marital_status: Literal["MARRIED", "WIDOW", "WIDOWER", "UNMARRIED"]
    husband_name: str = ""
    state: str
    block: str
    village: str
    bank_account_masked: str
    ifsc: str
    ekyc_reference: str = "[Aadhaar Redacted]"
    status: Literal["PENDING", "UNDER_VERIFICATION", "APPROVED", "REJECTED"]
    status_note_hi: str
    submitted_at: str
    updated_at: str


class SessionSnapshot(BaseModel):
    """Complete hydrated conversation state returned to UI and tests."""

    session_id: str
    language: str = "Hindi"
    fsm_state: FSMState = FSMState.CONSENT
    intent: Literal["discover_apply", "track_application"] | None = None
    consent_granted: bool = False
    consent_timestamp: str | None = None
    consent_utterance: str | None = None
    profile: CitizenProfile = Field(default_factory=CitizenProfile)
    normalizations: list[NormalizationEvent] = Field(default_factory=list)
    eligibility: EligibilityReport = Field(default_factory=EligibilityReport)
    selected_scheme_id: str | None = None
    secondary_pdf_scheme_id: str | None = None
    ekyc_verified: bool = False
    verbal_confirmed: bool = False
    submitted_application_id: str | None = None
    turns: list[ConversationTurn] = Field(default_factory=list)
    mcp_traces: list[McpCallTrace] = Field(default_factory=list)
    created_at: str
    updated_at: str
