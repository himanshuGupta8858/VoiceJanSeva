import React, { useState } from "react";
import {
  Check,
  Code2,
  FileCheck2,
  FileWarning,
  Lock,
  ShieldCheck,
  Sparkles,
  Unlock,
} from "lucide-react";
import SchemeCards from "./SchemeCards";
import McpInspector from "./McpInspector";

const FSM_STEPS = [
  { id: "CONSENT", short: "Consent" },
  { id: "INTENT_ROUTING", short: "Intent" },
  { id: "PROFILE_GATHERING", short: "Profile" },
  { id: "SCHEME_MATCHING", short: "Match" },
  { id: "FIELD_COLLECTION", short: "Collect" },
  { id: "VERBAL_CONFIRMATION", short: "Confirm" },
  { id: "SUBMISSION_AND_PDF", short: "Submit" },
];

const NORM_COLORS = {
  income: "bg-emerald-50 text-emerald-800 border-emerald-200",
  age: "bg-sky-50 text-sky-800 border-sky-200",
  land: "bg-lime-50 text-lime-800 border-lime-200",
  trait: "bg-purple-50 text-purple-800 border-purple-200",
  location: "bg-orange-50 text-orange-800 border-orange-200",
  ifsc: "bg-indigo-50 text-indigo-800 border-indigo-200",
  correction: "bg-amber-50 text-amber-900 border-amber-300",
  pii_redacted: "bg-rose-50 text-rose-800 border-rose-200",
};

export default function TelemetryPanel({
  session,
  officerPending,
  officerStats,
  officerLoading,
  onRefreshOfficer,
}) {
  const [activeTab, setActiveTab] = useState("schemes");

  const currentState = session?.fsm_state || "CONSENT";
  const currentIdx = FSM_STEPS.findIndex((s) => s.id === currentState);
  const profile = session?.profile || {};
  const normalizations = session?.normalizations || [];
  const eligibility = session?.eligibility || {};
  const docReadiness = eligibility.document_readiness || [];
  const mcpTraces = session?.mcp_traces || [];

  const profilePills = [
    ["Name", profile.name],
    ["Mobile", profile.mobile],
    ["Age", profile.age != null ? `${profile.age}${profile.age_estimated ? " (est.)" : ""}` : null],
    ["DOB", profile.dob],
    ["Gender", profile.gender !== "unknown" ? profile.gender : null],
    ["Marital", profile.marital_status !== "unknown" ? profile.marital_status : null],
    ["State", profile.state],
    ["Block", profile.block],
    ["Village", profile.village],
    [
      "Income/yr",
      profile.annual_income_inr != null
        ? `₹${Number(profile.annual_income_inr).toLocaleString("en-IN")}`
        : null,
    ],
    [
      "Land",
      profile.owns_agricultural_land === true
        ? `${profile.land_hectares || 0} ha`
        : profile.owns_agricultural_land === false
        ? "None"
        : null,
    ],
    ["IFSC", profile.ifsc],
    ["Account", profile.bank_account_masked],
    ["eKYC", profile.ekyc_reference],
  ].filter(([, val]) => val !== null && val !== undefined && val !== "");

  return (
    <section className="flex flex-col rounded-2xl border border-slate-200 bg-white shadow-sm overflow-hidden min-h-[700px] max-h-[860px]">
      {/* Header + 7-Step Interactive FSM Stepper */}
      <div className="border-b border-slate-200 bg-slate-50/90 px-4 py-3">
        <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-xs font-extrabold uppercase tracking-wider text-slate-700">
            Live Judge Telemetry &amp; Compliance Proof
          </h2>

          <div className="flex flex-wrap items-center gap-1.5">
            <span
              className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-bold border ${
                session?.consent_granted
                  ? "bg-emerald-50 text-emerald-800 border-emerald-200"
                  : "bg-slate-100 text-slate-600 border-slate-200"
              }`}
            >
              <ShieldCheck className="h-3 w-3" />
              {session?.consent_granted ? "DPDP Consent Granted" : "Awaiting DPDP Consent"}
            </span>

            <span
              className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-bold border ${
                session?.verbal_confirmed && session?.submitted_application_id
                  ? "bg-emerald-100 text-emerald-900 border-emerald-300"
                  : "bg-amber-50 text-amber-900 border-amber-200"
              }`}
            >
              {session?.verbal_confirmed && session?.submitted_application_id ? (
                <>
                  <Unlock className="h-3 w-3" />
                  <span>MCP Gate Unlocked</span>
                </>
              ) : (
                <>
                  <Lock className="h-3 w-3" />
                  <span>MCP Hard-Gated</span>
                </>
              )}
            </span>
          </div>
        </div>

        {/* 7-Step FSM Stepper */}
        <div className="grid grid-cols-7 gap-1">
          {FSM_STEPS.map((step, idx) => {
            const isDone = idx < currentIdx || (currentState === "SUBMISSION_AND_PDF" && idx === currentIdx);
            const isActive = idx === currentIdx && !(currentState === "SUBMISSION_AND_PDF" && isDone);
            return (
              <div
                key={step.id}
                className={`flex flex-col items-center rounded-lg px-1 py-1.5 text-center transition border ${
                  isActive
                    ? "border-orange-400 bg-orange-50 text-orange-900 shadow-sm"
                    : isDone
                    ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                    : "border-slate-200 bg-white text-slate-400"
                }`}
              >
                <span
                  className={`flex h-4 w-4 items-center justify-center rounded-full text-[9px] font-bold ${
                    isActive
                      ? "bg-orange-600 text-white"
                      : isDone
                      ? "bg-emerald-600 text-white"
                      : "bg-slate-200 text-slate-600"
                  }`}
                >
                  {isDone ? <Check className="h-2.5 w-2.5" /> : idx + 1}
                </span>
                <span className="mt-1 truncate w-full text-[10px] font-bold">
                  {step.short}
                </span>
              </div>
            );
          })}
        </div>
      </div>

      {/* Scrollable Body */}
      <div className="flex-1 space-y-4 overflow-y-auto p-4">
        {/* Extracted Profile & Normalization Chips */}
        <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-3">
          <div className="mb-2 flex items-center justify-between gap-2">
            <h3 className="flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-slate-700">
              <Sparkles className="h-3.5 w-3.5 text-orange-600" />
              <span>Normalized Citizen Profile &amp; PII Guardrails</span>
            </h3>
            <span className="rounded bg-rose-50 px-2 py-0.5 font-mono text-[10px] font-semibold text-rose-700 border border-rose-200">
              {profile.ekyc_reference || "[Aadhaar Redacted Ready]"}
            </span>
          </div>

          {normalizations.length > 0 && (
            <div className="mb-2.5 flex flex-wrap gap-1.5">
              {normalizations.map((ev, i) => (
                <span
                  key={`${ev.field}-${i}`}
                  className={`rounded-lg border px-2 py-0.5 text-[11px] font-semibold ${
                    NORM_COLORS[ev.kind] ||
                    "bg-slate-100 text-slate-800 border-slate-200"
                  }`}
                >
                  {ev.badge_text}
                </span>
              ))}
            </div>
          )}

          {profilePills.length === 0 ? (
            <p className="text-xs text-slate-500">
              No citizen slots extracted yet. Grant consent and speak or run a Demo Preset.
            </p>
          ) : (
            <div className="flex flex-wrap gap-1.5">
              {profilePills.map(([label, val]) => (
                <div
                  key={label}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px]"
                >
                  <span className="font-semibold text-slate-500">{label}:</span>
                  <span className="font-bold text-slate-900">{String(val)}</span>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Color-Coded Document Readiness Checklist */}
        {docReadiness.length > 0 && (
          <div className="rounded-xl border border-slate-200 bg-white p-3">
            <h3 className="mb-2 text-xs font-bold uppercase tracking-wider text-slate-700">
              Document Readiness Checklist
            </h3>
            <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
              {docReadiness.map((doc) => {
                const isGreen = doc.available || doc.status_color === "green";
                return (
                  <div
                    key={doc.doc_id}
                    className={`flex items-center justify-between gap-2 rounded-lg border px-2.5 py-1.5 text-xs ${
                      isGreen
                        ? "border-emerald-200 bg-emerald-50 text-emerald-900"
                        : "border-rose-200 bg-rose-50 text-rose-900"
                    }`}
                  >
                    <div className="flex items-center gap-1.5 min-w-0">
                      {isGreen ? (
                        <FileCheck2 className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
                      ) : (
                        <FileWarning className="h-3.5 w-3.5 shrink-0 text-rose-600" />
                      )}
                      <span className="truncate font-semibold">{doc.name_en}</span>
                    </div>
                    <span
                      className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] font-extrabold uppercase ${
                        isGreen
                          ? "bg-emerald-200/70 text-emerald-900"
                          : "bg-rose-200/70 text-rose-900"
                      }`}
                    >
                      {isGreen ? "Available" : "Missing"}
                    </span>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* Tab Switcher: Schemes | MCP & Officer Queue | Raw Profile JSON */}
        <div>
          <div className="mb-3 flex items-center gap-1.5 border-b border-slate-200 pb-2">
            {[
              {
                id: "schemes",
                label: `Schemes (${eligibility.eligible?.length || 0})`,
              },
              {
                id: "mcp",
                label: `MCP & Officer Queue (${mcpTraces.length})`,
              },
              { id: "json", label: "Raw Profile JSON" },
            ].map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setActiveTab(tab.id)}
                className={`rounded-lg px-3 py-1.5 text-xs font-bold transition ${
                  activeTab === tab.id
                    ? "bg-indigo-900 text-white shadow-sm"
                    : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          {activeTab === "schemes" && <SchemeCards eligibility={eligibility} />}

          {activeTab === "mcp" && (
            <McpInspector
              traces={mcpTraces}
              officerPending={officerPending}
              officerStats={officerStats}
              officerLoading={officerLoading}
              onRefreshOfficer={onRefreshOfficer}
            />
          )}

          {activeTab === "json" && (
            <div className="rounded-xl border border-slate-200 bg-slate-900 p-3">
              <div className="mb-2 flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-wider text-slate-400">
                <Code2 className="h-3.5 w-3.5 text-emerald-400" />
                <span>Live Redacted CitizenProfile &amp; FSM State</span>
              </div>
              <pre className="max-h-96 overflow-auto font-mono text-xs leading-relaxed text-emerald-300">
                {JSON.stringify(
                  {
                    session_id: session?.session_id,
                    fsm_state: session?.fsm_state,
                    intent: session?.intent,
                    consent_granted: session?.consent_granted,
                    consent_timestamp: session?.consent_timestamp,
                    ekyc_verified: session?.ekyc_verified,
                    verbal_confirmed: session?.verbal_confirmed,
                    submitted_application_id: session?.submitted_application_id,
                    profile: session?.profile,
                  },
                  null,
                  2
                )}
              </pre>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
