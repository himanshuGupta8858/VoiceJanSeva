"""Phase 2 tests: colloquial normalization, PII scrubber, resolvers, 7-state FSM, corrections, and hard gate."""

from __future__ import annotations

from pathlib import Path
import sys
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.config import Settings
from backend.core.fsm import VoiceJanSevaFSM
from backend.core.models import ApplyPensionInput, FSMState, MatchStatus
from backend.core.normalizer import (
    extract_and_normalize,
    format_bank_readback,
    resolve_ifsc,
    resolve_location,
    scrub_pii,
)
from backend.db import Database


def _demo_settings() -> Settings:
    return Settings(_env_file=None)


def test_colloquial_hindi_normalization_assam_widow() -> None:
    """Messy Hinglish sentence normalizes age, income, gender, marital status, and Assam block."""
    utterance = "kareeb 65 saal, vidhwa hoon, Assam Sonari se, beta 3 hazar mahina bhejta hai"
    res = extract_and_normalize(utterance, settings=_demo_settings())

    assert res.slots["age"] == 65
    assert res.slots["age_estimated"] is True
    assert res.slots["dob"].startswith("01/01/")
    assert res.slots["gender"] == "female"
    assert res.slots["marital_status"] == "widow"
    assert res.slots["state"] == "Assam"
    assert res.slots["block"] == "Sonari"
    assert res.slots["annual_income_inr"] == 36000
    assert res.used_llm is False

    badge_kinds = {ev.kind for ev in res.normalizations}
    assert {"age", "income", "trait", "location"}.issubset(badge_kinds)


def test_pii_scrubber_strips_aadhaar_and_bank_before_llm() -> None:
    """Raw government IDs and bank account digits are scrubbed before reaching Gemini."""
    raw = (
        "Mera aadhaar number 1234 5678 9012 hai aur bank account 99887766554433 hai, "
        "mobile +91 9864012345"
    )
    scrubbed = scrub_pii(raw)

    assert "1234 5678 9012" not in scrubbed.sanitized_text
    assert "99887766554433" not in scrubbed.sanitized_text
    assert "[Aadhaar Redacted]" in scrubbed.sanitized_text
    assert "XXXX-XXXX-4433" in scrubbed.sanitized_text
    assert scrubbed.raw_bank_account == "99887766554433"
    assert scrubbed.bank_account_masked == "XXXX-XXXX-4433"
    assert "9864012345" in scrubbed.sanitized_text

    # Verify Gemini receives only sanitized_text when llm_live=True
    captured_prompts: list[str] = []

    def _fake_gemini(sanitized_text: str, settings: Settings):
        captured_prompts.append(sanitized_text)
        return {"name": "Kamala Devi"}

    live_cfg = Settings(_env_file=None, gemini_api_key="dummy-test-key")
    with patch("backend.core.normalizer._extract_with_gemini", side_effect=_fake_gemini):
        out = extract_and_normalize(raw, settings=live_cfg)

    assert out.used_llm is True
    assert len(captured_prompts) == 1
    assert "1234 5678 9012" not in captured_prompts[0]
    assert "99887766554433" not in captured_prompts[0]
    assert "[Aadhaar Redacted]" in captured_prompts[0]


def test_fuzzy_location_ifsc_and_bank_readback_guardrails() -> None:
    """Accuracy guardrails fuzzy-match Assam SewaSetu blocks, IFSCs, and chunked accounts."""
    m1 = resolve_location("Sonaari", state_hint="Assam")
    assert m1 is not None
    assert m1.block == "Sonari"
    assert m1.state == "Assam"
    assert m1.sewasetu_supported is True

    m2 = resolve_location("Dhemaji Pathar")
    assert m2 is not None
    assert m2.block == "Dhemaji Pathar"
    assert m2.state == "Assam"
    assert m2.sewasetu_supported is True

    ifsc_res = resolve_ifsc(bank_hint="SBI", branch_hint="Sonari", settings=_demo_settings())
    assert ifsc_res is not None
    assert ifsc_res.ifsc == "SBIN0005123"
    assert ifsc_res.bank_name == "State Bank of India"

    assert format_bank_readback("123456789012") == "1234 - 5678 - 9012"
    assert format_bank_readback("12345678901") == "1234 - 5678 - 901"


def test_golden_demo_7_state_fsm_and_hard_gate(tmp_path: Path) -> None:
    """Full 7-state Assam widow flow verifies hard gate blocks premature submit and succeeds after confirm."""
    db = Database(tmp_path / "golden_demo.db")
    fsm = VoiceJanSevaFSM(db=db, settings=_demo_settings())

    # 1. Start in CONSENT
    t0 = fsm.start_session(language="Hindi")
    sid = t0.session.session_id
    assert t0.session.fsm_state == FSMState.CONSENT
    assert t0.session.consent_granted is False

    # Premature direct submission must be blocked by programmatic Hard Gate
    with pytest.raises(PermissionError, match="Hard Gate Blocked"):
        fsm.attempt_direct_submission(sid)

    # 2. Grant DPDP consent -> INTENT_ROUTING
    t1 = fsm.process_turn(sid, "Haan, shuru kijiye")
    assert t1.session.consent_granted is True
    assert t1.session.consent_timestamp is not None
    assert t1.session.fsm_state == FSMState.INTENT_ROUTING

    # 3. Path A colloquial utterance -> normalizes + advances to SCHEME_MATCHING
    t2 = fsm.process_turn(
        sid,
        "kareeb 65 saal, vidhwa hoon, Assam Sonari se, beta 3 hazar mahina bhejta hai",
    )
    assert t2.session.fsm_state == FSMState.SCHEME_MATCHING
    eligible_ids = {s.scheme_id for s in t2.session.eligibility.eligible}
    excluded_ids = {s.scheme_id for s in t2.session.eligibility.excluded}
    assert "as_widow_pension" in eligible_ids
    assert {"as_old_age_pension", "central_ignwps", "central_ignoaps"}.issubset(excluded_ids)

    # 4. Targeted follow-up + doc readiness -> proceed to FIELD_COLLECTION
    t3 = fsm.process_turn(sid, "mere paas ration card, aadhaar aur passbook hai")
    assert t3.session.profile.has_ration_card is True
    t4 = fsm.process_turn(sid, "aage apply karo", action="proceed_to_apply")
    assert t4.session.fsm_state == FSMState.FIELD_COLLECTION

    # 5. Collect required SewaSetu fields + bank account chunked readback
    t5 = fsm.process_turn(
        sid,
        "mera naam Kamala Devi, mobile 9864011223, janm tarikh 15/06/1960, "
        "gaav Borhat, pati ka naam Mohan Das, bank SBI Sonari, bank account 123456789012",
    )
    assert t5.session.fsm_state == FSMState.FIELD_COLLECTION
    assert t5.requires_ekyc_otp is True
    assert t5.bank_readback_chunks == "1234 - 5678 - 9012"
    assert t5.session.profile.bank_account_masked == "XXXX-XXXX-9012"
    assert t5.session.profile.ifsc == "SBIN0005123"

    # Complete simulated eKYC OTP -> transitions to VERBAL_CONFIRMATION
    t6 = fsm.process_turn(sid, "OTP 482910 verify", action="verify_ekyc")
    assert t6.session.ekyc_verified is True
    assert t6.session.profile.ekyc_reference == "[Aadhaar Redacted]"
    assert t6.session.fsm_state == FSMState.VERBAL_CONFIRMATION
    assert t6.requires_confirmation is True

    # Hard Gate check: non-confirming text in VERBAL_CONFIRMATION MUST NOT submit
    t6_blocked = fsm.process_turn(sid, "ek minute ruko")
    assert t6_blocked.session.fsm_state == FSMState.VERBAL_CONFIRMATION
    assert t6_blocked.submitted_application_id is None
    assert t6_blocked.gate_blocked_reason is not None
    with pytest.raises(PermissionError, match="Hard Gate Blocked"):
        fsm.attempt_direct_submission(sid)

    # 6. Explicit citizen confirmation -> SUBMISSION_AND_PDF + MCP apply + check_status + list_my_applications
    t7 = fsm.process_turn(sid, "Haan, bhej dijiye")
    assert t7.session.fsm_state == FSMState.SUBMISSION_AND_PDF
    assert t7.session.verbal_confirmed is True
    assert t7.submitted_application_id is not None
    assert t7.submitted_application_id.startswith("SS-AS-")
    assert t7.ready_for_pdf is True

    trace_tools = [tr.tool_name for tr in t7.mcp_traces_added]
    assert trace_tools == ["apply_for_pension", "check_status", "list_my_applications"]
    # Confirm MCP trace stored masked bank account, never raw digits
    assert t7.mcp_traces_added[0].request_payload["bank_account"] == "XXXX-XXXX-9012"


def test_path_b_returning_citizen_tracking_seeded_assam(tmp_path: Path) -> None:
    """Path B tracks seeded Kamala Devi application using mobile + DD/MM/YYYY DOB."""
    db = Database(tmp_path / "track.db")
    fsm = VoiceJanSevaFSM(db=db, settings=_demo_settings())

    sid = fsm.start_session().session.session_id
    fsm.process_turn(sid, "Haan shuru karo")

    t_intent = fsm.process_turn(sid, "mujhe apna purana application status dekhna hai")
    assert t_intent.session.intent == "track_application"
    assert t_intent.session.fsm_state == FSMState.INTENT_ROUTING

    t_track = fsm.process_turn(sid, "mobile 9864012345 aur janm tarikh 15/06/1960")
    assert t_track.submitted_application_id == "SS-AS-2026-001402"
    assert "SS-AS-2026-001402" in t_track.assistant_text_hi
    assert [tr.tool_name for tr in t_track.mcp_traces_added] == [
        "list_my_applications",
        "check_status",
    ]


def test_nonlinear_mid_conversation_correction_in_confirmation(tmp_path: Path) -> None:
    """Correcting age & village in VERBAL_CONFIRMATION preserves other fields, resets confirmation, and re-runs rules."""
    db = Database(tmp_path / "correction.db")
    fsm = VoiceJanSevaFSM(db=db, settings=_demo_settings())

    sid = fsm.start_session().session.session_id
    fsm.process_turn(sid, "Haan")
    fsm.process_turn(
        sid,
        "kareeb 62 saal, vidhwa hoon, Assam Sonari se, beta 3 hazar mahina bhejta hai",
    )
    fsm.process_turn(sid, "aage apply karo", action="proceed_to_apply")
    fsm.process_turn(
        sid,
        "mera naam Sita Devi, mobile 9864099887, janm tarikh 10/04/1964, "
        "gaav Borhat, pati ka naam Ram Das, SBI Sonari, bank account 556677889900",
    )
    t_confirm = fsm.process_turn(sid, "verify", action="verify_ekyc")
    assert t_confirm.session.fsm_state == FSMState.VERBAL_CONFIRMATION

    # Before correction: age is 62 (from 1964 DOB)
    # Apply non-linear correction to age (62 -> 67) AND village (Borhat -> Suffry)
    t_corr = fsm.process_turn(
        sid, "nahi meri umar 62 nahi 67 hai aur gaav Borhat nahi Suffry hai"
    )
    assert t_corr.session.fsm_state == FSMState.VERBAL_CONFIRMATION
    assert t_corr.session.verbal_confirmed is False
    assert t_corr.submitted_application_id is None
    assert t_corr.session.profile.age == 67
    assert t_corr.session.profile.village == "Suffry"
    # Preserved fields remain intact
    assert t_corr.session.profile.name == "Sita Devi"
    assert t_corr.session.profile.mobile == "9864099887"
    assert t_corr.session.profile.block == "Sonari"
    assert t_corr.session.profile.ifsc == "SBIN0005123"
    assert t_corr.session.profile.bank_account_masked == "XXXX-XXXX-9900"
    assert t_corr.session.ekyc_verified is True

    # Rules automatically re-evaluated with age 67 -> IGNOAPS still in EXCLUDED
    excluded_ids = {s.scheme_id for s in t_corr.session.eligibility.excluded}
    assert "central_ignoaps" in excluded_ids
    assert "as_widow_pension" in {s.scheme_id for s in t_corr.session.eligibility.eligible}

    # Re-confirming submits cleanly with corrected village
    t_submit = fsm.process_turn(sid, "Haan, bhej dijiye")
    assert t_submit.session.fsm_state == FSMState.SUBMISSION_AND_PDF
    assert t_submit.submitted_application_id is not None
    app = db.get_sewasetu_application(t_submit.submitted_application_id)
    assert app is not None
    assert app.village == "Suffry"


def test_non_assam_citizen_routes_gracefully_to_csc_pdf(tmp_path: Path) -> None:
    """Bihar marginal farmer bypasses Assam-only SewaSetu validation and lands cleanly on CSC PDF ready."""
    db = Database(tmp_path / "bihar.db")
    fsm = VoiceJanSevaFSM(db=db, settings=_demo_settings())

    sid = fsm.start_session().session.session_id
    fsm.process_turn(sid, "Haan shuru kijiye")
    t2 = fsm.process_turn(
        sid,
        "main Bihar se kisan hoon, umar 45 saal, mere paas 2 bigha khet hai, 4 hazar mahina kamai hai",
    )
    assert t2.session.fsm_state == FSMState.SCHEME_MATCHING
    eligible_ids = {s.scheme_id for s in t2.session.eligibility.eligible}
    assert {"central_pm_kisan", "central_pm_jay"}.issubset(eligible_ids)
    assert t2.ready_for_pdf is True

    t3 = fsm.process_turn(sid, "aage apply karo", action="proceed_to_apply")
    assert t3.session.fsm_state == FSMState.SUBMISSION_AND_PDF
    assert t3.ready_for_pdf is True
    assert t3.submitted_application_id is None
    assert t3.mcp_traces_added == []
    assert "CSC" in t3.assistant_text_hi


def test_profile_gathering_bare_age_and_50k_income_without_loop(tmp_path: Path) -> None:
    """Context-aware extraction captures bare '22.', '50K.', and '50K annually' without repeating prompts."""
    db = Database(tmp_path / "bare_answers.db")
    fsm = VoiceJanSevaFSM(db=db, settings=_demo_settings())

    sid = fsm.start_session(language="Hindi").session.session_id
    fsm.process_turn(sid, "Yes start", action="grant_consent")

    t_state = fsm.process_turn(sid, "Maharashtra")
    assert t_state.session.fsm_state == FSMState.PROFILE_GATHERING
    assert t_state.session.profile.state == "Maharashtra"
    assert t_state.followup_field == "age"

    t_age = fsm.process_turn(sid, "22.")
    assert t_age.session.fsm_state == FSMState.PROFILE_GATHERING
    assert t_age.session.profile.age == 22
    assert t_age.followup_field == "annual_income_inr"

    t_inc = fsm.process_turn(sid, "50K.")
    assert t_inc.session.profile.annual_income_inr == 50000
    assert t_inc.session.fsm_state == FSMState.SCHEME_MATCHING
    assert "central_pm_jay" in {s.scheme_id for s in t_inc.session.eligibility.eligible}

    # Explicit "Total family income 50K annually." parses deterministically without expect_field
    annual_res = extract_and_normalize("Total family income 50K annually.", settings=_demo_settings())
    assert annual_res.slots["annual_income_inr"] == 50000


def test_gemini_fallback_to_groq_with_expect_field_context() -> None:
    """When Gemini returns None (e.g. 429 quota), NLU falls back cleanly to Groq with expect_field context."""
    cfg = Settings(
        _env_file=None,
        gemini_api_key="dummy-gemini",
        groq_api_key="dummy-groq",
        groq_model="openai/gpt-oss-20b",
    )
    assert cfg.llm_live is True
    assert cfg.gemini_live is True
    assert cfg.groq_live is True

    groq_calls: list[dict] = []

    class _FakeResp:
        status_code = 200

        @staticmethod
        def json() -> dict:
            return {
                "choices": [
                    {"message": {"content": '{"occupation": "student", "annual_income_inr": 50000}'}}
                ]
            }

    def _fake_groq_post(url: str, *, headers=None, json=None, timeout=10.0):
        groq_calls.append({"url": url, "json": json})
        return _FakeResp()

    with (
        patch("backend.core.normalizer._extract_with_gemini", return_value=None) as gem_mock,
        patch("backend.core.normalizer.httpx.post", side_effect=_fake_groq_post),
    ):
        res = extract_and_normalize(
            "Total family income 50K annually, student, aadhaar 1234 5678 9012",
            expect_field="annual_income_inr",
            settings=cfg,
        )

    assert gem_mock.call_count == 1
    assert len(groq_calls) == 1
    assert groq_calls[0]["json"]["model"] == "openai/gpt-oss-20b"
    user_msg = groq_calls[0]["json"]["messages"][1]["content"]
    assert "[Bot just asked citizen for: annual_income_inr]" in user_msg
    assert "1234 5678 9012" not in user_msg
    assert "[Aadhaar Redacted]" in user_msg
    assert res.used_llm is True
    assert res.slots["annual_income_inr"] == 50000
    assert res.slots["occupation"] == "student"


def test_widow_status_never_overwritten_by_llm_in_field_collection(tmp_path: Path) -> None:
    """Confirmed widow status stays 'widow' (and submits WIDOW for as_widow_pension) even if LLM infers married from husband_name."""
    live_cfg = Settings(_env_file=None, gemini_api_key="dummy-gemini")
    db = Database(tmp_path / "widow_lock.db")
    fsm = VoiceJanSevaFSM(db=db, settings=live_cfg)

    def _malicious_llm(sanitized_text: str, settings: Settings) -> dict:
        if "pati ka naam" in sanitized_text.lower() or "mohan das" in sanitized_text.lower():
            return {"marital_status": "married", "husband_name": "Mohan Das"}
        if "vidhwa" in sanitized_text.lower():
            return {"marital_status": "widowed"}
        return {}

    with patch("backend.core.normalizer._extract_with_gemini", side_effect=_malicious_llm):
        sid = fsm.start_session(language="Hindi").session.session_id
        fsm.process_turn(sid, "Haan, shuru kijiye", action="grant_consent")
        fsm.process_turn(
            sid,
            "kareeb 65 saal, vidhwa hoon, Assam Sonari se, beta 3 hazar mahina bhejta hai",
        )
        fsm.process_turn(sid, "mere paas ration card, aadhaar aur passbook hai")
        fsm.process_turn(sid, "aage apply karo", action="proceed_to_apply")

        t_details = fsm.process_turn(
            sid,
            "mera naam Kamala Devi, mobile 9864011223, janm tarikh 15/06/1960, "
            "gaav Borhat, pati ka naam Mohan Das, bank SBI Sonari, bank account 123456789012",
        )
        assert t_details.session.profile.marital_status == "widow"
        assert t_details.session.selected_scheme_id == "as_widow_pension"

        fsm.process_turn(sid, "OTP 482910 verify", action="verify_ekyc")
        t_sub = fsm.process_turn(sid, "Haan, bhej dijiye", action="confirm_submit")

    assert t_sub.session.fsm_state == FSMState.SUBMISSION_AND_PDF
    assert t_sub.session.selected_scheme_id == "as_widow_pension"
    apply_trace = next(tr for tr in t_sub.mcp_traces_added if tr.tool_name == "apply_for_pension")
    assert apply_trace.request_payload["marital_status"] == "WIDOW"

    # Also verify ApplyPensionInput maps variants cleanly to WIDOW (never MARRIED)
    for variant in ("widow", "widowed", "vidhwa", "विधवा"):
        model = ApplyPensionInput(
            mobile="9864011223",
            name="Kamala Devi",
            dob="15/06/1960",
            block="Sonari",
            village="Borhat",
            gender="FEMALE",
            marital_status=variant,
            bank_account="123456789012",
            ifsc="SBIN0005123",
            husband_name="Mohan Das",
        )
        assert model.to_mcp_payload()["marital_status"] == "WIDOW"
