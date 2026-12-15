import { FormEvent, useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ApiClientError, apiClient } from "../api/client";
import { Layout } from "../components/Layout";
import { StatusBadge } from "../components/StatusBadge";
import { useAuth } from "../context/AuthContext";
import { useVmUpdates } from "../hooks/useVmUpdates";
import type { ExecutionDetail, VmDetail, VmEvent } from "../types";

const STOPPABLE_STATUSES = new Set(["queued", "provisioning", "starting", "ready"]);
const ACTIVE_EXECUTION_STATUSES = new Set(["queued", "running"]);

export function VmDetailPage() {
  const { vmId } = useParams<{ vmId: string }>();
  const { refreshUser } = useAuth();

  const [vm, setVm] = useState<VmDetail | null>(null);
  const [events, setEvents] = useState<VmEvent[]>([]);
  const [executions, setExecutions] = useState<ExecutionDetail[]>([]);
  const [selectedExecutionId, setSelectedExecutionId] = useState<string | null>(null);

  const [command, setCommand] = useState('python3 -c "print(\'hello from LightningVM\')"');
  const [timeoutSeconds, setTimeoutSeconds] = useState("10");
  const [loading, setLoading] = useState(true);
  const [runningCommand, setRunningCommand] = useState(false);
  const [stoppingVm, setStoppingVm] = useState(false);
  const [cancellingId, setCancellingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    if (!vmId) return;
    try {
      const [vmData, eventList, executionList] = await Promise.all([
        apiClient.getVm(vmId),
        apiClient.getVmEvents(vmId),
        apiClient.listVmExecutions(vmId),
      ]);
      setVm(vmData);
      setEvents(eventList);
      setExecutions(executionList);
      setSelectedExecutionId((prev) => prev ?? executionList[0]?.id ?? null);
      setError(null);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load VM details.");
    } finally {
      setLoading(false);
    }
  }, [vmId]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const { connectionMode } = useVmUpdates({
    enabled: Boolean(vmId),
    vmId,
    onRefresh: async () => {
      await loadAll();
      await refreshUser();
    },
  });

  const hasActiveExecution = executions.some((ex) => ACTIVE_EXECUTION_STATUSES.has(ex.status));

  useEffect(() => {
    if (!hasActiveExecution || !vmId) return;
    const timer = window.setInterval(() => {
      void loadAll();
    }, 1000);
    return () => window.clearInterval(timer);
  }, [hasActiveExecution, vmId, loadAll]);

  async function handleRunCommand(e: FormEvent) {
    e.preventDefault();
    if (!vmId || !command.trim()) return;
    setError(null);
    setRunningCommand(true);
    try {
      const timeoutNum = Math.max(1, Number(timeoutSeconds) || 10);
      const accepted = await apiClient.createExecution(vmId, {
        command,
        timeout_seconds: timeoutNum,
      });
      setSelectedExecutionId(accepted.id);
      await loadAll();
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err.requestId
            ? `${err.message} (${err.code}, ref ${err.requestId})`
            : err.message
          : "Failed to run command.",
      );
    } finally {
      setRunningCommand(false);
    }
  }

  async function handleStopVm() {
    if (!vmId) return;
    setError(null);
    setStoppingVm(true);
    try {
      await apiClient.stopVm(vmId);
      await loadAll();
      await refreshUser();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to stop VM.");
    } finally {
      setStoppingVm(false);
    }
  }

  async function handleCancelExecution(executionId: string) {
    setError(null);
    setCancellingId(executionId);
    try {
      await apiClient.cancelExecution(executionId);
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to cancel execution.");
    } finally {
      setCancellingId(null);
    }
  }

  const selectedExecution =
    executions.find((ex) => ex.id === selectedExecutionId) ?? executions[0] ?? null;

  const provisioningLatencyMs =
    vm?.ready_at && vm?.requested_at
      ? Math.max(0, new Date(vm.ready_at).getTime() - new Date(vm.requested_at).getTime())
      : null;

  return (
    <Layout connectionMode={connectionMode}>
      <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
        <div>
          <Link to="/vms" className="text-xs text-sky-400 hover:underline">
            ← Back to MicroVMs
          </Link>
          <h1 className="mt-1 text-xl font-bold text-white font-mono break-all">
            {vmId ?? "MicroVM"}
          </h1>
        </div>

        {vm && STOPPABLE_STATUSES.has(vm.status) && (
          <button
            type="button"
            onClick={() => void handleStopVm()}
            disabled={stoppingVm}
            className="rounded-lg border border-rose-700/60 bg-rose-950/60 px-4 py-2 text-sm font-semibold text-rose-200 hover:bg-rose-900/60 disabled:opacity-50"
          >
            {stoppingVm ? "Stopping VM…" : "Stop VM"}
          </button>
        )}
      </div>

      {error && (
        <div
          role="alert"
          className="mb-6 rounded-xl border border-rose-700/60 bg-rose-950/60 p-4 text-sm text-rose-200"
        >
          {error}
        </div>
      )}

      {loading && !vm ? (
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-8 text-center text-sm text-slate-400">
          Loading VM details…
        </div>
      ) : (
        vm && (
          <div className="space-y-6">
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
              <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-4 text-sm">
                <div>
                  <div className="text-xs text-slate-400 mb-1">Status</div>
                  <StatusBadge status={vm.status} />
                </div>
                <div>
                  <div className="text-xs text-slate-400 mb-1">Profile / Image</div>
                  <div className="font-medium text-slate-100">
                    {vm.profile} / {vm.image}
                  </div>
                </div>
                <div>
                  <div className="text-xs text-slate-400 mb-1">Runtime</div>
                  <div className="font-medium text-slate-100">
                    {vm.runtime_mode}
                    {vm.is_simulated ? " (Simulated)" : ""}
                  </div>
                </div>
                <div>
                  <div className="text-xs text-slate-400 mb-1">Provision Latency</div>
                  <div className="font-mono text-slate-100">
                    {provisioningLatencyMs !== null ? `${provisioningLatencyMs} ms` : "—"}
                  </div>
                </div>
                <div>
                  <div className="text-xs text-slate-400 mb-1">Host VM ID</div>
                  <div className="font-mono text-xs text-slate-300 truncate">
                    {vm.host_vm_id ?? "—"}
                  </div>
                </div>
                <div>
                  <div className="text-xs text-slate-400 mb-1">Expires At</div>
                  <div className="text-xs text-slate-300">
                    {new Date(vm.expires_at).toLocaleString()}
                  </div>
                </div>
              </div>

              {vm.failure_message && (
                <div className="mt-4 rounded-lg border border-rose-800 bg-rose-950/50 px-3 py-2 text-xs text-rose-200">
                  Failure ({vm.failure_code ?? "ERROR"}): {vm.failure_message}
                </div>
              )}
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
              <div className="lg:col-span-2 rounded-xl border border-slate-800 bg-slate-900/70 p-5 space-y-5">
                <div>
                  <h2 className="text-sm font-semibold text-white">Bounded Execution Console</h2>
                  <p className="text-xs text-slate-400">
                    Run non-interactive commands inside the guest VM with strict timeout and output
                    limits.
                  </p>
                </div>

                <form onSubmit={handleRunCommand} className="space-y-3">
                  <div>
                    <label
                      htmlFor="exec-command"
                      className="block text-xs font-medium text-slate-300 mb-1"
                    >
                      Command
                    </label>
                    <textarea
                      id="exec-command"
                      rows={3}
                      required
                      value={command}
                      onChange={(e) => setCommand(e.target.value)}
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
                    />
                  </div>

                  <div className="flex flex-wrap items-end justify-between gap-3">
                    <div>
                      <label
                        htmlFor="exec-timeout"
                        className="block text-xs font-medium text-slate-300 mb-1"
                      >
                        Timeout (seconds)
                      </label>
                      <input
                        id="exec-timeout"
                        type="number"
                        min={1}
                        max={60}
                        value={timeoutSeconds}
                        onChange={(e) => setTimeoutSeconds(e.target.value)}
                        className="w-28 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-sm text-white focus:border-sky-500 focus:outline-none"
                      />
                    </div>

                    <button
                      type="submit"
                      disabled={runningCommand || vm.status !== "ready"}
                      className="rounded-lg bg-sky-500 px-4 py-2 text-sm font-semibold text-slate-950 hover:bg-sky-400 disabled:opacity-50"
                    >
                      {runningCommand
                        ? "Submitting…"
                        : vm.status !== "ready"
                          ? `VM is ${vm.status}`
                          : "Run Command"}
                    </button>
                  </div>
                </form>

                {executions.length === 0 ? (
                  <div className="rounded-lg border border-dashed border-slate-800 p-6 text-center text-sm text-slate-400">
                    No commands executed on this VM yet.
                  </div>
                ) : (
                  <div className="space-y-4">
                    <div className="flex flex-wrap gap-2">
                      {executions.map((ex) => (
                        <button
                          key={ex.id}
                          type="button"
                          onClick={() => setSelectedExecutionId(ex.id)}
                          className={`rounded-lg border px-3 py-1.5 text-left text-xs transition-colors ${
                            selectedExecution?.id === ex.id
                              ? "border-sky-500/60 bg-sky-950/50 text-white"
                              : "border-slate-800 bg-slate-950 text-slate-300 hover:border-slate-700"
                          }`}
                        >
                          <div className="flex items-center gap-2">
                            <StatusBadge status={ex.status} />
                            <span className="font-mono truncate max-w-[180px]">{ex.command}</span>
                          </div>
                        </button>
                      ))}
                    </div>

                    {selectedExecution && (
                      <div className="rounded-xl border border-slate-800 bg-slate-950 p-4 space-y-3">
                        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                          <div className="flex items-center gap-2">
                            <StatusBadge status={selectedExecution.status} />
                            <span className="text-slate-400">
                              Exit code:{" "}
                              <strong className="text-slate-200 font-mono">
                                {selectedExecution.exit_code ?? "—"}
                              </strong>
                            </span>
                            <span className="text-slate-400">
                              Duration:{" "}
                              <strong className="text-slate-200 font-mono">
                                {selectedExecution.duration_ms !== null
                                  ? `${selectedExecution.duration_ms} ms`
                                  : "—"}
                              </strong>
                            </span>
                          </div>

                          {ACTIVE_EXECUTION_STATUSES.has(selectedExecution.status) && (
                            <button
                              type="button"
                              onClick={() => void handleCancelExecution(selectedExecution.id)}
                              disabled={cancellingId === selectedExecution.id}
                              className="rounded border border-rose-700/60 bg-rose-950/60 px-2.5 py-1 text-xs font-medium text-rose-200 hover:bg-rose-900/60 disabled:opacity-50"
                            >
                              {cancellingId === selectedExecution.id ? "Cancelling…" : "Cancel"}
                            </button>
                          )}
                        </div>

                        <div>
                          <div className="text-xs font-medium text-slate-400 mb-1">stdout</div>
                          <pre
                            data-testid="execution-stdout"
                            className="rounded-lg border border-slate-800 bg-slate-900 p-3 font-mono text-xs text-emerald-300 whitespace-pre-wrap break-words max-h-60 overflow-auto"
                          >
                            {selectedExecution.stdout || "(empty)"}
                          </pre>
                        </div>

                        {selectedExecution.stderr && (
                          <div>
                            <div className="text-xs font-medium text-slate-400 mb-1">stderr</div>
                            <pre
                              data-testid="execution-stderr"
                              className="rounded-lg border border-rose-900/50 bg-rose-950/30 p-3 font-mono text-xs text-rose-300 whitespace-pre-wrap break-words max-h-48 overflow-auto"
                            >
                              {selectedExecution.stderr}
                            </pre>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
                <h2 className="text-sm font-semibold text-white mb-4">Lifecycle Event Timeline</h2>
                {events.length === 0 ? (
                  <div className="text-sm text-slate-400">No lifecycle events recorded yet.</div>
                ) : (
                  <ol className="space-y-3 border-l border-slate-800 pl-4">
                    {events.map((ev) => (
                      <li key={ev.id} className="relative text-xs">
                        <span className="absolute -left-[21px] top-1.5 h-2.5 w-2.5 rounded-full bg-sky-400 ring-4 ring-slate-900" />
                        <div className="font-medium text-slate-200">{ev.event_type}</div>
                        <div className="text-slate-400">
                          {ev.from_status ?? "none"} →{" "}
                          <span className="text-slate-200 font-medium">{ev.to_status}</span>
                        </div>
                        <div className="text-[11px] text-slate-500 mt-0.5">
                          {new Date(ev.created_at).toLocaleString()}
                        </div>
                      </li>
                    ))}
                  </ol>
                )}
              </div>
            </div>
          </div>
        )
      )}
    </Layout>
  );
}
