# VoiceJanSeva — Complete Project Specification

## 1. Problem Statement & Hackathon Objective
**VoiceJanSeva** is a voice-first Indian government welfare scheme eligibility and application assistant built for low-literacy rural citizens speaking Hindi and regional dialects.

- **Real-World Problem:** India indexes 5,190+ central and state welfare schemes on MyScheme.gov.in and moves ₹34 lakh crore+ via DBT, yet an eligible rural citizen typically claims zero or one scheme. Web portals require literacy, smartphones, and exact document awareness, forcing citizens to pay middlemen ₹200–500 per form or miss out on lakhs of rupees in rightful benefits.
- **Core Solution:** A citizen speaks naturally in Hindi or a regional dialect (via browser call simulator or uploaded WhatsApp voice note) — e.g., *"Meri umar kareeb 65 saal hai, main vidhwa hoon, Rajasthan mein rehti hoon, beta 3 hazar mahina bhejta hai."* The system:
  1. Records informed DPDP verbal consent in Hindi.
  2. Understands and normalizes colloquial speech into a structured citizen profile.
  3. Matches them to all eligible schemes using a **deterministic Python rule engine** (never LLM guesswork) with mutual-exclusion logic and rupee payout totals.
  4. Speaks back eligible schemes, payouts, and required documents in natural Indian-language audio.
  5. Collects missing application fields step by step via voice Q&A with accuracy guardrails (bank/branch-to-IFSC lookup, fuzzy village matching, chunked number readback, safe eKYC verification).
  6. Hard-gates and submits a live pension application via the **SewaSetu MCP connector** (`apply_for_pension`, `check_status`, `list_my_applications`) and generates a downloadable **pre-filled CSC PDF** with a color-coded **Document Readiness Checklist**.
- **Target Submission Deliverables:**
  1. GitHub repository that boots completely in one command: `docker compose up --build`.
  2. Live deployed web link (React frontend on Vercel + Dockerized FastAPI backend on Railway).
  3. Zero-API-key **Demo Fallback Mode** so any judge can run the full voice, rule-engine, MCP, and PDF pipeline without configuring external keys.

---

## 2. Tech Stack & Runtime Architecture
- **Frontend:** React (Vite) + Tailwind CSS.
  - Browser `MediaRecorder` API for push-to-talk live voice calls.
  - File upload button for **WhatsApp Voice Notes** (`.ogg`, `.mp3`, `.wav`) routed through the same STT endpoint.
  - HTML5 Audio for TTS playback and instant local filler clips.
- **Backend:** Python 3.11 + FastAPI + Pydantic v2 + Uvicorn.
- **Persistence:** Lightweight **SQLite** (`backend/data/voicejanseva.db`) storing conversation sessions, DPDP consent timestamps, and Demo-Mode SewaSetu applications so `list_my_applications` and `check_status` persist across reloads and container restarts.
- **Runtime NLU LLM:** Gemini 3.8 Flash (`google-genai` SDK) used **strictly** for colloquial Hindi/dialect slot extraction, intent classification, correction parsing, and natural Hindi conversational phrasing — **NEVER** for scheme eligibility logic.
- **Indic Speech Layer:**
  - **STT:** Sarvam AI (`saaras:v4` / `saaras:v3` at `https://api.sarvam.ai/speech-to-text`, header `api-subscription-key`, `mode="codemix"` or `"transcribe"`).
  - **TTS:** Sarvam AI (`bulbul:v4-flash` at `https://api.sarvam.ai/text-to-speech`).
  - **Language/Dialect Selector:** `Hindi`, `Rajasthani-Hindi`, `Bhojpuri-Hindi`, `Marathi`, `Tamil`, `Bengali`.
  - **Fallback:** Browser Web Speech API / pre-bundled `.wav` sample clips + Text Simulation Mode when `SARVAM_API_KEY` is missing or venue audio is noisy.
- **Eligibility Engine:** Pure Python deterministic tri-state rule engine over `backend/data/schemes.json` (20–25 curated Central & State schemes).
- **SewaSetu MCP Client:** Official Python `mcp` SDK in `backend/core/mcp_client.py` connecting to a configured SewaSetu MCP server (`SEWASETU_MCP_URL` or stdio command) for `apply_for_pension`, `check_status`, and `list_my_applications`, with seamless fallback to the local SQLite-backed SewaSetu simulator when unconfigured.
- **Domain Utilities:**
  - `rapidfuzz` for fuzzy matching spoken `district`, `block`, and `village` names against `backend/data/locations.json`.
  - Local `backend/data/banks_ifsc.json` resolver (+ optional Razorpay public IFSC API fallback) so citizens never dictate raw 11-character IFSC codes.
  - `reportlab` or `pypdf` for generating downloadable pre-filled CSC PDFs with a color-coded Document Readiness Checklist.
- **Containerization:** Root `docker-compose.yml` orchestrating `backend/Dockerfile` and `frontend/Dockerfile` (Nginx serving built React bundle and proxying `/api` to FastAPI).

---

## 3. Complete Citizen Profile & Scheme Data Schemas

### A. Citizen Profile Schema (`backend/core/models.py`)
Must support all fields required for eligibility rules and SewaSetu submission:
- **Identity & Demographics:** `name` (str | null), `age` (int | null), `age_estimated` (bool), `dob` (str | null), `gender` (`female` | `male` | `other` | `unknown`), `caste_category` (`SC` | `ST` | `OBC` | `EWS` | `General` | `unknown`)
- **Location:** `state`, `district`, `block`, `village`
- **Household & Socioeconomic:** `marital_status` (`widow` | `married` | `single` | `divorced` | `unknown`), `family_status` (list/enum: e.g., `widow`, `bpl_family`, `single_parent`, `senior_household`, `girl_child`), `dependents_count` (int | null), `annual_income_inr` (int | null), `occupation` (`farmer` | `daily_wage` | `homemaker` | `student` | `unemployed` | `senior_citizen` | `unknown`)
- **Assets & Readiness:** `owns_agricultural_land` (bool | null), `land_hectares` (float | null), `has_ration_card` (bool | null), `available_docs` (list[str])
- **Banking & Verification (Form-Filling Only):** `bank_name`, `branch_hint`, `ifsc`, `bank_account_masked` (last 4 digits for UI/logs; full value held strictly in backend submission payload), `ekyc_verified` (bool), `ekyc_reference` (local-only placeholder `[Aadhaar Redacted]`)

### B. `backend/data/schemes.json` Schema (20–25 Curated Schemes)
Must cover flagship Central schemes (IGNOAPS Old Age Pension, IGNWPS Widow Pension, PM-KISAN, Ayushman Bharat PM-JAY, PM Ujjwala Yojana, PM Awas Yojana Gramin, MGNREGA, NFSA Ration Card, Sukanya Samriddhi Yojana, National Scholarship Portal SC/ST/OBC, PM Matru Vandana Yojana, PM Vishwakarma) plus high-impact State schemes for Rajasthan, Bihar, UP, and MP (e.g., Rajasthan Social Security Widow Pension, Rajasthan Old Age Pension, Palanhar Yojana, Mukhyamantri Ayushman Arogya / Chiranjeevi, Bihar Laxmibai Social Security Pension, UP Nirashrit Mahila Pension, Ladli Behna Yojana).

Each scheme object MUST include:
- `id` (str), `name_en` (str), `name_hi` (str), `category` (str), `level` (`central` | `state`), `state` (`ALL` or state name)
- `benefit_display_hi` (str), `annual_benefit_inr` (int)
- `rules`: list of deterministic condition objects (`{"field": "...", "op": "gte|lte|eq|in|bool", "value": ...}`)
- `excludes`: list of mutually exclusive scheme IDs (e.g., central/state overlapping pensions under NSAP single-pension rules)
- `priority`: integer used to auto-select the highest payout when mutually exclusive schemes both qualify
- `required_docs`: list of `{id, name_en, name_hi}` objects
- `submission_mode`: `"sewasetu_mcp"` | `"csc_pdf"` | `"guided_link"`

---

## 4. Strict Server-Side Finite State Machine (`backend/core/fsm.py`)
Never allow the LLM to wander freely or invoke write tools autonomously. Every conversation turn is controlled by `fsm.py`:

1. **`CONSENT`**
   - Opens with a 1-sentence Hindi DPDP verbal consent prompt explaining what data is collected and why (*"Aapki jankari sirf sarkari yojana check aur form bharne ke liye istemal hogi — kya hum shuru karein?"*).
   - Persists timestamped `consent_granted: true` in SQLite before advancing.
2. **`INTENT_ROUTING`**
   - Routes citizen intent into two supported paths:
     - **Path A — Discover & Apply:** Proceeds to `PROFILE_GATHERING`.
     - **Path B — Track Existing Application:** Directly invokes SewaSetu MCP `list_my_applications` / `check_status` and speaks back live application status in Hindi.
3. **`PROFILE_GATHERING`**
   - Parses messy colloquial Hindi/regional speech via `normalizer.py` and logs explicit normalization badges for the Judge Telemetry Panel:
     - Monthly income (*"3 hazar mahina"*) -> `annual_income_inr: 36000`
     - Approximate age (*"kareeb 65 saal"*) -> `age: 65`, `age_estimated: true`, estimated `dob`
     - Local land units (*"2 bigha khet"*) -> `owns_agricultural_land: true`, `land_hectares`
     - Implicit traits (*"vidhwa hoon"*) -> `gender: "female"`, `marital_status: "widow"`
4. **`SCHEME_MATCHING`**
   - Runs `rule_engine.py` across all 20–25 schemes producing tri-state outcomes: `ELIGIBLE`, `INELIGIBLE`, or `NEEDS_INFO`.
   - If high-impact schemes are `NEEDS_INFO`, asks **at most 1–2 targeted Hindi follow-up questions** (e.g., land ownership, caste category, or BPL/Ration card status).
   - Enforces `excludes` mutual-exclusion rules: picks the highest-payout pension, marks conflicting pensions as `EXCLUDED`, and records an explicit `exclusion_reason` in Hindi and English.
   - Performs a quick 1-turn document readiness check and speaks back matched schemes, total annual ₹ benefit, and missing documents.
5. **`FIELD_COLLECTION`**
   - Collects remaining exact parameters required by SewaSetu `apply_for_pension`: `name`, `dob`, `gender`, `marital_status`, `state`, `block`, `village`, `bank_account`, `ifsc`.
   - **High-Precision Accuracy Guardrails:**
     - **IFSC Lookup:** Asks for bank name + city/branch and resolves the 11-character IFSC via `banks_ifsc.json` / Razorpay IFSC API.
     - **Fuzzy Geography:** Matches transcribed `block` and `village` via `rapidfuzz` against `locations.json`.
     - **Chunked Bank Readback:** Validates account format and reads back digits in 4-digit chunks for verbal verification.
     - **Safe eKYC Step:** Supports a simulated DigiLocker OTP / masked Virtual ID verification step using local-only placeholder `[Aadhaar Redacted]`.
6. **`VERBAL_CONFIRMATION`**
   - Reads back a complete Hindi summary of the selected scheme and all collected form fields.
   - **HARD GATE:** `apply_for_pension` is programmatically locked in backend code until BOTH: (a) Pydantic validation passes for all required parameters, AND (b) the citizen explicitly confirms (*"Haan, bhej dijiye"* or Confirm button).
7. **`SUBMISSION_AND_PDF`**
   - Calls SewaSetu MCP `apply_for_pension`, immediately calls `check_status` to return the live Application ID & status, and updates `list_my_applications`.
   - Generates a downloadable **Pre-filled CSC Application PDF** for a secondary eligible scheme (e.g., Ujjwala / Ayushman / Pension CSC handoff) including a color-coded **Document Readiness Checklist** (Available = Green, Missing = Red).

### Non-Linear Mid-Conversation Corrections
Across `PROFILE_GATHERING`, `FIELD_COLLECTION`, and `VERBAL_CONFIRMATION`, if the citizen corrects any previously captured value (e.g., *"Nahi, meri umar 62 nahi 67 hai"* or *"gaav ka naam galat hai"*), update **only** the corrected field, automatically re-run `rule_engine.py` if eligibility-affecting fields changed, and preserve all other collected fields without restarting the session.

---

## 5. Privacy, Compliance & Live-Demo Resilience Invariants
1. **Strict PII Redaction:** NEVER send raw government ID numbers or full bank account numbers to external LLM prompts or application logs. Always substitute `[Aadhaar Redacted]` for ID fields in prompts/logs/PDFs and mask bank numbers to the last 4 digits (`XXXX-XXXX-1234`) in UI telemetry and logs.
2. **Instant Perceived-Latency Masking:** Immediately play a short bundled local Hindi filler clip (*"Ek second, main check kar rahi hoon..."*) when the user stops recording while STT + NLU + Rule Engine execute.
3. **3 One-Click Demo Presets:** Provide 3 pre-built citizen scenarios right inside the UI so judges testing silently or in noisy rooms can run the complete flow in one click:
   - *Preset 1 (Golden Demo):* 65-yr Widow from Rajasthan (Messy Hindi — triggers monthly-to-annual normalization, pension mutual exclusion, SewaSetu submission, and CSC PDF).
   - *Preset 2:* Small Marginal Farmer from Bihar (triggers PM-KISAN + land unit conversion + Ayushman Bharat).
   - *Preset 3:* Returning Citizen Checking Existing Application Status (triggers `list_my_applications` + `check_status`).
4. **Zero-Crash Fallback Mode:** If `SARVAM_API_KEY`, `GEMINI_API_KEY`, or `SEWASETU_MCP_URL` is absent from `.env`, automatically activate deterministic local fallbacks + SQLite SewaSetu simulator and display a subtle status pill (`LIVE` vs `DEMO MODE`).

---

## 6. Split-Screen UI Design (Citizen Experience + Judge Proof)
Build a responsive 2-column interface in React + Tailwind CSS:

- **Left Panel — Citizen Voice Interface (Phone Call Simulator):**
  - Header with Language/Dialect dropdown, Voice/Text mode toggle, and `LIVE / DEMO MODE` pill.
  - Large accessible Push-to-Talk microphone button with live listening waveform + **"Upload WhatsApp Voice Note"** file input.
  - 3 one-click Demo Preset chips + quick "Track Existing Application" button.
  - Bilingual transcript conversation feed with replayable Hindi audio controls.
  - Confirmation summary card, live SewaSetu Application ID badge, and **Download Pre-filled CSC PDF** button.
- **Right Panel — Live Judge Telemetry & Transparency Dashboard:**
  - Interactive FSM State Stepper (`CONSENT → INTENT → PROFILE → MATCH → COLLECT → CONFIRM → SUBMIT`).
  - Live Extracted Profile JSON viewer with **Normalization Chips** (e.g., `"3 hazar mahina" → ₹36,000/yr`, `"vidhwa" → female + widow`).
  - Tri-State Rule Engine Panel showing `ELIGIBLE` (green), `NEEDS_INFO` (amber), `EXCLUDED` (grey with mutual-exclusion explanation), and total annual rupee payout.
  - Color-coded **Document Readiness Checklist**.
  - Live **SewaSetu MCP Inspector** displaying exact JSON tool calls and responses for `apply_for_pension`, `check_status`, and `list_my_applications`.

---

## 7. Repository Structure & Phased Build Order

```text
voicejanseva/
├── GEMINI.md
├── README.md
├── docker-compose.yml
├── .env.example
├── backend/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── main.py                  # FastAPI app, CORS, healthcheck, REST endpoints
│   ├── config.py                # Env settings + automatic Demo Fallback flags
│   ├── db.py                    # SQLite persistence for sessions, consent & apps
│   ├── data/
│   │   ├── schemes.json         # 20-25 curated welfare schemes with rules & exclusions
│   │   ├── banks_ifsc.json      # Local bank/branch -> IFSC lookup table
│   │   └── locations.json       # States/districts/blocks/villages for rapidfuzz
│   ├── core/
│   │   ├── models.py            # Pydantic v2 models (Profile, Rules, FSM, MCP)
│   │   ├── rule_engine.py       # Deterministic tri-state matcher + mutual exclusion
│   │   ├── normalizer.py        # Colloquial Hindi/unit normalization + Gemini slot extractor
│   │   ├── fsm.py               # 7-step FSM + intent routing + mid-flow corrections + MCP gate
│   │   ├── voice_service.py     # Sarvam AI (Saaras V4 + Bulbul V4 Flash) + fallback
│   │   ├── mcp_client.py        # Official Python mcp SDK client + SQLite fallback simulator
│   │   └── pdf_generator.py     # Pre-filled CSC PDF + color-coded Document Checklist
│   └── tests/
│       └── test_core.py         # Pytest suite: rules, exclusions, normalization, FSM gate
└── frontend/
    ├── Dockerfile
    ├── nginx.conf
    ├── package.json
    ├── vite.config.js
    └── src/
        ├── App.jsx
        ├── api/client.js
        └── components/
            ├── VoiceCallPanel.jsx
            ├── TelemetryPanel.jsx
            ├── SchemeCards.jsx
            ├── McpInspector.jsx
            └── DemoPresets.jsx