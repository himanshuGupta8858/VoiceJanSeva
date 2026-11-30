/**
 * Typed REST client aligned verbatim with backend/main.py FastAPI routes.
 */

const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/+$/, "");

export function apiUrl(path) {
  const cleanPath = path.startsWith("/") ? path : `/${path}`;
  return `${API_BASE}${cleanPath}`;
}

async function requestJson(path, options = {}) {
  const response = await fetch(apiUrl(path), options);
  const contentType = response.headers.get("content-type") || "";
  const isJson = contentType.includes("application/json");
  const body = isJson ? await response.json() : await response.text();

  if (!response.ok) {
    const detail =
      typeof body === "object" && body !== null
        ? body.detail || JSON.stringify(body)
        : body;
    throw new Error(
      typeof detail === "string" ? detail : `HTTP ${response.status} error`
    );
  }
  return body;
}

export function getHealth() {
  return requestJson("/api/health");
}

export function createSession(language = "Hindi", presetId = null) {
  const payload = { language };
  if (presetId) {
    payload.preset_id = presetId;
  }
  return requestJson("/api/sessions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function getSession(sessionId) {
  return requestJson(`/api/sessions/${encodeURIComponent(sessionId)}`);
}

export function sendTurn(sessionId, payload) {
  return requestJson(`/api/sessions/${encodeURIComponent(sessionId)}/turn`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function sendVoiceTurn(
  sessionId,
  audioBlob,
  filename = "voice.webm",
  language = "Hindi",
  isWhatsappNote = false,
  clientTranscript = ""
) {
  const form = new FormData();
  form.append("audio", audioBlob, filename);
  form.append("language", language);
  form.append("is_whatsapp_note", String(Boolean(isWhatsappNote)));
  if (clientTranscript && clientTranscript.trim()) {
    form.append("client_transcript", clientTranscript.trim());
  }

  return requestJson(
    `/api/sessions/${encodeURIComponent(sessionId)}/voice-turn`,
    {
      method: "POST",
      body: form,
    }
  );
}

export function requestTts(sessionId, text, language = "Hindi") {
  return requestJson(`/api/sessions/${encodeURIComponent(sessionId)}/tts`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, language }),
  });
}

export function getPresets() {
  return requestJson("/api/presets");
}

export function getLastMilePack(sessionId) {
  return requestJson(
    `/api/sessions/${encodeURIComponent(sessionId)}/last-mile-pack`
  );
}

export function getSchemes(params = {}) {
  const query = new URLSearchParams();
  if (params.state) query.set("state", params.state);
  if (params.category) query.set("category", params.category);
  const qs = query.toString();
  return requestJson(`/api/schemes${qs ? `?${qs}` : ""}`);
}

export function getOfficerPending(block = "", limit = 50, offset = 0) {
  const query = new URLSearchParams({
    block,
    limit: String(limit),
    offset: String(offset),
  });
  return requestJson(`/api/officer/pending?${query.toString()}`);
}

export function getOfficerStats(block = "") {
  const query = new URLSearchParams({ block });
  return requestJson(`/api/officer/stats?${query.toString()}`);
}

export async function downloadCscPdf(sessionId, schemeId = null) {
  const query = new URLSearchParams();
  if (schemeId) query.set("scheme_id", schemeId);
  const qs = query.toString();
  const response = await fetch(
    apiUrl(
      `/api/sessions/${encodeURIComponent(sessionId)}/csc-pdf${qs ? `?${qs}` : ""}`
    )
  );
  if (!response.ok) {
    let errText = `Failed to download CSC PDF (HTTP ${response.status})`;
    try {
      const data = await response.json();
      if (data?.detail) errText = data.detail;
    } catch {
      // ignore parse fallback
    }
    throw new Error(errText);
  }

  const blob = await response.blob();
  const filename = `VoiceJanSeva_CSC_${sessionId.slice(0, 8)}.pdf`;
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = objectUrl;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
  return { blob, filename };
}
