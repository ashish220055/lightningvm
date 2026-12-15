import { useEffect, useState } from "react";
import { Link, NavLink, useNavigate } from "react-router-dom";
import { apiClient } from "../api/client";
import { useAuth } from "../context/AuthContext";
import type { LiveConnectionMode } from "../hooks/useVmUpdates";
import type { DashboardSummary } from "../types";

interface LayoutProps {
  children: React.ReactNode;
  summaryOverride?: DashboardSummary | null;
  connectionMode?: LiveConnectionMode;
}

export function Layout({ children, summaryOverride, connectionMode }: LayoutProps) {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const [fallbackSummary, setFallbackSummary] = useState<DashboardSummary | null>(null);
  const [signingOut, setSigningOut] = useState(false);

  const summary = summaryOverride ?? fallbackSummary;

  useEffect(() => {
    if (summaryOverride !== undefined) {
      return;
    }
    let active = true;
    apiClient
      .getDashboardSummary()
      .then((data) => {
        if (active) setFallbackSummary(data);
      })
      .catch(() => {
        // Summary banner fallback ignores transient errors; page handles full error state.
      });
    return () => {
      active = false;
    };
  }, [summaryOverride]);

  async function handleLogout() {
    setSigningOut(true);
    try {
      await logout();
      navigate("/login", { replace: true });
    } finally {
      setSigningOut(false);
    }
  }

  const navClass = ({ isActive }: { isActive: boolean }) =>
    `px-3 py-1.5 rounded-md text-sm font-medium transition-colors ${
      isActive
        ? "bg-sky-500/20 text-sky-300 border border-sky-500/30"
        : "text-slate-300 hover:text-white hover:bg-slate-800"
    }`;

  return (
    <div className="min-h-screen flex flex-col bg-slate-950 text-slate-100">
      <header className="border-b border-slate-800 bg-slate-900/90 backdrop-blur sticky top-0 z-20">
        <div className="mx-auto max-w-6xl px-4 sm:px-6 py-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-6">
            <Link to="/dashboard" className="flex items-center gap-2 font-semibold text-white">
              <span className="inline-flex h-7 w-7 items-center justify-center rounded-md bg-sky-500/20 text-sky-400 border border-sky-500/30 font-bold">
                ⚡
              </span>
              <span>LightningVM</span>
            </Link>

            <nav className="flex items-center gap-1" aria-label="Main navigation">
              <NavLink to="/dashboard" className={navClass}>
                Dashboard
              </NavLink>
              <NavLink to="/vms" className={navClass}>
                MicroVMs
              </NavLink>
              <NavLink to="/api-keys" className={navClass}>
                API Keys
              </NavLink>
            </nav>
          </div>

          <div className="flex flex-wrap items-center gap-3 text-xs">
            {connectionMode && (
              <span
                data-testid="live-connection-indicator"
                className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-medium ${
                  connectionMode === "websocket"
                    ? "border-emerald-700/60 bg-emerald-950/60 text-emerald-300"
                    : connectionMode === "polling"
                      ? "border-amber-700/60 bg-amber-950/60 text-amber-300"
                      : "border-slate-700 bg-slate-900 text-slate-300"
                }`}
              >
                <span
                  className={`h-1.5 w-1.5 rounded-full ${
                    connectionMode === "websocket"
                      ? "bg-emerald-400"
                      : connectionMode === "polling"
                        ? "bg-amber-400"
                        : "bg-slate-400"
                  }`}
                />
                {connectionMode === "websocket"
                  ? "Live (WebSocket)"
                  : connectionMode === "polling"
                    ? "Polling fallback"
                    : "Connecting…"}
              </span>
            )}

            {summary && !summary.is_simulated && summary.compute_hosts_online !== undefined && (
              <span
                data-testid="compute-host-indicator"
                className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-medium ${
                  summary.compute_hosts_online > 0
                    ? "border-emerald-700/60 bg-emerald-950/60 text-emerald-300"
                    : "border-rose-700/60 bg-rose-950/60 text-rose-300"
                }`}
              >
                <span
                  className={`h-1.5 w-1.5 rounded-full ${
                    summary.compute_hosts_online > 0 ? "bg-emerald-400" : "bg-rose-400"
                  }`}
                />
                {summary.compute_hosts_online > 0
                  ? `Compute: Online (${summary.compute_hosts_online}/${summary.compute_hosts_total ?? summary.compute_hosts_online})`
                  : "Compute: Offline"}
              </span>
            )}

            {user?.quotas && (
              <span className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-300">
                Quota: {user.quotas.active_vm_count}/{user.quotas.max_concurrent_vms} active VMs
              </span>
            )}

            {user && <span className="text-slate-400 hidden sm:inline">{user.email}</span>}

            <button
              type="button"
              onClick={handleLogout}
              disabled={signingOut}
              className="rounded-md border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-50"
            >
              {signingOut ? "Signing out…" : "Sign out"}
            </button>
          </div>
        </div>

        {summary && !summary.is_simulated && summary.compute_hosts_online === 0 && (
          <div
            role="status"
            data-testid="compute-offline-banner"
            className="border-t border-rose-700/50 bg-rose-950/80 px-4 py-2 text-center text-xs font-medium text-rose-200"
          >
            Compute Host Offline — The private Firecracker compute node is currently offline or
            unreachable over WireGuard. Control plane history remains available; new microVM
            launches require an online compute node (no silent mock fallback).
          </div>
        )}

        {summary?.is_simulated && (
          <div
            role="status"
            data-testid="simulated-runtime-banner"
            className="border-t border-amber-700/50 bg-amber-950/80 px-4 py-2 text-center text-xs font-medium text-amber-200"
          >
            Simulated Runtime Mode ({summary.runtime_mode}) — MicroVMs and executions are handled by{" "}
            <code className="font-mono text-amber-100">MockRuntimeAdapter</code> and are not running on real KVM/Firecracker hardware.
          </div>
        )}
      </header>

      <main className="mx-auto w-full max-w-6xl flex-1 px-4 sm:px-6 py-6">{children}</main>
    </div>
  );
}
