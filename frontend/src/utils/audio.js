import { useCallback, useEffect, useRef, useState } from "react";
import { apiUrl } from "../api/client";

export const LANGUAGE_TO_BCP47 = {
  Auto: "hi-IN",
  "Auto-Detect": "hi-IN",
  Hindi: "hi-IN",
  "Rajasthani-Hindi": "hi-IN",
  "Bhojpuri-Hindi": "hi-IN",
  Marathi: "mr-IN",
  Tamil: "ta-IN",
  Bengali: "bn-IN",
  Telugu: "te-IN",
  Gujarati: "gu-IN",
  Kannada: "kn-IN",
  Malayalam: "ml-IN",
  Punjabi: "pa-IN",
  Odia: "or-IN",
  English: "en-IN",
};

let activeAudioEl = null;

export function stopAllAudio() {
  if (activeAudioEl) {
    try {
      activeAudioEl.pause();
      activeAudioEl.currentTime = 0;
    } catch {
      // ignore
    }
    activeAudioEl = null;
  }
  if (typeof window !== "undefined" && "speechSynthesis" in window) {
    try {
      window.speechSynthesis.cancel();
    } catch {
      // ignore
    }
  }
}

export function playFillerClip(muted = false) {
  if (muted) return;
  try {
    const audio = new Audio(apiUrl("/api/audio/filler"));
    audio.volume = 0.65;
    audio.play().catch(() => {});
  } catch {
    // non-blocking perceived-latency cue
  }
}

export function speakWithBrowserTts(text, language = "Hindi") {
  if (
    typeof window === "undefined" ||
    !("speechSynthesis" in window) ||
    !text
  ) {
    return false;
  }
  try {
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(text);
    const bcp47 = LANGUAGE_TO_BCP47[language] || "hi-IN";
    utterance.lang = bcp47;
    utterance.rate = 0.98;
    utterance.pitch = 1.0;

    const voices = window.speechSynthesis.getVoices() || [];
    const exactVoice = voices.find(
      (v) => v.lang && v.lang.toLowerCase() === bcp47.toLowerCase()
    );
    const familyVoice = voices.find(
      (v) =>
        v.lang &&
        v.lang.toLowerCase().startsWith(bcp47.slice(0, 2).toLowerCase())
    );
    if (exactVoice || familyVoice) {
      utterance.voice = exactVoice || familyVoice;
    }

    window.speechSynthesis.speak(utterance);
    return true;
  } catch {
    return false;
  }
}

export async function playAssistantSpeech({
  audioB64,
  audioMime = "audio/wav",
  ttsProvider = "browser_tts_fallback",
  text = "",
  language = "Hindi",
  muted = false,
}) {
  if (muted || !text) return;
  stopAllAudio();

  if (audioB64 && ttsProvider !== "browser_tts_fallback") {
    try {
      const audio = new Audio(`data:${audioMime};base64,${audioB64}`);
      activeAudioEl = audio;
      await audio.play();
      return;
    } catch {
      // fall through to Web Speech API fallback
    }
  }
  speakWithBrowserTts(text, language);
}

export function useVoiceRecorder({ onRecorded, language = "Hindi" }) {
  const [isRecording, setIsRecording] = useState(false);
  const [durationMs, setDurationMs] = useState(0);
  const [micError, setMicError] = useState("");
  const [liveTranscript, setLiveTranscript] = useState("");
  const mediaRecorderRef = useRef(null);
  const streamRef = useRef(null);
  const recognitionRef = useRef(null);
  const onRecordedRef = useRef(onRecorded);
  const transcriptRef = useRef("");
  const chunksRef = useRef([]);
  const timerRef = useRef(null);
  const startTsRef = useRef(0);

  useEffect(() => {
    onRecordedRef.current = onRecorded;
  }, [onRecorded]);

  const supported =
    typeof navigator !== "undefined" &&
    Boolean(navigator.mediaDevices?.getUserMedia) &&
    typeof MediaRecorder !== "undefined";

  const stopRecognition = useCallback(() => {
    const recog = recognitionRef.current;
    if (recog) {
      recognitionRef.current = null;
      try {
        recog.onresult = null;
        recog.onerror = null;
        recog.onend = null;
        recog.stop();
      } catch {
        // ignore browser SpeechRecognition stop quirks
      }
    }
  }, []);

  const cleanupStream = useCallback(() => {
    stopRecognition();
    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((track) => track.stop());
      streamRef.current = null;
    }
  }, [stopRecognition]);

  useEffect(() => cleanupStream, [cleanupStream]);

  const startRecording = useCallback(async () => {
    setMicError("");
    setLiveTranscript("");
    transcriptRef.current = "";
    if (!supported) {
      setMicError(
        "Microphone capture unavailable in this browser. Use WhatsApp upload or Text mode."
      );
      return;
    }
    try {
      stopAllAudio();
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;

      const SpeechRec =
        typeof window !== "undefined"
          ? window.SpeechRecognition || window.webkitSpeechRecognition
          : null;
      if (SpeechRec) {
        try {
          const recognition = new SpeechRec();
          recognition.lang = LANGUAGE_TO_BCP47[language] || "hi-IN";
          recognition.continuous = true;
          recognition.interimResults = true;
          let finalText = "";
          recognition.onresult = (event) => {
            let interimText = "";
            for (let i = event.resultIndex; i < event.results.length; i += 1) {
              const phrase = event.results[i][0]?.transcript || "";
              if (event.results[i].isFinal) {
                finalText = `${finalText} ${phrase}`.trim();
              } else {
                interimText = `${interimText} ${phrase}`.trim();
              }
            }
            const combined = `${finalText} ${interimText}`.trim();
            transcriptRef.current = combined;
            setLiveTranscript(combined);
          };
          recognition.onerror = () => {
            // Keep MediaRecorder running even if SpeechRecognition errors/offline
          };
          recognition.start();
          recognitionRef.current = recognition;
        } catch {
          recognitionRef.current = null;
        }
      }

      const mimeCandidates = [
        "audio/webm;codecs=opus",
        "audio/webm",
        "audio/ogg;codecs=opus",
        "audio/mp4",
      ];
      const chosenMime =
        mimeCandidates.find((m) => MediaRecorder.isTypeSupported(m)) || "";

      const recorder = chosenMime
        ? new MediaRecorder(stream, { mimeType: chosenMime })
        : new MediaRecorder(stream);

      chunksRef.current = [];
      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) {
          chunksRef.current.push(ev.data);
        }
      };
      recorder.onstop = () => {
        const capturedTranscript = transcriptRef.current.trim();
        cleanupStream();
        setIsRecording(false);
        setDurationMs(0);
        const rawType = recorder.mimeType || chosenMime || "audio/webm";
        const baseType = rawType.split(";")[0].trim().toLowerCase() || "audio/webm";
        const cleanType =
          baseType === "video/webm"
            ? "audio/webm"
            : baseType === "video/ogg"
            ? "audio/ogg"
            : baseType;
        const ext = cleanType.includes("ogg")
          ? "ogg"
          : cleanType.includes("mp4")
          ? "mp4"
          : "webm";
        const blob = new Blob(chunksRef.current, { type: cleanType });
        if (blob.size > 0 && onRecordedRef.current) {
          onRecordedRef.current(blob, `mic_recording.${ext}`, capturedTranscript);
        } else {
          setMicError("Recording too short. Click Push to Talk, speak clearly, then click Stop & Send.");
        }
      };

      mediaRecorderRef.current = recorder;
      startTsRef.current = Date.now();
      setDurationMs(0);
      setIsRecording(true);
      recorder.start(150);

      timerRef.current = setInterval(() => {
        setDurationMs(Date.now() - startTsRef.current);
      }, 120);
    } catch (err) {
      cleanupStream();
      setIsRecording(false);
      setMicError(
        err?.message ||
          "Microphone access denied. Please allow mic permissions or use Text / WhatsApp upload."
      );
    }
  }, [cleanupStream, language, supported]);

  const stopRecording = useCallback(() => {
    stopRecognition();
    const rec = mediaRecorderRef.current;
    if (rec && rec.state !== "inactive") {
      rec.stop();
    } else {
      cleanupStream();
      setIsRecording(false);
    }
  }, [cleanupStream, stopRecognition]);

  return {
    supported,
    isRecording,
    durationMs,
    micError,
    liveTranscript,
    startRecording,
    stopRecording,
  };
}
