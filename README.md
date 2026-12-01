# VoiceJanSeva — Voice-First Indian Welfare & SewaSetu Assistant

**VoiceJanSeva** helps low-literacy rural citizens speaking Hindi and regional dialects discover every government welfare scheme they qualify for, verify document readiness, submit live pension applications via the **SewaSetu MCP** connector, and download a **pre-filled CSC PDF** with a **Zero-Literacy Last-Mile Pack** (vernacular Audio Brief, QR Receipt & 1-tap WhatsApp summary) — all through a natural phone-call interface.

---

## Live Deployment & Video Walkthrough

| Resource | Live Link |
| :--- | :--- |
| **Live Web App (Vercel)** | **[https://voice-jan-seva.vercel.app](https://voice-jan-seva.vercel.app)** |
| **Live Backend Health (Railway)** | **[https://voicejanseva-production.up.railway.app/api/health](https://voicejanseva-production.up.railway.app/api/health)** |
| **Full AI-Narrated Video Demo (2m 43s)** | **[https://www.youtube.com/watch?v=b7eFztj05N8](https://www.youtube.com/watch?v=b7eFztj05N8)** |

[![VoiceJanSeva Live Demo Preview](./assets/demo_preview.gif)](https://www.youtube.com/watch?v=b7eFztj05N8)

> **▶ [Watch the Full 2m 43s Demo With Sarvam AI Voice & Live Hindi Audio Brief on YouTube](https://www.youtube.com/watch?v=b7eFztj05N8)** · **[Try Live App (No Mic Required — Click Preset 1)](https://voice-jan-seva.vercel.app)**

---

## Why It Matters
- **The Access Gap:** India indexes **5,190+ central and state welfare schemes** on MyScheme.gov.in and transfers **₹34 lakh crore+** annually via DBT, yet an eligible rural citizen typically claims zero or one scheme due to literacy barriers, fragmented portals, and unfamiliar document requirements — paying middlemen ₹200–500 per form or losing rightful annual benefits.
- **Zero-Guesswork Eligibility:** Unlike pure LLM chatbots that hallucinate scheme rules, VoiceJanSeva runs a **strict deterministic Python tri-state rule engine** over 54 curated Central & State schemes across 12 states with single-pension mutual-exclusion logic and exact rupee totals.

---

## System Architecture

```text
┌────────────────────────────────────────────────────────────────────────────┐
│  React + Tailwind Split-Screen UI (http://localhost:3000 / Vite :5173)    │
│  ┌───────────────────────────────────┐ ┌────────────────────────────────┐  │
│  │ Citizen Voice Call Simulator      │ │ Live Judge Telemetry Dashboard │  │
│  │ • Push-to-Talk MediaRecorder      │ │ • 7-State FSM Stepper          │  │
│  │ • WhatsApp Voice Note Upload      │ │ • Normalization & PII Chips    │  │
│  │ • Auto + 11 Indic Langs & EN      │ │ • Tri-State Scheme Cards       │  │
│  │ • Instant Filler Audio + TTS      │ │ • Green/Red Doc Checklist      │  │
│  │ • 3 One-Click Demo Presets        │ │ • SewaSetu MCP & Officer Queue │  │
│  └─────────────────┬─────────────────┘ └───────────────▲────────────────┘  │
└────────────────────┼───────────────────────────────────┼───────────────────┘
                     │  Nginx / Vite Proxy (/api, /static)│
                     ▼                                   │
┌────────────────────────────────────────────────────────────────────────────┐
│  FastAPI Backend (http://localhost:8000)                                   │
│  ├── voice_service.py  -> Sarvam Auto STT, Translate & Bulbul TTS/Fallback │
│  ├── normalizer.py     -> Pre-LLM PII Scrubber + Hindi/Unit Parser +      │
│  │                        Gemini 2.5 -> Groq NLU + rapidfuzz Geo/IFSC     │
│  ├── fsm.py            -> Strict 7-State FSM + Non-Linear Corrections +   │
│  │                        Programmatic apply_for_pension Hard Gate        │
│  ├── rule_engine.py    -> Deterministic Tri-State Matcher (54 Schemes)    │
│  ├── mcp_client.py     -> Official MCP SSE Client (Citizen & Officer) +   │
│  │                        SQLite Simulator Fallback (8s timeout)          │
│  ├── pdf_generator.py  -> ReportLab Pre-Filled CSC PDF + Vector QR Code    │
│  ├── last_mile.py      -> Audio Brief, QR HTML Receipt & WhatsApp Share    │
│  └── db.py             -> SQLite (WAL mode) Persistence                   │
└────────────────────────────────────────────────────────────────────────────┘
```

### Strict 7-State Server-Side FSM & Safeguards
1. **`CONSENT`** — Captures timestamped Hindi DPDP verbal consent before collecting personal details.
2. **`INTENT_ROUTING`** — Branches cleanly between **Path A (Discover & Apply)** and **Path B (Track Existing Application)**.
3. **`PROFILE_GATHERING`** — Normalizes colloquial speech (*"3 hazar mahina"* → `₹36,000/yr`, *"kareeb 65 saal"* → `age 65 (estimated)`, *"2 bigha khet"* → `land_hectares`, *"vidhwa"* → `female + widow`).
4. **`SCHEME_MATCHING`** — Runs `rule_engine.py` (`ELIGIBLE`, `INELIGIBLE`, `NEEDS_INFO`), enforces single-pension `excludes` mutual exclusion (selecting highest payout with bilingual reasons), and checks document readiness.
5. **`FIELD_COLLECTION`** — Resolves Assam SewaSetu blocks (`Sonari`, `Rajapara`, `Dhemaji Pathar`, `Borgaon`, `Namti`, `Khelua`) via `rapidfuzz`, resolves 11-char IFSC codes from bank/branch hints, reads back bank digits in 4-digit chunks, and runs simulated DigiLocker eKYC OTP.
6. **`VERBAL_CONFIRMATION` (Hard Gate)** — `apply_for_pension` is locked until `ApplyPensionInput` Pydantic validation, `ekyc_verified == True`, and explicit citizen confirmation (`"Haan, bhej dijiye"`) all pass. Mid-conversation corrections update only the corrected field and automatically re-evaluate eligibility.
7. **`SUBMISSION_AND_PDF`** — Invokes SewaSetu `apply_for_pension` → `check_status` → `list_my_applications`, updates the Officer Queue, and enables downloadable **Pre-filled CSC PDF** generation.

**Privacy Invariant:** Aadhaar/government IDs are scrubbed to `[Aadhaar Redacted]` before any LLM prompt or log, and bank accounts are masked to `XXXX-XXXX-<last4>` across all UI telemetry, MCP traces, and generated PDFs.

---

## Quick Start (One Command)

Boot both the React frontend (`http://localhost:3000`) and FastAPI backend (`http://localhost:8002` by default, configurable via `BACKEND_PORT`, proxied internally on `:8000`) with zero external keys required:

```bash
docker compose up --build
```

Then open **[http://localhost:3000](http://localhost:3000)**.

- **Demo Fallback Mode (Default):** Boots out of the box with no `.env` file needed — deterministic Hindi NLU, browser Web Speech TTS fallback, bundled filler audio, SQLite SewaSetu simulator, and ReportLab PDF generation all work automatically (`DEMO MODE` badge in UI).
- **Live Mode:** Copy `.env.example` to `.env` and populate `GEMINI_API_KEY`, `GROQ_API_KEY` (automatic quota fallback using `openai/gpt-oss-20b`), `SARVAM_API_KEY`, `SEWASETU_CITIZEN_MCP_URL`, and `SEWASETU_OFFICER_MCP_URL` before running `docker compose up --build`.

---

## Judge Walkthrough Guide

1. **Preset 1 — 65-yr Widow from Sonari, Assam (`preset_assam_widow`):**
   - Click the preset chip and click **Auto-Play Demo** (or step through with **Send Next Turn**).
   - Watch `"kareeb 65 saal, vidhwa hoon, Assam Sonari se, beta 3 hazar mahina bhejta hai"` normalize into `₹36,000/yr`, trigger Assam + Central single-pension mutual exclusion, resolve `SBI Sonari` → `SBIN0005123`, complete eKYC, submit via SewaSetu MCP after confirmation, appear in the **Officer Review Queue**, and download the **Pre-filled CSC PDF**.
2. **Preset 2 — Marginal Farmer from Bihar (`preset_bihar_farmer`):**
   - Demonstrates `2 bigha` → `0.5 ha` conversion, matches **PM-KISAN** + **Ayushman Bharat**, and routes gracefully to a pan-India **Pre-filled CSC PDF** without Assam pilot block errors.
3. **Preset 3 — Returning Citizen Tracking (`preset_track_kamala`):**
   - Routes straight into Path B (`list_my_applications` + `check_status`) using mobile `9864012345` and DOB `15/06/1960` (derived password `15061960`) to retrieve seeded application `SS-AS-2026-001402`.
4. **WhatsApp Voice Note Upload:**
   - Grant DPDP consent, click **Upload WhatsApp Voice Note**, and upload any `.ogg`, `.mp3`, or `.wav` clip to run the STT → NLU → Rule Engine pipeline.

---

## Local Development (Without Docker)

```bash
# 1. Backend (port 8000)
python -m pip install -r backend/requirements.txt
uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000

# 2. Frontend (port 5173, proxies /api and /static to :8000)
cd frontend
npm install
npm run dev

# 3. Run backend test suite (34 tests)
python -m pytest backend/tests/ -v
```

---

## Cloud Deployment (Vercel + Railway)

### 1. Backend on Railway
1. Root [`railway.json`](./railway.json) configures Railway automatically with **`backend/Dockerfile`**, healthcheck **`/api/health`**, and dynamic `$PORT` probing (`CMD sh -c "uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000}"`).
2. Add a Railway Volume mounted at `/app/storage` and set environment variables:
   - `SQLITE_DB_PATH=/app/storage/voicejanseva.db`
   - `CORS_ORIGINS=https://<your-vercel-app>.vercel.app`
   - Optional Live Keys: `GEMINI_API_KEY`, `GROQ_API_KEY`, `GROQ_MODEL=openai/gpt-oss-20b`, `SARVAM_API_KEY`, `SEWASETU_CITIZEN_MCP_URL`, `SEWASETU_OFFICER_MCP_URL`

### 2. Frontend on Vercel
1. Import this repository in Vercel with **Root Directory** set to **`frontend`**.
2. Framework Preset: **Vite** (`npm run build`, output directory `dist`).
3. Set Environment Variable:
   - `VITE_API_BASE_URL=https://<your-railway-backend>.up.railway.app`
4. `frontend/vercel.json` handles SPA client routing automatically while skipping `/api/*` and `/assets/*`.
