import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ApiClientError, apiClient } from "../api/client";
import { LatencyChart } from "../components/LatencyChart";
import { Layout } from "../components/Layout";
import { StatusBadge } from "../components/StatusBadge";
import { useAuth } from "../context/AuthContext";
import { useVmUpdates } from "../hooks/useVmUpdates";
import type { DashboardSummary, VmDetail } from "../types";

export function DashboardPage() {
  const { refreshUser } = useAuth();
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [vms, setVms] = useState<VmDetail[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    try {
      const [summaryRes, vmsRes] = await Promise.all([
        apiClient.getDashboardSummary(),
        apiClient.listVms(8),
      ]);
      setSummary(summaryRes);
      setVms(vmsRes.items);
      setError(null);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load dashboard metrics.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
    void refreshUser();
  }, [loadData, refreshUser]);

  const { connectionMode } = useVmUpdates({
    onRefresh: async () => {
      await loadData();
      await refreshUser();
    },
  });

  return (
    <Layout summaryOverride={summary} connectionMode={connectionMode}>
      <div className="flex flex-wrap items-center justify-between gap-4 mb-6">
        <div>
          <h1 className="text-2xl font-bold text-white">Control Plane Overview</h1>
          <p className="text-sm text-slate-400">
            Real-time VM fleet activity, execution outcomes, and provisioning latency.
          </p>
        </div>

        <div className="flex items-center gap-3">
          <Link
            to="/vms"
            className="rounded-lg bg-sky-500 px-4 py-2 text-sm font-semibold text-slate-950 hover:bg-sky-400"
          >
            Launch MicroVM
          </Link>
          <Link
            to="/api-keys"
            className="rounded-lg border border-slate-700 bg-slate-900 px-4 py-2 text-sm font-medium text-slate-200 hover:bg-slate-800"
          >
            Manage API Keys
          </Link>
        </div>
      </div>

      {error && (
        <div
          role="alert"
          className="mb-6 rounded-xl border border-rose-700/60 bg-rose-950/60 p-4 text-sm text-rose-200 flex items-center justify-between gap-4"
        >
          <span>{error}</span>
          <button
            type="button"
            onClick={() => void loadData()}
            className="rounded-md border border-rose-500/40 px-3 py-1 text-xs font-medium hover:bg-rose-900/50"
          >
            Retry
          </button>
        </div>
      )}

      {loading && !summary ? (
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-8 text-center text-sm text-slate-400">
          Loading dashboard summary…
        </div>
      ) : (
        summary && (
          <div className="space-y-6">
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
              <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                <div className="text-xs font-medium text-slate-400 uppercase tracking-wide">
                  Active VMs
                </div>
                <div className="mt-2 text-3xl font-bold text-white">{summary.active_vm_count}</div>
                <div className="mt-1 text-xs text-slate-400">
                  of {summary.total_vm_count} total VMs created
                </div>
              </div>

              <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                <div className="text-xs font-medium text-slate-400 uppercase tracking-wide">
                  Total Executions
                </div>
                <div className="mt-2 text-3xl font-bold text-white">
                  {summary.total_execution_count}
                </div>
                <div className="mt-1 text-xs text-slate-400">Bounded commands run inside VMs</div>
              </div>

              <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                <div className="text-xs font-medium text-slate-400 uppercase tracking-wide">
                  Succeeded Executions
                </div>
                <div className="mt-2 text-3xl font-bold text-emerald-400">
                  {summary.succeeded_execution_count}
                </div>
                <div className="mt-1 text-xs text-slate-400">Exit code 0 completions</div>
              </div>

              <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                <div className="text-xs font-medium text-slate-400 uppercase tracking-wide">
                  Failed / Timed Out
                </div>
                <div className="mt-2 text-3xl font-bold text-rose-400">
                  {summary.failed_execution_count}
                </div>
                <div className="mt-1 text-xs text-slate-400">
                  Non-zero exit, timeout, or runtime failure
                </div>
              </div>
            </div>

            <LatencyChart summary={summary} />

            <div className="rounded-xl border border-slate-800 bg-slate-900/70 overflow-hidden">
              <div className="flex items-center justify-between px-5 py-4 border-b border-slate-800">
                <h2 className="text-sm font-semibold text-white">Recent MicroVMs</h2>
                <Link to="/vms" className="text-xs font-medium text-sky-400 hover:text-sky-300">
                  View all →
                </Link>
              </div>

              {vms.length === 0 ? (
                <div className="p-8 text-center text-sm text-slate-400">
                  No microVMs launched yet.{" "}
                  <Link to="/vms" className="text-sky-400 hover:underline">
                    Create your first microVM
                  </Link>
                  .
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead className="bg-slate-950/60 text-xs uppercase text-slate-400">
                      <tr>
                        <th className="px-5 py-3 font-medium">VM ID</th>
                        <th className="px-5 py-3 font-medium">Status</th>
                        <th className="px-5 py-3 font-medium">Profile / Image</th>
                        <th className="px-5 py-3 font-medium">Runtime</th>
                        <th className="px-5 py-3 font-medium">Created</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800">
                      {vms.map((vm) => (
                        <tr key={vm.id} className="hover:bg-slate-800/40">
                          <td className="px-5 py-3 font-mono text-xs">
                            <Link
                              to={`/vms/${vm.id}`}
                              className="text-sky-400 hover:text-sky-300 hover:underline"
                            >
                              {vm.id}
                            </Link>
                          </td>
                          <td className="px-5 py-3">
                            <StatusBadge status={vm.status} />
                          </td>
                          <td className="px-5 py-3 text-slate-300">
                            {vm.profile} / {vm.image}
                          </td>
                          <td className="px-5 py-3 text-xs text-slate-300">
                            {vm.runtime_mode}
                            {vm.is_simulated ? " (simulated)" : ""}
                          </td>
                          <td className="px-5 py-3 text-xs text-slate-400">
                            {new Date(vm.created_at).toLocaleString()}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>
        )
      )}
    </Layout>
  );
}
