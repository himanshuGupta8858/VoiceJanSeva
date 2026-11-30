"""FastAPI REST application for VoiceJanSeva citizen voice calls, telemetry, MCP, and CSC PDF."""

from __future__ import annotations

import base64
from functools import lru_cache
import hashlib
import os
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from backend.config import Settings, get_settings
from backend.core.fsm import FSMTurnResult, VoiceJanSevaFSM
from backend.core.mcp_client import SewaSetuMcpClient
from backend.core.models import (
    CheckStatusInput,
    McpCallTrace,
    SchemeDefinition,
    SessionSnapshot,
)
from backend.core.normalizer import resolve_ifsc, resolve_location
from backend.core.last_mile import (
    build_audio_brief_script,
    build_whatsapp_share_payload,
    generate_fallback_audio_brief_wav,
    render_csc_receipt_html,
)
from backend.core.pdf_generator import generate_csc_pdf
from backend.core.rule_engine import load_schemes
from backend.core.voice_service import (
    FILLER_WAV_PATH,
    STATIC_DIR,
    VoiceService,
    ensure_filler_audio,
)
from backend.db import Database

MAX_AUDIO_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB


class CreateSessionRequest(BaseModel):
    language: str = "Hindi"


class TurnRequest(BaseModel):
    text: str = ""
    action: str | None = None
    field_overrides: dict[str, Any] | None = None
    language: str | None = None
    source_type: str = "text"


class TtsRequest(BaseModel):
    text: str
    language: str = "Hindi"


class AssistantMessage(BaseModel):
    text_hi: str
    text_en: str


class TurnResponse(BaseModel):
    session: SessionSnapshot
    assistant_message: AssistantMessage
    audio_b64: str | None = None
    audio_mime: str = "audio/wav"
    tts_provider: str = "browser_tts_fallback"
    mcp_traces_added: list[McpCallTrace] = Field(default_factory=list)
    ready_for_pdf: bool = False
    followup_field: str | None = None
    bank_readback_chunks: str | None = None
    requires_ekyc_otp: bool = False
    requires_confirmation: bool = False
    submitted_application_id: str | None = None
    gate_blocked_reason: str | None = None


class VoiceTurnResponse(BaseModel):
    transcript: str
    stt_provider: str
    is_whatsapp_note: bool
    used_fallback: bool
    turn_response: TurnResponse


class DemoPreset(BaseModel):
    id: str
    title: str
    subtitle: str
    language: str
    highlight_tags: list[str]
    turns: list[dict[str, Any]]


DEMO_PRESETS: list[DemoPreset] = [
    DemoPreset(
        id="preset_assam_widow",
        title="65-yr Widow — Sonari, Assam",
        subtitle="Messy Hindi normalization, single-pension mutual exclusion, live SewaSetu submit & CSC PDF",
        language="Hindi",
        highlight_tags=["Assam Live Block", "Income ₹36k/yr", "Mutual Exclusion", "SewaSetu MCP"],
        turns=[
            {"label": "1. DPDP Consent", "text": "Haan, shuru kijiye", "action": "grant_consent"},
            {
                "label": "2. Profile (Messy Hindi)",
                "text": "kareeb 65 saal, vidhwa hoon, Assam Sonari se, beta 3 hazar mahina bhejta hai",
            },
            {
                "label": "3. Document Readiness",
                "text": "mere paas ration card, aadhaar aur passbook hai",
            },
            {"label": "4. Proceed to Form", "text": "aage apply karo", "action": "proceed_to_apply"},
            {
                "label": "5. Details & IFSC Lookup",
                "text": "mera naam Kamala Devi, mobile 9864011223, janm tarikh 15/06/1960, gaav Borhat, pati ka naam Mohan Das, bank SBI Sonari, bank account 123456789012",
            },
            {"label": "6. DigiLocker eKYC OTP", "text": "OTP 482910 verify", "action": "verify_ekyc"},
            {"label": "7. Confirm & Submit", "text": "Haan, bhej dijiye", "action": "confirm_submit"},
        ],
    ),
    DemoPreset(
        id="preset_bihar_farmer",
        title="Marginal Farmer — Bihar",
        subtitle="Bigha-to-hectare unit conversion, PM-KISAN + Ayushman Bharat & pan-India CSC PDF",
        language="Bhojpuri-Hindi",
        highlight_tags=["2 Bigha → ha", "PM-KISAN", "Ayushman ₹5L", "CSC PDF"],
        turns=[
            {"label": "1. DPDP Consent", "text": "Haan, shuru kijiye", "action": "grant_consent"},
            {
                "label": "2. Farmer Profile",
                "text": "main Bihar se kisan hoon, umar 45 saal, mere paas 2 bigha khet hai, 4 hazar mahina kamai hai",
            },
            {"label": "3. Ration Card Status", "text": "mere paas ration card aur aadhaar hai"},
            {"label": "4. Generate CSC PDF", "text": "aage apply karo", "action": "proceed_to_apply"},
        ],
    ),
    DemoPreset(
        id="preset_track_kamala",
        title="Track Existing App — Kamala Devi",
        subtitle="Returning citizen Path B invoking SewaSetu list_my_applications + check_status",
        language="Hindi",
        highlight_tags=["Path B", "Mobile + DDMMYYYY", "list_my_applications", "check_status"],
        turns=[
            {"label": "1. DPDP Consent", "text": "Haan, shuru karo", "action": "grant_consent"},
            {
                "label": "2. Track Intent",
                "text": "mujhe apna purana application status dekhna hai",
                "action": "track_applications",
            },
            {
                "label": "3. Mobile & DOB",
                "text": "mobile 9864012345 aur janm tarikh 15/06/1960",
            },
        ],
    ),
]


class AppContainer:
    """Dependency container cleanly overridable in tests."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.db = Database(self.settings.resolved_db_path)
        self.mcp_client = SewaSetuMcpClient(self.db, settings=self.settings)
        self.voice_service = VoiceService(settings=self.settings)
        self.fsm = VoiceJanSevaFSM(
            db=self.db,
            mcp_gateway=self.mcp_client,
            settings=self.settings,
            voice_service=self.voice_service,
        )
        self.schemes = load_schemes()
        self.audio_brief_cache: dict[tuple[str, str], tuple[bytes, str, str]] = {}


@lru_cache(maxsize=1)
def get_container() -> AppContainer:
    return AppContainer()


def _to_turn_response(
    result: FSMTurnResult, voice_service: VoiceService, language: str
) -> TurnResponse:
    tts = voice_service.synthesize(result.assistant_text_hi, language=language)
    return TurnResponse(
        session=result.session,
        assistant_message=AssistantMessage(
            text_hi=result.assistant_text_hi,
            text_en=result.assistant_text_en,
        ),
        audio_b64=tts.audio_b64,
        audio_mime=tts.audio_mime,
        tts_provider=tts.provider,
        mcp_traces_added=result.mcp_traces_added,
        ready_for_pdf=result.ready_for_pdf,
        followup_field=result.followup_field,
        bank_readback_chunks=result.bank_readback_chunks,
        requires_ekyc_otp=result.requires_ekyc_otp,
        requires_confirmation=result.requires_confirmation,
        submitted_application_id=result.submitted_application_id,
        gate_blocked_reason=result.gate_blocked_reason,
    )


def create_app(container: AppContainer | None = None) -> FastAPI:
    """Create configured FastAPI application instance."""
    ensure_filler_audio()
    app = FastAPI(
        title="VoiceJanSeva API",
        version="1.0.0",
        description="Voice-first Indian welfare scheme eligibility & SewaSetu application assistant",
    )

    cfg = (container.settings if container else get_settings())
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins_list or ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    def _deps() -> AppContainer:
        return container or get_container()

    @app.get("/api/health")
    def healthcheck() -> dict[str, Any]:
        c = _deps()
        db_ok = True
        try:
            c.db.list_sewasetu_applications()
        except Exception:
            db_ok = False
        return {
            "status": "ok",
            "mode": "DEMO" if c.settings.demo_mode else "LIVE",
            "mode_label": c.settings.mode_label,
            "subsystems": {
                "llm_live": c.settings.llm_live,
                "voice_live": c.settings.voice_live,
                "mcp_live": c.settings.mcp_live,
                "officer_mcp_live": c.settings.officer_mcp_live,
            },
            "schemes_count": len(c.schemes),
            "db_ok": db_ok,
        }

    @app.get("/api/audio/filler")
    def get_filler_audio() -> FileResponse:
        path = ensure_filler_audio(FILLER_WAV_PATH)
        return FileResponse(path, media_type="audio/wav", filename="filler_checking.wav")

    @app.post("/api/sessions", status_code=201, response_model=TurnResponse)
    def create_session(req: CreateSessionRequest | None = None) -> TurnResponse:
        c = _deps()
        lang = req.language if req else "Hindi"
        result = c.fsm.start_session(language=lang)
        return _to_turn_response(result, c.voice_service, lang)

    @app.get("/api/sessions/{session_id}", response_model=SessionSnapshot)
    def get_session(session_id: str) -> SessionSnapshot:
        c = _deps()
        snapshot = c.db.get_session(session_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return snapshot

    @app.post("/api/sessions/{session_id}/turn", response_model=TurnResponse)
    def post_turn(session_id: str, req: TurnRequest) -> TurnResponse:
        c = _deps()
        if c.db.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="Session not found")

        valid_sources = {"voice", "whatsapp_audio", "text", "preset", "action"}
        src = req.source_type if req.source_type in valid_sources else "text"
        result = c.fsm.process_turn(
            session_id,
            req.text,
            action=req.action,
            field_overrides=req.field_overrides,
            source_type=src,  # type: ignore[arg-type]
            language=req.language,
        )
        return _to_turn_response(
            result, c.voice_service, result.session.language
        )

    @app.post("/api/sessions/{session_id}/voice-turn", response_model=VoiceTurnResponse)
    def post_voice_turn(
        session_id: str,
        audio: UploadFile = File(...),
        language: str = Form("Auto"),
        is_whatsapp_note: bool = Form(False),
        client_transcript: str = Form(""),
    ) -> VoiceTurnResponse:
        c = _deps()
        existing_session = c.db.get_session(session_id)
        if existing_session is None:
            raise HTTPException(status_code=404, detail="Session not found")

        audio_bytes = audio.file.read(MAX_AUDIO_UPLOAD_BYTES + 1)
        if len(audio_bytes) > MAX_AUDIO_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Audio file exceeds 25MB limit")

        stt = c.voice_service.transcribe(
            audio_bytes,
            filename=audio.filename or "voice.wav",
            content_type=audio.content_type or "audio/wav",
            language=language,
            is_whatsapp_note=is_whatsapp_note,
            client_transcript=client_transcript,
        )
        if not stt.transcript.strip():
            raise HTTPException(
                status_code=422,
                detail=stt.error_detail
                or "आपकी आवाज़ साफ़ सुनाई नहीं दी — कृपया दोबारा बोलें या नीचे लिखें।",
            )

        if c.voice_service.is_auto_language(language):
            prev_lang = (
                existing_session.language
                if not c.voice_service.is_auto_language(existing_session.language)
                else "Hindi"
            )
            effective_language = (
                stt.language if stt.stt_provider == "sarvam_stt" else prev_lang
            )
        else:
            effective_language = stt.language or language

        result = c.fsm.process_turn(
            session_id,
            stt.transcript,
            source_type="whatsapp_audio" if is_whatsapp_note else "voice",
            language=effective_language,
        )
        turn_resp = _to_turn_response(
            result, c.voice_service, result.session.language
        )
        return VoiceTurnResponse(
            transcript=stt.transcript,
            stt_provider=stt.stt_provider,
            is_whatsapp_note=is_whatsapp_note,
            used_fallback=stt.used_fallback,
            turn_response=turn_resp,
        )

    @app.post("/api/sessions/{session_id}/tts")
    def post_tts(session_id: str, req: TtsRequest) -> dict[str, Any]:
        c = _deps()
        if c.db.get_session(session_id) is None:
            raise HTTPException(status_code=404, detail="Session not found")
        tts = c.voice_service.synthesize(req.text, language=req.language)
        return tts.model_dump()

    @app.get("/api/schemes", response_model=list[SchemeDefinition])
    def list_schemes(
        state: str | None = Query(default=None),
        category: str | None = Query(default=None),
    ) -> list[SchemeDefinition]:
        c = _deps()
        results = c.schemes
        if state:
            target_st = state.strip().lower()
            results = [
                s
                for s in results
                if s.state.lower() == target_st or s.state.upper() == "ALL"
            ]
        if category:
            target_cat = category.strip().lower()
            results = [s for s in results if s.category.lower() == target_cat]
        return results

    @app.get("/api/presets", response_model=list[DemoPreset])
    def get_presets() -> list[DemoPreset]:
        return DEMO_PRESETS

    @app.get("/api/applications")
    def list_applications(
        mobile: str = Query(...),
        password: str = Query(...),
        session_id: str = Query(default="direct_lookup"),
    ) -> dict[str, Any]:
        c = _deps()
        try:
            query = CheckStatusInput(mobile=mobile, password=password)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.errors()) from exc

        payload, trace = c.mcp_client.list_my_applications(
            query, session_id=session_id
        )
        return {"applications": payload.get("applications", []), "count": payload.get("count", 0), "trace": trace.model_dump()}

    @app.get("/api/applications/status")
    def get_application_status(
        mobile: str = Query(...),
        password: str = Query(...),
        session_id: str = Query(default="direct_lookup"),
    ) -> dict[str, Any]:
        c = _deps()
        try:
            query = CheckStatusInput(mobile=mobile, password=password)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.errors()) from exc

        payload, trace = c.mcp_client.check_status(query, session_id=session_id)
        return {"status_result": payload, "trace": trace.model_dump()}

    @app.get("/api/officer/pending")
    def get_officer_pending(
        block: str = Query(default=""),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        c = _deps()
        payload, trace = c.mcp_client.get_officer_pending_applications(
            block=block, limit=limit, offset=offset
        )
        return {"data": payload, "trace": trace.model_dump()}

    @app.get("/api/officer/stats")
    def get_officer_stats(block: str = Query(default="")) -> dict[str, Any]:
        c = _deps()
        return c.mcp_client.get_officer_statistics(block=block)

    def _resolve_public_base_url(request: Request) -> str:
        env_url = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
        if env_url:
            return env_url
        xf_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
        xf_host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
        if xf_host:
            scheme = xf_proto or request.url.scheme or "http"
            return f"{scheme}://{xf_host}".rstrip("/")
        host = request.headers.get("host", "").strip()
        if host:
            scheme = xf_proto or request.url.scheme or "http"
            return f"{scheme}://{host}".rstrip("/")
        return str(request.base_url).rstrip("/")

    def _build_pdf_response(
        session_id: str,
        request: Request,
        scheme_id: str | None = None,
    ) -> Response:
        c = _deps()
        snapshot = c.db.get_session(session_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail="Session not found")
        if not snapshot.eligibility.eligible:
            raise HTTPException(
                status_code=409,
                detail="No eligible schemes matched yet; complete scheme matching before generating CSC PDF.",
            )

        base_url = _resolve_public_base_url(request)
        receipt_url = f"{base_url}/api/sessions/{session_id}/csc-receipt"
        pdf_bytes = generate_csc_pdf(
            snapshot,
            scheme_id=scheme_id,
            receipt_url=receipt_url,
        )
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="VoiceJanSeva_CSC_{session_id}.pdf"'
            },
        )

    @app.get("/api/sessions/{session_id}/csc-pdf")
    def download_csc_pdf(
        session_id: str,
        request: Request,
        scheme_id: str | None = Query(default=None),
    ) -> Response:
        return _build_pdf_response(session_id, request, scheme_id=scheme_id)

    @app.get("/api/sessions/{session_id}/pdf")
    def download_csc_pdf_alias(
        session_id: str,
        request: Request,
        scheme_id: str | None = Query(default=None),
    ) -> Response:
        return _build_pdf_response(session_id, request, scheme_id=scheme_id)

    @app.get("/api/sessions/{session_id}/last-mile-pack")
    def get_last_mile_pack(session_id: str, request: Request) -> dict[str, Any]:
        c = _deps()
        snapshot = c.db.get_session(session_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail="Session not found")

        base_url = _resolve_public_base_url(request)
        receipt_url = f"{base_url}/api/sessions/{session_id}/csc-receipt"
        brief_script, lang_code = build_audio_brief_script(
            snapshot, voice_service=c.voice_service
        )
        wa = build_whatsapp_share_payload(snapshot, receipt_url=receipt_url)
        return {
            "session_id": session_id,
            "language_code": lang_code,
            "brief_script": brief_script,
            "audio_brief_url": f"/api/sessions/{session_id}/audio-brief",
            "audio_brief_download_url": f"/api/sessions/{session_id}/audio-brief?download=1",
            "receipt_url": receipt_url,
            "whatsapp_share_url": wa["whatsapp_share_url"],
            "whatsapp_text": wa["whatsapp_text"],
            "missing_docs_count": wa["missing_docs_count"],
        }

    @app.get("/api/sessions/{session_id}/audio-brief")
    def get_audio_brief(
        session_id: str,
        download: bool = Query(default=False),
    ) -> Response:
        c = _deps()
        snapshot = c.db.get_session(session_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail="Session not found")

        brief_script, _lang_code = build_audio_brief_script(
            snapshot, voice_service=c.voice_service
        )
        script_hash = hashlib.sha256(
            f"{snapshot.language}:{brief_script}".encode("utf-8")
        ).hexdigest()
        cache_key = (session_id, script_hash)

        cached = c.audio_brief_cache.get(cache_key)
        if cached is not None:
            audio_bytes, media_type, audio_mode = cached
        else:
            tts = c.voice_service.synthesize(
                brief_script, language=snapshot.language or "Hindi"
            )
            if tts.provider == "sarvam_tts" and tts.audio_b64:
                try:
                    audio_bytes = base64.b64decode(tts.audio_b64)
                    media_type = tts.audio_mime or "audio/wav"
                    audio_mode = "live_tts"
                except Exception:
                    audio_bytes = generate_fallback_audio_brief_wav()
                    media_type = "audio/wav"
                    audio_mode = "fallback_wav"
            else:
                audio_bytes = generate_fallback_audio_brief_wav()
                media_type = "audio/wav"
                audio_mode = "fallback_wav"

            if len(c.audio_brief_cache) >= 256:
                c.audio_brief_cache.clear()
            c.audio_brief_cache[cache_key] = (audio_bytes, media_type, audio_mode)

        headers: dict[str, str] = {
            "X-Audio-Mode": audio_mode,
            "Cache-Control": "private, max-age=300",
        }
        if download:
            headers["Content-Disposition"] = (
                f'attachment; filename="VoiceJanSeva_Audio_Brief_{session_id[:8]}.wav"'
            )
        return Response(content=audio_bytes, media_type=media_type, headers=headers)

    @app.get("/api/sessions/{session_id}/csc-receipt", response_class=HTMLResponse)
    def get_csc_receipt(session_id: str, request: Request) -> HTMLResponse:
        c = _deps()
        snapshot = c.db.get_session(session_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail="Session not found")

        base_url = _resolve_public_base_url(request)
        audio_brief_url = f"{base_url}/api/sessions/{session_id}/audio-brief"
        pdf_url = f"{base_url}/api/sessions/{session_id}/pdf"
        html_body = render_csc_receipt_html(
            snapshot,
            audio_brief_url=audio_brief_url,
            pdf_url=pdf_url,
        )
        return HTMLResponse(content=html_body, status_code=200)

    @app.get("/api/lookups/ifsc")
    def lookup_ifsc(
        bank: str = Query(default=""),
        branch: str = Query(default=""),
        ifsc: str | None = Query(default=None),
    ) -> dict[str, Any]:
        c = _deps()
        match = resolve_ifsc(
            bank_hint=bank,
            branch_hint=branch,
            explicit_ifsc=ifsc,
            settings=c.settings,
        )
        if match is None:
            raise HTTPException(status_code=404, detail="No matching IFSC found")
        return match.model_dump()

    @app.get("/api/lookups/location")
    def lookup_location(
        q: str = Query(...),
        state: str | None = Query(default=None),
    ) -> dict[str, Any]:
        match = resolve_location(q, state_hint=state)
        if match is None:
            raise HTTPException(status_code=404, detail="No matching location found")
        return match.model_dump()

    return app


app = create_app()
