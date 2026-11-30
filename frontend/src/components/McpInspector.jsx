import React, { useState } from "react";
import {
  Activity,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  RefreshCw,
  Server,
  ShieldAlert,
} from "lucide-react";

function TraceCard({ trace }) {
  const [expanded, setExpanded] = useState(true);
  const isLive = trace.mode === "live_mcp";

  return (
    <div className="rounded-xl border border-slate-200 bg-white shadow-sm overflow-hidden">
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="flex w-full items-center justify-between gap-2 bg-slate-50 px-3 py-2 text-left hover:bg-slate-100"
      >
        <div className="flex items-center gap-2 min-w-0">
          {expanded ? (
            <ChevronDown className="h-3.5 w-3.5 text-slate-500 shrink-0" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5 text-slate-500 shrink-0" />
          )}
          <span className="font-mono text-xs font-bold text-indigo-900 truncate">
            {trace.tool_name}
          </span>
          <span
            className={`rounded-full px-2 py-0.5 text-[10px] font-bold uppercase ${
              isLive
                ? "bg-emerald-100 text-emerald-800 border border-emerald-200"
                : "bg-indigo-100 text-indigo-800 border border-indigo-200"
            }`}
          >
            {isLive ? "LIVE MCP" : "SQLITE SIM"}
          </span>
        </div>
        <div className="flex items-center gap-2 shrink-0 text-[11px] text-slate-500">
          <span className="inline-flex items-center gap-1 font-mono">
            <Clock className="h-3 w-3" />
            {trace.latency_ms}ms
          </span>
          {trace.success ? (
            <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
          ) : (
            <ShieldAlert className="h-3.5 w-3.5 text-rose-600" />
          )}
        </div>
      </button>

      {expanded && (
        <div className="grid grid-cols-1 gap-2 p-3 sm:grid-cols-2 border-t border-slate-100">
          <div>
            <p className="mb-1 text-[10px] font-bold uppercase tracking-wider text-slate-500">
              Request Payload (PII Masked)
            </p>
            <pre className="max-h-44 overflow-auto rounded-lg bg-slate-900 p-2 font-mono text-[11px] leading-relaxed text-emerald-300">
              {JSON.stringify(trace.request_payload, null, 2)}
            </pre>
          </div>
          <div>
            <p className="mb-1 text-[10px] font-bold uppercase tracking-wider text-slate-500">
              Response Payload
            </p>
            <pre className="max-h-44 overflow-auto rounded-lg bg-slate-900 p-2 font-mono text-[11px] leading-relaxed text-sky-300">
              {JSON.stringify(trace.response_payload, null, 2)}
            </pre>
          </div>
        </div>
      )}
    </div>
  );
}

export default function McpInspector({
  traces = [],
  officerPending,
  officerStats,
  officerLoading = false,
  onRefreshOfficer,
}) {
  const pendingApps = officerPending?.data?.applications || [];
  const pendingMode = officerPending?.trace?.mode || officerStats?.mode || "sqlite_simulator";
  const totalCount = officerStats?.stats?.total ?? pendingApps.length;
  const byStatus = officerStats?.stats?.by_status || {};

  return (
    <div className="space-y-4">
      {/* Citizen MCP Call Traces */}
      <div>
        <h4 className="mb-2 flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-indigo-900">
          <Activity className="h-4 w-4 text-indigo-600" />
          <span>SewaSetu Citizen MCP Inspector ({traces.length})</span>
        </h4>
        {traces.length === 0 ? (
          <div className="rounded-xl border border-dashed border-slate-200 bg-slate-50 p-4 text-center text-xs text-slate-500">
            No MCP tool calls yet. Complete verbal confirmation (Path A) or track an existing application (Path B) to inspect live JSON traces.
          </div>
        ) : (
          <div className="space-y-2.5">
            {traces.map((tr, idx) => (
              <TraceCard key={`${tr.id || idx}-${tr.created_at}`} trace={tr} />
            ))}
          </div>
        )}
      </div>

      {/* Live SewaSetu Officer Review Queue */}
      <div className="rounded-xl border border-indigo-200 bg-indigo-50/40 p-3.5">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h4 className="flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-indigo-950">
              <Server className="h-4 w-4 text-indigo-700" />
              <span>SewaSetu Officer Review Queue</span>
              <span className="rounded-full bg-white px-2 py-0.5 text-[10px] font-bold text-indigo-800 border border-indigo-200">
                {pendingMode === "live_mcp" ? "LIVE OFFICER MCP" : "SQLITE SIMULATOR"}
              </span>
            </h4>
            <p className="mt-0.5 text-[11px] text-slate-600">
              Total Records: <span className="font-bold text-slate-900">{totalCount}</span>
              {Object.entries(byStatus).length > 0 && (
                <span className="ml-2">
                  (
                  {Object.entries(byStatus)
                    .map(([k, v]) => `${k}: ${v}`)
                    .join(" · ")}
                  )
                </span>
              )}
            </p>
          </div>
          <button
            type="button"
            disabled={officerLoading}
            onClick={onRefreshOfficer}
            className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-300 bg-white px-2.5 py-1 text-xs font-semibold text-indigo-800 transition hover:bg-indigo-100 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${officerLoading ? "animate-spin" : ""}`} />
            <span>Refresh Queue</span>
          </button>
        </div>

        {pendingApps.length === 0 ? (
          <p className="rounded-lg bg-white p-3 text-center text-xs text-slate-600 border border-slate-200 whitespace-pre-line">
            {officerPending?.data?.raw_text || "No pending applications in queue."}
          </p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
            <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
              <thead className="bg-slate-50 text-[10px] font-bold uppercase text-slate-500">
                <tr>
                  <th className="px-3 py-2">App ID</th>
                  <th className="px-3 py-2">Applicant</th>
                  <th className="px-3 py-2">Block / Village</th>
                  <th className="px-3 py-2">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {pendingApps.map((app, i) => (
                  <tr key={app.application_id || i} className="hover:bg-slate-50">
                    <td className="px-3 py-2 font-mono font-semibold text-indigo-900">
                      {app.application_id || app.id}
                    </td>
                    <td className="px-3 py-2 font-medium text-slate-800">
                      {app.applicant_name || app.name}
                    </td>
                    <td className="px-3 py-2 text-slate-600">
                      {app.block}
                      {app.village ? `, ${app.village}` : ""}
                    </td>
                    <td className="px-3 py-2">
                      <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-bold text-amber-900">
                        {app.status}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
