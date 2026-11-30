"""Tests for the Zero-Literacy Last-Mile Pack: audio brief, WhatsApp share, QR receipt, and QR PDF."""

from __future__ import annotations

from pathlib import Path
import sys
from unittest.mock import patch

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.config import Settings
from backend.core import pdf_generator
from backend.core.last_mile import (
    build_audio_brief_script,
    build_whatsapp_share_payload,
    render_csc_receipt_html,
)
from backend.main import AppContainer, create_app


def _make_client(tmp_path: Path) -> tuple[TestClient, AppContainer]:
    settings = Settings(
        _env_file=None,
        sqlite_db_path=str(tmp_path / "last_mile_test.db"),
        razorpay_ifsc_enabled=False,
    )
    container = AppContainer(settings=settings)
    app = create_app(container=container)
    return TestClient(app), container


def _run_preset(client: TestClient, preset_id: str) -> str:
    presets = {p["id"]: p for p in client.get("/api/presets").json()}
    preset = presets[preset_id]
    sid = client.post(
        "/api/sessions", json={"language": preset["language"]}
    ).json()["session"]["session_id"]
    for step in preset["turns"]:
        resp = client.post(
            f"/api/sessions/{sid}/turn",
            json={
                "text": step["text"],
                "action": step.get("action"),
                "source_type": "preset",
            },
        )
        assert resp.status_code == 200
    return sid


def test_last_mile_pack_for_assam_live_and_bihar_csc_handoff(tmp_path: Path) -> None:
    """Preset 1 (Assam) and Preset 2 (Bihar) generate valid WhatsApp URLs, <=280-char scripts, and receipt URLs."""
    client, _ = _make_client(tmp_path)

    for preset_id in ("preset_assam_widow", "preset_bihar_farmer"):
        sid = _run_preset(client, preset_id)
        pack_resp = client.get(f"/api/sessions/{sid}/last-mile-pack")
        assert pack_resp.status_code == 200
        pack = pack_resp.json()

        assert pack["session_id"] == sid
        assert pack["whatsapp_share_url"].startswith("https://wa.me/?text=")
        assert pack["brief_script"].strip()
        assert len(pack["brief_script"]) <= 280
        assert f"/api/sessions/{sid}/csc-receipt" in pack["receipt_url"]
        assert pack["audio_brief_url"] == f"/api/sessions/{sid}/audio-brief"
        assert pack["audio_brief_download_url"] == f"/api/sessions/{sid}/audio-brief?download=1"


def test_last_mile_dpdp_pii_never_leaks_to_audio_whatsapp_or_receipt(tmp_path: Path) -> None:
    """Raw 12-digit Aadhaar and bank account numbers never leak into audio brief, WhatsApp text/URL, or receipt HTML."""
    client, container = _make_client(tmp_path)
    sid = _run_preset(client, "preset_assam_widow")

    raw_aadhaar = "491283746519"
    raw_bank = "998877665544"

    # Inject raw PII both via storage AND directly onto an in-memory snapshot copy
    snapshot = container.db.get_session(sid)
    assert snapshot is not None
    snapshot.profile.ekyc_reference = raw_aadhaar
    snapshot.profile.bank_account_masked = raw_bank
    container.db.save_session_state(snapshot, raw_bank_account=raw_bank)

    # Also validate pure helper guards even if raw digits appear inside free-text profile strings
    poisoned = snapshot.model_copy(deep=True)
    poisoned.profile.name = f"Kamala {raw_aadhaar}"
    poisoned.profile.village = f"Borhat {raw_bank}"

    script, _ = build_audio_brief_script(poisoned)
    wa = build_whatsapp_share_payload(poisoned, receipt_url=f"http://localhost:3000/api/sessions/{sid}/csc-receipt")
    receipt_html = render_csc_receipt_html(
        poisoned,
        audio_brief_url=f"/api/sessions/{sid}/audio-brief",
        pdf_url=f"/api/sessions/{sid}/pdf",
    )

    for text_blob in (script, wa["whatsapp_text"], wa["whatsapp_share_url"], receipt_html):
        assert raw_aadhaar not in text_blob
        assert raw_bank not in text_blob

    pack = client.get(f"/api/sessions/{sid}/last-mile-pack").json()
    receipt = client.get(f"/api/sessions/{sid}/csc-receipt")
    assert receipt.status_code == 200
    for text_blob in (pack["brief_script"], pack["whatsapp_text"], pack["whatsapp_share_url"], receipt.text):
        assert raw_aadhaar not in text_blob
        assert raw_bank not in text_blob
    assert "[Aadhaar Redacted]" in receipt.text
    assert "XXXX-XXXX-5544" in receipt.text


def test_audio_brief_endpoint_play_and_download_headers(tmp_path: Path) -> None:
    """/audio-brief returns playable audio/* bytes with X-Audio-Mode and attachment header when download=1."""
    client, _ = _make_client(tmp_path)
    sid = _run_preset(client, "preset_assam_widow")

    play_resp = client.get(f"/api/sessions/{sid}/audio-brief")
    assert play_resp.status_code == 200
    assert play_resp.headers["content-type"].startswith("audio/")
    assert play_resp.headers["x-audio-mode"] == "fallback_wav"
    assert len(play_resp.content) > 44
    assert play_resp.content[:4] == b"RIFF"
    assert "attachment" not in play_resp.headers.get("content-disposition", "").lower()

    dl_resp = client.get(f"/api/sessions/{sid}/audio-brief", params={"download": "1"})
    assert dl_resp.status_code == 200
    assert dl_resp.headers["content-type"].startswith("audio/")
    assert dl_resp.headers["x-audio-mode"] == "fallback_wav"
    assert len(dl_resp.content) > 44
    cd = dl_resp.headers.get("content-disposition", "")
    assert "attachment" in cd.lower()
    assert f"VoiceJanSeva_Audio_Brief_{sid[:8]}.wav" in cd


def test_csc_receipt_html_renders_schemes_checklist_and_audio_player(tmp_path: Path) -> None:
    """/csc-receipt renders HTML5 page with DPDP badge, schemes, checklist, and embedded audio player."""
    client, _ = _make_client(tmp_path)
    sid = _run_preset(client, "preset_assam_widow")

    resp = client.get(f"/api/sessions/{sid}/csc-receipt")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    body = resp.text
    assert "DPDP Consent: GRANTED" in body
    assert "Assam Chief Minister&#x27;s Widow Pension Scheme" in body or "Assam Chief Minister's Widow Pension Scheme" in body
    assert "Document Readiness Checklist" in body
    assert "<audio" in body
    assert f"/api/sessions/{sid}/audio-brief" in body


def test_csc_pdf_embeds_qr_code_and_valid_pdf_bytes(tmp_path: Path) -> None:
    """/pdf embeds a real scannable ReportLab QR code pointing to /csc-receipt and returns valid %PDF- bytes."""
    client, _ = _make_client(tmp_path)
    sid = _run_preset(client, "preset_bihar_farmer")

    with patch.object(
        pdf_generator,
        "_build_qr_drawing",
        wraps=pdf_generator._build_qr_drawing,
    ) as qr_spy:
        resp = client.get(f"/api/sessions/{sid}/pdf")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/pdf")
    assert resp.content.startswith(b"%PDF-")
    assert qr_spy.call_count == 1
    assert f"/api/sessions/{sid}/csc-receipt" in qr_spy.call_args[0][0]
