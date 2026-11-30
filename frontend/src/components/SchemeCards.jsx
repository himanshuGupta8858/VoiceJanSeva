import React from "react";
import {
  AlertCircle,
  Ban,
  CheckCircle2,
  IndianRupee,
  Landmark,
} from "lucide-react";

const MODE_LABELS = {
  sewasetu_mcp: "SewaSetu Live MCP",
  csc_pdf: "Pre-filled CSC PDF",
  guided_link: "Guided Portal",
};

function formatInr(amount) {
  return `₹${Number(amount || 0).toLocaleString("en-IN")}`;
}

export default function SchemeCards({ eligibility }) {
  const eligible = eligibility?.eligible || [];
  const needsInfo = eligibility?.needs_info || [];
  const excluded = eligibility?.excluded || [];
  const totalBenefit = eligibility?.total_annual_benefit_inr || 0;

  return (
    <div className="space-y-4">
      {/* Total Annual Benefit Highlight Banner */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-200 bg-gradient-to-r from-emerald-600 to-teal-700 p-4 text-white shadow-sm">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wider text-emerald-100">
            Deterministic Rule Engine Output
          </p>
          <div className="mt-0.5 flex items-baseline gap-2">
            <span className="text-2xl font-extrabold tracking-tight">
              {formatInr(totalBenefit)}
            </span>
            <span className="text-xs font-medium text-emerald-100">
              / year combined potential
            </span>
          </div>
        </div>
        <div className="flex items-center gap-2 text-xs font-semibold">
          <span className="rounded-lg bg-white/20 px-2.5 py-1">
            {eligible.length} Eligible
          </span>
          <span className="rounded-lg bg-amber-400/25 px-2.5 py-1">
            {needsInfo.length} Needs Info
          </span>
          <span className="rounded-lg bg-slate-900/25 px-2.5 py-1">
            {excluded.length} Excluded
          </span>
        </div>
      </div>

      {/* ELIGIBLE SCHEMES */}
      <div>
        <h4 className="mb-2 flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-emerald-800">
          <CheckCircle2 className="h-4 w-4 text-emerald-600" />
          <span>Eligible Schemes ({eligible.length})</span>
        </h4>
        {eligible.length === 0 ? (
          <div className="rounded-xl border border-dashed border-slate-200 bg-slate-50 p-4 text-center text-xs text-slate-500">
            Share age, state, and income/land details to run deterministic scheme matching across 24 schemes.
          </div>
        ) : (
          <div className="space-y-2.5">
            {eligible.map((item) => (
              <div
                key={item.scheme_id}
                className="rounded-xl border border-emerald-200 bg-emerald-50/50 p-3 shadow-sm"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-sm font-bold text-slate-900">
                        {item.name_hi}
                      </span>
                      <span className="rounded bg-white px-1.5 py-0.5 text-[10px] font-semibold uppercase text-emerald-800 border border-emerald-200">
                        {item.level} · {item.state}
                      </span>
                    </div>
                    <p className="text-xs font-medium text-slate-600">
                      {item.name_en}
                    </p>
                  </div>
                  <div className="text-right">
                    <div className="inline-flex items-center gap-0.5 rounded-lg bg-emerald-700 px-2.5 py-1 text-xs font-bold text-white">
                      <IndianRupee className="h-3 w-3" />
                      <span>{Number(item.annual_benefit_inr).toLocaleString("en-IN")}/yr</span>
                    </div>
                    <div className="mt-1">
                      <span className="inline-flex items-center gap-1 rounded bg-white px-1.5 py-0.5 text-[10px] font-semibold text-indigo-800 border border-indigo-200">
                        <Landmark className="h-2.5 w-2.5" />
                        {MODE_LABELS[item.submission_mode] || item.submission_mode}
                      </span>
                    </div>
                  </div>
                </div>
                <p className="mt-1.5 text-xs font-semibold text-emerald-900">
                  {item.benefit_display_hi}
                </p>
                {item.matched_reasons?.length > 0 && (
                  <div className="mt-2 flex flex-wrap gap-1">
                    {item.matched_reasons.map((reason, idx) => (
                      <span
                        key={idx}
                        className="rounded-md bg-white px-2 py-0.5 text-[10px] font-medium text-slate-700 border border-emerald-200/80"
                      >
                        ✓ {reason}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* MUTUALLY EXCLUDED SCHEMES */}
      {excluded.length > 0 && (
        <div>
          <h4 className="mb-2 flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-slate-600">
            <Ban className="h-4 w-4 text-slate-500" />
            <span>Mutually Excluded — Single-Pension Rule ({excluded.length})</span>
          </h4>
          <div className="space-y-2">
            {excluded.map((item) => (
              <div
                key={item.scheme_id}
                className="rounded-xl border border-slate-200 bg-slate-100/80 p-3 text-slate-700"
              >
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <span className="text-xs font-bold text-slate-800 line-through decoration-slate-400">
                      {item.name_hi}
                    </span>
                    <span className="ml-2 text-[11px] text-slate-500">
                      ({item.name_en})
                    </span>
                  </div>
                  <span className="rounded bg-slate-200 px-2 py-0.5 text-[10px] font-bold text-slate-700">
                    EXCLUDED · {formatInr(item.annual_benefit_inr)}/yr
                  </span>
                </div>
                {item.exclusion_reason_hi && (
                  <p className="mt-1.5 text-[11px] font-medium text-slate-800">
                    {item.exclusion_reason_hi}
                  </p>
                )}
                {item.exclusion_reason_en && (
                  <p className="mt-0.5 text-[11px] text-slate-600">
                    {item.exclusion_reason_en}
                  </p>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* NEEDS INFO SCHEMES */}
      {needsInfo.length > 0 && (
        <div>
          <h4 className="mb-2 flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-amber-800">
            <AlertCircle className="h-4 w-4 text-amber-600" />
            <span>Needs More Info ({needsInfo.length})</span>
          </h4>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            {needsInfo.slice(0, 6).map((item) => (
              <div
                key={item.scheme_id}
                className="rounded-xl border border-amber-200 bg-amber-50/70 p-2.5"
              >
                <div className="flex items-start justify-between gap-1.5">
                  <span className="text-xs font-bold text-slate-900">
                    {item.name_en}
                  </span>
                  <span className="shrink-0 rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-bold text-amber-900">
                    {formatInr(item.annual_benefit_inr)}
                  </span>
                </div>
                <p className="mt-1 text-[11px] text-amber-900">
                  Missing:{" "}
                  <span className="font-mono font-semibold">
                    {(item.missing_fields || []).join(", ")}
                  </span>
                </p>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
