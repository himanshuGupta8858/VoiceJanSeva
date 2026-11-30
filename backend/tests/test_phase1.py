"""Phase 1 tests: schema validation, live SewaSetu constraints, rule engine, and SQLite persistence."""

from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest
from pydantic import ValidationError

# Ensure repo root is importable regardless of pytest invocation cwd
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.config import DATA_DIR, Settings
from backend.core.models import (
    ApplyPensionInput,
    CheckStatusInput,
    CitizenProfile,
    ConversationTurn,
    FSMState,
    MatchStatus,
    McpCallTrace,
    SEWASETU_BLOCKS,
    SewaSetuApplication,
)
from backend.core.rule_engine import evaluate_eligibility, load_schemes
from backend.db import Database, utc_now_iso


def test_datasets_validate_and_cover_assam_plus_target_states() -> None:
    """All curated schemes (>= 50) and Assam/state location + IFSC tables load cleanly."""
    schemes = load_schemes()
    assert len(schemes) >= 50

    levels = {s.level for s in schemes}
    assert levels == {"central", "state"}

    states_covered = {s.state for s in schemes}
    assert {"ALL", "Assam", "Rajasthan", "Bihar", "Uttar Pradesh", "Madhya Pradesh"}.issubset(
        states_covered
    )

    # Verify Assam locations include all 6 exact SewaSetu blocks
    locations = json.loads((DATA_DIR / "locations.json").read_text(encoding="utf-8"))
    assam_entry = next(st for st in locations["states"] if st["name"] == "Assam")
    assam_blocks = {
        block["name"]
        for dist in assam_entry["districts"]
        for block in dist["blocks"]
    }
    assert set(SEWASETU_BLOCKS) == assam_blocks

    # Verify IFSC table covers all 6 Assam SewaSetu blocks + target states
    ifsc_rows = json.loads((DATA_DIR / "banks_ifsc.json").read_text(encoding="utf-8"))
    ifsc_assam_branches = {r["branch"] for r in ifsc_rows if r["state"] == "Assam"}
    assert set(SEWASETU_BLOCKS).issubset(ifsc_assam_branches)
    assert {"Assam", "Rajasthan", "Bihar", "Uttar Pradesh", "Madhya Pradesh"}.issubset(
        {r["state"] for r in ifsc_rows}
    )


def test_config_subsystem_flags_and_officer_url() -> None:
    """Config exposes llm_live, voice_live, mcp_live, officer_mcp_live, and demo_mode."""
    demo_cfg = Settings(_env_file=None)
    assert demo_cfg.llm_live is False
    assert demo_cfg.voice_live is False
    assert demo_cfg.mcp_live is False
    assert demo_cfg.officer_mcp_live is False
    assert demo_cfg.demo_mode is True
    assert demo_cfg.mode_label == "DEMO MODE"

    live_cfg = Settings(
        _env_file=None,
        gemini_api_key="g-key",
        sarvam_api_key="s-key",
        sewasetu_citizen_mcp_url="http://34.93.157.4:8101/sse",
        sewasetu_officer_mcp_url="http://34.93.157.4:8102/sse",
    )
    assert live_cfg.llm_live is True
    assert live_cfg.voice_live is True
    assert live_cfg.mcp_live is True
    assert live_cfg.officer_mcp_live is True
    assert live_cfg.demo_mode is False
    assert live_cfg.mode_label == "LIVE"


def test_apply_pension_input_strict_sewasetu_validation() -> None:
    """ApplyPensionInput accepts valid Assam SewaSetu params and rejects bad blocks/DOB."""
    valid = ApplyPensionInput(
        mobile="+91 98640-12345",
        name="Kamala Devi",
        dob="15/06/1960",
        block="Sonari",
        village="Borhat",
        gender="FEMALE",
        marital_status="WIDOW",
        bank_account="123456789012",
        ifsc="sbin0005123",
        husband_name="Late Mohan Das",
    )
    assert valid.mobile == "9864012345"
    assert valid.ifsc == "SBIN0005123"
    assert valid.derive_password() == "15061960"
    assert valid.to_masked_payload()["bank_account"] == "XXXX-XXXX-9012"
    assert valid.to_mcp_payload()["bank_account"] == "123456789012"

    status_check = CheckStatusInput.from_dob(valid.mobile, valid.dob)
    assert status_check.password == "15061960"

    # Reject non-SewaSetu block
    with pytest.raises(ValidationError):
        ApplyPensionInput(
            mobile="9864012345",
            name="Kamala Devi",
            dob="15/06/1960",
            block="Bassi",  # Invalid for live SewaSetu Assam server
            village="Kanota",
            gender="FEMALE",
            marital_status="WIDOW",
            bank_account="123456789012",
            ifsc="SBIN0005123",
        )

    # Reject ISO YYYY-MM-DD DOB format (must be DD/MM/YYYY)
    with pytest.raises(ValidationError):
        ApplyPensionInput(
            mobile="9864012345",
            name="Kamala Devi",
            dob="1960-06-15",
            block="Sonari",
            village="Borhat",
            gender="FEMALE",
            marital_status="WIDOW",
            bank_account="123456789012",
            ifsc="SBIN0005123",
        )

    # Reject invalid calendar date
    with pytest.raises(ValidationError):
        ApplyPensionInput(
            mobile="9864012345",
            name="Kamala Devi",
            dob="31/02/1960",
            block="Sonari",
            village="Borhat",
            gender="FEMALE",
            marital_status="WIDOW",
            bank_account="123456789012",
            ifsc="SBIN0005123",
        )


def test_assam_65yr_widow_mutual_exclusion_and_schemes() -> None:
    """65-yr Assam widow (₹36,000/yr) wins highest widow pension & excludes overlapping ones."""
    profile = CitizenProfile(
        age=65,
        age_estimated=True,
        gender="female",
        marital_status="widow",
        state="Assam",
        block="Sonari",
        village="Borhat",
        annual_income_inr=36000,
        available_docs=["aadhaar", "bank_passbook"],
    )
    report = evaluate_eligibility(profile)

    eligible_ids = {s.scheme_id for s in report.eligible}
    excluded_map = {s.scheme_id: s for s in report.excluded}

    # Highest-payout Assam Widow Pension (₹15,000) + Orunodoi + Ayushman Bharat qualify
    assert "as_widow_pension" in eligible_ids
    assert "as_orunodoi" in eligible_ids
    assert "central_pm_jay" in eligible_ids
    assert report.primary_mcp_scheme_id == "as_widow_pension"

    # Overlapping pensions must be EXCLUDED with bilingual reasons
    for loser_id in ("as_old_age_pension", "central_ignwps", "central_ignoaps"):
        assert loser_id in excluded_map
        loser = excluded_map[loser_id]
        assert loser.status == MatchStatus.EXCLUDED
        assert loser.excluded_by == "as_widow_pension"
        assert loser.exclusion_reason_en and "single-pension" in loser.exclusion_reason_en
        assert loser.exclusion_reason_hi and "एकल पेंशन नियम" in loser.exclusion_reason_hi

    # Document readiness checklist colors green/red accurately
    readiness_map = {d.doc_id: d for d in report.document_readiness}
    assert readiness_map["aadhaar"].status_color == "green"
    assert readiness_map["bank_passbook"].status_color == "green"
    assert readiness_map["death_cert_husband"].status_color == "red"


def test_rajasthan_65yr_widow_mutual_exclusion() -> None:
    """65-yr Rajasthan widow (₹36,000/yr) wins RJ Widow Pension & excludes overlapping pensions."""
    profile = CitizenProfile(
        age=65,
        gender="female",
        marital_status="widow",
        state="Rajasthan",
        district="Jaipur",
        block="Bassi",
        annual_income_inr=36000,
    )
    report = evaluate_eligibility(profile)

    eligible_ids = {s.scheme_id for s in report.eligible}
    excluded_map = {s.scheme_id: s for s in report.excluded}

    assert "rj_widow_pension" in eligible_ids
    assert "rj_chiranjeevi" in eligible_ids
    assert "central_pm_jay" in eligible_ids
    assert report.primary_mcp_scheme_id == "rj_widow_pension"

    for loser_id in ("rj_old_age_pension", "central_ignwps", "central_ignoaps"):
        assert loser_id in excluded_map
        assert excluded_map[loser_id].excluded_by == "rj_widow_pension"
        assert excluded_map[loser_id].exclusion_reason_hi is not None


def test_bihar_marginal_farmer_matches_pm_kisan_ayushman_and_needs_info() -> None:
    """Bihar marginal farmer matches PM-KISAN + Ayushman Bharat and flags NEEDS_INFO."""
    profile = CitizenProfile(
        age=45,
        gender="male",
        marital_status="married",
        state="Bihar",
        occupation="farmer",
        owns_agricultural_land=True,
        land_hectares=0.5,
        annual_income_inr=48000,
    )
    report = evaluate_eligibility(profile)

    eligible_ids = {s.scheme_id for s in report.eligible}
    needs_info_ids = {s.scheme_id for s in report.needs_info}
    ineligible_ids = {s.scheme_id for s in report.ineligible}

    assert {"central_pm_kisan", "central_pm_jay", "central_mgnrega"}.issubset(eligible_ids)
    # Ration card / dependents were not provided -> surfaced as NEEDS_INFO
    assert {"central_pm_awas_gramin", "central_nfsa_ration", "central_sukanya_samriddhi"}.issubset(
        needs_info_ids
    )
    assert "has_ration_card" in report.recommended_followup_fields
    # Female/widow/other-state schemes are strictly INELIGIBLE
    assert "central_ignwps" in ineligible_ids
    assert "as_widow_pension" in ineligible_ids


def test_sqlite_persistence_and_pii_isolation(tmp_path: Path) -> None:
    """SQLite persists sessions, consent, turns, MCP traces, and seeded Assam apps across reconnects."""
    db_file = tmp_path / "voicejanseva_test.db"
    db1 = Database(db_file)

    # Seeded returning-citizen Assam applications are queryable via mobile + DDMMYYYY password
    seeded = db1.list_sewasetu_applications(mobile="9864012345", password="15061960")
    assert len(seeded) == 1
    assert seeded[0].application_id == "SS-AS-2026-001402"
    assert seeded[0].block == "Sonari"

    # Wrong password returns empty list
    assert db1.list_sewasetu_applications(mobile="9864012345", password="01011990") == []

    # Create session and store profile + raw bank account privately
    session = db1.create_session(language="Rajasthani-Hindi")
    session.consent_granted = True
    session.consent_timestamp = utc_now_iso()
    session.consent_utterance = "Haan, shuru kijiye"
    session.fsm_state = FSMState.SCHEME_MATCHING
    session.profile = CitizenProfile(
        name="Sita Devi",
        mobile="9864000011",
        age=65,
        dob="01/01/1961",
        gender="female",
        marital_status="widow",
        state="Assam",
        block="Sonari",
        village="Borhat",
        annual_income_inr=36000,
        bank_account_masked="123456789012",  # Auto-masked by CitizenProfile validator
        ekyc_verified=True,
        ekyc_reference="1234-5678-9012",  # Auto-redacted by CitizenProfile validator
    )
    db1.save_session_state(session, raw_bank_account="123456789012")

    db1.append_turn(
        ConversationTurn(
            session_id=session.session_id,
            turn_index=0,
            speaker="citizen",
            source_type="text",
            fsm_state_before=FSMState.CONSENT,
            fsm_state_after=FSMState.INTENT_ROUTING,
            text_original="Haan, shuru kijiye",
            text_hi="हाँ, शुरू कीजिए",
            text_en="Yes, please start",
            created_at=utc_now_iso(),
        )
    )

    db1.append_mcp_trace(
        McpCallTrace(
            session_id=session.session_id,
            tool_name="apply_for_pension",
            mode="sqlite_simulator",
            request_payload={"mobile": "9864000011", "bank_account": "XXXX-XXXX-9012"},
            response_payload={"application_id": "SS-AS-2026-009999", "status": "PENDING"},
            success=True,
            latency_ms=14,
            created_at=utc_now_iso(),
        )
    )

    db1.create_sewasetu_application(
        SewaSetuApplication(
            application_id="SS-AS-2026-009999",
            session_id=session.session_id,
            mobile="9864000011",
            scheme_id="as_widow_pension",
            scheme_name_en="Assam Chief Minister's Widow Pension Scheme",
            applicant_name="Sita Devi",
            dob="01/01/1961",
            gender="FEMALE",
            marital_status="WIDOW",
            husband_name="Late Ram Das",
            state="Assam",
            block="Sonari",
            village="Borhat",
            bank_account_masked="XXXX-XXXX-9012",
            ifsc="SBIN0005123",
            status="PENDING",
            status_note_hi="आवेदन प्राप्त हुआ।",
            submitted_at=utc_now_iso(),
            updated_at=utc_now_iso(),
        )
    )

    # Reconnect with a fresh Database instance (simulating container restart)
    db2 = Database(db_file)
    reloaded = db2.get_session(session.session_id)
    assert reloaded is not None
    assert reloaded.consent_granted is True
    assert reloaded.fsm_state == FSMState.SCHEME_MATCHING
    assert reloaded.profile.bank_account_masked == "XXXX-XXXX-9012"
    assert reloaded.profile.ekyc_reference == "[Aadhaar Redacted]"
    assert len(reloaded.turns) == 1
    assert len(reloaded.mcp_traces) == 1

    # Raw bank account is isolated from SessionSnapshot and accessible only via dedicated helper
    assert "123456789012" not in reloaded.model_dump_json()
    assert db2.get_raw_bank_account(session.session_id) == "123456789012"

    # Submitted application persists across reconnect
    apps = db2.list_sewasetu_applications(mobile="9864000011", password="01011961")
    assert len(apps) == 1
    assert apps[0].application_id == "SS-AS-2026-009999"


def test_expanded_catalog_senior_vaya_vandana_and_maharashtra_woman() -> None:
    """Verify newly added 70+ universal health cover and Maharashtra state schemes."""
    senior_high_income = CitizenProfile(
        age=72,
        gender="male",
        marital_status="married",
        state="Gujarat",
        annual_income_inr=1200000,
    )
    senior_report = evaluate_eligibility(senior_high_income)
    senior_eligible_ids = {s.scheme_id for s in senior_report.eligible}
    assert "central_ayushman_vaya_vandana" in senior_eligible_ids
    assert "central_pm_jay" not in senior_eligible_ids

    mh_woman = CitizenProfile(
        age=35,
        gender="female",
        marital_status="married",
        state="Maharashtra",
        district="Pune",
        block="Haveli",
        annual_income_inr=180000,
    )
    mh_report = evaluate_eligibility(mh_woman)
    mh_eligible_ids = {s.scheme_id for s in mh_report.eligible}
    assert {"mh_majhi_ladki_bahin", "mh_mjpjay"}.issubset(mh_eligible_ids)


def test_up_student_matches_scholarship_tablet_and_central_without_other_states() -> None:
    """22-yr male UP student (₹48k/yr) matches UP student + Central schemes without non-UP leakage."""
    up_student = CitizenProfile(
        age=22,
        gender="male",
        marital_status="single",
        state="Uttar Pradesh",
        occupation="student",
        annual_income_inr=48000,
    )
    report = evaluate_eligibility(up_student)
    eligible_ids = {s.scheme_id for s in report.eligible}

    assert {
        "up_post_matric_scholarship",
        "up_swami_vivekananda_tablet",
        "central_pm_jay",
        "central_pmkvy",
    }.issubset(eligible_ids)
    assert all(s.state in {"ALL", "Uttar Pradesh"} for s in report.eligible)
