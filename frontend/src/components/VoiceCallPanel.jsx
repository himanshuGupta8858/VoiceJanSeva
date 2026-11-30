import React, { useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  Download,
  FileAudio,
  Keyboard,
  Loader2,
  Mic,
  MicOff,
  PhoneCall,
  QrCode,
  RotateCcw,
  Send,
  Share2,
  ShieldCheck,
  Square,
  Volume2,
  VolumeX,
} from "lucide-react";
import { apiUrl, getLastMilePack } from "../api/client";
import { playFillerClip, useVoiceRecorder } from "../utils/audio";

const DIALECT_OPTIONS = [
  { value: "Auto", label: "Auto (Speak Any Language)" },
  { value: "Hindi", label: "Hindi" },
  { value: "Rajasthani-Hindi", label: "Rajasthani-Hindi" },
  { value: "Bhojpuri-Hindi", label: "Bhojpuri-Hindi" },
  { value: "Marathi", label: "Marathi" },
  { value: "Tamil", label: "Tamil" },
  { value: "Bengali", label: "Bengali" },
  { value: "Telugu", label: "Telugu" },
  { value: "Gujarati", label: "Gujarati" },
  { value: "Kannada", label: "Kannada" },
  { value: "Malayalam", label: "Malayalam" },
  { value: "Punjabi", label: "Punjabi" },
  { value: "Odia", label: "Odia" },
  { value: "English", label: "English" },
];

const SOURCE_LABELS = {
  voice: "Voice",
  whatsapp_audio: "WhatsApp Note",
  preset: "Preset",
  action: "Action",
  text: "Text",
};

export default function VoiceCallPanel({
  health,
  session,
  turnMeta,
  language,
  muted,
  isBusy,
  pdfDownloading,
  errorMessage,
  onLanguageChange,
  onToggleMute,
  onResetCall,
  onSendTextTurn,
  onSendActionTurn,
  onSendVoiceAudio,
  onReplayMessage,
  onDownloadPdf,
}) {
  const [inputMode, setInputMode] = useState("voice");
  const [draftText, setDraftText] = useState("");
  const [lastMilePack, setLastMilePack] = useState(null);
  const [audioBriefPlaying, setAudioBriefPlaying] = useState(false);
  const [audioBriefLoading, setAudioBriefLoading] = useState(false);
  const transcriptEndRef = useRef(null);
  const whatsappInputRef = useRef(null);
  const briefAudioRef = useRef(null);

  const handleRecorded = async (blob, filename, clientTranscript = "") => {
    playFillerClip(muted);
    await onSendVoiceAudio(blob, filename, false, clientTranscript);
  };

  const detectedLanguage =
    session?.language && session.language !== "Auto" ? session.language : "";
  const effectiveMicLanguage =
    language === "Auto" ? detectedLanguage || "Hindi" : language;

  const {
    supported: micSupported,
    isRecording,
    durationMs,
    micError,
    liveTranscript,
    startRecording,
    stopRecording,
  } = useVoiceRecorder({ onRecorded: handleRecorded, language: effectiveMicLanguage });

  const turns = session?.turns || [];
  const fsmState = session?.fsm_state || "CONSENT";
  const profile = session?.profile || {};
  const eligibleCount = session?.eligibility?.eligible?.length || 0;
  const submittedAppId =
    turnMeta?.submitted_application_id || session?.submitted_application_id;
  const readyForPdf = Boolean(
    turnMeta?.ready_for_pdf ||
      (fsmState === "SUBMISSION_AND_PDF" && eligibleCount > 0)
  );
  const isLive = health?.mode === "LIVE";

  useEffect(() => {
    transcriptEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [turns.length]);

  const stopBriefAudio = () => {
    if (briefAudioRef.current) {
      try {
        briefAudioRef.current.pause();
        briefAudioRef.current.currentTime = 0;
      } catch {
        // ignore audio reset error
      }
      briefAudioRef.current = null;
    }
    setAudioBriefPlaying(false);
    setAudioBriefLoading(false);
  };

  useEffect(() => {
    if (!readyForPdf || !session?.session_id) {
      setLastMilePack(null);
      stopBriefAudio();
      return;
    }
    let active = true;
    getLastMilePack(session.session_id)
      .then((pack) => {
        if (active) setLastMilePack(pack);
      })
      .catch(() => {
        if (active) setLastMilePack(null);
      });
    return () => {
      active = false;
    };
  }, [
    readyForPdf,
    session?.session_id,
    eligibleCount,
    submittedAppId,
    profile?.available_docs?.length,
  ]);

  useEffect(() => {
    return () => {
      stopBriefAudio();
    };
  }, []);

  const handleToggleAudioBrief = async () => {
    if (audioBriefPlaying) {
      stopBriefAudio();
      return;
    }
    if (!session?.session_id || audioBriefLoading) return;
    const srcPath =
      lastMilePack?.audio_brief_url ||
      `/api/sessions/${encodeURIComponent(session.session_id)}/audio-brief`;
    setAudioBriefLoading(true);
    try {
      const audio = new Audio(apiUrl(srcPath));
      briefAudioRef.current = audio;
      audio.onplaying = () => {
        setAudioBriefLoading(false);
        setAudioBriefPlaying(true);
      };
      audio.onended = () => {
        briefAudioRef.current = null;
        setAudioBriefPlaying(false);
      };
      audio.onerror = () => {
        briefAudioRef.current = null;
        setAudioBriefLoading(false);
        setAudioBriefPlaying(false);
      };
      await audio.play();
      setAudioBriefLoading(false);
      setAudioBriefPlaying(true);
    } catch {
      briefAudioRef.current = null;
      setAudioBriefLoading(false);
      setAudioBriefPlaying(false);
    }
  };

  const handleSubmitText = async (e) => {
    e.preventDefault();
    const trimmed = draftText.trim();
    if (!trimmed || isBusy) return;
    setDraftText("");
    await onSendTextTurn(trimmed);
  };

  const handleWhatsappUpload = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file || isBusy) return;
    playFillerClip(muted);
    await onSendVoiceAudio(file, file.name || "whatsapp_note.ogg", true);
  };

  const formatTimer = (ms) => {
    const secs = Math.floor(ms / 1000);
    const rem = Math.floor((ms % 1000) / 100);
    return `0:${String(secs).padStart(2, "0")}.${rem}`;
  };

  return (
    <section className="flex flex-col rounded-2xl border border-slate-200 bg-white shadow-sm overflow-hidden min-h-[700px] max-h-[860px]">
      {/* Top Civic Call Bar */}
      <div className="bg-gradient-to-r from-indigo-950 via-indigo-900 to-slate-900 px-4 py-3 text-white">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-orange-500 text-white shadow">
              <PhoneCall className="h-4.5 w-4.5" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-extrabold tracking-tight">
                  Citizen Voice Call Simulator
                </h2>
                <span
                  className={`rounded-full px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider ${
                    isLive
                      ? "bg-emerald-500/20 text-emerald-300 border border-emerald-400/40"
                      : "bg-amber-500/20 text-amber-200 border border-amber-400/40"
                  }`}
                >
                  {health?.mode_label || "DEMO MODE"}
                </span>
              </div>
              <p className="text-[11px] text-indigo-200">
                Session {session?.session_id ? session.session_id.slice(0, 8) : "..."} ·{" "}
                <span className="font-semibold text-white">{fsmState}</span> ·{" "}
                <span className="text-emerald-300 font-medium">
                  {language === "Auto"
                    ? detectedLanguage
                      ? `Auto (${detectedLanguage})`
                      : "Auto-Detect Mic"
                    : language}
                </span>
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <select
              aria-label="Language or Dialect"
              value={language}
              onChange={(e) => onLanguageChange(e.target.value)}
              className="rounded-lg border border-indigo-700 bg-indigo-900/80 px-2 py-1 text-xs font-semibold text-white focus:outline-none focus:ring-2 focus:ring-orange-400"
            >
              {DIALECT_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value} className="bg-slate-900 text-white">
                  {opt.label}
                </option>
              ))}
            </select>

            <button
              type="button"
              onClick={() =>
                setInputMode((m) => (m === "voice" ? "text" : "voice"))
              }
              title="Toggle Voice / Text emphasis"
              className="inline-flex items-center gap-1 rounded-lg border border-indigo-700 bg-indigo-900/70 px-2 py-1 text-xs font-semibold text-indigo-100 hover:bg-indigo-800"
            >
              {inputMode === "voice" ? (
                <>
                  <Keyboard className="h-3.5 w-3.5" />
                  <span className="hidden sm:inline">Text Mode</span>
                </>
              ) : (
                <>
                  <Mic className="h-3.5 w-3.5" />
                  <span className="hidden sm:inline">Voice Mode</span>
                </>
              )}
            </button>

            <button
              type="button"
              onClick={onToggleMute}
              title={muted ? "Unmute speech audio" : "Mute speech audio"}
              className="rounded-lg border border-indigo-700 bg-indigo-900/70 p-1.5 text-indigo-100 hover:bg-indigo-800"
            >
              {muted ? (
                <VolumeX className="h-3.5 w-3.5 text-rose-300" />
              ) : (
                <Volume2 className="h-3.5 w-3.5 text-emerald-300" />
              )}
            </button>

            <button
              type="button"
              disabled={isBusy}
              onClick={onResetCall}
              className="inline-flex items-center gap-1 rounded-lg bg-orange-600 px-2.5 py-1 text-xs font-bold text-white transition hover:bg-orange-500 disabled:opacity-50"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              <span>New Call</span>
            </button>
          </div>
        </div>
      </div>

      {/* Error Notice */}
      {(errorMessage || micError) && (
        <div className="border-b border-rose-200 bg-rose-50 px-4 py-2 text-xs font-medium text-rose-800">
          {errorMessage || micError}
        </div>
      )}

      {/* Bilingual Transcript Conversation Feed */}
      <div className="flex-1 space-y-3 overflow-y-auto bg-slate-50/70 p-4">
        {turns.map((turn, idx) => {
          const isCitizen = turn.speaker === "citizen";
          const mainText = turn.text_hi || turn.text_original;
          return (
            <div
              key={`${turn.id || idx}-${turn.turn_index}`}
              className={`flex ${isCitizen ? "justify-end" : "justify-start"}`}
            >
              <div
                className={`max-w-[88%] rounded-2xl px-3.5 py-2.5 shadow-sm ${
                  isCitizen
                    ? "rounded-br-sm bg-indigo-900 text-white"
                    : "rounded-bl-sm border border-slate-200 border-l-4 border-l-orange-500 bg-white text-slate-900"
                }`}
              >
                <div className="mb-1 flex items-center justify-between gap-3">
                  <span
                    className={`text-[10px] font-bold uppercase tracking-wider ${
                      isCitizen ? "text-indigo-200" : "text-orange-700"
                    }`}
                  >
                    {isCitizen ? "Citizen" : "VoiceJanSeva Assistant"}
                  </span>
                  <div className="flex items-center gap-1.5">
                    {isCitizen && (
                      <span className="rounded bg-indigo-800 px-1.5 py-0.5 text-[10px] font-semibold text-indigo-100">
                        {SOURCE_LABELS[turn.source_type] || turn.source_type}
                      </span>
                    )}
                    {!isCitizen && (
                      <button
                        type="button"
                        onClick={() => onReplayMessage(mainText)}
                        className="inline-flex items-center gap-1 rounded-md bg-orange-50 px-1.5 py-0.5 text-[10px] font-semibold text-orange-800 hover:bg-orange-100 border border-orange-200"
                      >
                        <Volume2 className="h-3 w-3" />
                        <span>Replay</span>
                      </button>
                    )}
                  </div>
                </div>

                <p className="text-sm font-medium leading-relaxed whitespace-pre-wrap">
                  {mainText}
                </p>

                {!isCitizen && turn.text_en && (
                  <p className="mt-1.5 border-t border-slate-100 pt-1 text-[11px] leading-snug text-slate-500">
                    <span className="font-semibold text-slate-600">EN:</span>{" "}
                    {turn.text_en}
                  </p>
                )}
              </div>
            </div>
          );
        })}

        {isBusy && (
          <div className="flex justify-start">
            <div className="inline-flex items-center gap-2 rounded-2xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-600 shadow-sm">
              <Loader2 className="h-3.5 w-3.5 animate-spin text-orange-600" />
              <span>Ek second, main check kar rahi hoon...</span>
            </div>
          </div>
        )}
        <div ref={transcriptEndRef} />
      </div>

      {/* Inline Contextual Action & Confirmation / Success Cards */}
      <div className="space-y-2 border-t border-slate-200 bg-white px-4 pt-3">
        {fsmState === "CONSENT" && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-200 bg-emerald-50/80 p-2.5">
            <span className="text-xs font-semibold text-emerald-950">
              DPDP Verbal Consent Required Before Data Collection
            </span>
            <button
              type="button"
              disabled={isBusy}
              onClick={() =>
                onSendActionTurn("Haan, shuru kijiye", "grant_consent")
              }
              className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-bold text-white shadow-sm hover:bg-emerald-700 disabled:opacity-50"
            >
              Haan, Shuru Karein (Grant Consent)
            </button>
          </div>
        )}

        {fsmState === "INTENT_ROUTING" && (
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={isBusy}
              onClick={() =>
                onSendTextTurn(
                  "kareeb 65 saal, vidhwa hoon, Assam Sonari se, beta 3 hazar mahina bhejta hai"
                )
              }
              className="rounded-lg border border-orange-200 bg-orange-50 px-3 py-1.5 text-xs font-semibold text-orange-900 hover:bg-orange-100 disabled:opacity-50"
            >
              Try Sample Hindi Intro (Assam Widow)
            </button>
            <button
              type="button"
              disabled={isBusy}
              onClick={() =>
                onSendActionTurn(
                  "mujhe apna purana application status dekhna hai",
                  "track_applications"
                )
              }
              className="rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-1.5 text-xs font-semibold text-indigo-900 hover:bg-indigo-100 disabled:opacity-50"
            >
              Track Existing Application
            </button>
          </div>
        )}

        {fsmState === "SCHEME_MATCHING" && eligibleCount > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-indigo-200 bg-indigo-50/70 p-2.5">
            <span className="text-xs font-semibold text-indigo-950">
              {eligibleCount} eligible scheme(s) matched. Ready for form filling / PDF.
            </span>
            <button
              type="button"
              disabled={isBusy}
              onClick={() =>
                onSendActionTurn("aage apply karo", "proceed_to_apply")
              }
              className="rounded-lg bg-indigo-700 px-3 py-1.5 text-xs font-bold text-white shadow-sm hover:bg-indigo-800 disabled:opacity-50"
            >
              Proceed to Application
            </button>
          </div>
        )}

        {fsmState === "FIELD_COLLECTION" &&
          (turnMeta?.requires_ekyc_otp ||
            turnMeta?.followup_field === "ekyc") && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-200 bg-amber-50 p-2.5">
              <div className="flex items-center gap-2 text-xs font-semibold text-amber-950">
                <ShieldCheck className="h-4 w-4 text-amber-700" />
                <span>
                  Simulated DigiLocker OTP Verification (stores [Aadhaar Redacted])
                </span>
              </div>
              <button
                type="button"
                disabled={isBusy}
                onClick={() =>
                  onSendActionTurn("OTP 482910 verify", "verify_ekyc")
                }
                className="rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-bold text-white shadow-sm hover:bg-amber-700 disabled:opacity-50"
              >
                Verify eKYC OTP
              </button>
            </div>
          )}

        {fsmState === "VERBAL_CONFIRMATION" && (
          <div className="rounded-xl border-2 border-orange-300 bg-orange-50/80 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-xs text-slate-800">
                <p className="font-bold text-orange-950">
                  Hard-Gated Verbal Confirmation Summary
                </p>
                <p className="mt-0.5 text-[11px] text-slate-700">
                  {profile.name} · DOB {profile.dob} · {profile.block},{" "}
                  {profile.village} · IFSC{" "}
                  <span className="font-mono font-semibold">{profile.ifsc}</span>{" "}
                  · Account{" "}
                  <span className="font-mono font-semibold">
                    {turnMeta?.bank_readback_chunks ||
                      profile.bank_account_masked}
                  </span>
                </p>
              </div>
              <button
                type="button"
                disabled={isBusy}
                onClick={() =>
                  onSendActionTurn("Haan, bhej dijiye", "confirm_submit")
                }
                className="rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-extrabold text-white shadow hover:bg-emerald-700 disabled:opacity-50"
              >
                Haan, Bhej Dijiye (Confirm &amp; Submit)
              </button>
            </div>
          </div>
        )}

        {(submittedAppId || readyForPdf) && (
          <div className="space-y-2.5 rounded-xl border border-emerald-300 bg-emerald-50 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <CheckCircle2 className="h-5 w-5 text-emerald-600 shrink-0" />
                <div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-xs font-extrabold text-emerald-950">
                      {submittedAppId
                        ? "SewaSetu Application Submitted"
                        : "Pre-Filled CSC Handoff Ready"}
                    </span>
                    {submittedAppId && (
                      <span className="rounded-md bg-emerald-700 px-2 py-0.5 font-mono text-[11px] font-bold text-white">
                        {submittedAppId}
                      </span>
                    )}
                  </div>
                  <p className="text-[11px] text-emerald-800">
                    Includes color-coded Document Readiness Checklist &amp; masked PII
                  </p>
                </div>
              </div>

              {readyForPdf && (
                <button
                  type="button"
                  disabled={pdfDownloading}
                  onClick={onDownloadPdf}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-900 px-3.5 py-2 text-xs font-bold text-white shadow-sm transition hover:bg-indigo-800 disabled:opacity-60"
                >
                  {pdfDownloading ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Download className="h-3.5 w-3.5" />
                  )}
                  <span>Download Pre-filled CSC PDF</span>
                </button>
              )}
            </div>

            {readyForPdf && lastMilePack && (
              <div className="border-t border-emerald-200/80 pt-2">
                <div className="mb-1.5 flex items-center justify-between gap-2">
                  <span className="text-[11px] font-bold uppercase tracking-wider text-emerald-900">
                    Zero-Literacy Last-Mile Pack
                  </span>
                  <span className="text-[10px] font-medium text-emerald-800">
                    Vernacular Voice · WhatsApp · QR Receipt
                  </span>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    disabled={audioBriefLoading}
                    onClick={handleToggleAudioBrief}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-orange-600 px-2.5 py-1.5 text-xs font-bold text-white shadow-sm transition hover:bg-orange-700 disabled:opacity-60"
                  >
                    {audioBriefLoading ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : audioBriefPlaying ? (
                      <Square className="h-3 w-3 fill-current" />
                    ) : (
                      <Volume2 className="h-3.5 w-3.5" />
                    )}
                    <span>
                      {audioBriefPlaying
                        ? "Stop Audio Brief"
                        : "Play Audio Brief (ऑडियो सारांश सुनें)"}
                    </span>
                  </button>

                  <a
                    href={apiUrl(lastMilePack.audio_brief_download_url)}
                    download
                    className="inline-flex items-center gap-1 rounded-lg border border-orange-300 bg-white px-2.5 py-1.5 text-xs font-semibold text-orange-900 transition hover:bg-orange-50"
                  >
                    <Download className="h-3.5 w-3.5" />
                    <span>Download Audio</span>
                  </a>

                  <a
                    href={lastMilePack.whatsapp_share_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-2.5 py-1.5 text-xs font-bold text-white shadow-sm transition hover:bg-emerald-700"
                  >
                    <Share2 className="h-3.5 w-3.5" />
                    <span>Share to CSC on WhatsApp</span>
                  </a>

                  <a
                    href={apiUrl(
                      `/api/sessions/${encodeURIComponent(
                        session.session_id
                      )}/csc-receipt`
                    )}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-200 bg-white px-2.5 py-1.5 text-xs font-bold text-indigo-900 transition hover:bg-indigo-50"
                  >
                    <QrCode className="h-3.5 w-3.5" />
                    <span>Open QR CSC Receipt</span>
                  </a>
                </div>
              </div>
            )}
          </div>
        )}
      </div>

      {/* Push-to-Talk Microphone, WhatsApp Voice Note Upload & Text Fallback */}
      <div className="space-y-2.5 bg-white px-4 py-3">
        {isRecording && (
          <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-1.5 text-xs text-rose-900">
            <span className="font-bold">Sun rahi hoon ({formatTimer(durationMs)}): </span>
            <span>
              {liveTranscript
                ? `“${liveTranscript}”`
                : "Bolein, phir 'Stop & Send' button dabayein..."}
            </span>
          </div>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={isBusy}
            onClick={isRecording ? stopRecording : startRecording}
            className={`relative flex flex-1 min-w-[200px] items-center justify-center gap-2.5 rounded-xl px-4 py-3 text-sm font-extrabold text-white shadow transition ${
              isRecording
                ? "bg-rose-600 hover:bg-rose-700 ring-4 ring-rose-200"
                : "bg-gradient-to-r from-orange-600 to-amber-600 hover:from-orange-500 hover:to-amber-500"
            } disabled:opacity-50`}
          >
            {isRecording ? (
              <>
                <MicOff className="h-5 w-5" />
                <span>Stop &amp; Send ({formatTimer(durationMs)})</span>
                <span className="ml-1 flex items-end gap-0.5 h-4">
                  {[0, 120, 240, 80].map((delay, i) => (
                    <span
                      key={i}
                      style={{ animationDelay: `${delay}ms` }}
                      className="voice-bar w-1 h-4 rounded-full bg-white/90"
                    />
                  ))}
                </span>
              </>
            ) : (
              <>
                <Mic className="h-5 w-5" />
                <span>
                  {micSupported
                    ? "Push to Talk (Bolein)"
                    : "Mic Unavailable — Use Upload / Text"}
                </span>
              </>
            )}
          </button>

          <input
            ref={whatsappInputRef}
            type="file"
            accept=".ogg,.mp3,.wav,.webm,.m4a,audio/*"
            onChange={handleWhatsappUpload}
            className="hidden"
          />
          <button
            type="button"
            disabled={isBusy || isRecording}
            onClick={() => whatsappInputRef.current?.click()}
            className="inline-flex items-center gap-1.5 rounded-xl border border-emerald-300 bg-emerald-50 px-3.5 py-3 text-xs font-bold text-emerald-900 transition hover:bg-emerald-100 disabled:opacity-50"
          >
            <FileAudio className="h-4 w-4 text-emerald-700" />
            <span>Upload WhatsApp Voice Note</span>
          </button>
        </div>

        <form onSubmit={handleSubmitText} className="flex items-center gap-2">
          <input
            type="text"
            value={draftText}
            onChange={(e) => setDraftText(e.target.value)}
            placeholder={
              inputMode === "text"
                ? language === "Auto"
                  ? "Apni bhasha mein bolein ya jawab likhein..."
                  : `Apni bhasha (${language}) ya Hinglish mein jawab likhein...`
                : language === "Auto"
                ? "Just speak in any language, or type here..."
                : `Text simulation fallback (${language} / Hinglish)...`
            }
            disabled={isBusy}
            className="flex-1 rounded-xl border border-slate-300 bg-slate-50 px-3.5 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-indigo-500 focus:bg-white focus:outline-none focus:ring-2 focus:ring-indigo-200"
          />
          <button
            type="submit"
            disabled={isBusy || !draftText.trim()}
            className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-900 px-4 py-2 text-xs font-bold text-white transition hover:bg-indigo-800 disabled:opacity-40"
          >
            <Send className="h-3.5 w-3.5" />
            <span>Send</span>
          </button>
        </form>
      </div>
    </section>
  );
}
