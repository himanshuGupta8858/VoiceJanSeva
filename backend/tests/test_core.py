"""Consolidated FastAPI E2E, MCP fallback/event-loop, voice upload, and CSC PDF tests."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
import re
import sys
from unittest.mock import patch
import zlib

from fastapi.testclient import TestClient
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.config import Settings
from backend.core.mcp_client import SewaSetuMcpClient
from backend.core.models import ApplyPensionInput, CheckStatusInput
from backend.db import Database
from backend.main import AppContainer, create_app


def _make_client(tmp_path: Path) -> tuple[TestClient, AppContainer]:
    settings = Settings(
        _env_file=None,
        sqlite_db_path=str(tmp_path / "e2e_voicejanseva.db"),
        razorpay_ifsc_enabled=False,
    )
    container = AppContainer(settings=settings)
    app = create_app(container=container)
    return TestClient(app), container


def _extract_pdf_text(pdf_bytes: bytes) -> str:
    """Extract ASCII text from ReportLab PDF streams (ASCII85 + FlateDecode)."""
    chunks: list[str] = [pdf_bytes.decode("latin-1", errors="ignore")]
    for match in re.finditer(rb"stream[\r\n]+(.*?)[\r\n]*endstream", pdf_bytes, re.DOTALL):
        raw_stream = match.group(1).strip()
        candidates = [raw_stream]
        if raw_stream.endswith(b"~>"):
            a85_body = raw_stream[:-2].strip()
            try:
                candidates.append(base64.a85decode(a85_body))
            except Exception:
                pass
        for cand in candidates:
            try:
                chunks.append(zlib.decompress(cand).decode("latin-1", errors="ignore"))
            except Exception:
                pass
    return "\n".join(chunks)


def test_health_schemes_presets_lookups_and_filler_audio(tmp_path: Path) -> None:
    """Verify /api/health, >= 50 schemes, 3 presets, IFSC/location lookups, and filler WAV."""
    client, _ = _make_client(tmp_path)

    health = client.get("/api/health")
    assert health.status_code == 200
    h_data = health.json()
    assert h_data["status"] == "ok"
    assert h_data["mode"] == "DEMO"
    assert h_data["mode_label"] == "DEMO MODE"
    assert h_data["schemes_count"] >= 50
    assert h_data["db_ok"] is True
    assert h_data["subsystems"] == {
        "llm_live": False,
        "voice_live": False,
        "mcp_live": False,
        "officer_mcp_live": False,
    }

    schemes_all = client.get("/api/schemes")
    assert schemes_all.status_code == 200
    assert len(schemes_all.json()) >= 50

    schemes_assam = client.get("/api/schemes", params={"state": "Assam"})
    assert schemes_assam.status_code == 200
    assam_ids = {s["id"] for s in schemes_assam.json()}
    assert {"as_widow_pension", "as_orunodoi", "central_pm_jay"}.issubset(assam_ids)

    presets = client.get("/api/presets")
    assert presets.status_code == 200
    preset_ids = [p["id"] for p in presets.json()]
    assert preset_ids == [
        "preset_assam_widow",
        "preset_bihar_farmer",
        "preset_track_kamala",
    ]

    ifsc_resp = client.get("/api/lookups/ifsc", params={"bank": "SBI", "branch": "Sonari"})
    assert ifsc_resp.status_code == 200
    assert ifsc_resp.json()["ifsc"] == "SBIN0005123"

    loc_resp = client.get("/api/lookups/location", params={"q": "Dhemaji Pathar"})
    assert loc_resp.status_code == 200
    assert loc_resp.json()["block"] == "Dhemaji Pathar"
    assert loc_resp.json()["sewasetu_supported"] is True

    filler_api = client.get("/api/audio/filler")
    assert filler_api.status_code == 200
    assert filler_api.content[:4] == b"RIFF"

    filler_static = client.get("/static/filler_checking.wav")
    assert filler_static.status_code == 200
    assert filler_static.content[:4] == b"RIFF"


def test_preset1_assam_widow_full_e2e_and_csc_pdf(tmp_path: Path) -> None:
    """Full Preset 1 API flow: consent, matching, hard gate, MCP submit, officer queue, and CSC PDF."""
    client, _ = _make_client(tmp_path)
    presets = {p["id"]: p for p in client.get("/api/presets").json()}
    p1 = presets["preset_assam_widow"]

    sess_resp = client.post("/api/sessions", json={"language": p1["language"]})
    assert sess_resp.status_code == 201
    sid = sess_resp.json()["session"]["session_id"]

    # PDF must return 409 before eligible schemes are matched
    early_pdf = client.get(f"/api/sessions/{sid}/csc-pdf")
    assert early_pdf.status_code == 409

    # Run turns 1..6 up to VERBAL_CONFIRMATION
    for step in p1["turns"][:-1]:
        res = client.post(
            f"/api/sessions/{sid}/turn",
            json={
                "text": step["text"],
                "action": step.get("action"),
                "source_type": "preset",
            },
        )
        assert res.status_code == 200

    pre_confirm = client.get(f"/api/sessions/{sid}").json()
    assert pre_confirm["fsm_state"] == "VERBAL_CONFIRMATION"
    assert pre_confirm["submitted_application_id"] is None

    # Non-confirming phrase must stay blocked by Hard Gate
    blocked = client.post(
        f"/api/sessions/{sid}/turn",
        json={"text": "ek second ruko", "source_type": "text"},
    )
    assert blocked.status_code == 200
    assert blocked.json()["submitted_application_id"] is None
    assert blocked.json()["gate_blocked_reason"] is not None

    # Final confirmation turn -> SUBMISSION_AND_PDF
    final_step = p1["turns"][-1]
    submit_resp = client.post(
        f"/api/sessions/{sid}/turn",
        json={
            "text": final_step["text"],
            "action": final_step.get("action"),
            "source_type": "preset",
        },
    )
    assert submit_resp.status_code == 200
    sub_data = submit_resp.json()
    assert sub_data["session"]["fsm_state"] == "SUBMISSION_AND_PDF"
    assert sub_data["ready_for_pdf"] is True
    app_id = sub_data["submitted_application_id"]
    assert app_id and app_id.startswith("SS-AS-")
    assert [t["tool_name"] for t in sub_data["mcp_traces_added"]] == [
        "apply_for_pension",
        "check_status",
        "list_my_applications",
    ]

    # Verify citizen lookup + officer telemetry endpoints see the submitted application
    apps_list = client.get(
        "/api/applications",
        params={"mobile": "9864011223", "password": "15061960"},
    )
    assert apps_list.status_code == 200
    assert apps_list.json()["count"] == 1
    assert apps_list.json()["applications"][0]["application_id"] == app_id

    app_status = client.get(
        "/api/applications/status",
        params={"mobile": "9864011223", "password": "15061960"},
    )
    assert app_status.status_code == 200
    assert app_status.json()["status_result"]["status"] == "PENDING"

    officer_pending = client.get("/api/officer/pending", params={"block": "Sonari"})
    assert officer_pending.status_code == 200
    pending_ids = {
        a["application_id"]
        for a in officer_pending.json()["data"]["applications"]
    }
    assert app_id in pending_ids

    officer_stats = client.get("/api/officer/stats", params={"block": "Sonari"})
    assert officer_stats.status_code == 200
    assert officer_stats.json()["stats"]["total"] >= 2

    # Download CSC PDF and inspect rendered bytes + PII masking
    pdf_resp = client.get(f"/api/sessions/{sid}/csc-pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"].startswith("application/pdf")
    assert pdf_resp.content.startswith(b"%PDF-")

    rendered_text = _extract_pdf_text(pdf_resp.content)
    assert "[Aadhaar Redacted]" in rendered_text
    assert "XXXX-XXXX-9012" in rendered_text
    assert "123456789012" not in rendered_text
    assert app_id in rendered_text


def test_preset2_bihar_farmer_api_flow_and_pdf(tmp_path: Path) -> None:
    """Full Preset 2 Bihar marginal farmer flow produces pan-India CSC PDF without Assam errors."""
    client, _ = _make_client(tmp_path)
    presets = {p["id"]: p for p in client.get("/api/presets").json()}
    p2 = presets["preset_bihar_farmer"]

    sid = client.post("/api/sessions", json={"language": p2["language"]}).json()["session"]["session_id"]
    last_resp = None
    for step in p2["turns"]:
        last_resp = client.post(
            f"/api/sessions/{sid}/turn",
            json={
                "text": step["text"],
                "action": step.get("action"),
                "source_type": "preset",
            },
        )
        assert last_resp.status_code == 200

    assert last_resp is not None
    body = last_resp.json()
    assert body["session"]["fsm_state"] == "SUBMISSION_AND_PDF"
    assert body["ready_for_pdf"] is True
    assert body["submitted_application_id"] is None
    eligible_ids = {s["scheme_id"] for s in body["session"]["eligibility"]["eligible"]}
    assert {"central_pm_kisan", "central_pm_jay"}.issubset(eligible_ids)

    pdf_resp = client.get(f"/api/sessions/{sid}/csc-pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.content.startswith(b"%PDF-")


def test_preset3_returning_citizen_tracking_api(tmp_path: Path) -> None:
    """Full Preset 3 tracks seeded Kamala Devi application via Path B."""
    client, _ = _make_client(tmp_path)
    presets = {p["id"]: p for p in client.get("/api/presets").json()}
    p3 = presets["preset_track_kamala"]

    sid = client.post("/api/sessions", json={"language": p3["language"]}).json()["session"]["session_id"]
    last_resp = None
    for step in p3["turns"]:
        last_resp = client.post(
            f"/api/sessions/{sid}/turn",
            json={
                "text": step["text"],
                "action": step.get("action"),
                "source_type": "preset",
            },
        )
        assert last_resp.status_code == 200

    assert last_resp is not None
    data = last_resp.json()
    assert data["submitted_application_id"] == "SS-AS-2026-001402"
    assert "SS-AS-2026-001402" in data["assistant_message"]["text_hi"]
    assert [t["tool_name"] for t in data["mcp_traces_added"]] == [
        "list_my_applications",
        "check_status",
    ]


def test_whatsapp_voice_note_upload_and_tts_replay(tmp_path: Path) -> None:
    """WhatsApp .ogg upload runs STT Demo fallback -> FSM matching and TTS replay works cleanly."""
    client, _ = _make_client(tmp_path)
    sid = client.post("/api/sessions", json={"language": "Hindi"}).json()["session"]["session_id"]

    # Grant consent first
    consent = client.post(
        f"/api/sessions/{sid}/turn",
        json={"text": "Haan, shuru kijiye", "action": "grant_consent"},
    )
    assert consent.status_code == 200

    # Upload simulated WhatsApp .ogg voice note
    voice_resp = client.post(
        f"/api/sessions/{sid}/voice-turn",
        files={"audio": ("whatsapp_assam_widow.ogg", b"OggS\x00\x02fake_opus_bytes", "audio/ogg")},
        data={"language": "Hindi", "is_whatsapp_note": "true"},
    )
    assert voice_resp.status_code == 200
    v_data = voice_resp.json()
    assert v_data["stt_provider"] == "demo_fallback"
    assert v_data["is_whatsapp_note"] is True
    assert v_data["used_fallback"] is True
    assert "vidhwa" in v_data["transcript"]

    turn_res = v_data["turn_response"]
    assert turn_res["session"]["fsm_state"] == "SCHEME_MATCHING"
    assert "as_widow_pension" in {
        s["scheme_id"] for s in turn_res["session"]["eligibility"]["eligible"]
    }

    tts_resp = client.post(
        f"/api/sessions/{sid}/tts",
        json={"text": "Namaste! Aapki yojana tayar hai.", "language": "Hindi"},
    )
    assert tts_resp.status_code == 200
    assert tts_resp.json()["provider"] == "browser_tts_fallback"


def test_mcp_client_event_loop_safety_timeout_fallback_and_live_mock(tmp_path: Path) -> None:
    """SewaSetuMcpClient handles running asyncio loops, 8s/unreachable fallback, and live mock masking."""
    db = Database(tmp_path / "mcp_safety.db")
    unreachable_settings = Settings(
        _env_file=None,
        sqlite_db_path=str(tmp_path / "mcp_safety.db"),
        sewasetu_citizen_mcp_url="http://127.0.0.1:59999/sse",
        sewasetu_officer_mcp_url="http://127.0.0.1:59998/sse",
    )
    mcp_client = SewaSetuMcpClient(
        db=db, settings=unreachable_settings, timeout_seconds=0.3
    )

    payload = ApplyPensionInput(
        mobile="9864077777",
        name="Rina Bora",
        dob="12/05/1962",
        block="Namti",
        village="Namti Chariali",
        gender="FEMALE",
        marital_status="WIDOW",
        bank_account="112233445566",
        ifsc="SBIN0007412",
        husband_name="Late Hari Bora",
    )

    # Call from INSIDE a running asyncio event loop -> must NOT raise RuntimeError
    async def _invoke_inside_running_loop():
        apply_res, apply_trace = mcp_client.apply_for_pension(
            payload,
            session_id="sess_loop",
            scheme_id="as_widow_pension",
            scheme_name_en="Assam Chief Minister's Widow Pension Scheme",
            state="Assam",
        )
        status_res, status_trace = mcp_client.check_status(
            CheckStatusInput.from_dob("9864077777", "12/05/1962"),
            session_id="sess_loop",
        )
        officer_res, officer_trace = mcp_client.get_officer_pending_applications(
            block="Namti"
        )
        return apply_res, apply_trace, status_res, status_trace, officer_res, officer_trace

    apply_res, apply_trace, status_res, status_trace, officer_res, officer_trace = asyncio.run(
        _invoke_inside_running_loop()
    )

    assert apply_trace.mode == "sqlite_simulator"
    assert status_trace.mode == "sqlite_simulator"
    assert officer_trace.mode == "sqlite_simulator"
    assert apply_res["application_id"].startswith("SS-AS-")
    assert status_res["found"] is True
    assert officer_res["count"] >= 1

    # Mock live SSE response to verify mode='live_mcp' and strict trace PII masking
    with patch.object(
        mcp_client,
        "_call_sse_tool",
        return_value=({"application_id": "LIVE-9001", "status": "PENDING"}, True),
    ):
        live_res, live_trace = mcp_client.apply_for_pension(
            payload,
            session_id="sess_live_mock",
            scheme_id="as_widow_pension",
            scheme_name_en="Assam Chief Minister's Widow Pension Scheme",
            state="Assam",
        )

    assert live_trace.mode == "live_mcp"
    assert live_res["application_id"] == "LIVE-9001"
    assert live_trace.request_payload["bank_account"] == "XXXX-XXXX-5566"
    assert "112233445566" not in str(live_trace.request_payload)


def test_live_mic_strips_codecs_mime_and_never_hallucinates_demo_text(tmp_path: Path) -> None:
    """Live Sarvam STT strips ';codecs=opus', handles silence with 422, and honors browser_stt."""
    from backend.core.voice_service import VoiceService

    assert VoiceService.normalize_audio_mime("mic.webm", "audio/webm;codecs=opus") == "audio/webm"
    assert VoiceService.normalize_audio_mime("note.ogg", "audio/ogg;codecs=opus") == "audio/ogg"
    assert VoiceService.normalize_audio_mime("note.webm", "video/webm;codecs=opus") == "audio/webm"
    assert VoiceService.normalize_audio_mime("clip.webm", "application/octet-stream") == "audio/webm"

    live_settings = Settings(
        _env_file=None,
        sarvam_api_key="sk_test_dummy_key",
        sqlite_db_path=str(tmp_path / "live_voice.db"),
        razorpay_ifsc_enabled=False,
    )
    container = AppContainer(settings=live_settings)
    client = TestClient(create_app(container=container))
    sid = client.post("/api/sessions", json={"language": "Hindi"}).json()["session"]["session_id"]

    seen_mimes: list[str] = []

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.text = str(payload)

        def json(self):
            return self._payload

    def _fake_post_success(url, *, headers=None, files=None, data=None, json=None, timeout=12.0):
        if "speech-to-text" in url:
            seen_mimes.append(files["file"][2])
            return _FakeResp(200, {"transcript": "हाँ शुरू करें", "language_code": "hi-IN"})
        return _FakeResp(200, {"audios": ["UklGRg=="]})

    with patch("backend.core.voice_service.httpx.post", side_effect=_fake_post_success):
        resp = client.post(
            f"/api/sessions/{sid}/voice-turn",
            files={"audio": ("mic_recording.webm", b"webm_fake_bytes", "audio/webm;codecs=opus")},
            data={"language": "Hindi", "is_whatsapp_note": "false"},
        )

    assert resp.status_code == 200
    assert seen_mimes == ["audio/webm"]
    v = resp.json()
    assert v["stt_provider"] == "sarvam_stt"
    assert v["used_fallback"] is False
    assert v["transcript"] == "हाँ शुरू करें"
    assert v["turn_response"]["session"]["consent_granted"] is True
    assert v["turn_response"]["session"]["fsm_state"] == "INTENT_ROUTING"

    # Silent audio in live mode without browser speech must return 422, NOT "kareeb 65 saal..."
    def _fake_post_empty(url, *, headers=None, files=None, data=None, json=None, timeout=12.0):
        return _FakeResp(200, {"transcript": "", "language_code": "hi-IN"})

    with patch("backend.core.voice_service.httpx.post", side_effect=_fake_post_empty):
        silent_resp = client.post(
            f"/api/sessions/{sid}/voice-turn",
            files={"audio": ("mic_recording.webm", b"webm_silence", "audio/webm;codecs=opus")},
            data={"language": "Hindi", "is_whatsapp_note": "false"},
        )
    assert silent_resp.status_code == 422
    assert "सुनाई" in silent_resp.json()["detail"]

    # When browser Web Speech captured transcript, rescue cleanly instead of hallucinating
    with patch("backend.core.voice_service.httpx.post", side_effect=_fake_post_empty):
        rescued = client.post(
            f"/api/sessions/{sid}/voice-turn",
            files={"audio": ("mic_recording.webm", b"webm_low_vol", "audio/webm;codecs=opus")},
            data={
                "language": "Hindi",
                "is_whatsapp_note": "false",
                "client_transcript": "मेरी उम्र 45 साल है, किसान हूँ",
            },
        )
    assert rescued.status_code == 200
    r_data = rescued.json()
    assert r_data["stt_provider"] == "browser_stt"
    assert r_data["transcript"] == "मेरी उम्र 45 साल है, किसान हूँ"
    assert r_data["turn_response"]["session"]["profile"]["age"] == 45


def test_multilingual_same_language_stt_translate_tts_and_pii_safety(tmp_path: Path) -> None:
    """Tamil/Marathi/Bengali sessions run STT -> PII-safe Translate -> FSM -> Translate -> same-lang TTS."""
    live_settings = Settings(
        _env_file=None,
        sarvam_api_key="sk_test_dummy_key",
        sqlite_db_path=str(tmp_path / "multilang.db"),
        razorpay_ifsc_enabled=False,
    )
    container = AppContainer(settings=live_settings)
    client = TestClient(create_app(container=container))

    translate_calls: list[dict] = []
    tts_calls: list[dict] = []

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.text = str(payload)

        def json(self):
            return self._payload

    def _fake_sarvam(url, *, headers=None, files=None, data=None, json=None, timeout=12.0):
        if "speech-to-text" in url:
            assert data["language_code"] == "ta-IN"
            return _FakeResp(
                200,
                {"transcript": "ஆம், தொடங்கலாம் என் ஆதார் 1234 5678 9012", "language_code": "ta-IN"},
            )
        if "translate" in url:
            translate_calls.append(json)
            # Raw Aadhaar MUST be redacted BEFORE hitting Sarvam /translate
            assert "1234 5678 9012" not in json["input"]
            assert "987654321098" not in json["input"]
            if json["source_language_code"] == "ta-IN" and json["target_language_code"] == "hi-IN":
                return _FakeResp(200, {"translated_text": "हाँ, शुरू करते हैं"})
            if json["target_language_code"] == "ta-IN":
                return _FakeResp(200, {"translated_text": f"[TA] {json['input']}"})
            if json["target_language_code"] == "mr-IN":
                return _FakeResp(200, {"translated_text": f"[MR] {json['input']}"})
            return _FakeResp(200, {"translated_text": json["input"]})
        if "text-to-speech" in url:
            tts_calls.append(json)
            return _FakeResp(200, {"audios": ["UklGRg=="]})
        return _FakeResp(404, {})

    with patch("backend.core.voice_service.httpx.post", side_effect=_fake_sarvam):
        created = client.post("/api/sessions", json={"language": "Tamil"})
        assert created.status_code == 201
        c_data = created.json()
        sid = c_data["session"]["session_id"]
        assert c_data["assistant_message"]["text_hi"].startswith("[TA] ")
        assert tts_calls[-1]["target_language_code"] == "ta-IN"
        assert tts_calls[-1]["text"].startswith("[TA] ")

        vt = client.post(
            f"/api/sessions/{sid}/voice-turn",
            files={"audio": ("mic_recording.webm", b"webm_ta", "audio/webm;codecs=opus")},
            data={"language": "Tamil", "is_whatsapp_note": "false"},
        )
        assert vt.status_code == 200
        v_data = vt.json()
        assert v_data["stt_provider"] == "sarvam_stt"
        turn_resp = v_data["turn_response"]
        assert turn_resp["session"]["consent_granted"] is True
        assert turn_resp["session"]["fsm_state"] in {"INTENT_ROUTING", "PROFILE_GATHERING"}
        assert turn_resp["session"]["profile"]["ekyc_reference"] == "[Aadhaar Redacted]"
        # Citizen turn preserves original Tamil utterance (with Aadhaar scrubbed)
        citizen_turns = [t for t in turn_resp["session"]["turns"] if t["speaker"] == "citizen"]
        assert citizen_turns[-1]["text_original"].startswith("ஆம், தொடங்கலாம்")
        assert "1234 5678 9012" not in citizen_turns[-1]["text_original"]
        assert "[Aadhaar Redacted]" in citizen_turns[-1]["text_original"]
        # Assistant reply + TTS are in Tamil
        assert turn_resp["assistant_message"]["text_hi"].startswith("[TA] ")
        assert tts_calls[-1]["target_language_code"] == "ta-IN"
        assert tts_calls[-1]["text"].startswith("[TA] ")

        # Mid-conversation switch to Marathi via action=set_language
        switched = client.post(
            f"/api/sessions/{sid}/turn",
            json={"text": "", "action": "set_language", "language": "Marathi", "source_type": "action"},
        )
        assert switched.status_code == 200
        sw_data = switched.json()
        assert sw_data["session"]["language"] == "Marathi"
        assert sw_data["assistant_message"]["text_hi"].startswith("[MR] ")
        assert tts_calls[-1]["target_language_code"] == "mr-IN"
        assert tts_calls[-1]["text"].startswith("[MR] ")


def test_auto_detect_zero_selection_switches_session_and_tts(tmp_path: Path) -> None:
    """With language='Auto', Sarvam STT detects spoken language dynamically across turns."""
    live_settings = Settings(
        _env_file=None,
        sarvam_api_key="sk_test_dummy_key",
        sqlite_db_path=str(tmp_path / "autodetect.db"),
        razorpay_ifsc_enabled=False,
    )
    container = AppContainer(settings=live_settings)
    client = TestClient(create_app(container=container))

    stt_requests: list[dict] = []
    tts_requests: list[dict] = []
    turn_idx = 0

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.text = str(payload)

        def json(self):
            return self._payload

    def _fake_sarvam(url, *, headers=None, files=None, data=None, json=None, timeout=12.0):
        nonlocal turn_idx
        if "speech-to-text" in url:
            stt_requests.append(dict(data))
            turn_idx += 1
            if turn_idx == 1:
                return _FakeResp(200, {"transcript": "ஆம், தொடங்கலாம்", "language_code": "ta-IN"})
            return _FakeResp(
                200,
                {"transcript": "నా వయసు 65, నేను వితంతువును, అస్సాం", "language_code": "te-IN"},
            )
        if "translate" in url:
            src = json["source_language_code"]
            tgt = json["target_language_code"]
            if src == "ta-IN" and tgt == "hi-IN":
                return _FakeResp(200, {"translated_text": "हाँ, शुरू करते हैं"})
            if src == "te-IN" and tgt == "hi-IN":
                return _FakeResp(200, {"translated_text": "मेरी उम्र 65 साल है, विधवा हूँ, असम से हूँ, ₹3,000 प्रति माह कमाती हूँ"})
            if tgt == "ta-IN":
                return _FakeResp(200, {"translated_text": f"[TA] {json['input']}"})
            if tgt == "te-IN":
                return _FakeResp(200, {"translated_text": f"[TE] {json['input']}"})
            return _FakeResp(200, {"translated_text": json["input"]})
        if "text-to-speech" in url:
            tts_requests.append(dict(json))
            return _FakeResp(200, {"audios": ["UklGRg=="]})
        return _FakeResp(404, {})

    with patch("backend.core.voice_service.httpx.post", side_effect=_fake_sarvam):
        created = client.post("/api/sessions", json={"language": "Auto"})
        assert created.status_code == 201
        c_data = created.json()
        sid = c_data["session"]["session_id"]
        # Initial greeting before speech plays in hi-IN cleanly
        assert tts_requests[-1]["target_language_code"] == "hi-IN"

        # Turn 1: speak Tamil with language='Auto' (no dropdown switch needed!)
        vt1 = client.post(
            f"/api/sessions/{sid}/voice-turn",
            files={"audio": ("mic_recording.webm", b"webm_ta", "audio/webm;codecs=opus")},
            data={"language": "Auto", "is_whatsapp_note": "false"},
        )
        assert vt1.status_code == 200
        assert stt_requests[-1]["language_code"] == "unknown"
        tr1 = vt1.json()["turn_response"]
        assert tr1["session"]["language"] == "Tamil"
        assert tr1["session"]["consent_granted"] is True
        assert tr1["assistant_message"]["text_hi"].startswith("[TA] ")
        assert tts_requests[-1]["target_language_code"] == "ta-IN"

        # Turn 2: speak Telugu still with language='Auto' -> seamlessly switches to Telugu!
        vt2 = client.post(
            f"/api/sessions/{sid}/voice-turn",
            files={"audio": ("mic_recording.webm", b"webm_te", "audio/webm;codecs=opus")},
            data={"language": "Auto", "is_whatsapp_note": "false"},
        )
        assert vt2.status_code == 200
        assert stt_requests[-1]["language_code"] == "unknown"
        tr2 = vt2.json()["turn_response"]
        assert tr2["session"]["language"] == "Telugu"
        assert tr2["session"]["profile"]["age"] == 65
        assert tr2["session"]["profile"]["state"] == "Assam"
        assert tr2["session"]["profile"]["annual_income_inr"] == 36000
        assert tr2["assistant_message"]["text_hi"].startswith("[TE] ")
        assert tts_requests[-1]["target_language_code"] == "te-IN"


def test_list_my_applications_parses_live_raw_text_and_avoids_zero_count(tmp_path: Path) -> None:
    """SewaSetuMcpClient parses live multi-line raw_text and FSM confirmation never prints count 0."""
    from backend.core.fsm import VoiceJanSevaFSM
    from backend.core.mcp_client import parse_list_applications_raw_text

    sample_raw = (
        "Applications for mobile 9864011223:\n\n"
        "• SSP26340203 (ID: 100012) - PENDING\n"
        "  Submitted: 2026-11-29 07:14:57.947784\n\n"
        "• SS-AS-2026-001402 - APPROVED\n"
        "  Scheme: Assam Chief Minister's Widow Pension Scheme\n"
        "  Applicant: Kamala Devi\n"
        "  Submitted: 2026-11-20 10:00:00\n"
    )
    parsed_list = parse_list_applications_raw_text(sample_raw)
    assert len(parsed_list) == 2
    assert parsed_list[0]["application_id"] == "SSP26340203"
    assert parsed_list[0]["status"] == "PENDING"
    assert parsed_list[0]["record_id"] == "100012"
    assert parsed_list[1]["application_id"] == "SS-AS-2026-001402"
    assert parsed_list[1]["status"] == "APPROVED"
    assert parsed_list[1]["applicant_name"] == "Kamala Devi"

    db = Database(tmp_path / "live_list_parse.db")
    live_cfg = Settings(
        _env_file=None,
        sqlite_db_path=str(tmp_path / "live_list_parse.db"),
        sewasetu_citizen_mcp_url="http://127.0.0.1:59999/sse",
    )
    mcp_client = SewaSetuMcpClient(db=db, settings=live_cfg)

    def _fake_sse(url: str, tool_name: str, arguments: dict):
        if tool_name == "apply_for_pension":
            return {"application_id": "SSP26340203", "status": "PENDING"}, True
        if tool_name == "check_status":
            return {"raw_text": "Application SSP26340203\nStatus: PENDING", "application_id": "SSP26340203", "status": "PENDING"}, True
        if tool_name == "list_my_applications":
            return {"raw_text": sample_raw}, True
        return {}, False

    with patch.object(mcp_client, "_call_sse_tool", side_effect=_fake_sse):
        list_res, list_trace = mcp_client.list_my_applications(
            CheckStatusInput.from_dob("9864011223", "15/06/1960"),
            session_id="sess_parse",
        )
        assert list_res["count"] == 2
        assert len(list_res["applications"]) == 2
        assert list_res["applications"][0]["application_id"] == "SSP26340203"

        fsm = VoiceJanSevaFSM(db=db, mcp_gateway=mcp_client, settings=live_cfg)
        sid = fsm.start_session(language="Hindi").session.session_id
        fsm.process_turn(sid, "Haan", action="grant_consent")
        fsm.process_turn(sid, "kareeb 65 saal, vidhwa hoon, Assam Sonari se, beta 3 hazar mahina bhejta hai")
        fsm.process_turn(sid, "aage apply karo", action="proceed_to_apply")
        fsm.process_turn(
            sid,
            "mera naam Kamala Devi, mobile 9864011223, janm tarikh 15/06/1960, "
            "gaav Borhat, pati ka naam Mohan Das, SBI Sonari, bank account 123456789012",
        )
        fsm.process_turn(sid, "OTP 482910 verify", action="verify_ekyc")
        sub = fsm.process_turn(sid, "Haan, bhej dijiye", action="confirm_submit")

    assert sub.submitted_application_id == "SSP26340203"
    assert "कुल दर्ज आवेदन: 0" not in sub.assistant_text_hi
    assert "कुल दर्ज आवेदन: 2" in sub.assistant_text_hi
    assert "Total applications: 0" not in sub.assistant_text_en
