import React from "react";
import {
  Play,
  FastForward,
  SearchCheck,
  Sparkles,
  Square,
  X,
} from "lucide-react";

const PRESET_BADGE_COLORS = {
  preset_assam_widow: "border-orange-200 bg-orange-50/70 hover:border-orange-400",
  preset_bihar_farmer: "border-emerald-200 bg-emerald-50/70 hover:border-emerald-400",
  preset_track_kamala: "border-indigo-200 bg-indigo-50/70 hover:border-indigo-400",
};

export default function DemoPresets({
  presets = [],
  activePreset,
  presetTurnIndex = 0,
  isAutoPlaying = false,
  isBusy = false,
  onSelectPreset,
  onSendNextPresetTurn,
  onToggleAutoPlay,
  onExitPreset,
  onQuickTrack,
}) {
  const totalTurns = activePreset?.turns?.length || 0;
  const remaining = Math.max(0, totalTurns - presetTurnIndex);
  const nextTurn =
    activePreset && presetTurnIndex < totalTurns
      ? activePreset.turns[presetTurnIndex]
      : null;

  return (
    <div className="rounded-2xl border border-slate-200 bg-white p-3.5 shadow-sm">
      <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-xs font-bold uppercase tracking-wider text-slate-600">
          <Sparkles className="h-3.5 w-3.5 text-orange-600" />
          <span>Judge One-Click Demo Scenarios</span>
        </div>
        <button
          type="button"
          disabled={isBusy}
          onClick={onQuickTrack}
          className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-xs font-semibold text-indigo-800 transition hover:bg-indigo-100 disabled:opacity-50"
        >
          <SearchCheck className="h-3.5 w-3.5" />
          <span>Track Existing Application</span>
        </button>
      </div>

      <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
        {presets.map((preset) => {
          const isActive = activePreset?.id === preset.id;
          const colorCls =
            PRESET_BADGE_COLORS[preset.id] ||
            "border-slate-200 bg-slate-50 hover:border-slate-400";
          return (
            <button
              key={preset.id}
              type="button"
              disabled={isBusy && !isActive}
              onClick={() => onSelectPreset(preset)}
              className={`group rounded-xl border p-2.5 text-left transition ${colorCls} ${
                isActive ? "ring-2 ring-indigo-600 ring-offset-1" : ""
              } disabled:opacity-60`}
            >
              <div className="flex items-start justify-between gap-1">
                <span className="text-xs font-bold text-slate-900 leading-snug">
                  {preset.title}
                </span>
                <span className="shrink-0 rounded bg-white/80 px-1.5 py-0.5 text-[10px] font-semibold text-slate-600 border border-slate-200">
                  {preset.turns.length} turns
                </span>
              </div>
              <p className="mt-1 line-clamp-2 text-[11px] leading-relaxed text-slate-600">
                {preset.subtitle}
              </p>
              <div className="mt-2 flex flex-wrap gap-1">
                {preset.highlight_tags.slice(0, 3).map((tag) => (
                  <span
                    key={tag}
                    className="rounded-md bg-white/90 px-1.5 py-0.5 text-[10px] font-medium text-slate-700 border border-slate-200/80"
                  >
                    {tag}
                  </span>
                ))}
              </div>
            </button>
          );
        })}
      </div>

      {activePreset && (
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-indigo-200 bg-indigo-50/70 px-3 py-2">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2 text-xs font-bold text-indigo-950">
              <span>Active: {activePreset.title}</span>
              <span className="rounded-full bg-indigo-600 px-2 py-0.5 text-[10px] font-semibold text-white">
                Step {Math.min(presetTurnIndex, totalTurns)} / {totalTurns}
              </span>
            </div>
            {nextTurn ? (
              <p className="mt-0.5 truncate text-[11px] text-indigo-800">
                Next ({nextTurn.label}): “{nextTurn.text}”
              </p>
            ) : (
              <p className="mt-0.5 text-[11px] font-medium text-emerald-700">
                All scripted preset turns completed! You can download the PDF or type a follow-up.
              </p>
            )}
          </div>

          <div className="flex items-center gap-1.5">
            {remaining > 0 && (
              <>
                <button
                  type="button"
                  disabled={isBusy || isAutoPlaying}
                  onClick={onSendNextPresetTurn}
                  className="inline-flex items-center gap-1 rounded-lg bg-indigo-700 px-2.5 py-1.5 text-xs font-semibold text-white shadow-sm transition hover:bg-indigo-800 disabled:opacity-50"
                >
                  <FastForward className="h-3.5 w-3.5" />
                  <span>Send Next Turn</span>
                </button>
                <button
                  type="button"
                  onClick={onToggleAutoPlay}
                  className={`inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-xs font-semibold shadow-sm transition ${
                    isAutoPlaying
                      ? "bg-rose-600 text-white hover:bg-rose-700"
                      : "bg-orange-600 text-white hover:bg-orange-700"
                  }`}
                >
                  {isAutoPlaying ? (
                    <>
                      <Square className="h-3 w-3 fill-current" />
                      <span>Stop Auto-Play</span>
                    </>
                  ) : (
                    <>
                      <Play className="h-3 w-3 fill-current" />
                      <span>Auto-Play Demo</span>
                    </>
                  )}
                </button>
              </>
            )}
            <button
              type="button"
              onClick={onExitPreset}
              title="Exit Preset Bar"
              className="rounded-lg p-1.5 text-slate-500 hover:bg-white hover:text-slate-800"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
