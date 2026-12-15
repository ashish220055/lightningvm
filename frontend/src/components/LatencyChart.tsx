import type { DashboardSummary } from "../types";

export function LatencyChart({ summary }: { summary: DashboardSummary }) {
  const p50 = summary.provisioning_latency_p50_ms;
  const p95 = summary.provisioning_latency_p95_ms;
  const maxVal = Math.max(p50 ?? 0, p95 ?? 0, 1);

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
        <div>
          <h3 className="text-sm font-semibold text-slate-100">
            VM Provisioning Latency (ready_at - requested_at)
          </h3>
          <p className="text-xs text-slate-400">
            Measured across {summary.provisioning_sample_count} ready VM sample
            {summary.provisioning_sample_count === 1 ? "" : "s"}
          </p>
        </div>
        <span className="text-xs rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-slate-300">
          Runtime: {summary.runtime_mode}
        </span>
      </div>

      {summary.provisioning_sample_count === 0 ? (
        <div className="rounded-lg border border-dashed border-slate-800 p-6 text-center text-sm text-slate-400">
          No ready VM samples recorded yet. Launch a microVM to record real provisioning latency.
        </div>
      ) : (
        <div className="space-y-4">
          <div>
            <div className="flex justify-between text-xs mb-1">
              <span className="text-slate-300 font-medium">p50 Latency</span>
              <span className="font-mono text-sky-300">
                {p50 !== null ? `${p50.toFixed(1)} ms` : "—"}
              </span>
            </div>
            <div className="h-3 w-full rounded-full bg-slate-800 overflow-hidden">
              <div
                className="h-full rounded-full bg-sky-500 transition-all"
                style={{ width: `${p50 !== null ? Math.max(6, (p50 / maxVal) * 100) : 0}%` }}
              />
            </div>
          </div>

          <div>
            <div className="flex justify-between text-xs mb-1">
              <span className="text-slate-300 font-medium">p95 Latency</span>
              <span className="font-mono text-emerald-300">
                {p95 !== null ? `${p95.toFixed(1)} ms` : "—"}
              </span>
            </div>
            <div className="h-3 w-full rounded-full bg-slate-800 overflow-hidden">
              <div
                className="h-full rounded-full bg-emerald-500 transition-all"
                style={{ width: `${p95 !== null ? Math.max(6, (p95 / maxVal) * 100) : 0}%` }}
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
