"""Zero-Literacy Last-Mile Pack: vernacular audio brief, WhatsApp CSC summary, and QR HTML receipt."""

from __future__ import annotations

import html
import io
import math
import re
import struct
from typing import Any
from urllib.parse import quote
import wave

from backend.core.models import (
    DocumentReadinessItem,
    SessionSnapshot,
    mask_bank_account,
)
from backend.core.normalizer import scrub_pii
from backend.core.voice_service import VoiceService

_AADHAAR_ANY_RE = re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b")
_LONG_DIGITS_RE = re.compile(r"(?<!\d)(?![6-9]\d{9}\b)\d{9,18}(?!\d)")


def _sanitize_last_mile_text(text: str) -> str:
    """Strictly redact 12-digit Aadhaar IDs and long raw bank numbers from last-mile outputs."""
    raw = (text or "").strip()
    if not raw:
        return ""
    scrubbed = scrub_pii(raw).sanitized_text
    scrubbed = _AADHAAR_ANY_RE.sub("[Aadhaar Redacted]", scrubbed)

    def _mask_non_mobile(match: re.Match[str]) -> str:
        digits = match.group(0)
        if len(digits) == 12:
            return "[Aadhaar Redacted]"
        return mask_bank_account(digits)

    return _LONG_DIGITS_RE.sub(_mask_non_mobile, scrubbed)


def _collect_checklist(session: SessionSnapshot) -> list[DocumentReadinessItem]:
    if session.eligibility.document_readiness:
        return session.eligibility.document_readiness

    available_set = {d.strip().lower() for d in session.profile.available_docs}
    items: dict[str, DocumentReadinessItem] = {}
    for scheme in session.eligibility.eligible:
        for doc in scheme.required_docs:
            is_avail = doc.id.lower() in available_set
            if doc.id not in items:
                items[doc.id] = DocumentReadinessItem(
                    doc_id=doc.id,
                    name_en=doc.name_en,
                    name_hi=doc.name_hi,
                    available=is_avail,
                    status_color="green" if is_avail else "red",
                    required_for_schemes=[scheme.scheme_id],
                )
            elif scheme.scheme_id not in items[doc.id].required_for_schemes:
                items[doc.id].required_for_schemes.append(scheme.scheme_id)
    return list(items.values())


def _sorted_eligible(session: SessionSnapshot):
    return sorted(
        session.eligibility.eligible,
        key=lambda s: (-s.annual_benefit_inr, -s.priority, s.scheme_id),
    )


def _trim_to_budget(text: str, max_chars: int = 280) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= max_chars:
        return clean
    truncated = clean[: max_chars - 3].rsplit(" ", 1)[0].rstrip(".,;:- ")
    return f"{truncated}..." if truncated else clean[:max_chars]


def build_audio_brief_script(
    session: SessionSnapshot,
    voice_service: VoiceService | None = None,
) -> tuple[str, str]:
    """Build a concise (<= 280 chars) PII-safe vernacular spoken summary and BCP-47 language code."""
    lang_code = VoiceService.resolve_language_code(session.language or "Hindi")
    eligible = _sorted_eligible(session)
    checklist = _collect_checklist(session)
    missing_docs = [
        d for d in checklist if not d.available and d.status_color != "green"
    ]

    raw_name = _sanitize_last_mile_text(session.profile.name or "").strip()
    if "[Aadhaar Redacted]" in raw_name or "XXXX" in raw_name:
        safe_name = ""
    else:
        safe_name = raw_name

    app_id = _sanitize_last_mile_text(session.submitted_application_id or "")

    if lang_code == "en-IN":
        top_names = ", ".join(s.name_en for s in eligible[:2])
        if len(top_names) > 85:
            top_names = _trim_to_budget(eligible[0].name_en, 55) if eligible else "Welfare Schemes"
        greeting = f"{safe_name}, " if safe_name else ""
        if eligible:
            scheme_part = f"{len(eligible)} schemes eligible ({top_names})."
        else:
            scheme_part = "Your welfare check is complete."
        status_part = (
            f" App {app_id} submitted."
            if app_id
            else " CSC summary ready."
        )
        miss_names = ", ".join(d.name_en for d in missing_docs[:2])
        doc_part = f" Bring to CSC: {miss_names}." if miss_names else ""
        candidate = f"{greeting}{scheme_part}{status_part}{doc_part}"
        if len(candidate) > 280 and doc_part:
            miss_short = missing_docs[0].name_en
            candidate = f"{greeting}{scheme_part}{status_part} Bring: {miss_short}."
        if len(candidate) > 280 and eligible:
            candidate = f"{greeting}{len(eligible)} schemes matched ({_trim_to_budget(eligible[0].name_en, 45)}).{status_part}"
        return _trim_to_budget(_sanitize_last_mile_text(candidate), 280), lang_code

    # Author canonical concise Hindi script first, then localize if citizen uses another Indic language
    top_names_hi = ", ".join(s.name_hi for s in eligible[:2])
    if len(top_names_hi) > 85 and eligible:
        top_names_hi = _trim_to_budget(eligible[0].name_hi, 55)
    greeting_hi = f"{safe_name}, " if safe_name else ""
    if eligible:
        scheme_hi = f"कुल {len(eligible)} योजनाएं पात्र ({top_names_hi})।"
    else:
        scheme_hi = "आपकी योजना जांच पूरी हुई।"
    status_hi = f" आवेदन {app_id} दर्ज।" if app_id else " CSC फॉर्म तैयार है।"
    miss_names_hi = ", ".join(d.name_hi for d in missing_docs[:2])
    doc_hi = f" CSC साथ लाएं: {miss_names_hi}।" if miss_names_hi else ""

    script_hi = f"{greeting_hi}{scheme_hi}{status_hi}{doc_hi}"
    if len(script_hi) > 250 and doc_hi:
        script_hi = f"{greeting_hi}{scheme_hi}{status_hi} साथ लाएं: {missing_docs[0].name_hi}।"
    if len(script_hi) > 250 and eligible:
        script_hi = f"{greeting_hi}{len(eligible)} योजनाएं पात्र ({_trim_to_budget(eligible[0].name_hi, 45)})।{status_hi}"

    script_hi = _trim_to_budget(_sanitize_last_mile_text(script_hi), 250)

    if lang_code != "hi-IN" and voice_service is not None:
        localized = voice_service.localize_from_hindi(
            script_hi, target_language=session.language
        )
        localized = _trim_to_budget(_sanitize_last_mile_text(localized), 280)
        return localized, lang_code

    return _trim_to_budget(script_hi, 280), lang_code


def generate_fallback_audio_brief_wav() -> bytes:
    """Create a valid minimal PCM WAV fallback when live TTS is unavailable or offline."""
    sample_rate = 16000
    duration_sec = 0.85
    num_frames = int(sample_rate * duration_sec)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for idx in range(num_frames):
            t = idx / sample_rate
            freq = 523.25 if t < 0.4 else 659.25
            env = min(1.0, idx / 600.0) * max(0.0, 1.0 - (idx / num_frames) ** 2)
            sample = int(7000 * env * math.sin(2.0 * math.pi * freq * t))
            frames.extend(struct.pack("<h", sample))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


def build_whatsapp_share_payload(
    session: SessionSnapshot,
    receipt_url: str,
) -> dict[str, Any]:
    """Build DPDP-safe WhatsApp CSC readiness text and 1-tap wa.me share link."""
    p = session.profile
    eligible = _sorted_eligible(session)
    checklist = _collect_checklist(session)
    missing_docs = [
        d for d in checklist if not d.available and d.status_color != "green"
    ]

    applicant = _sanitize_last_mile_text(p.name or "") or "Citizen"
    loc_parts = [
        _sanitize_last_mile_text(part)
        for part in (p.state, p.district, p.block)
        if part and _sanitize_last_mile_text(part)
    ]
    location_line = " / ".join(loc_parts) if loc_parts else "India"
    ref_id = _sanitize_last_mile_text(
        session.submitted_application_id or "CSC-HANDOFF-PENDING"
    )

    lines = [
        "*VoiceJanSeva — CSC Readiness Summary*",
        f"Applicant: {applicant}",
        f"Location: {location_line}",
        f"Reference ID: {ref_id}",
        "",
        f"*Eligible Schemes ({len(eligible)}):*",
    ]
    if eligible:
        for s in eligible[:5]:
            lines.append(f"- {s.name_en} (INR {s.annual_benefit_inr:,}/yr)")
    else:
        lines.append("- Scheme matching in progress")

    lines.append("")
    lines.append(f"*Missing Documents to Bring to CSC ({len(missing_docs)}):*")
    if missing_docs:
        for d in missing_docs:
            lines.append(f"- {d.name_en}")
    else:
        lines.append("- All verified documents marked ready")

    lines.extend(
        [
            "",
            f"Live Verification & Audio Link: {receipt_url}",
            "DPDP Protected: Aadhaar & full bank details masked.",
        ]
    )

    whatsapp_text = _sanitize_last_mile_text("\n".join(lines))
    whatsapp_share_url = f"https://wa.me/?text={quote(whatsapp_text, safe='')}"
    return {
        "whatsapp_text": whatsapp_text,
        "whatsapp_share_url": whatsapp_share_url,
        "missing_docs_count": len(missing_docs),
    }


def render_csc_receipt_html(
    session: SessionSnapshot,
    audio_brief_url: str,
    pdf_url: str,
) -> str:
    """Render a self-contained mobile-first HTML5 verification receipt for QR scans at a CSC."""
    p = session.profile
    eligible = _sorted_eligible(session)
    checklist = _collect_checklist(session)

    safe_name = html.escape(_sanitize_last_mile_text(p.name or "To Be Filled") or "To Be Filled")
    safe_gender = html.escape((p.gender or "unknown").upper())
    safe_age = html.escape(f"{p.age} yrs" if p.age is not None else "N/A")
    loc_str = " / ".join(
        part for part in (p.state, p.district, p.block) if part
    ) or "N/A"
    safe_loc = html.escape(_sanitize_last_mile_text(loc_str))
    masked_acc = mask_bank_account(p.bank_account_masked) if p.bank_account_masked else "Not Provided"
    bank_summary = f"{_sanitize_last_mile_text(p.bank_name or 'Bank')} ({_sanitize_last_mile_text(p.ifsc or 'IFSC Pending')}) · {masked_acc}"
    safe_bank = html.escape(bank_summary)

    ref_id = _sanitize_last_mile_text(session.submitted_application_id or "CSC-HANDOFF-PENDING")
    safe_ref = html.escape(ref_id)
    live_status_badge = "SUBMITTED (PENDING VERIFICATION)" if session.submitted_application_id else "CSC HANDOFF READY"
    consent_badge = (
        f"GRANTED ({_sanitize_last_mile_text(session.consent_timestamp or 'Recorded')})"
        if session.consent_granted
        else "NOT GRANTED"
    )

    scheme_rows_html = ""
    for s in eligible:
        scheme_rows_html += (
            "<tr>"
            f"<td><strong>{html.escape(_sanitize_last_mile_text(s.name_en))}</strong><br>"
            f"<span class='muted'>{html.escape(_sanitize_last_mile_text(s.name_hi))}</span></td>"
            f"<td><span class='pill'>{html.escape(s.submission_mode)}</span></td>"
            f"<td class='num'>INR {s.annual_benefit_inr:,}/yr</td>"
            "</tr>"
        )
    if not scheme_rows_html:
        scheme_rows_html = "<tr><td colspan='3' class='muted'>No eligible schemes matched yet.</td></tr>"

    checklist_html = ""
    for item in checklist:
        is_green = item.available or item.status_color == "green"
        cls = "status-green" if is_green else "status-red"
        label = "VERIFIED" if is_green else "MISSING - BRING TO CSC"
        checklist_html += (
            "<li class='doc-row'>"
            f"<div><strong>{html.escape(_sanitize_last_mile_text(item.name_en))}</strong>"
            f"<div class='muted'>{html.escape(_sanitize_last_mile_text(item.name_hi))}</div></div>"
            f"<span class='doc-pill {cls}'>{label}</span>"
            "</li>"
        )
    if not checklist_html:
        checklist_html = (
            "<li class='doc-row'><div><strong>Aadhaar Card / Bank Passbook</strong></div>"
            "<span class='doc-pill status-red'>MISSING - BRING TO CSC</span></li>"
        )

    safe_audio_url = html.escape(audio_brief_url, quote=True)
    safe_pdf_url = html.escape(pdf_url, quote=True)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>VoiceJanSeva — Verified CSC Readiness Receipt</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; padding: 16px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #f1f5f9; color: #0f172a; line-height: 1.45;
    }}
    .wrap {{ max-width: 680px; margin: 0 auto; }}
    .card {{
      background: #ffffff; border: 1px solid #cbd5e1; border-radius: 14px;
      padding: 16px; margin-bottom: 14px; box-shadow: 0 1px 3px rgba(15, 23, 42, 0.06);
    }}
    .header {{
      background: linear-gradient(135deg, #1e1b4b, #0f172a);
      color: #ffffff; border: none;
    }}
    .badges {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }}
    .badge {{
      display: inline-block; font-size: 11px; font-weight: 700;
      padding: 4px 10px; border-radius: 999px;
      background: rgba(16, 185, 129, 0.2); color: #a7f3d0; border: 1px solid rgba(52, 211, 153, 0.45);
    }}
    .badge-ref {{
      background: rgba(249, 115, 22, 0.25); color: #fed7aa; border-color: rgba(251, 146, 60, 0.5);
    }}
    h1 {{ font-size: 18px; margin: 0; }}
    h2 {{ font-size: 14px; margin: 0 0 10px; color: #1e3a8a; text-transform: uppercase; letter-spacing: 0.03em; }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 10px; }}
    .kv {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 8px 10px; font-size: 13px; }}
    .kv label {{ display: block; font-size: 11px; color: #64748b; font-weight: 700; text-transform: uppercase; }}
    .audio-box {{ background: #eff6ff; border: 1px solid #bfdbfe; }}
    audio {{ width: 100%; margin-top: 8px; }}
    .btn {{
      display: inline-block; margin-top: 10px; padding: 9px 14px; border-radius: 8px;
      background: #1e3a8a; color: #fff; text-decoration: none; font-size: 13px; font-weight: 700;
    }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{ text-align: left; padding: 8px 6px; border-bottom: 1px solid #e2e8f0; vertical-align: top; }}
    th {{ font-size: 11px; color: #475569; text-transform: uppercase; }}
    .num {{ text-align: right; font-weight: 700; white-space: nowrap; }}
    .muted {{ font-size: 12px; color: #64748b; }}
    .pill {{ display: inline-block; font-size: 11px; padding: 2px 7px; border-radius: 6px; background: #e2e8f0; color: #334155; font-weight: 600; }}
    .doc-list {{ list-style: none; padding: 0; margin: 0; display: grid; gap: 8px; }}
    .doc-row {{ display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 8px 10px; border: 1px solid #e2e8f0; border-radius: 8px; }}
    .doc-pill {{ font-size: 11px; font-weight: 800; padding: 4px 8px; border-radius: 6px; white-space: nowrap; }}
    .status-green {{ background: #dcfce7; color: #166534; }}
    .status-red {{ background: #fee2e2; color: #991b1b; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card header">
      <h1>VoiceJanSeva — Verified CSC Readiness Receipt</h1>
      <div class="badges">
        <span class="badge">DPDP Consent: {html.escape(consent_badge)}</span>
        <span class="badge badge-ref">Ref: {safe_ref} · {live_status_badge}</span>
      </div>
    </div>

    <div class="card audio-box">
      <h2>Listen to Spoken Summary (ऑडियो सारांश सुनें)</h2>
      <div class="muted">Play vernacular audio brief for the citizen or CSC operator ({html.escape(session.language or "Hindi")}):</div>
      <audio controls preload="none" src="{safe_audio_url}">Your browser does not support HTML5 audio.</audio>
      <div><a class="btn" href="{safe_pdf_url}">Download Pre-filled PDF</a></div>
    </div>

    <div class="card">
      <h2>Citizen Summary (DPDP Masked)</h2>
      <div class="grid">
        <div class="kv"><label>Applicant Name</label>{safe_name}</div>
        <div class="kv"><label>Age / Gender</label>{safe_age} / {safe_gender}</div>
        <div class="kv"><label>State / District / Block</label>{safe_loc}</div>
        <div class="kv"><label>Bank &amp; IFSC (Masked)</label>{safe_bank}</div>
        <div class="kv"><label>eKYC Privacy Guard</label>[Aadhaar Redacted]</div>
        <div class="kv"><label>Total Potential Benefit</label>INR {session.eligibility.total_annual_benefit_inr:,}/yr</div>
      </div>
    </div>

    <div class="card">
      <h2>Eligible Schemes ({len(eligible)})</h2>
      <table>
        <thead><tr><th>Scheme</th><th>Channel</th><th class="num">Benefit</th></tr></thead>
        <tbody>{scheme_rows_html}</tbody>
      </table>
    </div>

    <div class="card">
      <h2>Document Readiness Checklist</h2>
      <ul class="doc-list">{checklist_html}</ul>
    </div>
  </div>
</body>
</html>"""
