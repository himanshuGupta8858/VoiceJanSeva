"""Pure Python deterministic tri-state welfare scheme eligibility & mutual-exclusion engine."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
from typing import Any

from backend.config import DATA_DIR
from backend.core.models import (
    CitizenProfile,
    DocumentReadinessItem,
    EligibilityReport,
    MatchStatus,
    RuleCondition,
    SchemeDefinition,
    SchemeMatchResult,
)

FIELD_PROMPTS_HI: dict[str, str] = {
    "age": "आपकी उम्र लगभग कितने साल है?",
    "gender": "क्या आप महिला हैं या पुरुष?",
    "marital_status": "आपकी वैवाहिक स्थिति क्या है (विवाहित, विधवा या अविवाहित)?",
    "state": "आप किस राज्य में रहती/रहते हैं?",
    "annual_income_inr": "आपके परिवार की कुल सालाना या मासिक आमदनी कितनी है?",
    "owns_agricultural_land": "क्या आपके परिवार के नाम कोई खेती की जमीन है?",
    "land_hectares": "आपके पास लगभग कितनी खेती की जमीन (बीघा या एकड़) है?",
    "has_ration_card": "क्या आपके पास राशन कार्ड बना हुआ है?",
    "caste_category": "आप किस वर्ग (SC, ST, OBC, EWS या General) में आते हैं?",
    "occupation": "आप मुख्य रूप से क्या काम करते हैं (किसान, मजदूरी, गृहिणी, विद्यार्थी या कारीगर)?",
    "dependents_count": "आपके परिवार में कितने आश्रित बच्चे हैं?",
    "family_status": "क्या परिवार में कोई 10 वर्ष से कम की बेटी या गर्भवती माता है?",
}


def load_schemes(path: Path | None = None) -> list[SchemeDefinition]:
    """Load and Pydantic-validate all curated schemes from schemes.json."""
    target = path or (DATA_DIR / "schemes.json")
    raw = json.loads(target.read_text(encoding="utf-8"))
    return [SchemeDefinition.model_validate(item) for item in raw]


def _is_unknown(value: Any, op: str) -> bool:
    """Determine if a profile field lacks sufficient information for deterministic matching."""
    if value is None:
        return True
    if isinstance(value, str) and value.strip().lower() in {"", "unknown"}:
        return True
    if op == "contains" and isinstance(value, list) and len(value) == 0:
        return True
    return False


def _evaluate_condition(profile: CitizenProfile, rule: RuleCondition) -> str:
    """Return 'PASS', 'FAIL', or 'MISSING' for a single deterministic rule."""
    val = getattr(profile, rule.field, None)
    if _is_unknown(val, rule.op):
        return "MISSING"

    op = rule.op
    target = rule.value

    if op == "gte":
        return "PASS" if float(val) >= float(target) else "FAIL"
    if op == "lte":
        return "PASS" if float(val) <= float(target) else "FAIL"
    if op == "bool":
        return "PASS" if bool(val) is bool(target) else "FAIL"
    if op == "eq":
        if isinstance(val, str) and isinstance(target, str):
            return "PASS" if val.strip().lower() == target.strip().lower() else "FAIL"
        return "PASS" if val == target else "FAIL"
    if op == "in":
        allowed = (
            [str(x).strip().lower() for x in target]
            if isinstance(target, list)
            else [str(target).strip().lower()]
        )
        if isinstance(val, list):
            normalized_vals = {str(x).strip().lower() for x in val}
            return "PASS" if any(v in allowed for v in normalized_vals) else "FAIL"
        return "PASS" if str(val).strip().lower() in allowed else "FAIL"
    if op == "contains":
        if isinstance(val, list):
            normalized_vals = {str(x).strip().lower() for x in val}
            return "PASS" if str(target).strip().lower() in normalized_vals else "FAIL"
        return "PASS" if str(target).strip().lower() in str(val).strip().lower() else "FAIL"

    raise ValueError(f"Unsupported rule operator: {op!r}")


def _evaluate_single_scheme(
    profile: CitizenProfile, scheme: SchemeDefinition
) -> SchemeMatchResult:
    """Evaluate all rules for one scheme into ELIGIBLE, INELIGIBLE, or NEEDS_INFO."""
    matched_reasons: list[str] = []
    failed_reasons: list[str] = []
    missing_fields: list[str] = []
    missing_prompts_hi: list[str] = []

    for rule in scheme.rules:
        outcome = _evaluate_condition(profile, rule)
        reason_label = rule.label_en or f"{rule.field} {rule.op} {rule.value}"
        if outcome == "PASS":
            matched_reasons.append(reason_label)
        elif outcome == "FAIL":
            failed_reasons.append(reason_label)
        else:
            if rule.field not in missing_fields:
                missing_fields.append(rule.field)
                prompt = FIELD_PROMPTS_HI.get(
                    rule.field, f"कृपया {rule.field} की जानकारी बताएं।"
                )
                missing_prompts_hi.append(prompt)

    if failed_reasons:
        status = MatchStatus.INELIGIBLE
    elif missing_fields:
        status = MatchStatus.NEEDS_INFO
    else:
        status = MatchStatus.ELIGIBLE

    return SchemeMatchResult(
        scheme_id=scheme.id,
        name_en=scheme.name_en,
        name_hi=scheme.name_hi,
        category=scheme.category,
        level=scheme.level,
        state=scheme.state,
        status=status,
        annual_benefit_inr=scheme.annual_benefit_inr,
        benefit_display_hi=scheme.benefit_display_hi,
        submission_mode=scheme.submission_mode,
        priority=scheme.priority,
        matched_reasons=matched_reasons,
        failed_reasons=failed_reasons,
        missing_fields=missing_fields,
        missing_prompts_hi=missing_prompts_hi,
        required_docs=scheme.required_docs,
    )


def _apply_mutual_exclusions(
    eligible_candidates: list[SchemeMatchResult],
    scheme_map: dict[str, SchemeDefinition],
) -> tuple[list[SchemeMatchResult], list[SchemeMatchResult]]:
    """Resolve mutually exclusive eligible schemes by highest annual payout, then priority."""
    ordered = sorted(
        eligible_candidates,
        key=lambda item: (-item.annual_benefit_inr, -item.priority, item.scheme_id),
    )

    winners: list[SchemeMatchResult] = []
    excluded: list[SchemeMatchResult] = []
    excluded_ids: set[str] = set()

    for candidate in ordered:
        if candidate.scheme_id in excluded_ids:
            continue

        winners.append(candidate)
        cand_def = scheme_map[candidate.scheme_id]

        for other in ordered:
            if other.scheme_id == candidate.scheme_id or other.scheme_id in excluded_ids:
                continue
            other_def = scheme_map[other.scheme_id]
            mutually_exclusive = (
                other.scheme_id in cand_def.excludes
                or candidate.scheme_id in other_def.excludes
            )
            if mutually_exclusive:
                excluded_ids.add(other.scheme_id)
                excluded.append(
                    other.model_copy(
                        update={
                            "status": MatchStatus.EXCLUDED,
                            "excluded_by": candidate.scheme_id,
                            "exclusion_reason_en": (
                                f"Excluded under single-pension rule because '{candidate.name_en}' "
                                f"provides higher/priority benefit (₹{candidate.annual_benefit_inr:,}/yr "
                                f"vs ₹{other.annual_benefit_inr:,}/yr)."
                            ),
                            "exclusion_reason_hi": (
                                f"एकल पेंशन नियम के तहत '{candidate.name_hi}' "
                                f"(₹{candidate.annual_benefit_inr:,}/वर्ष) अधिक लाभ देने के कारण "
                                f"चुनी गई है, इसलिए यह योजना (₹{other.annual_benefit_inr:,}/वर्ष) बाहर की गई।"
                            ),
                        }
                    )
                )

    return winners, excluded


def _build_document_readiness(
    eligible_schemes: list[SchemeMatchResult], available_docs: list[str]
) -> list[DocumentReadinessItem]:
    """Aggregate required documents across eligible schemes with green/red readiness."""
    available_set = {d.strip().lower() for d in available_docs if d.strip()}
    doc_index: dict[str, DocumentReadinessItem] = {}

    for scheme in eligible_schemes:
        for doc in scheme.required_docs:
            is_available = doc.id.lower() in available_set
            if doc.id not in doc_index:
                doc_index[doc.id] = DocumentReadinessItem(
                    doc_id=doc.id,
                    name_en=doc.name_en,
                    name_hi=doc.name_hi,
                    available=is_available,
                    status_color="green" if is_available else "red",
                    required_for_schemes=[scheme.scheme_id],
                )
            else:
                if scheme.scheme_id not in doc_index[doc.id].required_for_schemes:
                    doc_index[doc.id].required_for_schemes.append(scheme.scheme_id)

    return list(doc_index.values())


def evaluate_eligibility(
    profile: CitizenProfile,
    schemes: list[SchemeDefinition] | None = None,
) -> EligibilityReport:
    """Evaluate all curated schemes deterministically and resolve exclusions & doc readiness."""
    all_schemes = schemes if schemes is not None else load_schemes()
    scheme_map = {s.id: s for s in all_schemes}

    eligible_raw: list[SchemeMatchResult] = []
    needs_info: list[SchemeMatchResult] = []
    ineligible: list[SchemeMatchResult] = []

    for scheme in all_schemes:
        result = _evaluate_single_scheme(profile, scheme)
        if result.status == MatchStatus.ELIGIBLE:
            eligible_raw.append(result)
        elif result.status == MatchStatus.NEEDS_INFO:
            needs_info.append(result)
        else:
            ineligible.append(result)

    eligible_final, excluded_final = _apply_mutual_exclusions(eligible_raw, scheme_map)

    needs_info.sort(key=lambda item: (-item.priority, -item.annual_benefit_inr, item.scheme_id))

    total_annual = sum(item.annual_benefit_inr for item in eligible_final)

    primary_mcp_id = next(
        (s.scheme_id for s in eligible_final if s.submission_mode == "sewasetu_mcp"),
        None,
    )
    secondary_pdf_id = next(
        (
            s.scheme_id
            for s in eligible_final
            if s.submission_mode == "csc_pdf" and s.scheme_id != primary_mcp_id
        ),
        next(
            (s.scheme_id for s in eligible_final if s.scheme_id != primary_mcp_id),
            primary_mcp_id,
        ),
    )

    # Recommend highest-leverage follow-up fields from NEEDS_INFO schemes
    field_scores: Counter[str] = Counter()
    for item in needs_info:
        for field_name in item.missing_fields:
            field_scores[field_name] += item.priority
    recommended_followups = [field for field, _ in field_scores.most_common(3)]

    doc_readiness = _build_document_readiness(eligible_final, profile.available_docs)

    return EligibilityReport(
        eligible=eligible_final,
        needs_info=needs_info,
        excluded=excluded_final,
        ineligible=ineligible,
        total_annual_benefit_inr=total_annual,
        primary_mcp_scheme_id=primary_mcp_id,
        secondary_pdf_scheme_id=secondary_pdf_id,
        recommended_followup_fields=recommended_followups,
        document_readiness=doc_readiness,
    )
