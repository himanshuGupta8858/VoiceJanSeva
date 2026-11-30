"""Colloquial Hindi/Hinglish NLU normalizer, pre-LLM PII scrubber, and accuracy guardrails."""

from __future__ import annotations

from datetime import datetime
from functools import lru_cache
import json
import re
import time
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field
from rapidfuzz import fuzz, process

from backend.config import DATA_DIR, Settings, get_settings
from backend.core.models import (
    CitizenProfile,
    NormalizationEvent,
    SEWASETU_BLOCKS,
    mask_bank_account,
)

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

_HINDI_NUMBER_WORDS: dict[str, float] = {
    "ek": 1,
    "एक": 1,
    "do": 2,
    "दो": 2,
    "teen": 3,
    "तीन": 3,
    "char": 4,
    "chaar": 4,
    "चार": 4,
    "paanch": 5,
    "panch": 5,
    "पांच": 5,
    "पाँच": 5,
    "chhe": 6,
    "chhah": 6,
    "छह": 6,
    "saat": 7,
    "sat": 7,
    "सात": 7,
    "aath": 8,
    "ath": 8,
    "आठ": 8,
    "nau": 9,
    "नौ": 9,
    "das": 10,
    "दस": 10,
    "gyarah": 11,
    "barah": 12,
    "pandrah": 15,
    "bees": 20,
    "बीस": 20,
    "pachees": 25,
    "tees": 30,
    "तीस": 30,
    "chalis": 40,
    "चालीस": 40,
    "pachas": 50,
    "पचास": 50,
    "saath": 60,
    "साठ": 60,
    "painsath": 65,
    "sattar": 70,
    "सत्तर": 70,
    "assi": 80,
    "nabbe": 90,
    "sau": 100,
    "सौ": 100,
    "aadha": 0.5,
    "adha": 0.5,
    "आधा": 0.5,
    "paune": 0.75,
    "sava": 1.25,
    "सवा": 1.25,
    "dedh": 1.5,
    "डेढ़": 1.5,
    "dhai": 2.5,
    "ढाई": 2.5,
}

_MULTIPLIERS: dict[str, int] = {
    "hazar": 1000,
    "hazaar": 1000,
    "hajar": 1000,
    "हजार": 1000,
    "हज़ार": 1000,
    "k": 1000,
    "lakh": 100000,
    "laakh": 100000,
    "lac": 100000,
    "लाख": 100000,
}

_BIGHA_TO_HECTARES_BY_STATE: dict[str, float] = {
    "Assam": 0.134,
    "Rajasthan": 0.25,
    "Bihar": 0.25,
    "Uttar Pradesh": 0.25,
    "Madhya Pradesh": 0.25,
}

_MONTH_NAMES: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "जनवरी": 1,
    "feb": 2,
    "february": 2,
    "फरवरी": 2,
    "mar": 3,
    "march": 3,
    "मार्च": 3,
    "apr": 4,
    "april": 4,
    "अप्रैल": 4,
    "may": 5,
    "मई": 5,
    "jun": 6,
    "june": 6,
    "जून": 6,
    "jul": 7,
    "july": 7,
    "जुलाई": 7,
    "aug": 8,
    "august": 8,
    "अगस्त": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "सितंबर": 9,
    "oct": 10,
    "october": 10,
    "अक्टूबर": 10,
    "nov": 11,
    "november": 11,
    "नवंबर": 11,
    "dec": 12,
    "december": 12,
    "दिसंबर": 12,
}

_STATE_ALIASES: dict[str, str] = {
    "assam": "Assam",
    "asam": "Assam",
    "asom": "Assam",
    "असम": "Assam",
    "rajasthan": "Rajasthan",
    "rajesthan": "Rajasthan",
    "राजस्थान": "Rajasthan",
    "bihar": "Bihar",
    "bihaar": "Bihar",
    "बिहार": "Bihar",
    "uttar pradesh": "Uttar Pradesh",
    "u.p.": "Uttar Pradesh",
    "up": "Uttar Pradesh",
    "उत्तर प्रदेश": "Uttar Pradesh",
    "madhya pradesh": "Madhya Pradesh",
    "m.p.": "Madhya Pradesh",
    "mp": "Madhya Pradesh",
    "मध्य प्रदेश": "Madhya Pradesh",
}


class ScrubbedResult(BaseModel):
    """Output of Pre-LLM PII scrubbing."""

    sanitized_text: str
    raw_bank_account: str | None = None
    bank_account_masked: str | None = None
    ekyc_redacted: bool = False
    events: list[NormalizationEvent] = Field(default_factory=list)


class LocationMatch(BaseModel):
    """Resolved Indian administrative location hierarchy."""

    state: str | None = None
    district: str | None = None
    block: str | None = None
    village: str | None = None
    score: float = 0.0
    matched_level: Literal["state", "district", "block", "village"] = "block"
    sewasetu_supported: bool = False


class IfscMatch(BaseModel):
    """Resolved bank branch and 11-character IFSC code."""

    bank_name: str
    branch: str
    ifsc: str
    state: str | None = None
    score: float = 100.0
    source: Literal["local_table", "razorpay_api", "direct_format"] = "local_table"


class ExtractionResult(BaseModel):
    """Structured NLU output returned to the server-side FSM."""

    sanitized_text: str
    intent: Literal["discover_apply", "track_application"] | None = None
    is_correction: bool = False
    corrected_fields: list[str] = Field(default_factory=list)
    slots: dict[str, Any] = Field(default_factory=dict)
    raw_bank_account: str | None = None
    normalizations: list[NormalizationEvent] = Field(default_factory=list)
    used_llm: bool = False


@lru_cache(maxsize=1)
def _load_locations() -> dict[str, Any]:
    return json.loads((DATA_DIR / "locations.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _load_banks() -> list[dict[str, Any]]:
    return json.loads((DATA_DIR / "banks_ifsc.json").read_text(encoding="utf-8"))


def normalize_digits(text: str) -> str:
    """Convert Devanagari numerals to ASCII digits."""
    return (text or "").translate(_DEVANAGARI_DIGITS)


def format_bank_readback(account_number: str) -> str:
    """Format an account number in 4-digit chunks for accessible verbal confirmation."""
    digits = re.sub(r"\D", "", account_number or "")
    if not digits:
        return ""
    chunks = [digits[i : i + 4] for i in range(0, len(digits), 4)]
    return " - ".join(chunks)


def scrub_pii(
    text: str,
    *,
    expect_bank_account: bool = False,
) -> ScrubbedResult:
    """Redact government IDs and isolate raw bank account numbers before any LLM call."""
    cleaned = normalize_digits(text or "")
    events: list[NormalizationEvent] = []
    raw_bank_account: str | None = None
    bank_account_masked: str | None = None
    ekyc_redacted = False

    # 1. Explicit Aadhaar / VID / Government ID mentions (12 to 16 digits with optional separators)
    explicit_id_pat = re.compile(
        r"(?i)(\b(?:aadhaar|aadhar|adhaar|uid|vid|ekyc|kyc|आधार)\b[\s:#-]*(?:number|no|num|card|नंबर)?[\s:#-]*)"
        r"(\d(?:[\s-]?\d){10,15}\d)"
    )

    def _redact_explicit_id(match: re.Match[str]) -> str:
        nonlocal ekyc_redacted
        ekyc_redacted = True
        events.append(
            NormalizationEvent(
                field="ekyc_reference",
                raw_phrase="[Government ID]",
                normalized_value="[Aadhaar Redacted]",
                badge_text="PII Redacted → [Aadhaar Redacted]",
                kind="pii_redacted",
            )
        )
        return f"{match.group(1)}[Aadhaar Redacted]"

    cleaned = explicit_id_pat.sub(_redact_explicit_id, cleaned)

    # 2. Explicit PAN redaction
    pan_pat = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
    if pan_pat.search(cleaned):
        ekyc_redacted = True
        cleaned = pan_pat.sub("[ID Redacted]", cleaned)

    # 3. Extract bank account when bank keywords appear or FSM expects bank_account
    bank_context_pat = re.compile(
        r"(?i)(\b(?:bank\s+account|account|a/c|ac|khata|खाता)\b[\s:#-]*(?:number|no|num|sankhya|संख्या|नंबर)?[\s:#-]*)"
        r"(\d[\d\s-]{7,20}\d)"
    )

    def _extract_and_mask_bank(match: re.Match[str]) -> str:
        nonlocal raw_bank_account, bank_account_masked
        digits = re.sub(r"\D", "", match.group(2))
        if 9 <= len(digits) <= 18:
            raw_bank_account = digits
            bank_account_masked = mask_bank_account(digits)
            return f"{match.group(1)}{bank_account_masked}"
        return match.group(0)

    cleaned = bank_context_pat.sub(_extract_and_mask_bank, cleaned)

    # 4. Standalone 4-4-4 grouped 12-digit numbers (classic Aadhaar formatting)
    grouped_aadhaar_pat = re.compile(r"(?<!\d)(\d{4}[\s-]\d{4}[\s-]\d{4})(?!\d)")

    def _redact_grouped_aadhaar(match: re.Match[str]) -> str:
        nonlocal ekyc_redacted
        # Avoid false positives on +91 mobile numbers
        start = match.start()
        prefix = cleaned[max(0, start - 5) : start]
        if "+91" in prefix:
            return match.group(0)
        ekyc_redacted = True
        events.append(
            NormalizationEvent(
                field="ekyc_reference",
                raw_phrase="[12-digit ID]",
                normalized_value="[Aadhaar Redacted]",
                badge_text="PII Redacted → [Aadhaar Redacted]",
                kind="pii_redacted",
            )
        )
        return "[Aadhaar Redacted]"

    cleaned = grouped_aadhaar_pat.sub(_redact_grouped_aadhaar, cleaned)

    # 5. Bare 9-18 digit sequences not tied to +91 mobile
    bare_long_digits_pat = re.compile(r"(?<!\d)(\d{9,18})(?!\d)")

    def _handle_bare_digits(match: re.Match[str]) -> str:
        nonlocal raw_bank_account, bank_account_masked, ekyc_redacted
        digits = match.group(1)
        start = match.start()
        prefix = cleaned[max(0, start - 12) : start].lower()

        # Keep 10-digit Indian mobile numbers intact unless user is strictly providing bank_account
        if len(digits) == 10 and digits[0] in "6789" and not expect_bank_account:
            return digits
        if len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
            if "mobile" in prefix or "phone" in prefix or "+" in prefix:
                return digits

        if expect_bank_account and raw_bank_account is None and 9 <= len(digits) <= 18:
            raw_bank_account = digits
            bank_account_masked = mask_bank_account(digits)
            return bank_account_masked

        if len(digits) == 12:
            ekyc_redacted = True
            return "[Aadhaar Redacted]"

        if raw_bank_account is None and 9 <= len(digits) <= 18:
            raw_bank_account = digits
            bank_account_masked = mask_bank_account(digits)
            return bank_account_masked

        return mask_bank_account(digits)

    cleaned = bare_long_digits_pat.sub(_handle_bare_digits, cleaned)

    return ScrubbedResult(
        sanitized_text=cleaned,
        raw_bank_account=raw_bank_account,
        bank_account_masked=bank_account_masked,
        ekyc_redacted=ekyc_redacted,
        events=events,
    )


def _parse_numeric_token(num_str: str, mult_str: str | None = None) -> float | None:
    """Parse numeric digit or Hindi word combined with optional hazar/lakh multiplier."""
    token = num_str.replace(",", "").strip().lower()
    base: float | None = None
    if re.match(r"^\d+(?:\.\d+)?$", token):
        base = float(token)
    elif token in _HINDI_NUMBER_WORDS:
        base = _HINDI_NUMBER_WORDS[token]

    if base is None:
        return None
    if mult_str:
        mult = _MULTIPLIERS.get(mult_str.strip().lower())
        if mult:
            return base * mult
    return base


def resolve_location(query: str, state_hint: str | None = None) -> LocationMatch | None:
    """Fuzzy-match spoken state/district/block/village against locations.json via rapidfuzz."""
    cleaned = normalize_digits(query or "").strip()
    if not cleaned:
        return None

    data = _load_locations()
    states = data["states"]

    # Detect explicit state mention first (keep state_hint strictly as search scope)
    explicit_state: str | None = None
    q_lower = cleaned.lower()
    for alias, canonical in sorted(_STATE_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", q_lower):
            explicit_state = canonical
            break

    if explicit_state is None:
        state_choices: list[str] = []
        alias_to_state: dict[str, str] = {}
        for st in states:
            state_choices.append(st["name"])
            alias_to_state[st["name"]] = st["name"]
            for al in st.get("aliases", []):
                state_choices.append(al)
                alias_to_state[al] = st["name"]

        tokens = re.findall(r"[A-Za-z\u0900-\u097F]+", cleaned)
        ngrams = tokens + [
            f"{tokens[i]} {tokens[i + 1]}" for i in range(len(tokens) - 1)
        ]
        for cand in ngrams:
            if len(cand) < 3:
                continue
            hit = process.extractOne(cand, state_choices, scorer=fuzz.WRatio)
            if hit and hit[1] >= 84:
                explicit_state = alias_to_state[hit[0]]
                break

    scope_state = explicit_state or state_hint

    # Build candidate pool scoped by scope_state when available
    block_records: list[tuple[str, str, dict[str, Any]]] = []
    village_records: list[tuple[str, str, str, dict[str, Any]]] = []
    district_records: list[tuple[str, str]] = []

    for st in states:
        if scope_state and st["name"] != scope_state:
            continue
        for dist in st["districts"]:
            district_records.append((st["name"], dist["name"]))
            for blk in dist["blocks"]:
                block_records.append((st["name"], dist["name"], blk))
                for vil in blk["villages"]:
                    village_records.append((st["name"], dist["name"], vil, blk))

    # Build 1-gram, 2-gram, and 3-gram phrases from cleaned query for accurate matching
    words = re.findall(r"[A-Za-z0-9\u0900-\u097F]+", cleaned)
    stop_words = {
        "main",
        "mein",
        "me",
        "se",
        "hai",
        "he",
        "hoon",
        "hu",
        "meri",
        "mera",
        "ka",
        "ki",
        "ke",
        "rehti",
        "rehta",
        "kareeb",
        "karib",
        "lagbhag",
        "saal",
        "varsh",
        "umar",
        "age",
        "vidhwa",
        "widow",
        "beta",
        "hazar",
        "hazaar",
        "lakh",
        "mahina",
        "mahine",
        "bhejta",
        "bhejti",
        "rupaye",
        "block",
        "village",
        "gaav",
        "gaon",
        "district",
        "jila",
        "state",
        "naam",
        "name",
        "nahi",
        "nhi",
        "aur",
        "and",
        "assam",
        "asam",
        "asom",
        "rajasthan",
        "bihar",
        "uttar",
        "pradesh",
        "madhya",
    }
    filtered_words = [w for w in words if w.lower() not in stop_words]
    candidates: list[str] = []
    for n in (3, 2, 1):
        for i in range(max(0, len(filtered_words) - n + 1)):
            phrase = " ".join(filtered_words[i : i + n])
            if len(phrase) >= 3:
                candidates.append(phrase)
    if len(words) <= 3:
        candidates.insert(0, " ".join(words))

    # 1. Try block match (prioritize exact SewaSetu block matches)
    block_names = [b[2]["name"] for b in block_records]
    best_block: tuple[tuple[str, str, dict[str, Any]], float] | None = None
    for cand in candidates:
        hit = process.extractOne(cand, block_names, scorer=fuzz.ratio)
        if hit and hit[1] >= 76:
            rec = block_records[hit[2]]
            if best_block is None or hit[1] > best_block[1]:
                best_block = (rec, float(hit[1]))

    # 2. Try village match
    village_names = [v[2] for v in village_records]
    best_village: tuple[tuple[str, str, str, dict[str, Any]], float] | None = None
    for cand in candidates:
        hit = process.extractOne(cand, village_names, scorer=fuzz.ratio)
        if hit and hit[1] >= 78:
            rec = village_records[hit[2]]
            if best_village is None or hit[1] > best_village[1]:
                best_village = (rec, float(hit[1]))

    # Return village match if strictly stronger and not colliding with a block name
    if best_village and (not best_block or best_village[1] > best_block[1] + 5):
        st_name, dist_name, vil_name, blk_dict = best_village[0]
        return LocationMatch(
            state=st_name,
            district=dist_name,
            block=blk_dict["name"],
            village=vil_name,
            score=best_village[1],
            matched_level="village",
            sewasetu_supported=bool(blk_dict.get("sewasetu_supported", False)),
        )

    if best_block:
        st_name, dist_name, blk_dict = best_block[0]
        return LocationMatch(
            state=st_name,
            district=dist_name,
            block=blk_dict["name"],
            village=best_village[0][2] if best_village and best_village[0][3]["name"] == blk_dict["name"] else None,
            score=best_block[1],
            matched_level="block",
            sewasetu_supported=bool(blk_dict.get("sewasetu_supported", False)),
        )

    # 3. Try district match
    dist_names = [d[1] for d in district_records]
    for cand in candidates:
        hit = process.extractOne(cand, dist_names, scorer=fuzz.WRatio)
        if hit and hit[1] >= 82:
            st_name, dist_name = district_records[hit[2]]
            return LocationMatch(
                state=st_name,
                district=dist_name,
                score=float(hit[1]),
                matched_level="district",
                sewasetu_supported=False,
            )

    if explicit_state:
        return LocationMatch(
            state=explicit_state,
            score=100.0,
            matched_level="state",
            sewasetu_supported=False,
        )

    return None


def resolve_ifsc(
    bank_hint: str = "",
    branch_hint: str = "",
    explicit_ifsc: str | None = None,
    *,
    settings: Settings | None = None,
) -> IfscMatch | None:
    """Resolve bank + branch hint to 11-char IFSC via local banks_ifsc.json (+ optional Razorpay fallback)."""
    cfg = settings or get_settings()
    banks = _load_banks()

    if explicit_ifsc:
        code = explicit_ifsc.strip().upper()
        if re.match(r"^[A-Z]{4}0[A-Z0-9]{6}$", code):
            for entry in banks:
                if entry["ifsc"].upper() == code:
                    return IfscMatch(
                        bank_name=entry["bank_name"],
                        branch=entry["branch"],
                        ifsc=code,
                        state=entry.get("state"),
                        score=100.0,
                        source="local_table",
                    )
            if cfg.razorpay_ifsc_enabled:
                try:
                    resp = httpx.get(
                        f"https://ifsc.razorpay.com/{code}", timeout=2.0
                    )
                    if resp.status_code == 200:
                        payload = resp.json()
                        return IfscMatch(
                            bank_name=payload.get("BANK", "Bank"),
                            branch=payload.get("BRANCH", branch_hint or "Main"),
                            ifsc=code,
                            state=payload.get("STATE"),
                            score=100.0,
                            source="razorpay_api",
                        )
                except Exception:
                    pass
            return IfscMatch(
                bank_name=bank_hint or "Bank",
                branch=branch_hint or "Branch",
                ifsc=code,
                score=90.0,
                source="direct_format",
            )

    combined = f"{bank_hint} {branch_hint}".strip().lower()
    if not combined:
        return None

    best_row: dict[str, Any] | None = None
    best_score = 0.0

    for row in banks:
        score = 0.0
        bank_tokens = [row["bank_name"].lower(), *[a.lower() for a in row.get("aliases", [])]]
        if any(re.search(rf"(?<!\w){re.escape(tok)}(?!\w)", combined) for tok in bank_tokens):
            score += 60.0
        else:
            bank_fuzz = max(fuzz.partial_ratio(tok, combined) for tok in bank_tokens)
            if bank_fuzz >= 85:
                score += 45.0

        loc_tokens = [row["branch"].lower(), row["city"].lower(), row["district"].lower()]
        if any(re.search(rf"(?<!\w){re.escape(tok)}(?!\w)", combined) for tok in loc_tokens if tok):
            score += 40.0
        elif branch_hint.strip():
            loc_fuzz = max(
                fuzz.ratio(branch_hint.strip().lower(), tok)
                for tok in loc_tokens
                if tok
            )
            if loc_fuzz >= 80:
                score += 32.0

        if score > best_score:
            best_score = score
            best_row = row

    if best_row is not None and best_score >= 60.0:
        return IfscMatch(
            bank_name=best_row["bank_name"],
            branch=best_row["branch"],
            ifsc=best_row["ifsc"],
            state=best_row.get("state"),
            score=best_score,
            source="local_table",
        )
    return None


def _parse_explicit_dob(text: str) -> str | None:
    """Extract DD/MM/YYYY from numeric or month-name date expressions."""
    # Numeric DD/MM/YYYY or DD-MM-YYYY or DD.MM.YYYY
    m = re.search(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b", text)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            dt = datetime(year, month, day)
            if 1900 <= dt.year <= datetime.now().year:
                return dt.strftime("%d/%m/%Y")
        except ValueError:
            pass

    # Month name e.g. 15 June 1960
    m2 = re.search(
        r"\b(\d{1,2})\s+([A-Za-z\u0900-\u097F]+)\s+(\d{4})\b", text, re.IGNORECASE
    )
    if m2:
        day = int(m2.group(1))
        month = _MONTH_NAMES.get(m2.group(2).lower())
        year = int(m2.group(3))
        if month:
            try:
                dt = datetime(year, month, day)
                if 1900 <= dt.year <= datetime.now().year:
                    return dt.strftime("%d/%m/%Y")
            except ValueError:
                pass
    return None


def parse_colloquial_hindi(
    sanitized_text: str,
    *,
    current_profile: CitizenProfile | None = None,
    expect_field: str | None = None,
) -> tuple[dict[str, Any], list[NormalizationEvent], bool, list[str]]:
    """Deterministically parse Hindi/Hinglish speech into normalized slots and events."""
    text = normalize_digits(sanitized_text or "").strip()
    lower = text.lower()
    slots: dict[str, Any] = {}
    events: list[NormalizationEvent] = []
    corrected_fields: list[str] = []

    is_correction = bool(
        re.search(
            r"\b(nahi|nhi|galat|badal|badalna|change|correct|actually)\b|नहीं|गलत|बदल",
            lower,
        )
    )

    # --- 1. Contrastive Mid-Conversation Corrections ("X nahi Y") ---
    contrast_age = re.search(
        r"(?:umar|age|उम्र)[^0-9]{0,20}\d+\s*(?:nahi|nhi|नहीं)\s*(?:ab\s*)?(\d{1,3})",
        lower,
    )
    if contrast_age:
        new_age = int(contrast_age.group(1))
        if 1 <= new_age <= 120:
            slots["age"] = new_age
            corrected_fields.append("age")
            events.append(
                NormalizationEvent(
                    field="age",
                    raw_phrase=contrast_age.group(0).strip(),
                    normalized_value=new_age,
                    badge_text=f"Correction → Age {new_age}",
                    kind="correction",
                )
            )

    contrast_block = re.search(
        r"(?:block|ब्लॉक|ब्लाक)\s+[A-Za-z\s]{2,25}?\s+(?:nahi|nhi|नहीं)\s+([A-Za-z][A-Za-z\s]{1,25}?)(?=\s+(?:hai|he|village|gaav|aur|and)|\s*[,.\n]|$)",
        text,
        re.IGNORECASE,
    )
    if contrast_block:
        raw_blk = contrast_block.group(1).strip()
        loc = resolve_location(
            raw_blk, state_hint=current_profile.state if current_profile else None
        )
        resolved_blk = loc.block if loc and loc.block else raw_blk
        slots["block"] = resolved_blk
        if loc and loc.district:
            slots["district"] = loc.district
        if loc and loc.state:
            slots["state"] = loc.state
        corrected_fields.append("block")
        events.append(
            NormalizationEvent(
                field="block",
                raw_phrase=contrast_block.group(0).strip(),
                normalized_value=resolved_blk,
                badge_text=f"Correction → Block {resolved_blk}",
                kind="correction",
            )
        )

    contrast_village = re.search(
        r"(?:village|gaav|gaon|गाँव|गांव)\s+(?:ka\s+naam\s+)?[A-Za-z\s]{2,25}?\s+(?:nahi|nhi|नहीं)\s+([A-Za-z][A-Za-z\s]{1,25}?)(?=\s+(?:hai|he|block|aur|and)|\s*[,.\n]|$)",
        text,
        re.IGNORECASE,
    )
    if contrast_village:
        new_vil = contrast_village.group(1).strip().title()
        slots["village"] = new_vil
        corrected_fields.append("village")
        events.append(
            NormalizationEvent(
                field="village",
                raw_phrase=contrast_village.group(0).strip(),
                normalized_value=new_vil,
                badge_text=f"Correction → Village {new_vil}",
                kind="correction",
            )
        )

    contrast_name = re.search(
        r"(?:naam|name|नाम)\s+[A-Za-z\s]{2,30}?\s+(?:nahi|nhi|नहीं)\s+([A-Za-z][A-Za-z\s]{1,30}?)(?=\s+(?:hai|he|aur|and)|\s*[,.\n]|$)",
        text,
        re.IGNORECASE,
    )
    if contrast_name:
        new_name = contrast_name.group(1).strip().title()
        slots["name"] = new_name
        corrected_fields.append("name")
        events.append(
            NormalizationEvent(
                field="name",
                raw_phrase=contrast_name.group(0).strip(),
                normalized_value=new_name,
                badge_text=f"Correction → Name {new_name}",
                kind="correction",
            )
        )

    # --- 2. Explicit DOB & Approximate/Exact Age ---
    dob_str = _parse_explicit_dob(text)
    if dob_str:
        slots["dob"] = dob_str
        slots["age_estimated"] = False
        birth_year = int(dob_str.split("/")[-1])
        slots["age"] = max(0, datetime.now().year - birth_year)
        events.append(
            NormalizationEvent(
                field="dob",
                raw_phrase=dob_str,
                normalized_value=dob_str,
                badge_text=f"DOB → {dob_str}",
                kind="age",
            )
        )
    elif "age" not in slots:
        approx_age_pat = re.search(
            r"(?:kareeb|karib|lagbhag|approx|around|करीब|लगभग)\s*(\d{1,3})\s*(?:saal|varsh|years?|yrs?|साल|वर्ष)?",
            lower,
        )
        exact_age_pat = re.search(
            r"(?:umar|age|उम्र)\s*(?:hai|is|:)?\s*(\d{1,3})\b|\b(\d{1,3})\s*(?:saal|varsh|years?|yrs?|साल|वर्ष)",
            lower,
        )
        if approx_age_pat:
            age_val = int(approx_age_pat.group(1))
            if 1 <= age_val <= 120:
                est_dob = f"01/01/{datetime.now().year - age_val}"
                slots["age"] = age_val
                slots["age_estimated"] = True
                slots["dob"] = est_dob
                events.append(
                    NormalizationEvent(
                        field="age",
                        raw_phrase=approx_age_pat.group(0).strip(),
                        normalized_value=age_val,
                        badge_text=f'"{approx_age_pat.group(0).strip()}" → Age {age_val} (est., DOB {est_dob})',
                        kind="age",
                    )
                )
        elif exact_age_pat:
            age_raw = exact_age_pat.group(1) or exact_age_pat.group(2)
            age_val = int(age_raw)
            if 1 <= age_val <= 120:
                slots["age"] = age_val
                slots["age_estimated"] = False
                events.append(
                    NormalizationEvent(
                        field="age",
                        raw_phrase=exact_age_pat.group(0).strip(),
                        normalized_value=age_val,
                        badge_text=f"Age → {age_val} yrs",
                        kind="age",
                    )
                )
        elif (
            expect_field == "age"
            and not re.search(
                r"\b(hazar|hazaar|hajar|lakh|laakh|lac|rupaye|rupees|rs|inr|mobile|phone|account|khata|otp)\b|₹|रुपये|लाख|हजार",
                lower,
            )
        ):
            ctx_age = re.search(
                r"(?<!\d)(\d{1,3})(?!\s*(?:hazar|hazaar|hajar|lakh|laakh|lac|k\b|%|bigha|beegha|acre|acres|kattha|katha|hectare|hectares|ha\b|bachhe|bachche|children|dependents))(?:\b|$)",
                lower,
            )
            if ctx_age:
                age_val = int(ctx_age.group(1))
                if 1 <= age_val <= 120:
                    slots["age"] = age_val
                    slots["age_estimated"] = False
                    events.append(
                        NormalizationEvent(
                            field="age",
                            raw_phrase=text,
                            normalized_value=age_val,
                            badge_text=f"Age → {age_val} yrs",
                            kind="age",
                        )
                    )

    # --- 3. Monthly / Weekly / Daily / Annual Income ---
    num_alt = "|".join(re.escape(w) for w in _HINDI_NUMBER_WORDS)
    mult_alt = "|".join(re.escape(w) for w in _MULTIPLIERS)
    curr_alt = r"rupaye|rupees|rs|inr|₹|रुपये|रुपए|रुपया|टका"
    period_alt = (
        r"mahina|mahine|mah|maah|masik|monthly|month|महीना|महीने|माह|मासिक|"
        r"hafta|hafte|weekly|week|हफ्ता|हफ्ते|"
        r"roz|din|dihadi|daily|रोज़|रोज|दिन|"
        r"saal|salana|varshik|varsh|yearly|year|annually|annual|per\s+annum|pa|yr|yrs|साल|सालाना|वार्षिक|वर्ष"
    )

    def _apply_income_match(num_tok: str, mult_tok: str | None, curr_tok: str | None, period: str, raw_phrase: str) -> bool:
        p = period.lower()
        if p in {"saal", "year", "yr", "yrs", "साल", "varsh", "वर्ष"} and not mult_tok and not curr_tok:
            return False
        base_amt = _parse_numeric_token(num_tok, mult_tok)
        if base_amt is None:
            return False
        if p in {"mahina", "mahine", "mah", "maah", "masik", "monthly", "month", "महीना", "महीने", "माह", "मासिक"}:
            annual = int(round(base_amt * 12))
        elif p in {"hafta", "hafte", "weekly", "week", "हफ्ता", "हफ्ते"}:
            annual = int(round(base_amt * 52))
        elif p in {"roz", "din", "dihadi", "daily", "रोज़", "रोज", "दिन"}:
            annual = int(round(base_amt * 300))
        else:
            annual = int(round(base_amt))

        slots["annual_income_inr"] = annual
        if is_correction:
            corrected_fields.append("annual_income_inr")
        events.append(
            NormalizationEvent(
                field="annual_income_inr",
                raw_phrase=raw_phrase,
                normalized_value=annual,
                badge_text=f'"{raw_phrase}" → ₹{annual:,}/yr',
                kind="income",
            )
        )
        return True

    digit_pat = r"(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d+)?"
    income_after_pat = re.compile(
        rf"(?:{curr_alt})?\s*({digit_pat}|{num_alt})\s*({mult_alt})?\s*({curr_alt})?\s*(?:har\s+|prati\s+|per\s+|हर\s+|प्रति\s+)?({period_alt})"
    )
    matched_income = False
    for m in income_after_pat.finditer(lower):
        if _apply_income_match(m.group(1), m.group(2), m.group(3), m.group(4), m.group(0).strip()):
            matched_income = True
            break

    if not matched_income:
        # Handle period-first wording from translations e.g. "प्रति माह ₹3,000" or "मासिक आय 3,000 रुपये"
        income_before_pat = re.compile(
            rf"(?:har\s+|prati\s+|per\s+|हर\s+|प्रति\s+)?({period_alt})(?:\s+(?:aay|income|kamai|आय|कमाई))?\s*(?::|-)?\s*({curr_alt})?\s*({digit_pat}|{num_alt})\s*({mult_alt})?\s*({curr_alt})?"
        )
        for m in income_before_pat.finditer(lower):
            if _apply_income_match(
                m.group(3),
                m.group(4),
                m.group(2) or m.group(5) or "₹",
                m.group(1),
                m.group(0).strip(),
            ):
                matched_income = True
                break

    if not matched_income:
        explicit_inc_pat = re.compile(
            rf"\b(?:income|salary|earning|kamai|aay|आय|कमाई)\b\s*(?:is|hai|:|-)?\s*({curr_alt})?\s*({digit_pat}|{num_alt})\s*({mult_alt})?"
        )
        m_inc = explicit_inc_pat.search(lower)
        if m_inc:
            matched_income = _apply_income_match(
                m_inc.group(2),
                m_inc.group(3),
                m_inc.group(1) or "₹",
                "annually",
                m_inc.group(0).strip(),
            )

    if not matched_income and expect_field == "annual_income_inr" and "annual_income_inr" not in slots:
        bare_inc = re.fullmatch(
            rf"[\s.,!?;:\-]*(?:{curr_alt})?\s*({digit_pat}|{num_alt})\s*({mult_alt})?\s*(?:{curr_alt})?[\s.,!?;:\-]*",
            lower,
        )
        if bare_inc:
            _apply_income_match(
                bare_inc.group(1),
                bare_inc.group(2),
                "₹",
                "annually",
                text,
            )

    # --- 4. Location (State, District, Block, Village) ---
    # Explicit state override first
    for alias, canonical in sorted(_STATE_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", lower):
            slots["state"] = canonical
            break

    state_ctx = slots.get("state") or (current_profile.state if current_profile else None)
    if "block" not in slots and "village" not in slots:
        loc_match = resolve_location(text, state_hint=state_ctx)
        if loc_match:
            if loc_match.state:
                slots["state"] = loc_match.state
            if loc_match.district:
                slots["district"] = loc_match.district
            if loc_match.block:
                slots["block"] = loc_match.block
                events.append(
                    NormalizationEvent(
                        field="block",
                        raw_phrase=loc_match.block,
                        normalized_value=loc_match.block,
                        badge_text=f"Geo Match → {loc_match.block}, {loc_match.state}",
                        kind="location",
                    )
                )
            if loc_match.village:
                slots["village"] = loc_match.village

    # Explicit "village / gaav <name>" capture when not in locations.json list
    if "village" not in slots:
        vil_pat = re.search(
            r"(?:village|gaav|gaon|गाँव|गांव)\s+(?:ka\s+naam\s+)?(?:hai\s+|is\s+)?([A-Za-z][A-Za-z\s]{1,28}?)(?=\s+(?:hai|he|block|district|aur|and)|\s*[,.\n]|$)",
            text,
            re.IGNORECASE,
        )
        if vil_pat:
            cand_vil = vil_pat.group(1).strip()
            if cand_vil.lower() not in {"ka", "naam", "kya", "galat", "nahi"}:
                slots["village"] = cand_vil.title()

    if expect_field == "village" and "village" not in slots and not is_correction:
        words_only = re.sub(r"[^A-Za-z\s]", "", text).strip()
        if 2 <= len(words_only) <= 40:
            slots["village"] = words_only.title()

    # --- 5. Land Units & Agricultural Ownership ---
    land_neg = re.search(
        r"\b(zameen nahi|jameen nahi|khet nahi|no land|bhoomiheen|landless)\b|जमीन नहीं|खेत नहीं",
        lower,
    )
    land_pos = re.search(
        rf"(\d+(?:\.\d+)?|{num_alt})\s*(?:(bigha|beegha|acre|acres|kattha|katha|hectare|hectares|ha)\b|(बीघा|एकड़|कठ्ठा|हेक्टेयर))",
        lower,
    )
    if land_neg:
        slots["owns_agricultural_land"] = False
        slots["land_hectares"] = 0.0
        events.append(
            NormalizationEvent(
                field="owns_agricultural_land",
                raw_phrase=land_neg.group(0),
                normalized_value=False,
                badge_text="No agricultural land",
                kind="land",
            )
        )
    elif land_pos:
        qty = _parse_numeric_token(land_pos.group(1))
        unit = land_pos.group(2) or land_pos.group(3)
        if qty is not None:
            st_for_land = slots.get("state") or (
                current_profile.state if current_profile else None
            )
            if unit in {"bigha", "beegha", "बीघा"}:
                factor = _BIGHA_TO_HECTARES_BY_STATE.get(st_for_land or "", 0.25)
            elif unit in {"acre", "acres", "एकड़"}:
                factor = 0.4047
            elif unit in {"kattha", "katha", "कठ्ठा"}:
                factor = 0.0126
            else:
                factor = 1.0
            hectares = round(qty * factor, 2)
            slots["owns_agricultural_land"] = True
            slots["land_hectares"] = hectares
            events.append(
                NormalizationEvent(
                    field="land_hectares",
                    raw_phrase=land_pos.group(0).strip(),
                    normalized_value=hectares,
                    badge_text=f'"{land_pos.group(0).strip()}" → {hectares} ha',
                    kind="land",
                )
            )
    elif re.search(r"\b(zameen hai|khet hai|kheti hai)\b|जमीन है|खेत है", lower):
        slots["owns_agricultural_land"] = True

    # --- 6. Implicit Traits: Gender, Marital Status, Occupation, Caste, Ration Card ---
    widow_denied = bool(
        re.search(
            r"\b(vidhwa\s+nahi|vidhva\s+nahi|widow\s+nahi|widowed\s+nahi|not\s+(?:a\s+)?widow)\b|विधवा\s+नहीं",
            lower,
        )
    )
    if widow_denied:
        corrected_fields.append("marital_status")

    if not widow_denied and re.search(
        r"\b(vidhwa|vidhva|widow|widowed|pati nahi rahe|pati guzar|beva)\b|विधवा",
        lower,
    ):
        slots["gender"] = "female"
        slots["marital_status"] = "widow"
        events.append(
            NormalizationEvent(
                field="marital_status",
                raw_phrase="vidhwa",
                normalized_value="female + widow",
                badge_text='"vidhwa" → female + widow',
                kind="trait",
            )
        )
    elif re.search(r"\b(vidhur|widower|patni nahi rahi)\b|विधुर", lower):
        slots["gender"] = "male"
        slots["marital_status"] = "widower"
    elif re.search(r"\b(shadi\s*shuda|married|vivahit)\b|विवाहित", lower):
        slots["marital_status"] = "married"
        if widow_denied or is_correction:
            corrected_fields.append("marital_status")
    elif re.search(r"\b(avivahit|unmarried|kuwari|single)\b|अविवाहित", lower):
        slots["marital_status"] = "single"
        if is_correction:
            corrected_fields.append("marital_status")

    if "gender" not in slots:
        if re.search(
            r"\b(mahila|aurat|female|woman|rehti|bhejti|karti|hoon|ladki)\b|महिला|औरत|रहती",
            lower,
        ):
            if re.search(r"\b(mahila|aurat|female|woman|rehti|ladki)\b|महिला|औरत|रहती", lower):
                slots["gender"] = "female"
        if re.search(r"\b(purush|aadmi|male|man|rehta|karta)\b|पुरुष|आदमी|रहता", lower):
            slots["gender"] = "male"

    if re.search(r"\b(kisan|kisaan|kheti|farmer)\b|किसान", lower):
        slots["occupation"] = "farmer"
        if "owns_agricultural_land" not in slots and not land_neg:
            slots["owns_agricultural_land"] = True
    elif re.search(r"\b(mazdoor|majdoor|daily wage|dihadi)\b|मजदूर", lower):
        slots["occupation"] = "daily_wage"
    elif re.search(r"\b(student|vidyarthi|padhai)\b|विद्यार्थी", lower):
        slots["occupation"] = "student"
    elif re.search(r"\b(karigar|artisan|carpenter|lohar|weaver|bunakar)\b|कारीगर", lower):
        slots["occupation"] = "artisan"
    elif re.search(r"\b(grihini|homemaker|housewife)\b|गृहिणी", lower):
        slots["occupation"] = "homemaker"
    elif re.search(r"\b(unemployed|jobless|no job|berojgar|berozgar)\b|बेरोजगार|बेरोज़गार", lower):
        slots["occupation"] = "unemployed"
    elif re.search(r"\b(retired|senior citizen)\b|सेवानिवृत्त", lower):
        slots["occupation"] = "senior_citizen"

    # Caste category
    for cat_pat, cat_val in (
        (r"\b(sc|dalit|scheduled caste)\b", "SC"),
        (r"\b(st|adivasi|scheduled tribe)\b", "ST"),
        (r"\b(obc|pichhda)\b", "OBC"),
        (r"\b(ews)\b", "EWS"),
        (r"\b(general|samanya)\b", "General"),
    ):
        if re.search(cat_pat, lower):
            slots["caste_category"] = cat_val
            break

    # Ration card & available docs
    docs_found: list[str] = []
    if re.search(
        r"\b(ration card nahi|no ration|ration nahi)\b|राशन कार्ड नहीं", lower
    ):
        slots["has_ration_card"] = False
    elif re.search(
        r"\b(ration card hai|ration card|bpl card|bpl|राशन कार्ड)\b", lower
    ):
        slots["has_ration_card"] = True
        docs_found.append("ration_card")

    doc_keywords = {
        "aadhaar": r"\b(aadhaar|aadhar|adhaar|ekyc)\b|आधार",
        "bank_passbook": r"\b(passbook|bank passbook|khata copy)\b|पासबुक",
        "death_cert_husband": r"\b(death certificate|mrityu praman)\b|मृत्यु प्रमाण",
        "income_cert": r"\b(income certificate|aay praman)\b|आय प्रमाण",
        "land_record": r"\b(land record|khatauni|jamabandi|patta)\b|खतौनी",
        "residence_proof": r"\b(residence|domicile|niwas)\b|निवास",
    }
    for doc_id, pat in doc_keywords.items():
        if re.search(pat, lower) and not re.search(rf"{pat}.*nahi", lower):
            if doc_id not in docs_found:
                docs_found.append(doc_id)
    if docs_found:
        slots["available_docs"] = docs_found

    # Dependents count & family status
    dep_match = re.search(r"(\d+)\s*(?:bachhe|bachche|children|dependents?|बच्चे)", lower)
    if dep_match:
        slots["dependents_count"] = int(dep_match.group(1))
    elif expect_field == "dependents_count" and "dependents_count" not in slots:
        bare_dep = re.fullmatch(r"[\s.,!?;:\-]*(\d{1,2})[\s.,!?;:\-]*", lower)
        if bare_dep:
            dep_val = int(bare_dep.group(1))
            if 0 <= dep_val <= 20:
                slots["dependents_count"] = dep_val
    if re.search(r"\b(beti|girl child|ladki)\b|बेटी", lower):
        slots.setdefault("family_status", []).append("girl_child")
    if re.search(r"\b(pregnant|garbhvati|lactating)\b|गर्भवती", lower):
        slots.setdefault("family_status", []).append("pregnant_lactating")

    # --- 7. Mobile, Name, Husband Name, Bank / IFSC ---
    mob_match = re.search(r"(?:\+?91[\s-]?)?([6-9]\d{9})\b", text)
    if mob_match and expect_field != "bank_account":
        slots["mobile"] = mob_match.group(1)

    if "name" not in slots:
        name_pat = re.search(
            r"(?:mera\s+naam|my\s+name\s+is|(?<!ka\s)(?<!husband\s)naam|name\s+is|मेरा नाम|(?<!का\s)नाम)\s+([A-Za-z][A-Za-z\s]{1,35}?)(?=\s+(?:hai|he|mobile|dob|janm|umar)|\s*[,.\n]|$)",
            text,
            re.IGNORECASE,
        )
        if name_pat:
            cand_name = name_pat.group(1).strip()
            if cand_name.lower() not in {"kya", "galat", "batao", "nahi", "pati"}:
                slots["name"] = cand_name.title()
        elif expect_field == "name" and not is_correction:
            bare = re.sub(r"[^A-Za-z\s]", "", text).strip()
            if 2 <= len(bare) <= 40:
                slots["name"] = bare.title()

    husb_pat = re.search(
        r"(?:pati\s+ka\s+naam|husband\s+name|husband|पति का नाम)\s*(?:is|hai|:)?\s*(?:late\s+|swargiya\s+)?([A-Za-z][A-Za-z\s]{1,35}?)(?=\s+(?:hai|he|tha)|\s*[,.\n]|$)",
        text,
        re.IGNORECASE,
    )
    if husb_pat:
        slots["husband_name"] = husb_pat.group(1).strip().title()
    elif expect_field == "husband_name":
        if re.search(r"\b(nahi|nhi|skip|none|no)\b|नहीं", lower):
            slots["husband_name"] = ""
        elif not is_correction:
            bare = re.sub(r"[^A-Za-z\s]", "", text).strip()
            if 2 <= len(bare) <= 40:
                slots["husband_name"] = bare.title()

    # Explicit IFSC or bank+branch lookup
    ifsc_code_match = re.search(r"\b([A-Z]{4}0[A-Z0-9]{6})\b", text.upper())
    if ifsc_code_match:
        ifsc_res = resolve_ifsc(explicit_ifsc=ifsc_code_match.group(1))
        if ifsc_res:
            slots["ifsc"] = ifsc_res.ifsc
            slots["bank_name"] = ifsc_res.bank_name
            slots["branch_hint"] = ifsc_res.branch
            events.append(
                NormalizationEvent(
                    field="ifsc",
                    raw_phrase=ifsc_code_match.group(1),
                    normalized_value=ifsc_res.ifsc,
                    badge_text=f"IFSC → {ifsc_res.ifsc} ({ifsc_res.bank_name})",
                    kind="ifsc",
                )
            )
    elif re.search(
        r"\b(sbi|state bank|agvb|assam gramin|gramin bank|pnb|bob|baroda|bank of india|boi|rmgb|dbgb|bank)\b",
        lower,
    ) or expect_field == "ifsc":
        branch_ctx = (
            slots.get("block")
            or (current_profile.block if current_profile else "")
            or ""
        )
        ifsc_res = resolve_ifsc(bank_hint=text, branch_hint=branch_ctx)
        if ifsc_res:
            slots["ifsc"] = ifsc_res.ifsc
            slots["bank_name"] = ifsc_res.bank_name
            slots["branch_hint"] = ifsc_res.branch
            events.append(
                NormalizationEvent(
                    field="ifsc",
                    raw_phrase=text[:40],
                    normalized_value=ifsc_res.ifsc,
                    badge_text=f"Bank Lookup → {ifsc_res.ifsc} ({ifsc_res.bank_name}, {ifsc_res.branch})",
                    kind="ifsc",
                )
            )

    return slots, events, is_correction, corrected_fields


_UNAVAILABLE_GEMINI_MODELS: set[str] = set()
_GEMINI_COOLDOWN_UNTIL: dict[str, float] = {}
_GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"

_NLU_SYSTEM_PROMPT = (
    "You are a strict Hindi/regional/English NLU slot extractor for Indian welfare schemes. "
    "ONLY extract citizen profile fields, intent ('discover_apply' or 'track_application'), "
    "and correction flags as JSON. NEVER evaluate eligibility or call tools. "
    "If the input begins with '[Bot just asked citizen for: <field>]', resolve short answers against that field. "
    "Return ONLY valid JSON and never invent Aadhaar or bank account digits."
)


def _build_nlu_user_prompt(sanitized_text: str) -> str:
    return (
        f"Text (PII-scrubbed): {sanitized_text}\n"
        "Return JSON with optional keys: intent, is_correction (bool), "
        "name, mobile, age (int), age_estimated (bool), dob (DD/MM/YYYY), gender (female|male|other), "
        "marital_status (widow|widower|married|single), husband_name, state, district, block, village, "
        "annual_income_inr (int), occupation (farmer|daily_wage|homemaker|student|unemployed|senior_citizen|artisan), "
        "caste_category (SC|ST|OBC|EWS|General), owns_agricultural_land (bool), "
        "land_hectares (float), has_ration_card (bool), dependents_count (int)."
    )


def _parse_json_object(raw_text: str) -> dict[str, Any] | None:
    clean = (raw_text or "").strip()
    if not clean:
        return None
    try:
        parsed = json.loads(clean)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        match = re.search(r"\{.*\}", clean, re.DOTALL)
        if match:
            try:
                parsed = json.loads(match.group(0))
                return parsed if isinstance(parsed, dict) else None
            except Exception:
                return None
    return None


def _extract_with_gemini(
    sanitized_text: str,
    settings: Settings,
) -> dict[str, Any] | None:
    """Call Gemini Flash strictly for NLU slot/intent/correction extraction on scrubbed text."""
    if not settings.gemini_live or not sanitized_text.strip():
        return None

    try:
        from google import genai
        from google.genai import types

        client = genai.Client(
            api_key=settings.gemini_api_key.strip("\"' "),
            http_options=types.HttpOptions(
                api_version="v1beta",
                timeout=8000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        user_prompt = _build_nlu_user_prompt(sanitized_text)
        now_mono = time.monotonic()

        candidates: list[str] = []
        for cand in (settings.gemini_model, "gemini-2.5-flash", "gemini-2.5-flash-lite"):
            clean = (cand or "").strip()
            if (
                clean
                and clean not in candidates
                and clean not in _UNAVAILABLE_GEMINI_MODELS
                and _GEMINI_COOLDOWN_UNTIL.get(clean, 0.0) <= now_mono
            ):
                candidates.append(clean)

        for model_name in candidates:
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=user_prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=_NLU_SYSTEM_PROMPT,
                        temperature=0.0,
                        response_mime_type="application/json",
                    ),
                )
                parsed = _parse_json_object(response.text or "")
                if parsed is not None:
                    return parsed
            except Exception as model_exc:
                err_msg = str(model_exc).lower()
                if any(tok in err_msg for tok in ("429", "resource_exhausted", "quota", "rate limit")):
                    _GEMINI_COOLDOWN_UNTIL[model_name] = time.monotonic() + 300.0
                    continue
                if any(
                    tok in err_msg
                    for tok in ("timeout", "timed out", "not_found", "404", "not found")
                ):
                    _UNAVAILABLE_GEMINI_MODELS.add(model_name)
                if "401" in err_msg or "403" in err_msg or "api_key_invalid" in err_msg:
                    break
        return None
    except Exception:
        return None


def _extract_with_groq(
    sanitized_text: str,
    settings: Settings,
) -> dict[str, Any] | None:
    """Fallback NLU slot extraction via Groq Chat Completions when Gemini fails or hits quota."""
    if not settings.groq_live or not sanitized_text.strip():
        return None

    model_name = (settings.groq_model or "openai/gpt-oss-20b").strip()
    payload: dict[str, Any] = {
        "model": model_name,
        "temperature": 0.0,
        "max_completion_tokens": 512,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": _NLU_SYSTEM_PROMPT},
            {"role": "user", "content": _build_nlu_user_prompt(sanitized_text)},
        ],
    }
    if "gpt-oss" in model_name.lower():
        payload["reasoning_effort"] = "low"

    try:
        api_key = settings.groq_api_key.strip("\"' ")
        resp = httpx.post(
            _GROQ_CHAT_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=10.0,
        )
        if resp.status_code != 200:
            return None
        content = (
            resp.json()
            .get("choices", [{}])[0]
            .get("message", {})
            .get("content", "")
        )
        return _parse_json_object(str(content))
    except Exception:
        return None


def extract_and_normalize(
    raw_text: str,
    *,
    current_profile: CitizenProfile | None = None,
    expect_field: str | None = None,
    settings: Settings | None = None,
    use_llm: bool = True,
) -> ExtractionResult:
    """Run PII scrubbing, deterministic normalization, and optional Gemini -> Groq NLU slot extraction."""
    cfg = settings or get_settings()
    scrubbed = scrub_pii(
        raw_text,
        expect_bank_account=(expect_field == "bank_account"),
    )

    slots, events, is_correction, corrected_fields = parse_colloquial_hindi(
        scrubbed.sanitized_text,
        current_profile=current_profile,
        expect_field=expect_field,
    )
    events = [*scrubbed.events, *events]

    if scrubbed.bank_account_masked:
        slots["bank_account_masked"] = scrubbed.bank_account_masked
    if scrubbed.ekyc_redacted:
        slots["ekyc_reference"] = "[Aadhaar Redacted]"

    # Classify intent deterministically
    lower = scrubbed.sanitized_text.lower()
    intent: Literal["discover_apply", "track_application"] | None = None
    if re.search(
        r"\b(status|track|purana|application status|sthiti|check status)\b|स्टेटस|स्थिति|पुराना आवेदन",
        lower,
    ):
        intent = "track_application"
    elif slots or re.search(
        r"\b(yojana|scheme|pension|apply|naya|new|check|eligibility|madad)\b|योजना|पेंशन|आवेदन",
        lower,
    ):
        intent = "discover_apply"

    used_llm = False
    llm_payload: dict[str, Any] | None = None
    if use_llm and scrubbed.sanitized_text.strip():
        llm_input_text = (
            f"[Bot just asked citizen for: {expect_field}]\n{scrubbed.sanitized_text}"
            if expect_field
            else scrubbed.sanitized_text
        )
        if cfg.gemini_live:
            llm_payload = _extract_with_gemini(llm_input_text, cfg)
        if llm_payload is None and cfg.groq_live:
            llm_payload = _extract_with_groq(llm_input_text, cfg)

    if llm_payload:
        used_llm = True
        if intent is None and llm_payload.get("intent") in (
            "discover_apply",
            "track_application",
        ):
            intent = llm_payload["intent"]
        if llm_payload.get("is_correction"):
            is_correction = True

        allowed_llm_fields = {
            "name",
            "mobile",
            "age",
            "age_estimated",
            "dob",
            "gender",
            "marital_status",
            "husband_name",
            "state",
            "district",
            "block",
            "village",
            "annual_income_inr",
            "occupation",
            "caste_category",
            "owns_agricultural_land",
            "land_hectares",
            "has_ration_card",
            "dependents_count",
        }
        # Deterministic normalizations take precedence over LLM guesses
        marital_aliases = {
            "widowed": "widow",
            "vidhwa": "widow",
            "vidhva": "widow",
            "विधवा": "widow",
            "beva": "widow",
            "unmarried": "single",
        }
        for key in allowed_llm_fields:
            val = llm_payload.get(key)
            if isinstance(val, str) and not val.strip():
                continue
            if key == "marital_status" and isinstance(val, str):
                val = marital_aliases.get(val.strip().lower(), val.strip().lower())
                if (
                    current_profile is not None
                    and current_profile.marital_status == "widow"
                    and val == "married"
                    and "marital_status" not in corrected_fields
                ):
                    # Preserve confirmed widow status against LLM inference from husband_name
                    continue
            if val is not None and key not in slots:
                slots[key] = val

    return ExtractionResult(
        sanitized_text=scrubbed.sanitized_text,
        intent=intent,
        is_correction=is_correction,
        corrected_fields=corrected_fields,
        slots=slots,
        raw_bank_account=scrubbed.raw_bank_account,
        normalizations=events,
        used_llm=used_llm,
    )
