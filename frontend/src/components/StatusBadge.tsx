import type { ExecutionStatus, VmStatus } from "../types";

const STATUS_STYLES: Record<VmStatus | ExecutionStatus, string> = {
  queued: "bg-slate-800 text-slate-200 border-slate-700",
  provisioning: "bg-amber-950/70 text-amber-300 border-amber-700/60",
  starting: "bg-sky-950/70 text-sky-300 border-sky-700/60",
  running: "bg-sky-950/70 text-sky-300 border-sky-700/60",
  ready: "bg-emerald-950/70 text-emerald-300 border-emerald-700/60",
  succeeded: "bg-emerald-950/70 text-emerald-300 border-emerald-700/60",
  stopping: "bg-orange-950/70 text-orange-300 border-orange-700/60",
  stopped: "bg-slate-900 text-slate-400 border-slate-700",
  expired: "bg-violet-950/70 text-violet-300 border-violet-700/60",
  failed: "bg-rose-950/70 text-rose-300 border-rose-700/60",
  timed_out: "bg-rose-950/70 text-rose-300 border-rose-700/60",
  cancelled: "bg-zinc-900 text-zinc-400 border-zinc-700",
};

export function StatusBadge({ status }: { status: VmStatus | ExecutionStatus }) {
  const style = STATUS_STYLES[status] ?? "bg-slate-800 text-slate-200 border-slate-700";
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium uppercase tracking-wide ${style}`}
    >
      {status.replace("_", " ")}
    </span>
  );
}
