"""Indic speech layer (Sarvam AI Saaras STT + Bulbul TTS) with Zero-Key Demo Fallback."""

from __future__ import annotations

import logging
import math
from pathlib import Path
import re
import struct
from typing import Literal
import wave

import httpx
from pydantic import BaseModel

from backend.config import BACKEND_DIR, Settings, get_settings

logger = logging.getLogger(__name__)

_SARVAM_ALLOWED_MIMES: frozenset[str] = frozenset(
    {
        "audio/mpeg",
        "audio/mp3",
        "audio/mpeg3",
        "audio/x-mpeg-3",
        "audio/x-mp3",
        "audio/wav",
        "audio/x-wav",
        "audio/wave",
        "audio/pcm_s16le",
        "audio/l16",
        "audio/raw",
        "application/octet-stream",
        "audio/aac",
        "audio/x-aac",
        "audio/aiff",
        "audio/x-aiff",
        "audio/ogg",
        "audio/opus",
        "audio/flac",
        "audio/x-flac",
        "audio/mp4",
        "audio/x-m4a",
        "audio/amr",
        "audio/x-ms-wma",
        "audio/webm",
        "video/webm",
    }
)

_MIME_ALIASES: dict[str, str] = {
    "video/webm": "audio/webm",
    "video/ogg": "audio/ogg",
    "video/mp4": "audio/mp4",
    "audio/m4a": "audio/x-m4a",
    "audio/x-opus": "audio/opus",
    "audio/vnd.wave": "audio/wav",
}

_EXT_TO_MIME: dict[str, str] = {
    ".webm": "audio/webm",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".wav": "audio/wav",
    ".mp3": "audio/mp3",
    ".mpeg": "audio/mpeg",
    ".m4a": "audio/x-m4a",
    ".mp4": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".amr": "audio/amr",
    ".wma": "audio/x-ms-wma",
    ".aiff": "audio/aiff",
}

LANGUAGE_TO_BCP47: dict[str, str] = {
    "Hindi": "hi-IN",
    "Rajasthani-Hindi": "hi-IN",
    "Bhojpuri-Hindi": "hi-IN",
    "Marathi": "mr-IN",
    "Tamil": "ta-IN",
    "Bengali": "bn-IN",
    "Telugu": "te-IN",
    "Gujarati": "gu-IN",
    "Kannada": "kn-IN",
    "Malayalam": "ml-IN",
    "Punjabi": "pa-IN",
    "Odia": "od-IN",
    "English": "en-IN",
}

BCP47_TO_LANGUAGE: dict[str, str] = {
    "hi-IN": "Hindi",
    "mr-IN": "Marathi",
    "ta-IN": "Tamil",
    "bn-IN": "Bengali",
    "te-IN": "Telugu",
    "gu-IN": "Gujarati",
    "kn-IN": "Kannada",
    "ml-IN": "Malayalam",
    "pa-IN": "Punjabi",
    "od-IN": "Odia",
    "or-IN": "Odia",
    "en-IN": "English",
}

AUTO_LANGUAGE_TOKENS: frozenset[str] = frozenset({"", "auto", "auto-detect", "unknown"})

SARVAM_STT_URL = "https://api.sarvam.ai/speech-to-text"
SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"
SARVAM_TRANSLATE_URL = "https://api.sarvam.ai/translate"
STATIC_DIR = BACKEND_DIR / "static"
FILLER_WAV_PATH = STATIC_DIR / "filler_checking.wav"

_ASCII_ONLY_PAT = re.compile(r"^[\x00-\x7F]+$")


def ensure_filler_audio(target_path: Path = FILLER_WAV_PATH) -> Path:
    """Create a lightweight bundled WAV notification clip if missing."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if target_path.exists() and target_path.stat().st_size > 100:
        return target_path

    sample_rate = 16000
    duration_sec = 0.55
    num_frames = int(sample_rate * duration_sec)
    freq_hz = 523.25  # Gentle C5 chime tone

    with wave.open(str(target_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for idx in range(num_frames):
            t = idx / sample_rate
            # Smooth fade-in and fade-out envelope
            env = min(1.0, idx / 800.0) * max(0.0, 1.0 - (idx / num_frames) ** 2)
            sample = int(8000 * env * math.sin(2.0 * math.pi * freq_hz * t))
            frames.extend(struct.pack("<h", sample))
        wf.writeframes(bytes(frames))

    return target_path


class TranscriptionResult(BaseModel):
    """Speech-to-text output from Sarvam AI, Browser Speech API, or Demo Fallback."""

    transcript: str
    language: str
    language_code: str
    stt_provider: Literal["sarvam_stt", "browser_stt", "demo_fallback"]
    is_whatsapp_note: bool = False
    used_fallback: bool = False
    error_detail: str | None = None


class TtsResult(BaseModel):
    """Text-to-speech output from Sarvam AI or browser fallback marker."""

    audio_b64: str | None = None
    audio_mime: str = "audio/wav"
    provider: Literal["sarvam_tts", "browser_tts_fallback"]
    text: str
    language: str
    language_code: str


class VoiceService:
    """Sarvam AI Saaras STT & Bulbul TTS wrapper with zero-crash offline fallback."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._translate_cache: dict[tuple[str, str, str], str] = {}
        ensure_filler_audio()

    @staticmethod
    def _split_translation_chunks(text: str, max_chars: int = 1800) -> list[str]:
        """Split long prompt text at sentence/pipe boundaries so Sarvam Translate stays within limits."""
        clean = (text or "").strip()
        if len(clean) <= max_chars:
            return [clean] if clean else []

        parts: list[str] = []
        current = ""
        for piece in re.split(r"(?<=[।.!?|])\s+", clean):
            if not piece:
                continue
            if len(current) + len(piece) + 1 <= max_chars:
                current = f"{current} {piece}".strip()
            else:
                if current:
                    parts.append(current)
                current = piece[:max_chars]
        if current:
            parts.append(current)
        return parts or [clean[:max_chars]]

    def translate_text(
        self,
        text: str,
        *,
        source_language_code: str,
        target_language_code: str,
    ) -> str:
        """Translate text between Indic languages and English via Sarvam AI Translate API."""
        clean = (text or "").strip()
        if (
            not clean
            or not self.settings.voice_live
            or source_language_code == target_language_code
        ):
            return text

        cache_key = (source_language_code, target_language_code, clean)
        if cache_key in self._translate_cache:
            return self._translate_cache[cache_key]

        headers = {
            "api-subscription-key": self.settings.sarvam_api_key.strip("\"' "),
            "Content-Type": "application/json",
        }
        translated_parts: list[str] = []
        for chunk in self._split_translation_chunks(clean, max_chars=1800):
            candidate_models = ["sarvam-translate:v1"]
            if len(chunk) <= 950:
                candidate_models.append("mayura:v1")

            chunk_result: str | None = None
            for model_name in candidate_models:
                try:
                    resp = httpx.post(
                        SARVAM_TRANSLATE_URL,
                        headers=headers,
                        json={
                            "input": chunk,
                            "source_language_code": source_language_code,
                            "target_language_code": target_language_code,
                            "model": model_name,
                        },
                        timeout=10.0,
                    )
                    if resp.status_code in (401, 403):
                        chunk_result = None
                        break
                    if resp.status_code == 200:
                        candidate_out = str(resp.json().get("translated_text", "")).strip()
                        if candidate_out:
                            chunk_result = candidate_out
                            break
                    else:
                        logger.warning(
                            "Sarvam Translate non-200 (%s) %s->%s: %s",
                            resp.status_code,
                            source_language_code,
                            target_language_code,
                            resp.text[:160],
                        )
                except Exception as exc:
                    logger.warning("Sarvam Translate error (%s): %s", model_name, exc)
                    continue

            if chunk_result is None:
                return text
            translated_parts.append(chunk_result)

        joined = " ".join(translated_parts).strip() or text
        if len(self._translate_cache) >= 512:
            self._translate_cache.clear()
        self._translate_cache[cache_key] = joined
        return joined

    def localize_from_hindi(self, hindi_text: str, *, target_language: str) -> str:
        """Translate Hindi assistant text to the citizen's selected language when non-Hindi."""
        target_code = self.resolve_language_code(target_language)
        if target_code == "hi-IN" or not (hindi_text or "").strip():
            return hindi_text
        return self.translate_text(
            hindi_text,
            source_language_code="hi-IN",
            target_language_code=target_code,
        )

    def inbound_to_hindi(self, user_text: str, *, source_language: str) -> str:
        """Translate PII-scrubbed regional Indic utterances to Hindi for deterministic FSM matching."""
        clean = (user_text or "").strip()
        src_code = self.resolve_language_code(source_language)
        if src_code == "hi-IN" or not clean or _ASCII_ONLY_PAT.match(clean):
            return user_text
        return self.translate_text(
            clean,
            source_language_code=src_code,
            target_language_code="hi-IN",
        )

    @staticmethod
    def is_auto_language(language: str | None) -> bool:
        """Return True when language is unset or set to automatic speech detection."""
        return (language or "").strip().lower() in AUTO_LANGUAGE_TOKENS

    @staticmethod
    def resolve_language_code(language: str) -> str:
        """Map UI dialect selector to a concrete BCP-47 Indic output language code."""
        if (language or "").strip().lower() in AUTO_LANGUAGE_TOKENS:
            return "hi-IN"
        return LANGUAGE_TO_BCP47.get(language, "hi-IN")

    @staticmethod
    def resolve_language_name(bcp47_or_name: str | None) -> str:
        """Convert Sarvam detected BCP-47 tag (e.g. 'ta-IN') back to canonical language name."""
        raw = (bcp47_or_name or "").strip()
        if raw in BCP47_TO_LANGUAGE:
            return BCP47_TO_LANGUAGE[raw]
        lower = raw.lower()
        for code, name in BCP47_TO_LANGUAGE.items():
            if code.lower() == lower or name.lower() == lower:
                return name
        if raw in LANGUAGE_TO_BCP47:
            return raw
        return "Hindi"

    @staticmethod
    def normalize_audio_mime(filename: str | None, content_type: str | None) -> str:
        """Strip codec parameters (e.g. ';codecs=opus') so Sarvam STT accepts browser audio."""
        base = (content_type or "").split(";", 1)[0].strip().lower()
        base = _MIME_ALIASES.get(base, base)
        ext = Path(filename or "").suffix.lower()
        if not base or base == "application/octet-stream" or base not in _SARVAM_ALLOWED_MIMES:
            return _EXT_TO_MIME.get(ext, "audio/wav")
        return base

    @staticmethod
    def _demo_transcript_for_upload(
        filename: str, is_whatsapp_note: bool
    ) -> str:
        """Provide deterministic demo speech transcript when SARVAM_API_KEY is absent."""
        lower = (filename or "").lower()
        if "preset2" in lower or "bihar" in lower or "farmer" in lower or "kisan" in lower:
            return "main Bihar se kisan hoon, umar 45 saal, mere paas 2 bigha khet hai, 4 hazar mahina kamai hai"
        if "preset3" in lower or "track" in lower or "status" in lower or "kamala" in lower:
            return "mera purana application status dekhna hai, mobile 9864012345 aur janm tarikh 15/06/1960"
        if is_whatsapp_note:
            return "kareeb 65 saal, vidhwa hoon, Assam Sonari se, beta 3 hazar mahina bhejta hai"
        return "kareeb 65 saal, vidhwa hoon, Assam Sonari se, beta 3 hazar mahina bhejta hai"

    def transcribe(
        self,
        audio_bytes: bytes,
        *,
        filename: str = "audio.wav",
        content_type: str = "audio/wav",
        language: str = "Hindi",
        is_whatsapp_note: bool = False,
        client_transcript: str = "",
    ) -> TranscriptionResult:
        """Transcribe live mic or WhatsApp voice notes via Sarvam STT or clean fallbacks."""
        is_auto = self.is_auto_language(language)
        lang_code = self.resolve_language_code(language)
        stt_lang_param = "unknown" if is_auto else lang_code
        fallback_lang_name = "Hindi" if is_auto else language
        browser_text = (client_transcript or "").strip()

        if not self.settings.voice_live or not audio_bytes:
            if browser_text and not is_whatsapp_note:
                return TranscriptionResult(
                    transcript=browser_text,
                    language=fallback_lang_name,
                    language_code=lang_code,
                    stt_provider="browser_stt",
                    is_whatsapp_note=is_whatsapp_note,
                    used_fallback=True,
                )
            return TranscriptionResult(
                transcript=self._demo_transcript_for_upload(filename, is_whatsapp_note),
                language=fallback_lang_name,
                language_code=lang_code,
                stt_provider="demo_fallback",
                is_whatsapp_note=is_whatsapp_note,
                used_fallback=True,
            )

        normalized_mime = self.normalize_audio_mime(filename, content_type)
        headers = {"api-subscription-key": self.settings.sarvam_api_key.strip("\"' ")}
        candidate_models = [self.settings.sarvam_stt_model]
        if "saaras:v3" not in candidate_models:
            candidate_models.append("saaras:v3")

        saw_http_200 = False
        last_error: str | None = None

        for model_name in candidate_models:
            try:
                files = {"file": (filename or "voice.wav", audio_bytes, normalized_mime)}
                data = {
                    "model": model_name,
                    "language_code": stt_lang_param,
                    "mode": "codemix",
                }
                resp = httpx.post(
                    SARVAM_STT_URL,
                    headers=headers,
                    files=files,
                    data=data,
                    timeout=12.0,
                )
                if resp.status_code in (401, 403):
                    last_error = f"HTTP {resp.status_code} invalid Sarvam API key"
                    logger.warning("Sarvam STT auth failed (%s) for model=%s", resp.status_code, model_name)
                    break
                if resp.status_code == 200:
                    saw_http_200 = True
                    payload = resp.json()
                    transcript = str(payload.get("transcript", "")).strip()
                    if transcript:
                        detected_code = str(payload.get("language_code") or "").strip()
                        if is_auto and detected_code and detected_code.lower() != "unknown":
                            resolved_lang = self.resolve_language_name(detected_code)
                            resolved_code = self.resolve_language_code(resolved_lang)
                        else:
                            resolved_lang = fallback_lang_name
                            resolved_code = lang_code
                        return TranscriptionResult(
                            transcript=transcript,
                            language=resolved_lang,
                            language_code=resolved_code,
                            stt_provider="sarvam_stt",
                            is_whatsapp_note=is_whatsapp_note,
                            used_fallback=False,
                        )
                    logger.info("Sarvam STT returned empty transcript for model=%s mime=%s", model_name, normalized_mime)
                else:
                    last_error = f"HTTP {resp.status_code}"
                    logger.warning(
                        "Sarvam STT non-200 (%s) for model=%s mime=%s: %s",
                        resp.status_code,
                        model_name,
                        normalized_mime,
                        resp.text[:200],
                    )
            except Exception as exc:
                last_error = str(exc)
                logger.warning("Sarvam STT exception for model=%s: %s", model_name, exc)
                continue

        if browser_text:
            return TranscriptionResult(
                transcript=browser_text,
                language=fallback_lang_name,
                language_code=lang_code,
                stt_provider="browser_stt",
                is_whatsapp_note=is_whatsapp_note,
                used_fallback=True,
            )

        if not is_whatsapp_note:
            detail = (
                "आपकी आवाज़ साफ़ सुनाई नहीं दी — कृपया Push to Talk दबाकर माइक के पास साफ़ बोलें, फिर Stop & Send दबाएं।"
                if saw_http_200
                else f"वॉइस पहचान सेवा उपलब्ध नहीं हुई ({last_error or 'network error'}) — कृपया दोबारा बोलें या नीचे लिखें।"
            )
            return TranscriptionResult(
                transcript="",
                language=fallback_lang_name,
                language_code=lang_code,
                stt_provider="sarvam_stt",
                is_whatsapp_note=False,
                used_fallback=False,
                error_detail=detail,
            )

        return TranscriptionResult(
            transcript=self._demo_transcript_for_upload(filename, is_whatsapp_note),
            language=fallback_lang_name,
            language_code=lang_code,
            stt_provider="demo_fallback",
            is_whatsapp_note=is_whatsapp_note,
            used_fallback=True,
        )

    def synthesize(
        self,
        text: str,
        *,
        language: str = "Hindi",
    ) -> TtsResult:
        """Synthesize natural Indic audio via Sarvam Bulbul TTS or return browser fallback."""
        lang_code = self.resolve_language_code(language)
        clean_text = (text or "").strip()

        if not self.settings.voice_live or not clean_text:
            return TtsResult(
                audio_b64=None,
                audio_mime="audio/wav",
                provider="browser_tts_fallback",
                text=clean_text,
                language=language,
                language_code=lang_code,
            )

        headers = {
            "api-subscription-key": self.settings.sarvam_api_key.strip("\"' "),
            "Content-Type": "application/json",
        }
        candidate_models = [self.settings.sarvam_tts_model]
        if "bulbul:v3" not in candidate_models:
            candidate_models.append("bulbul:v3")

        for model_name in candidate_models:
            try:
                resp = httpx.post(
                    SARVAM_TTS_URL,
                    headers=headers,
                    json={
                        "text": clean_text[:1500],
                        "target_language_code": lang_code,
                        "model": model_name,
                    },
                    timeout=10.0,
                )
                if resp.status_code in (401, 403):
                    break
                if resp.status_code == 200:
                    payload = resp.json()
                    audios = payload.get("audios") or []
                    if audios and isinstance(audios[0], str):
                        return TtsResult(
                            audio_b64=audios[0],
                            audio_mime="audio/wav",
                            provider="sarvam_tts",
                            text=clean_text,
                            language=language,
                            language_code=lang_code,
                        )
            except Exception:
                continue

        return TtsResult(
            audio_b64=None,
            audio_mime="audio/wav",
            provider="browser_tts_fallback",
            text=clean_text,
            language=language,
            language_code=lang_code,
        )
