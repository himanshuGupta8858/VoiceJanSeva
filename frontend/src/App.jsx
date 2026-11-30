import React, { useCallback, useEffect, useRef, useState } from "react";
import { ShieldCheck } from "lucide-react";
import {
  createSession,
  downloadCscPdf,
  getHealth,
  getOfficerPending,
  getOfficerStats,
  getPresets,
  requestTts,
  sendTurn,
  sendVoiceTurn,
} from "./api/client";
import DemoPresets from "./components/DemoPresets";
import VoiceCallPanel from "./components/VoiceCallPanel";
import TelemetryPanel from "./components/TelemetryPanel";
import { playAssistantSpeech, stopAllAudio } from "./utils/audio";

export default function App() {
  const [health, setHealth] = useState(null);
  const [presets, setPresets] = useState([]);
  const [session, setSession] = useState(null);
  const [turnMeta, setTurnMeta] = useState(null);
  const [language, setLanguage] = useState("Auto");
  const [muted, setMuted] = useState(false);
  const [isBusy, setIsBusy] = useState(false);
  const [pdfDownloading, setPdfDownloading] = useState(false);
  const [errorMessage, setErrorMessage] = useState("");

  // Officer review queue telemetry
  const [officerPending, setOfficerPending] = useState(null);
  const [officerStats, setOfficerStats] = useState(null);
  const [officerLoading, setOfficerLoading] = useState(false);

  // Preset runner state
  const [activePreset, setActivePreset] = useState(null);
  const [presetTurnIndex, setPresetTurnIndex] = useState(0);
  const [isAutoPlaying, setIsAutoPlaying] = useState(false);

  const sessionIdRef = useRef(null);
  const mutedRef = useRef(false);
  const languageRef = useRef("Auto");
  const autoPlayCancelRef = useRef(false);

  useEffect(() => {
    mutedRef.current = muted;
  }, [muted]);

  useEffect(() => {
    languageRef.current = language;
  }, [language]);

  const refreshOfficerQueue = useCallback(async () => {
    setOfficerLoading(true);
    try {
      const [pendingRes, statsRes] = await Promise.all([
        getOfficerPending("", 50, 0),
        getOfficerStats(""),
      ]);
      setOfficerPending(pendingRes);
      setOfficerStats(statsRes);
    } catch {
      // non-fatal telemetry fetch
    } finally {
      setOfficerLoading(false);
    }
  }, []);

  const applyTurnResponse = useCallback(
    async (resp, { speak = true } = {}) => {
      if (!resp?.session) return;
      sessionIdRef.current = resp.session.session_id;
      setSession(resp.session);
      setTurnMeta(resp);

      if (resp.submitted_application_id || resp.mcp_traces_added?.length > 0) {
        refreshOfficerQueue();
      }

      if (speak && resp.assistant_message?.text_hi) {
        await playAssistantSpeech({
          audioB64: resp.audio_b64,
          audioMime: resp.audio_mime,
          ttsProvider: resp.tts_provider,
          text: resp.assistant_message.text_hi,
          language: resp.session.language || languageRef.current,
          muted: mutedRef.current,
        });
      }
    },
    [refreshOfficerQueue]
  );

  const startFreshSession = useCallback(
    async (lang = "Hindi", presetId = null, speakOpening = false) => {
      stopAllAudio();
      setErrorMessage("");
      setIsBusy(true);
      try {
        const res = await createSession(lang, presetId);
        await applyTurnResponse(res, { speak: speakOpening });
        return res;
      } catch (err) {
        setErrorMessage(err?.message || "Failed to start backend session");
        return null;
      } finally {
        setIsBusy(false);
      }
    },
    [applyTurnResponse]
  );

  useEffect(() => {
    let mounted = true;
    (async () => {
      try {
        const [h, p] = await Promise.all([getHealth(), getPresets()]);
        if (!mounted) return;
        setHealth(h);
        setPresets(p);
      } catch (err) {
        if (mounted) {
          setErrorMessage(
            err?.message ||
              "Cannot reach FastAPI backend on /api/health. Start uvicorn on port 8000."
          );
        }
      }
      if (mounted) {
        await Promise.all([startFreshSession("Auto", null, false), refreshOfficerQueue()]);
      }
    })();

    return () => {
      mounted = false;
      autoPlayCancelRef.current = true;
      stopAllAudio();
    };
  }, [refreshOfficerQueue, startFreshSession]);

  const handleLanguageChange = async (newLang) => {
    setLanguage(newLang);
    if (!sessionIdRef.current || newLang === "Auto") return;
    const hasCitizenTurns = Boolean(
      (session?.turns || []).some((t) => t.speaker === "citizen")
    );
    if (session?.fsm_state === "CONSENT" && !hasCitizenTurns) {
      await startFreshSession(newLang, null, true);
      return;
    }
    setErrorMessage("");
    setIsBusy(true);
    try {
      const res = await sendTurn(sessionIdRef.current, {
        text: "",
        action: "set_language",
        language: newLang,
        source_type: "action",
      });
      await applyTurnResponse(res, { speak: true });
    } catch (err) {
      setErrorMessage(err?.message || "Language switch failed");
    } finally {
      setIsBusy(false);
    }
  };

  const handleToggleMute = () => {
    setMuted((prev) => {
      const next = !prev;
      if (next) stopAllAudio();
      return next;
    });
  };

  const handleResetCall = async () => {
    autoPlayCancelRef.current = true;
    setIsAutoPlaying(false);
    setActivePreset(null);
    setPresetTurnIndex(0);
    await startFreshSession(language, null, false);
  };

  const executeTurn = useCallback(
    async ({ text = "", action = null, source_type = "text" }) => {
      const sid = sessionIdRef.current;
      if (!sid) return null;
      setErrorMessage("");
      setIsBusy(true);
      try {
        const res = await sendTurn(sid, {
          text,
          action,
          language: languageRef.current === "Auto" ? undefined : languageRef.current,
          source_type,
        });
        await applyTurnResponse(res, { speak: true });
        return res;
      } catch (err) {
        setErrorMessage(err?.message || "Failed to process turn");
        return null;
      } finally {
        setIsBusy(false);
      }
    },
    [applyTurnResponse]
  );

  const handleSendVoiceAudio = async (
    blob,
    filename,
    isWhatsappNote,
    clientTranscript = ""
  ) => {
    const sid = sessionIdRef.current;
    if (!sid) return;
    setErrorMessage("");
    setIsBusy(true);
    try {
      const voiceRes = await sendVoiceTurn(
        sid,
        blob,
        filename,
        languageRef.current,
        isWhatsappNote,
        clientTranscript
      );
      if (voiceRes?.turn_response) {
        await applyTurnResponse(voiceRes.turn_response, { speak: true });
      }
    } catch (err) {
      setErrorMessage(err?.message || "Voice upload processing failed");
    } finally {
      setIsBusy(false);
    }
  };

  const handleReplayMessage = async (text) => {
    const sid = sessionIdRef.current;
    if (!sid || !text) return;
    const replayLang =
      session?.language && session.language !== "Auto"
        ? session.language
        : languageRef.current === "Auto"
        ? "Hindi"
        : languageRef.current;
    try {
      const tts = await requestTts(sid, text, replayLang);
      await playAssistantSpeech({
        audioB64: tts.audio_b64,
        audioMime: tts.audio_mime,
        ttsProvider: tts.provider,
        text,
        language: replayLang,
        muted: false,
      });
    } catch {
      await playAssistantSpeech({
        audioB64: null,
        ttsProvider: "browser_tts_fallback",
        text,
        language: replayLang,
        muted: false,
      });
    }
  };

  const handleDownloadPdf = async () => {
    const sid = sessionIdRef.current;
    if (!sid) return;
    setErrorMessage("");
    setPdfDownloading(true);
    try {
      await downloadCscPdf(sid);
    } catch (err) {
      setErrorMessage(err?.message || "Could not download CSC PDF");
    } finally {
      setPdfDownloading(false);
    }
  };

  // Preset orchestration
  const handleSelectPreset = async (preset) => {
    autoPlayCancelRef.current = true;
    setIsAutoPlaying(false);
    const targetLang = preset.language || "Hindi";
    setLanguage(targetLang);
    setActivePreset(preset);
    setPresetTurnIndex(0);
    await startFreshSession(targetLang, preset.id, false);
  };

  const handleSendNextPresetTurn = async () => {
    if (!activePreset || presetTurnIndex >= activePreset.turns.length || isBusy) {
      return;
    }
    const step = activePreset.turns[presetTurnIndex];
    const res = await executeTurn({
      text: step.text,
      action: step.action || null,
      source_type: "preset",
    });
    if (res) {
      setPresetTurnIndex((i) => i + 1);
    }
  };

  const handleToggleAutoPlay = async () => {
    if (isAutoPlaying) {
      autoPlayCancelRef.current = true;
      setIsAutoPlaying(false);
      return;
    }
    if (!activePreset) return;

    autoPlayCancelRef.current = false;
    setIsAutoPlaying(true);

    let idx = presetTurnIndex;
    while (
      idx < activePreset.turns.length &&
      !autoPlayCancelRef.current
    ) {
      const step = activePreset.turns[idx];
      const res = await executeTurn({
        text: step.text,
        action: step.action || null,
        source_type: "preset",
      });
      if (!res || autoPlayCancelRef.current) break;
      idx += 1;
      setPresetTurnIndex(idx);
      if (idx < activePreset.turns.length) {
        await new Promise((r) => setTimeout(r, 650));
      }
    }

    setIsAutoPlaying(false);
  };

  const handleQuickTrack = async () => {
    const trackPreset = presets.find((p) => p.id === "preset_track_kamala");
    if (trackPreset) {
      await handleSelectPreset(trackPreset);
      return;
    }
    await executeTurn({
      text: "mujhe apna purana application status dekhna hai",
      action: "track_applications",
      source_type: "action",
    });
  };

  return (
    <div className="min-h-screen bg-slate-100 text-slate-900">
      {/* Subtle Tricolor Top Accent */}
      <div className="h-1 w-full bg-gradient-to-r from-orange-500 via-white to-emerald-600" />

      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-indigo-950 text-orange-400 shadow-sm font-extrabold text-lg">
              VJ
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-lg font-extrabold tracking-tight text-indigo-950">
                  VoiceJanSeva
                </h1>
                <span className="rounded-md bg-orange-50 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-orange-800 border border-orange-200">
                  Citizen Voice + Judge Proof
                </span>
              </div>
              <p className="text-xs text-slate-500">
                Voice-First Indian Welfare Eligibility Engine · SewaSetu MCP · Pre-Filled CSC PDF
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 font-semibold text-slate-700">
              <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
              <span>{health?.schemes_count ?? 24} Curated Schemes</span>
            </span>
            {health?.subsystems && (
              <div className="hidden md:flex items-center gap-1.5">
                {[
                  ["NLU", health.subsystems.llm_live],
                  ["Sarvam", health.subsystems.voice_live],
                  ["Citizen MCP", health.subsystems.mcp_live],
                  ["Officer MCP", health.subsystems.officer_mcp_live],
                ].map(([label, live]) => (
                  <span
                    key={label}
                    className={`rounded-full px-2 py-0.5 text-[10px] font-bold border ${
                      live
                        ? "bg-emerald-50 text-emerald-800 border-emerald-200"
                        : "bg-slate-100 text-slate-600 border-slate-200"
                    }`}
                  >
                    {label}: {live ? "LIVE" : "SIM"}
                  </span>
                ))}
              </div>
            )}
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-[1440px] space-y-4 px-4 py-4 sm:px-6">
        <DemoPresets
          presets={presets}
          activePreset={activePreset}
          presetTurnIndex={presetTurnIndex}
          isAutoPlaying={isAutoPlaying}
          isBusy={isBusy}
          onSelectPreset={handleSelectPreset}
          onSendNextPresetTurn={handleSendNextPresetTurn}
          onToggleAutoPlay={handleToggleAutoPlay}
          onExitPreset={() => {
            autoPlayCancelRef.current = true;
            setIsAutoPlaying(false);
            setActivePreset(null);
          }}
          onQuickTrack={handleQuickTrack}
        />

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          <div className="lg:col-span-5">
            <VoiceCallPanel
              health={health}
              session={session}
              turnMeta={turnMeta}
              language={language}
              muted={muted}
              isBusy={isBusy}
              pdfDownloading={pdfDownloading}
              errorMessage={errorMessage}
              onLanguageChange={handleLanguageChange}
              onToggleMute={handleToggleMute}
              onResetCall={handleResetCall}
              onSendTextTurn={(text) =>
                executeTurn({ text, source_type: "text" })
              }
              onSendActionTurn={(text, action) =>
                executeTurn({ text, action, source_type: "action" })
              }
              onSendVoiceAudio={handleSendVoiceAudio}
              onReplayMessage={handleReplayMessage}
              onDownloadPdf={handleDownloadPdf}
            />
          </div>

          <div className="lg:col-span-7">
            <TelemetryPanel
              session={session}
              officerPending={officerPending}
              officerStats={officerStats}
              officerLoading={officerLoading}
              onRefreshOfficer={refreshOfficerQueue}
            />
          </div>
        </div>
      </main>
    </div>
  );
}
