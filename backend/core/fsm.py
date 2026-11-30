"""Strict server-side 7-state FSM with intent routing, corrections, and SewaSetu hard gate."""

from __future__ import annotations

from datetime import datetime
import re
import time
from typing import Any, Literal, Protocol
import uuid

from pydantic import BaseModel, Field, ValidationError

from backend.config import Settings, get_settings
from backend.core.models import (
    ApplyPensionInput,
    CheckStatusInput,
    CitizenProfile,
    ConversationTurn,
    EligibilityReport,
    FSMState,
    McpCallTrace,
    NormalizationEvent,
    SEWASETU_BLOCKS,
    SessionSnapshot,
    SewaSetuApplication,
    mask_bank_account,
)
from backend.core.normalizer import (
    extract_and_normalize,
    format_bank_readback,
    resolve_ifsc,
    resolve_location,
    scrub_pii,
)
from backend.core.rule_engine import (
    FIELD_PROMPTS_HI,
    evaluate_eligibility,
    load_schemes,
)
from backend.core.voice_service import VoiceService
from backend.db import Database, utc_now_iso

DPDP_CONSENT_PROMPT_HI = (
    "नमस्ते! आपकी जानकारी सिर्फ सरकारी योजना जांचने और फॉर्म भरने के लिए इस्तेमाल होगी — क्या हम शुरू करें?"
)
DPDP_CONSENT_PROMPT_EN = (
    "Namaste! Your details will only be used to check government welfare eligibility and fill your application — shall we begin?"
)

_ELIGIBILITY_FIELDS = {
    "age",
    "gender",
    "marital_status",
    "state",
    "annual_income_inr",
    "caste_category",
    "owns_agricultural_land",
    "land_hectares",
    "has_ration_card",
    "occupation",
    "dependents_count",
    "family_status",
}


class McpGateway(Protocol):
    """Injectable SewaSetu MCP gateway interface (implemented by live SSE client in Phase 3)."""

    def apply_for_pension(
        self,
        payload: ApplyPensionInput,
        *,
        session_id: str,
        scheme_id: str,
        scheme_name_en: str,
        state: str,
    ) -> tuple[dict[str, Any], McpCallTrace]: ...

    def check_status(
        self,
        query: CheckStatusInput,
        *,
        session_id: str,
    ) -> tuple[dict[str, Any], McpCallTrace]: ...

    def list_my_applications(
        self,
        query: CheckStatusInput,
        *,
        session_id: str,
    ) -> tuple[dict[str, Any], McpCallTrace]: ...


class SqliteMcpGateway:
    """Default SQLite-backed SewaSetu simulator implementing the exact Citizen MCP contract."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def apply_for_pension(
        self,
        payload: ApplyPensionInput,
        *,
        session_id: str,
        scheme_id: str,
        scheme_name_en: str,
        state: str,
    ) -> tuple[dict[str, Any], McpCallTrace]:
        start = time.perf_counter()
        now = utc_now_iso()
        app_id = f"SS-AS-{datetime.now().year}-{uuid.uuid4().hex[:6].upper()}"
        record = SewaSetuApplication(
            application_id=app_id,
            session_id=session_id,
            mobile=payload.mobile,
            scheme_id=scheme_id,
            scheme_name_en=scheme_name_en,
            applicant_name=payload.name,
            dob=payload.dob,
            gender=payload.gender,
            marital_status=payload.marital_status,
            husband_name=payload.husband_name,
            state=state,
            block=payload.block,
            village=payload.village,
            bank_account_masked=mask_bank_account(payload.bank_account),
            ifsc=payload.ifsc,
            ekyc_reference="[Aadhaar Redacted]",
            status="PENDING",
            status_note_hi=f"आवेदन संख्या {app_id} सफलतापूर्वक दर्ज हो गया है और {payload.block} ब्लॉक सत्यापन के लिए भेजा गया है।",
            submitted_at=now,
            updated_at=now,
        )
        self.db.create_sewasetu_application(record)
        resp_payload = {
            "application_id": app_id,
            "status": "PENDING",
            "block": payload.block,
            "message": f"Application {app_id} submitted successfully.",
        }
        elapsed = int((time.perf_counter() - start) * 1000)
        trace = McpCallTrace(
            session_id=session_id,
            tool_name="apply_for_pension",
            mode="sqlite_simulator",
            request_payload=payload.to_masked_payload(),
            response_payload=resp_payload,
            success=True,
            latency_ms=elapsed,
            created_at=now,
        )
        return resp_payload, trace

    def check_status(
        self,
        query: CheckStatusInput,
        *,
        session_id: str,
    ) -> tuple[dict[str, Any], McpCallTrace]:
        start = time.perf_counter()
        now = utc_now_iso()
        apps = self.db.list_sewasetu_applications(
            mobile=query.mobile, password=query.password
        )
        if apps:
            latest = apps[0]
            resp_payload: dict[str, Any] = {
                "found": True,
                "application_id": latest.application_id,
                "scheme_name": latest.scheme_name_en,
                "applicant_name": latest.applicant_name,
                "block": latest.block,
                "status": latest.status,
                "status_note_hi": latest.status_note_hi,
            }
        else:
            resp_payload = {
                "found": False,
                "message": "No matching application found for provided mobile and DOB.",
            }

        elapsed = int((time.perf_counter() - start) * 1000)
        trace = McpCallTrace(
            session_id=session_id,
            tool_name="check_status",
            mode="sqlite_simulator",
            request_payload={"mobile": query.mobile, "password": "********"},
            response_payload=resp_payload,
            success=True,
            latency_ms=elapsed,
            created_at=now,
        )
        return resp_payload, trace

    def list_my_applications(
        self,
        query: CheckStatusInput,
        *,
        session_id: str,
    ) -> tuple[dict[str, Any], McpCallTrace]:
        start = time.perf_counter()
        now = utc_now_iso()
        apps = self.db.list_sewasetu_applications(
            mobile=query.mobile, password=query.password
        )
        resp_payload = {
            "count": len(apps),
            "applications": [
                {
                    "application_id": a.application_id,
                    "scheme_name_en": a.scheme_name_en,
                    "applicant_name": a.applicant_name,
                    "block": a.block,
                    "village": a.village,
                    "status": a.status,
                    "status_note_hi": a.status_note_hi,
                    "submitted_at": a.submitted_at,
                }
                for a in apps
            ],
        }
        elapsed = int((time.perf_counter() - start) * 1000)
        trace = McpCallTrace(
            session_id=session_id,
            tool_name="list_my_applications",
            mode="sqlite_simulator",
            request_payload={"mobile": query.mobile, "password": "********"},
            response_payload=resp_payload,
            success=True,
            latency_ms=elapsed,
            created_at=now,
        )
        return resp_payload, trace


class FSMTurnResult(BaseModel):
    """Structured turn outcome returned by VoiceJanSevaFSM.process_turn()."""

    session: SessionSnapshot
    assistant_text_hi: str
    assistant_text_en: str
    ready_for_pdf: bool = False
    mcp_traces_added: list[McpCallTrace] = Field(default_factory=list)
    followup_field: str | None = None
    bank_readback_chunks: str | None = None
    requires_ekyc_otp: bool = False
    requires_confirmation: bool = False
    submitted_application_id: str | None = None
    gate_blocked_reason: str | None = None


class VoiceJanSevaFSM:
    """Strict 7-state server-side orchestrator enforcing DPDP consent, rules, and MCP gate."""

    def __init__(
        self,
        db: Database,
        mcp_gateway: McpGateway | None = None,
        settings: Settings | None = None,
        voice_service: VoiceService | None = None,
    ) -> None:
        self.db = db
        self.mcp_gateway = mcp_gateway or SqliteMcpGateway(db)
        self.settings = settings or get_settings()
        self.voice_service = voice_service or VoiceService(settings=self.settings)
        self._schemes = {s.id: s for s in load_schemes()}

    def start_session(self, language: str = "Hindi") -> FSMTurnResult:
        """Create a new SQLite session in CONSENT state with opening DPDP prompt."""
        session = self.db.create_session(language=language)
        opening_text = self.voice_service.localize_from_hindi(
            DPDP_CONSENT_PROMPT_HI, target_language=language
        )
        turn = ConversationTurn(
            session_id=session.session_id,
            turn_index=0,
            speaker="assistant",
            source_type="text",
            fsm_state_before=FSMState.CONSENT,
            fsm_state_after=FSMState.CONSENT,
            text_original=opening_text,
            text_hi=opening_text,
            text_en=DPDP_CONSENT_PROMPT_EN,
            created_at=utc_now_iso(),
        )
        self.db.append_turn(turn)
        hydrated = self.db.get_session(session.session_id) or session
        return FSMTurnResult(
            session=hydrated,
            assistant_text_hi=opening_text,
            assistant_text_en=DPDP_CONSENT_PROMPT_EN,
        )

    def process_turn(
        self,
        session_id: str,
        user_text: str = "",
        *,
        action: str | None = None,
        field_overrides: dict[str, Any] | None = None,
        source_type: Literal[
            "voice", "whatsapp_audio", "text", "preset", "action"
        ] = "text",
        language: str | None = None,
    ) -> FSMTurnResult:
        """Execute one deterministic FSM turn for a citizen utterance or UI action."""
        session = self.db.get_session(session_id)
        if session is None:
            raise KeyError(f"Unknown session_id: {session_id!r}")

        if language and not self.voice_service.is_auto_language(language):
            session.language = language

        state_before = session.fsm_state
        if action == "set_language":
            return self._handle_language_switch(session, state_before)

        overrides = dict(field_overrides or {})
        raw_bank_update: str | None = None
        new_traces: list[McpCallTrace] = []
        bank_readback_chunks: str | None = None
        followup_field: str | None = None
        gate_blocked_reason: str | None = None

        # Determine what field the current state is awaiting to tune context-aware extraction
        expected_field = self._expected_field_for_state(session)

        skip_llm_actions = {
            "grant_consent",
            "proceed_to_apply",
            "verify_ekyc",
            "confirm_submit",
            "track_applications",
        }
        # Scrub PII BEFORE any translation or NLU step so raw bank/Aadhaar digits never leave backend
        scrubbed_raw = scrub_pii(
            user_text, expect_bank_account=(expected_field == "bank_account")
        )
        citizen_display = scrubbed_raw.sanitized_text or (action or "")
        nlu_text = scrubbed_raw.sanitized_text
        if (
            nlu_text
            and action not in skip_llm_actions
            and self.voice_service.resolve_language_code(session.language) != "hi-IN"
        ):
            nlu_text = self.voice_service.inbound_to_hindi(
                nlu_text, source_language=session.language
            )

        extraction = extract_and_normalize(
            nlu_text,
            current_profile=session.profile,
            expect_field=expected_field,
            settings=self.settings,
            use_llm=(action not in skip_llm_actions),
        )
        raw_bank_update = scrubbed_raw.raw_bank_account or extraction.raw_bank_account
        if scrubbed_raw.bank_account_masked and "bank_account_masked" not in extraction.slots:
            extraction.slots["bank_account_masked"] = scrubbed_raw.bank_account_masked
        if scrubbed_raw.ekyc_redacted:
            extraction.slots["ekyc_reference"] = "[Aadhaar Redacted]"
        if scrubbed_raw.events:
            seen_badges = {ev.badge_text for ev in extraction.normalizations}
            missing_events = [
                ev for ev in scrubbed_raw.events if ev.badge_text not in seen_badges
            ]
            if missing_events:
                extraction.normalizations = [*missing_events, *extraction.normalizations]

        if "bank_account" in overrides and overrides["bank_account"]:
            raw_acc = re.sub(r"\D", "", str(overrides.pop("bank_account")))
            if 9 <= len(raw_acc) <= 18:
                raw_bank_update = raw_acc
                overrides["bank_account_masked"] = mask_bank_account(raw_acc)

        next_turn_idx = len(session.turns)

        # Track whether eligibility needs recomputation
        eligibility_changed = False
        changed_keys: set[str] = set()

        # --- STATE 1: CONSENT ---
        if session.fsm_state == FSMState.CONSENT:
            if self._is_consent_granted(nlu_text, action):
                session.consent_granted = True
                session.consent_timestamp = utc_now_iso()
                session.consent_utterance = citizen_display or "Confirmed"
                session.fsm_state = FSMState.INTENT_ROUTING
                # If user simultaneously spoke profile or tracking intent, continue into INTENT_ROUTING
                if (
                    action == "track_applications"
                    or extraction.intent == "track_application"
                    or extraction.slots
                    or overrides
                ):
                    return self._handle_intent_routing(
                        session=session,
                        state_before=state_before,
                        user_text=nlu_text,
                        citizen_display=citizen_display,
                        extraction=extraction,
                        overrides=overrides,
                        raw_bank_update=raw_bank_update,
                        action=action,
                        source_type=source_type,
                        turn_index=next_turn_idx,
                    )
                reply_hi = (
                    "धन्यवाद! क्या आप नई सरकारी योजनाओं की पात्रता जानना और आवेदन करना चाहते हैं, "
                    "या अपने पुराने आवेदन का स्टेटस देखना चाहते हैं?"
                )
                reply_en = (
                    "Thank you! Would you like to check eligibility and apply for welfare schemes, "
                    "or track an existing application?"
                )
            else:
                reply_hi = (
                    "बिना आपकी अनुमति के हम कोई जानकारी नहीं लेते। आपकी जानकारी सुरक्षित रहेगी — "
                    "क्या हम योजना जांच शुरू करें?"
                )
                reply_en = (
                    "We do not collect any information without your DPDP consent. "
                    "Your data stays private — shall we begin?"
                )

            return self._finalize_turn(
                session=session,
                state_before=state_before,
                citizen_display=citizen_display,
                reply_hi=reply_hi,
                reply_en=reply_en,
                source_type=source_type,
                turn_index=next_turn_idx,
                raw_bank_account=raw_bank_update,
                new_traces=new_traces,
            )

        # --- STATE 2: INTENT_ROUTING ---
        if session.fsm_state == FSMState.INTENT_ROUTING:
            return self._handle_intent_routing(
                session=session,
                state_before=state_before,
                user_text=nlu_text,
                citizen_display=citizen_display,
                extraction=extraction,
                overrides=overrides,
                raw_bank_update=raw_bank_update,
                action=action,
                source_type=source_type,
                turn_index=next_turn_idx,
            )

        # --- MID-CONVERSATION NON-LINEAR CORRECTIONS (States 3..6) ---
        if session.fsm_state in {
            FSMState.PROFILE_GATHERING,
            FSMState.SCHEME_MATCHING,
            FSMState.FIELD_COLLECTION,
            FSMState.VERBAL_CONFIRMATION,
        }:
            merged_slots = {**extraction.slots, **overrides}
            if merged_slots:
                changed_keys = self._merge_profile_slots(
                    session,
                    merged_slots,
                    extraction.normalizations,
                    corrected_fields=extraction.corrected_fields,
                    override_keys=set(overrides.keys()),
                )
                if any(k in _ELIGIBILITY_FIELDS for k in changed_keys):
                    eligibility_changed = True
                if (
                    extraction.is_correction or overrides
                ) and session.fsm_state == FSMState.VERBAL_CONFIRMATION:
                    session.verbal_confirmed = False
            elif extraction.normalizations:
                session.normalizations.extend(extraction.normalizations)

            if raw_bank_update:
                bank_readback_chunks = format_bank_readback(raw_bank_update)

        # --- STATE 3: PROFILE_GATHERING ---
        if session.fsm_state == FSMState.PROFILE_GATHERING:
            session.eligibility = evaluate_eligibility(session.profile)
            self._sync_selected_schemes(session)

            if self._has_core_profile(session.profile):
                session.fsm_state = FSMState.SCHEME_MATCHING
                reply_hi, reply_en, followup_field = self._build_matching_summary(
                    session, ask_followup=True
                )
            else:
                reply_hi, reply_en, followup_field = self._prompt_missing_core_profile(
                    session.profile
                )

            return self._finalize_turn(
                session=session,
                state_before=state_before,
                citizen_display=citizen_display,
                reply_hi=reply_hi,
                reply_en=reply_en,
                source_type=source_type,
                turn_index=next_turn_idx,
                raw_bank_account=raw_bank_update,
                new_traces=new_traces,
                followup_field=followup_field,
                bank_readback_chunks=bank_readback_chunks,
            )

        # --- STATE 4: SCHEME_MATCHING ---
        if session.fsm_state == FSMState.SCHEME_MATCHING:
            session.eligibility = evaluate_eligibility(session.profile)
            self._sync_selected_schemes(session)

            wants_proceed = action == "proceed_to_apply" or bool(
                re.search(
                    r"\b(apply|aage|proceed|form|bharo|bhariye|haan|yes|next)\b|आगे|आवेदन|फॉर्म|हाँ",
                    nlu_text.lower(),
                )
            )
            matching_turns = self._count_turns_in_state(
                session, FSMState.SCHEME_MATCHING
            )

            if not wants_proceed and matching_turns < 1 and session.eligibility.recommended_followup_fields:
                reply_hi, reply_en, followup_field = self._build_matching_summary(
                    session, ask_followup=True
                )
            else:
                # Route to Assam SewaSetu MCP collection OR pan-India CSC PDF handoff
                if self._can_submit_via_sewasetu(session):
                    session.fsm_state = FSMState.FIELD_COLLECTION
                    next_field = self._next_missing_pension_field(session)
                    if next_field is None:
                        session.fsm_state = FSMState.VERBAL_CONFIRMATION
                        reply_hi, reply_en = self._build_confirmation_summary(session)
                    else:
                        reply_hi, reply_en = self._prompt_for_pension_field(
                            session, next_field, bank_readback_chunks
                        )
                        followup_field = next_field
                else:
                    # Outside 6 SewaSetu Assam pilot blocks (e.g., Bihar / Rajasthan) -> CSC PDF handoff
                    session.fsm_state = FSMState.SUBMISSION_AND_PDF
                    reply_hi, reply_en = self._build_csc_handoff_message(session)

            return self._finalize_turn(
                session=session,
                state_before=state_before,
                citizen_display=citizen_display,
                reply_hi=reply_hi,
                reply_en=reply_en,
                source_type=source_type,
                turn_index=next_turn_idx,
                raw_bank_account=raw_bank_update,
                new_traces=new_traces,
                followup_field=followup_field,
                bank_readback_chunks=bank_readback_chunks,
            )

        # --- STATE 5: FIELD_COLLECTION ---
        if session.fsm_state == FSMState.FIELD_COLLECTION:
            if eligibility_changed:
                session.eligibility = evaluate_eligibility(session.profile)
                self._sync_selected_schemes(session)

            # If user explicitly answered/confirmed DOB, clear estimated flag
            if "dob" in extraction.slots or "dob" in overrides:
                session.profile.age_estimated = False
            elif (
                expected_field == "dob"
                and session.profile.dob
                and re.search(r"\b(haan|yes|theek|sahi|confirm|ok|हाँ|ठीक)\b", nlu_text.lower())
            ):
                session.profile.age_estimated = False

            next_field = self._next_missing_pension_field(session, raw_bank_update)

            # Check simulated eKYC OTP verification only after explicit keyword or when awaiting eKYC
            if action == "verify_ekyc" or self._detect_ekyc_otp(
                nlu_text, overrides, awaiting_ekyc=(next_field is None)
            ):
                session.ekyc_verified = True
                session.profile.ekyc_verified = True
                session.profile.ekyc_reference = "[Aadhaar Redacted]"

            if next_field is None and session.ekyc_verified:
                session.fsm_state = FSMState.VERBAL_CONFIRMATION
                reply_hi, reply_en = self._build_confirmation_summary(
                    session, bank_readback_chunks
                )
            else:
                target = next_field or "ekyc"
                followup_field = target
                reply_hi, reply_en = self._prompt_for_pension_field(
                    session, target, bank_readback_chunks
                )

            return self._finalize_turn(
                session=session,
                state_before=state_before,
                citizen_display=citizen_display,
                reply_hi=reply_hi,
                reply_en=reply_en,
                source_type=source_type,
                turn_index=next_turn_idx,
                raw_bank_account=raw_bank_update,
                new_traces=new_traces,
                followup_field=followup_field,
                bank_readback_chunks=bank_readback_chunks,
            )

        # --- STATE 6: VERBAL_CONFIRMATION (HARD GATE) ---
        if session.fsm_state == FSMState.VERBAL_CONFIRMATION:
            if eligibility_changed:
                session.eligibility = evaluate_eligibility(session.profile)
                self._sync_selected_schemes(session)

            # Correction or override occurred -> re-confirm, DO NOT submit!
            if extraction.is_correction or overrides or changed_keys:
                session.verbal_confirmed = False
                next_field = self._next_missing_pension_field(session, raw_bank_update)
                if next_field is not None or not session.ekyc_verified:
                    session.fsm_state = FSMState.FIELD_COLLECTION
                    target = next_field or "ekyc"
                    followup_field = target
                    reply_hi, reply_en = self._prompt_for_pension_field(
                        session, target, bank_readback_chunks
                    )
                else:
                    reply_hi, reply_en = self._build_confirmation_summary(
                        session,
                        bank_readback_chunks,
                        updated_notice=True,
                    )
                return self._finalize_turn(
                    session=session,
                    state_before=state_before,
                    citizen_display=citizen_display,
                    reply_hi=reply_hi,
                    reply_en=reply_en,
                    source_type=source_type,
                    turn_index=next_turn_idx,
                    raw_bank_account=raw_bank_update,
                    new_traces=new_traces,
                    followup_field=followup_field,
                    bank_readback_chunks=bank_readback_chunks,
                )

            # Evaluate explicit confirmation + Pydantic validation + eKYC Hard Gate
            if self._is_explicit_confirmation(nlu_text, action):
                raw_acc = raw_bank_update or self.db.get_raw_bank_account(session.session_id)
                validated, validation_err = self._validate_apply_payload(
                    session, raw_acc
                )
                if validated is None or not session.ekyc_verified:
                    session.verbal_confirmed = False
                    gate_blocked_reason = (
                        validation_err or "eKYC verification incomplete"
                    )
                    reply_hi = (
                        f"आवेदन भेजने से पहले सभी जानकारी और ई-केवाईसी पूरी होना जरूरी है ({gate_blocked_reason})।"
                    )
                    reply_en = f"Hard gate blocked submission: {gate_blocked_reason}."
                else:
                    session.verbal_confirmed = True
                    session.fsm_state = FSMState.SUBMISSION_AND_PDF
                    reply_hi, reply_en, new_traces = self._execute_gated_submission(
                        session, validated
                    )
            else:
                gate_blocked_reason = "Explicit citizen confirmation required"
                reply_hi, reply_en = self._build_confirmation_summary(session)

            return self._finalize_turn(
                session=session,
                state_before=state_before,
                citizen_display=citizen_display,
                reply_hi=reply_hi,
                reply_en=reply_en,
                source_type=source_type,
                turn_index=next_turn_idx,
                raw_bank_account=raw_bank_update,
                new_traces=new_traces,
                gate_blocked_reason=gate_blocked_reason,
            )

        # --- STATE 7: SUBMISSION_AND_PDF ---
        if action == "check_status" or re.search(
            r"\b(status|track|check)\b|स्टेटस", nlu_text.lower()
        ):
            raw_acc = self.db.get_raw_bank_account(session.session_id)
            if session.profile.mobile and session.profile.dob:
                query = CheckStatusInput.from_dob(
                    session.profile.mobile, session.profile.dob
                )
                status_resp, trace_status = self.mcp_gateway.check_status(
                    query, session_id=session.session_id
                )
                new_traces.append(trace_status)
                note = status_resp.get("status_note_hi") or status_resp.get("message", "")
                reply_hi = f"ताज़ा आवेदन स्थिति: {status_resp.get('status', 'INFO')}। {note}"
                reply_en = f"Live status: {status_resp}"
            else:
                reply_hi = "आपका प्री-भरा CSC PDF तैयार है, आप इसे डाउनलोड कर सकते हैं।"
                reply_en = "Your pre-filled CSC PDF is ready for download."
        else:
            reply_hi = "आपकी प्रक्रिया पूरी हो चुकी है। आप अपना CSC PDF डाउनलोड कर सकते हैं।"
            reply_en = "Your workflow is complete. You can download your pre-filled CSC PDF."

        return self._finalize_turn(
            session=session,
            state_before=state_before,
            citizen_display=citizen_display,
            reply_hi=reply_hi,
            reply_en=reply_en,
            source_type=source_type,
            turn_index=next_turn_idx,
            raw_bank_account=raw_bank_update,
            new_traces=new_traces,
        )

    def attempt_direct_submission(self, session_id: str) -> FSMTurnResult:
        """Programmatic Hard-Gate check helper verifying apply_for_pension cannot bypass confirmation."""
        session = self.db.get_session(session_id)
        if session is None:
            raise KeyError(f"Unknown session_id: {session_id!r}")

        if session.fsm_state != FSMState.VERBAL_CONFIRMATION or not session.verbal_confirmed:
            raise PermissionError(
                "Hard Gate Blocked: apply_for_pension requires VERBAL_CONFIRMATION and explicit verbal_confirmed=True."
            )
        if not session.ekyc_verified:
            raise PermissionError(
                "Hard Gate Blocked: apply_for_pension requires ekyc_verified=True."
            )
        raw_acc = self.db.get_raw_bank_account(session.session_id)
        validated, err = self._validate_apply_payload(session, raw_acc)
        if validated is None:
            raise ValueError(f"Hard Gate Blocked: ApplyPensionInput invalid: {err}")

        state_before = session.fsm_state
        session.fsm_state = FSMState.SUBMISSION_AND_PDF
        reply_hi, reply_en, traces = self._execute_gated_submission(session, validated)
        return self._finalize_turn(
            session=session,
            state_before=state_before,
            citizen_display="[direct_gate_submit]",
            reply_hi=reply_hi,
            reply_en=reply_en,
            source_type="action",
            turn_index=len(session.turns),
            new_traces=traces,
        )

    def _handle_intent_routing(
        self,
        *,
        session: SessionSnapshot,
        state_before: FSMState,
        user_text: str,
        citizen_display: str,
        extraction: Any,
        overrides: dict[str, Any],
        raw_bank_update: str | None,
        action: str | None,
        source_type: Literal["voice", "whatsapp_audio", "text", "preset", "action"],
        turn_index: int,
    ) -> FSMTurnResult:
        new_traces: list[McpCallTrace] = []
        merged_slots = {**extraction.slots, **overrides}
        if merged_slots or extraction.normalizations:
            self._merge_profile_slots(
                session,
                merged_slots,
                extraction.normalizations,
                corrected_fields=extraction.corrected_fields,
                override_keys=set(overrides.keys()),
            )

        wants_track = (
            action == "track_applications"
            or extraction.intent == "track_application"
            or (
                session.intent == "track_application"
                and not self._looks_like_discover_switch(user_text)
            )
        )

        if wants_track:
            session.intent = "track_application"
            if session.profile.mobile and session.profile.dob:
                try:
                    query = CheckStatusInput.from_dob(
                        session.profile.mobile, session.profile.dob
                    )
                    list_resp, trace_list = self.mcp_gateway.list_my_applications(
                        query, session_id=session.session_id
                    )
                    status_resp, trace_status = self.mcp_gateway.check_status(
                        query, session_id=session.session_id
                    )
                    new_traces.extend([trace_list, trace_status])

                    apps = list_resp.get("applications", [])
                    if apps:
                        latest = apps[0]
                        session.submitted_application_id = latest.get("application_id")
                        reply_hi = (
                            f"आपके {len(apps)} आवेदन मिले हैं। आवेदन संख्या {latest['application_id']} "
                            f"({latest['scheme_name_en']}) की स्थिति '{latest['status']}' है — "
                            f"{latest.get('status_note_hi', '')}"
                        )
                        reply_en = (
                            f"Found {len(apps)} application(s). Latest {latest['application_id']} "
                            f"is {latest['status']}."
                        )
                    else:
                        reply_hi = (
                            f"मोबाइल {session.profile.mobile} और जन्म तिथि {session.profile.dob} पर कोई पुराना आवेदन नहीं मिला। "
                            "क्या आप नई योजनाओं की जांच करना चाहेंगे?"
                        )
                        reply_en = "No existing applications found for that mobile and DOB."
                except ValidationError:
                    reply_hi = "कृपया सही 10 अंकों का मोबाइल नंबर और DD/MM/YYYY जन्म तिथि बताएं।"
                    reply_en = "Please provide a valid 10-digit mobile number and DD/MM/YYYY date of birth."
            else:
                missing_parts = []
                if not session.profile.mobile:
                    missing_parts.append("10 अंकों का मोबाइल नंबर")
                if not session.profile.dob:
                    missing_parts.append("जन्म तिथि (DD/MM/YYYY)")
                reply_hi = f"आवेदन का स्टेटस देखने के लिए कृपया अपना {' और '.join(missing_parts)} बताएं।"
                reply_en = "To track your application, please provide your 10-digit mobile number and DOB (DD/MM/YYYY)."

            return self._finalize_turn(
                session=session,
                state_before=state_before,
                citizen_display=citizen_display,
                reply_hi=reply_hi,
                reply_en=reply_en,
                source_type=source_type,
                turn_index=turn_index,
                raw_bank_account=raw_bank_update,
                new_traces=new_traces,
            )

        # Path A: Discover & Apply
        session.intent = "discover_apply"
        session.eligibility = evaluate_eligibility(session.profile)
        self._sync_selected_schemes(session)

        followup_field: str | None = None
        if self._has_core_profile(session.profile):
            session.fsm_state = FSMState.SCHEME_MATCHING
            reply_hi, reply_en, followup_field = self._build_matching_summary(
                session, ask_followup=True
            )
        else:
            session.fsm_state = FSMState.PROFILE_GATHERING
            reply_hi, reply_en, followup_field = self._prompt_missing_core_profile(
                session.profile
            )

        return self._finalize_turn(
            session=session,
            state_before=state_before,
            citizen_display=citizen_display,
            reply_hi=reply_hi,
            reply_en=reply_en,
            source_type=source_type,
            turn_index=turn_index,
            raw_bank_account=raw_bank_update,
            new_traces=new_traces,
            followup_field=followup_field,
        )

    def _execute_gated_submission(
        self,
        session: SessionSnapshot,
        validated: ApplyPensionInput,
    ) -> tuple[str, str, list[McpCallTrace]]:
        """Invoke SewaSetu apply_for_pension followed immediately by check_status & list_my_applications."""
        scheme_id = session.selected_scheme_id or "as_widow_pension"
        scheme_def = self._schemes.get(scheme_id)
        scheme_name_en = scheme_def.name_en if scheme_def else "Assam Pension Scheme"
        state_name = session.profile.state or "Assam"

        apply_resp, apply_trace = self.mcp_gateway.apply_for_pension(
            validated,
            session_id=session.session_id,
            scheme_id=scheme_id,
            scheme_name_en=scheme_name_en,
            state=state_name,
        )
        app_id = str(apply_resp.get("application_id", ""))
        session.submitted_application_id = app_id

        status_query = CheckStatusInput.from_dob(validated.mobile, validated.dob)
        status_resp, status_trace = self.mcp_gateway.check_status(
            status_query, session_id=session.session_id
        )
        list_resp, list_trace = self.mcp_gateway.list_my_applications(
            status_query, session_id=session.session_id
        )

        traces = [apply_trace, status_trace, list_trace]
        live_status = status_resp.get("status", apply_resp.get("status", "PENDING"))
        listed_len = len(list_resp.get("applications") or [])
        reported_count = int(list_resp.get("count") or 0)
        total_apps = max(1 if app_id else 0, reported_count, listed_len)

        reply_hi = (
            f"बधाई हो! आपका '{scheme_def.name_hi if scheme_def else scheme_name_en}' आवेदन "
            f"SewaSetu पर सफलतापूर्वक जमा हो गया है। आवेदन संख्या: {app_id} (स्थिति: {live_status}, "
            f"कुल दर्ज आवेदन: {total_apps})। आप अपने दूसरे पात्र लाभ के लिए प्री-भरा CSC PDF भी डाउनलोड कर सकते हैं।"
        )
        reply_en = (
            f"Submitted via SewaSetu MCP! Application ID: {app_id} (Status: {live_status}, "
            f"Total applications: {total_apps}). Pre-filled CSC PDF is ready for download."
        )
        return reply_hi, reply_en, traces

    def _handle_language_switch(
        self,
        session: SessionSnapshot,
        state_before: FSMState,
    ) -> FSMTurnResult:
        """Switch session language cleanly without appending a spurious rejection turn."""
        last_assistant = next(
            (t for t in reversed(session.turns) if t.speaker == "assistant"),
            None,
        )
        if (
            session.fsm_state == FSMState.CONSENT
            and not any(t.speaker == "citizen" for t in session.turns)
        ):
            reply_en = DPDP_CONSENT_PROMPT_EN
            local_reply = self.voice_service.localize_from_hindi(
                DPDP_CONSENT_PROMPT_HI, target_language=session.language
            )
        elif last_assistant:
            reply_en = last_assistant.text_en or ""
            target_code = self.voice_service.resolve_language_code(session.language)
            if reply_en and self.settings.voice_live:
                local_reply = self.voice_service.translate_text(
                    reply_en,
                    source_language_code="en-IN",
                    target_language_code=target_code,
                )
            else:
                local_reply = self.voice_service.localize_from_hindi(
                    last_assistant.text_hi or last_assistant.text_original,
                    target_language=session.language,
                )
        else:
            reply_en = DPDP_CONSENT_PROMPT_EN
            local_reply = self.voice_service.localize_from_hindi(
                DPDP_CONSENT_PROMPT_HI, target_language=session.language
            )

        self.db.append_turn(
            ConversationTurn(
                session_id=session.session_id,
                turn_index=len(session.turns),
                speaker="assistant",
                source_type="text",
                fsm_state_before=state_before,
                fsm_state_after=session.fsm_state,
                text_original=local_reply,
                text_hi=local_reply,
                text_en=reply_en,
                created_at=utc_now_iso(),
            )
        )
        hydrated = self.db.save_session_state(session)
        return FSMTurnResult(
            session=hydrated,
            assistant_text_hi=local_reply,
            assistant_text_en=reply_en,
            ready_for_pdf=self._is_ready_for_pdf(hydrated),
            requires_ekyc_otp=(
                hydrated.fsm_state == FSMState.FIELD_COLLECTION
                and not hydrated.ekyc_verified
                and self._next_missing_pension_field(hydrated) is None
            ),
            requires_confirmation=(
                hydrated.fsm_state == FSMState.VERBAL_CONFIRMATION
                and not hydrated.verbal_confirmed
            ),
            submitted_application_id=hydrated.submitted_application_id,
        )

    def _finalize_turn(
        self,
        *,
        session: SessionSnapshot,
        state_before: FSMState,
        citizen_display: str,
        reply_hi: str,
        reply_en: str,
        source_type: Literal["voice", "whatsapp_audio", "text", "preset", "action"],
        turn_index: int,
        raw_bank_account: str | None = None,
        new_traces: list[McpCallTrace] | None = None,
        followup_field: str | None = None,
        bank_readback_chunks: str | None = None,
        gate_blocked_reason: str | None = None,
    ) -> FSMTurnResult:
        localized_reply = self.voice_service.localize_from_hindi(
            reply_hi, target_language=session.language
        )
        now = utc_now_iso()
        if citizen_display:
            self.db.append_turn(
                ConversationTurn(
                    session_id=session.session_id,
                    turn_index=turn_index,
                    speaker="citizen",
                    source_type=source_type,
                    fsm_state_before=state_before,
                    fsm_state_after=session.fsm_state,
                    text_original=citizen_display,
                    text_hi=citizen_display,
                    created_at=now,
                )
            )
            turn_index += 1

        self.db.append_turn(
            ConversationTurn(
                session_id=session.session_id,
                turn_index=turn_index,
                speaker="assistant",
                source_type="text",
                fsm_state_before=state_before,
                fsm_state_after=session.fsm_state,
                text_original=localized_reply,
                text_hi=localized_reply,
                text_en=reply_en,
                created_at=utc_now_iso(),
            )
        )

        persisted_traces: list[McpCallTrace] = []
        for tr in new_traces or []:
            persisted_traces.append(self.db.append_mcp_trace(tr))

        hydrated = self.db.save_session_state(
            session, raw_bank_account=raw_bank_account
        )
        ready_for_pdf = self._is_ready_for_pdf(hydrated)
        return FSMTurnResult(
            session=hydrated,
            assistant_text_hi=localized_reply,
            assistant_text_en=reply_en,
            ready_for_pdf=ready_for_pdf,
            mcp_traces_added=persisted_traces,
            followup_field=followup_field,
            bank_readback_chunks=bank_readback_chunks,
            requires_ekyc_otp=(
                hydrated.fsm_state == FSMState.FIELD_COLLECTION
                and not hydrated.ekyc_verified
                and self._next_missing_pension_field(hydrated) is None
            ),
            requires_confirmation=(
                hydrated.fsm_state == FSMState.VERBAL_CONFIRMATION
                and not hydrated.verbal_confirmed
            ),
            submitted_application_id=hydrated.submitted_application_id,
            gate_blocked_reason=gate_blocked_reason,
        )

    @staticmethod
    def _is_consent_granted(user_text: str, action: str | None) -> bool:
        if action == "grant_consent":
            return True
        lower = (user_text or "").lower()
        if re.search(r"\b(nahi|no|mat|stop)\b|नहीं|मत", lower):
            return False
        return bool(
            re.search(
                r"\b(haan|ha|han|yes|ok|okay|theek|thik|shuru|chalu|ji|sahi)\b|हाँ|हां|ठीक|शुरू|जी",
                lower,
            )
        )

    @staticmethod
    def _is_explicit_confirmation(user_text: str, action: str | None) -> bool:
        if action == "confirm_submit":
            return True
        lower = (user_text or "").lower()
        if re.search(r"\b(nahi|nhi|galat|badal|change|ruk|mat)\b|नहीं|गलत|बदल", lower):
            return False
        return bool(
            re.search(
                r"\b(haan\s*bhej|bhej\s*di|bhej\s*do|submit|confirm|pakka|yes|haan|ha|han|ji)\b|हाँ|भेज|सबमिट|पक्का",
                lower,
            )
        )

    @staticmethod
    def _looks_like_discover_switch(user_text: str) -> bool:
        lower = (user_text or "").lower()
        return bool(re.search(r"\b(yojana|scheme|apply|naya)\b|योजना|नई", lower))

    @staticmethod
    def _detect_ekyc_otp(
        user_text: str, overrides: dict[str, Any], *, awaiting_ekyc: bool = False
    ) -> bool:
        if overrides.get("ekyc_verified") is True:
            return True
        lower = (user_text or "").lower().strip()
        if re.search(r"\b(otp|digilocker|verify|verified|ekyc)\b|ओटीपी|सत्यापित", lower):
            return True
        if awaiting_ekyc and re.fullmatch(r"\d{4,6}", lower):
            return True
        return False

    @staticmethod
    def _has_core_profile(profile: CitizenProfile) -> bool:
        has_state = bool(profile.state)
        has_person = profile.age is not None or profile.occupation != "unknown"
        has_economic = (
            profile.annual_income_inr is not None
            or profile.owns_agricultural_land is not None
        )
        return has_state and has_person and has_economic

    def _merge_profile_slots(
        self,
        session: SessionSnapshot,
        slots: dict[str, Any],
        new_events: list[NormalizationEvent],
        *,
        corrected_fields: list[str] | tuple[str, ...] = (),
        override_keys: set[str] | None = None,
    ) -> set[str]:
        """Merge extracted fields into CitizenProfile while preserving unrelated fields."""
        changed: set[str] = set()
        prof_data = session.profile.model_dump()
        explicit_corrections = set(corrected_fields) | (override_keys or set())

        for key, val in slots.items():
            if val is None or key not in prof_data:
                continue
            if (
                key == "marital_status"
                and prof_data.get("marital_status") == "widow"
                and str(val).strip().lower() == "married"
                and "marital_status" not in explicit_corrections
            ):
                continue
            if key == "available_docs" and isinstance(val, list):
                existing = list(prof_data.get("available_docs") or [])
                merged_docs = existing + [d for d in val if d not in existing]
                if merged_docs != existing:
                    prof_data["available_docs"] = merged_docs
                    changed.add(key)
            elif key == "family_status" and isinstance(val, list):
                existing = list(prof_data.get("family_status") or [])
                merged_fs = existing + [f for f in val if f not in existing]
                if merged_fs != existing:
                    prof_data["family_status"] = merged_fs
                    changed.add(key)
            else:
                if prof_data.get(key) != val:
                    prof_data[key] = val
                    changed.add(key)

        if "ekyc_verified" in slots and bool(slots["ekyc_verified"]):
            session.ekyc_verified = True
            prof_data["ekyc_verified"] = True
            prof_data["ekyc_reference"] = "[Aadhaar Redacted]"

        session.profile = CitizenProfile.model_validate(prof_data)
        if new_events:
            session.normalizations.extend(new_events)
        return changed

    def _sync_selected_schemes(self, session: SessionSnapshot) -> None:
        session.selected_scheme_id = session.eligibility.primary_mcp_scheme_id or (
            session.eligibility.eligible[0].scheme_id
            if session.eligibility.eligible
            else None
        )
        session.secondary_pdf_scheme_id = session.eligibility.secondary_pdf_scheme_id

    def _can_submit_via_sewasetu(self, session: SessionSnapshot) -> bool:
        if not session.selected_scheme_id:
            return False
        scheme = self._schemes.get(session.selected_scheme_id)
        if not scheme or scheme.submission_mode != "sewasetu_mcp":
            return False
        state = (session.profile.state or "").strip().lower()
        block = (session.profile.block or "").strip()
        return state == "assam" or block in SEWASETU_BLOCKS

    @staticmethod
    def _is_ready_for_pdf(session: SessionSnapshot) -> bool:
        if session.fsm_state == FSMState.SUBMISSION_AND_PDF:
            return bool(session.eligibility.eligible)
        if session.eligibility.eligible and (session.profile.state or "").lower() != "assam":
            return session.fsm_state in {FSMState.SCHEME_MATCHING, FSMState.SUBMISSION_AND_PDF}
        return False

    @staticmethod
    def _count_turns_in_state(session: SessionSnapshot, state: FSMState) -> int:
        return sum(
            1
            for t in session.turns
            if t.speaker == "citizen" and t.fsm_state_before == state
        )

    def _expected_field_for_state(self, session: SessionSnapshot) -> str | None:
        if session.fsm_state == FSMState.PROFILE_GATHERING:
            _, _, field_name = self._prompt_missing_core_profile(session.profile)
            return field_name
        if session.fsm_state == FSMState.SCHEME_MATCHING:
            if session.eligibility.recommended_followup_fields:
                return session.eligibility.recommended_followup_fields[0]
            if not session.profile.available_docs:
                return "available_docs"
            return None
        if session.fsm_state == FSMState.FIELD_COLLECTION:
            return self._next_missing_pension_field(session)
        return None

    def _prompt_missing_core_profile(
        self, profile: CitizenProfile
    ) -> tuple[str, str, str]:
        if not profile.state:
            return (
                FIELD_PROMPTS_HI["state"],
                "Which state do you live in (e.g., Assam, Rajasthan, Bihar)?",
                "state",
            )
        if profile.age is None and profile.occupation == "unknown":
            return (
                FIELD_PROMPTS_HI["age"],
                "What is your approximate age and occupation?",
                "age",
            )
        return (
            FIELD_PROMPTS_HI["annual_income_inr"],
            "What is your family's monthly or annual income?",
            "annual_income_inr",
        )

    def _build_matching_summary(
        self, session: SessionSnapshot, *, ask_followup: bool
    ) -> tuple[str, str, str | None]:
        report = session.eligibility
        if not report.eligible:
            if report.recommended_followup_fields:
                top_field = report.recommended_followup_fields[0]
                prompt_hi = FIELD_PROMPTS_HI.get(
                    top_field, f"कृपया {top_field} की जानकारी बताएं।"
                )
                return prompt_hi, f"Please tell us: {top_field}", top_field
            return (
                "अभी दी गई जानकारी के आधार पर कोई सीधी योजना नहीं मिली, कृपया अपनी आय या राज्य दोबारा जांचें।",
                "No direct scheme matched yet; please verify state or income.",
                None,
            )

        top_schemes = sorted(
            report.eligible,
            key=lambda s: (-s.annual_benefit_inr, -s.priority, s.scheme_id),
        )[:3]
        names_hi = ", ".join(
            f"{s.name_hi} (₹{s.annual_benefit_inr:,}/वर्ष)"
            if s.annual_benefit_inr > 0
            else s.name_hi
            for s in top_schemes
        )
        excl_note = ""
        if report.excluded:
            excl_note = f" एकल पेंशन नियम से {len(report.excluded)} कम राशि वाली पेंशन अलग की गई।"

        followup_field: str | None = None
        followup_hi = ""
        if ask_followup and report.recommended_followup_fields:
            followup_field = report.recommended_followup_fields[0]
            followup_hi = f" और योजनाओं के लिए बताएं: {FIELD_PROMPTS_HI.get(followup_field, followup_field)}"
        elif ask_followup and not session.profile.available_docs:
            followup_field = "available_docs"
            followup_hi = " क्या आपके पास आधार कार्ड, बैंक पासबुक और आवश्यक प्रमाण पत्र तैयार हैं?"

        total_count = len(report.eligible)
        if total_count > len(top_schemes):
            lead_hi = (
                f"बहुत बढ़िया! आप कुल {total_count} योजनाओं के लिए पात्र हैं — "
                f"सबसे मुख्य {len(top_schemes)} योजनाएं हैं: {names_hi}।"
            )
        else:
            lead_hi = f"बहुत बढ़िया! आप कुल {total_count} योजनाओं के लिए पात्र हैं: {names_hi}।"

        reply_hi = (
            f"{lead_hi} कुल अनुमानित वार्षिक लाभ ₹{report.total_annual_benefit_inr:,} है।{excl_note}{followup_hi}"
        )
        top_names_en = ", ".join(s.name_en for s in top_schemes)
        reply_en = (
            f"Matched {total_count} eligible schemes totaling ₹{report.total_annual_benefit_inr:,}/yr "
            f"(top {len(top_schemes)}: {top_names_en}; {len(report.excluded)} excluded via single-pension rule)."
        )
        return reply_hi, reply_en, followup_field

    def _build_csc_handoff_message(self, session: SessionSnapshot) -> tuple[str, str]:
        report = session.eligibility
        top_schemes = sorted(
            report.eligible,
            key=lambda s: (-s.annual_benefit_inr, -s.priority, s.scheme_id),
        )[:3]
        scheme_names = ", ".join(s.name_hi for s in top_schemes)
        state_name = session.profile.state or "आपके राज्य"
        total_count = len(report.eligible)
        cap_note = (
            f" (कुल {total_count} में से मुख्य {len(top_schemes)})"
            if total_count > len(top_schemes)
            else ""
        )
        reply_hi = (
            f"आपके राज्य ({state_name}) के लिए आपका प्री-भरा CSC आवेदन PDF और रंगीन दस्तावेज़ चेकलिस्ट तैयार है! "
            f"प्रमुख पात्र योजनाएं{cap_note}: {scheme_names} (कुल वार्षिक लाभ ₹{report.total_annual_benefit_inr:,})। "
            f"नोट: सीधा ऑनलाइन SewaSetu पोर्टल अभी असम के 6 पायलट ब्लॉक के लिए सक्रिय है, जबकि यह CSC PDF पूरे भारत में मान्य है।"
        )
        reply_en = (
            f"Pre-filled CSC PDF and Document Readiness Checklist ready for {state_name} "
            f"({total_count} schemes, ₹{report.total_annual_benefit_inr:,}/yr). "
            "Direct SewaSetu MCP submission is active for Assam's 6 pilot blocks."
        )
        return reply_hi, reply_en

    def _next_missing_pension_field(
        self, session: SessionSnapshot, pending_raw_bank: str | None = None
    ) -> str | None:
        p = session.profile
        raw_acc = pending_raw_bank or self.db.get_raw_bank_account(session.session_id)

        if not p.name or len(p.name.strip()) < 2:
            return "name"
        if not p.mobile or not re.match(r"^\d{10}$", p.mobile):
            return "mobile"
        if not p.dob or p.age_estimated:
            return "dob"
        if not p.block or p.block not in SEWASETU_BLOCKS:
            return "block"
        if not p.village or len(p.village.strip()) < 2:
            return "village"
        if p.gender not in {"female", "male", "other"}:
            return "gender"
        if p.marital_status not in {"married", "widow", "widower", "single"}:
            return "marital_status"
        if (
            p.gender == "female"
            and p.marital_status in {"widow", "married"}
            and p.husband_name is None
        ):
            return "husband_name"
        if not p.ifsc or not re.match(r"^[A-Z]{4}0[A-Z0-9]{6}$", p.ifsc):
            return "ifsc"
        if not raw_acc or not re.match(r"^\d{9,18}$", raw_acc):
            return "bank_account"
        return None

    def _prompt_for_pension_field(
        self,
        session: SessionSnapshot,
        field_name: str,
        bank_readback: str | None = None,
    ) -> tuple[str, str]:
        prefix_hi = (
            f"बैंक खाता संख्या {bank_readback} सुरक्षित रूप से दर्ज हो गई है। "
            if bank_readback
            else ""
        )
        prompts = {
            "name": ("कृपया आवेदन के लिए अपना पूरा नाम बताएं।", "Please state your full name."),
            "mobile": (
                "कृपया अपना 10 अंकों का मोबाइल नंबर बताएं (यही स्टेटस चेक करने में काम आएगा)।",
                "Please provide your 10-digit mobile number.",
            ),
            "dob": (
                f"पेंशन फॉर्म के लिए अपनी पक्की जन्म तिथि (DD/MM/YYYY) बताएं (अनुमानित: {session.profile.dob or '01/01/1961'})।",
                "Please provide or confirm your exact date of birth (DD/MM/YYYY).",
            ),
            "block": (
                f"असम पायलट SewaSetu के लिए कृपया अपना ब्लॉक चुनें ({', '.join(SEWASETU_BLOCKS)})।",
                f"Please select your Assam block ({', '.join(SEWASETU_BLOCKS)}).",
            ),
            "village": ("कृपया अपने गांव का नाम बताएं।", "Please provide your village name."),
            "gender": ("कृपया लिंग बताएं (महिला / पुरुष / अन्य)।", "Please confirm your gender."),
            "marital_status": (
                "कृपया वैवाहिक स्थिति बताएं (विवाहित / विधवा / अविवाहित)।",
                "Please confirm your marital status.",
            ),
            "husband_name": (
                "कृपया पति का नाम बताएं (या 'नहीं' कहें)।",
                "Please provide your husband's name.",
            ),
            "ifsc": (
                "IFSC के लिए अपने बैंक का नाम और शाखा/शहर बताएं (जैसे SBI Sonari), पूरा 11-अंक कोड याद होने की जरूरत नहीं है।",
                "Please say your bank name and branch/city (e.g., SBI Sonari) so we can resolve the IFSC.",
            ),
            "bank_account": (
                "कृपया अपनी 9 से 18 अंकों की बैंक खाता संख्या बताएं।",
                "Please provide your 9–18 digit bank account number.",
            ),
            "ekyc": (
                "अंतिम चरण: सुरक्षित DigiLocker / आधार eKYC सत्यापन के लिए OTP दर्ज करें या 'Verify eKYC' दबाएं।",
                "Final check: complete simulated DigiLocker / Aadhaar eKYC OTP verification.",
            ),
        }
        hi, en = prompts.get(field_name, ("कृपया अगली जानकारी बताएं।", f"Please provide {field_name}."))
        return f"{prefix_hi}{hi}", en

    def _build_confirmation_summary(
        self,
        session: SessionSnapshot,
        bank_readback: str | None = None,
        *,
        updated_notice: bool = False,
    ) -> tuple[str, str]:
        p = session.profile
        scheme = self._schemes.get(session.selected_scheme_id or "")
        scheme_hi = scheme.name_hi if scheme else "पेंशन योजना"
        scheme_en = scheme.name_en if scheme else "Pension Scheme"
        raw_acc = self.db.get_raw_bank_account(session.session_id) or ""
        chunk_readback = bank_readback or format_bank_readback(raw_acc) or (p.bank_account_masked or "")

        intro = "जानकारी अपडेट हो गई है! कृपया दोबारा जांचें: " if updated_notice else "कृपया आवेदन भेजने से पहले सभी जानकारी की पुष्टि करें: "
        reply_hi = (
            f"{intro}योजना: {scheme_hi} | नाम: {p.name} | जन्म तिथि: {p.dob} | मोबाइल: {p.mobile} | "
            f"ब्लॉक: {p.block}, गांव: {p.village} | IFSC: {p.ifsc} | खाता संख्या: {chunk_readback} ({p.bank_account_masked}) | "
            f"eKYC: {p.ekyc_reference}। क्या मैं आवेदन भेज दूं? ('हाँ, भेज दीजिए' कहें)"
        )
        reply_en = (
            f"Confirm before submission — Scheme: {scheme_en}, Name: {p.name}, DOB: {p.dob}, "
            f"Mobile: {p.mobile}, Block: {p.block}, Village: {p.village}, IFSC: {p.ifsc}, "
            f"Account: {p.bank_account_masked}, eKYC: {p.ekyc_reference}. Reply 'Haan, bhej dijiye' to submit."
        )
        return reply_hi, reply_en

    def _validate_apply_payload(
        self, session: SessionSnapshot, raw_bank_account: str | None
    ) -> tuple[ApplyPensionInput | None, str | None]:
        p = session.profile
        if not raw_bank_account:
            return None, "bank_account missing"
        try:
            validated = ApplyPensionInput(
                mobile=p.mobile or "",
                name=p.name or "",
                dob=p.dob or "",
                block=p.block or "",
                village=p.village or "",
                gender=(p.gender or "").upper(),
                marital_status=(p.marital_status or "").upper(),
                bank_account=raw_bank_account,
                ifsc=p.ifsc or "",
                husband_name=p.husband_name or "",
            )
            return validated, None
        except ValidationError as exc:
            return None, str(exc.errors()[0]["msg"])
