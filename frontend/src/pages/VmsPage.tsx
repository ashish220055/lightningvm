import { FormEvent, useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiClientError, apiClient } from "../api/client";
import { Layout } from "../components/Layout";
import { StatusBadge } from "../components/StatusBadge";
import { useAuth } from "../context/AuthContext";
import { useVmUpdates } from "../hooks/useVmUpdates";
import type { VmDetail, VmImage, VmProfile } from "../types";

const STOPPABLE_STATUSES = new Set(["queued", "provisioning", "starting", "ready"]);

export function VmsPage() {
  const { user, refreshUser } = useAuth();
  const navigate = useNavigate();

  const [vms, setVms] = useState<VmDetail[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [profiles, setProfiles] = useState<VmProfile[]>([]);
  const [images, setImages] = useState<VmImage[]>([]);
  const [selectedProfile, setSelectedProfile] = useState("");
  const [selectedImage, setSelectedImage] = useState("");
  const [ttlSeconds, setTtlSeconds] = useState("600");

  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);
  const [stoppingId, setStoppingId] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadInitial = useCallback(async () => {
    try {
      const [vmsRes, profilesRes, imagesRes] = await Promise.all([
        apiClient.listVms(20),
        apiClient.listProfiles(),
        apiClient.listImages(),
      ]);
      setVms(vmsRes.items);
      setNextCursor(vmsRes.next_cursor);
      setProfiles(profilesRes);
      setImages(imagesRes);
      setSelectedProfile((prev) => prev || profilesRes[0]?.name || "");
      setSelectedImage((prev) => prev || imagesRes[0]?.name || "");
      setError(null);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load microVMs.");
    } finally {
      setLoading(false);
    }
  }, []);

  const refreshList = useCallback(async () => {
    try {
      const vmsRes = await apiClient.listVms(20);
      setVms(vmsRes.items);
      setNextCursor(vmsRes.next_cursor);
    } catch {
      // Preserve existing state on transient background refresh error
    }
  }, []);

  useEffect(() => {
    void loadInitial();
  }, [loadInitial]);

  useEffect(() => {
    if (user?.quotas?.default_vm_ttl_seconds) {
      setTtlSeconds(String(user.quotas.default_vm_ttl_seconds));
    }
  }, [user?.quotas?.default_vm_ttl_seconds]);

  const { connectionMode } = useVmUpdates({
    onRefresh: async () => {
      await refreshList();
      await refreshUser();
    },
  });

  async function handleCreateVm(e: FormEvent) {
    e.preventDefault();
    if (!selectedProfile || !selectedImage) return;
    setError(null);
    setCreating(true);
    try {
      const parsedTtl = ttlSeconds.trim() ? Number(ttlSeconds) : undefined;
      const accepted = await apiClient.createVm({
        profile: selectedProfile,
        image: selectedImage,
        ttl_seconds: parsedTtl && Number.isFinite(parsedTtl) ? parsedTtl : undefined,
      });
      await refreshUser();
      navigate(`/vms/${accepted.id}`);
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err.requestId
            ? `${err.message} (${err.code}, ref ${err.requestId})`
            : err.message
          : "Failed to launch microVM.",
      );
    } finally {
      setCreating(false);
    }
  }

  async function handleStopVm(vmId: string) {
    setError(null);
    setStoppingId(vmId);
    try {
      await apiClient.stopVm(vmId);
      await refreshList();
      await refreshUser();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to stop microVM.");
    } finally {
      setStoppingId(null);
    }
  }

  async function handleLoadMore() {
    if (!nextCursor) return;
    setLoadingMore(true);
    try {
      const page = await apiClient.listVms(20, nextCursor);
      setVms((prev) => [...prev, ...page.items]);
      setNextCursor(page.next_cursor);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load more microVMs.");
    } finally {
      setLoadingMore(false);
    }
  }

  return (
    <Layout connectionMode={connectionMode}>
      <div className="mb-6">
        <h1 className="text-2xl font-bold text-white">MicroVMs</h1>
        <p className="text-sm text-slate-400">
          Provision ephemeral microVMs, inspect lifecycle states, and terminate workloads.
        </p>
      </div>

      {error && (
        <div
          role="alert"
          className="mb-6 rounded-xl border border-rose-700/60 bg-rose-950/60 p-4 text-sm text-rose-200"
        >
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <form
          onSubmit={handleCreateVm}
          className="rounded-xl border border-slate-800 bg-slate-900/70 p-5 space-y-4 h-fit"
        >
          <h2 className="text-sm font-semibold text-white">Launch MicroVM</h2>

          <div>
            <label htmlFor="vm-profile" className="block text-xs font-medium text-slate-300 mb-1">
              VM Profile
            </label>
            <select
              id="vm-profile"
              value={selectedProfile}
              onChange={(e) => setSelectedProfile(e.target.value)}
              disabled={profiles.length === 0}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white focus:border-sky-500 focus:outline-none"
            >
              {profiles.map((profile) => (
                <option key={profile.id} value={profile.name}>
                  {profile.name} ({profile.vcpu} vCPU, {profile.memory_mb} MB RAM)
                </option>
              ))}
            </select>
          </div>

          <div>
            <label htmlFor="vm-image" className="block text-xs font-medium text-slate-300 mb-1">
              Guest Image
            </label>
            <select
              id="vm-image"
              value={selectedImage}
              onChange={(e) => setSelectedImage(e.target.value)}
              disabled={images.length === 0}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white focus:border-sky-500 focus:outline-none"
            >
              {images.map((image) => (
                <option key={image.id} value={image.name}>
                  {image.name} ({image.version}, {image.architecture})
                </option>
              ))}
            </select>
          </div>

          <div>
            <label htmlFor="vm-ttl" className="block text-xs font-medium text-slate-300 mb-1">
              TTL (seconds)
            </label>
            <input
              id="vm-ttl"
              type="number"
              min={user?.quotas?.min_vm_ttl_seconds ?? 30}
              max={user?.quotas?.max_vm_ttl_seconds ?? 3600}
              value={ttlSeconds}
              onChange={(e) => setTtlSeconds(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white focus:border-sky-500 focus:outline-none"
            />
            {user?.quotas && (
              <p className="mt-1 text-xs text-slate-400">
                Allowed range: {user.quotas.min_vm_ttl_seconds}s – {user.quotas.max_vm_ttl_seconds}s
              </p>
            )}
          </div>

          <button
            type="submit"
            disabled={creating || !selectedProfile || !selectedImage}
            className="w-full rounded-lg bg-sky-500 px-4 py-2 text-sm font-semibold text-slate-950 hover:bg-sky-400 disabled:opacity-50"
          >
            {creating ? "Launching…" : "Launch MicroVM"}
          </button>
        </form>

        <div className="lg:col-span-2 rounded-xl border border-slate-800 bg-slate-900/70 overflow-hidden">
          <div className="px-5 py-4 border-b border-slate-800 flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">Your MicroVMs</h2>
            <button
              type="button"
              onClick={() => void refreshList()}
              className="text-xs font-medium text-slate-300 hover:text-white"
            >
              Refresh
            </button>
          </div>

          {loading ? (
            <div className="p-8 text-center text-sm text-slate-400">Loading microVMs…</div>
          ) : vms.length === 0 ? (
            <div className="p-8 text-center text-sm text-slate-400">
              No microVMs created yet. Use the form on the left to launch one.
            </div>
          ) : (
            <div>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead className="bg-slate-950/60 text-xs uppercase text-slate-400">
                    <tr>
                      <th className="px-4 py-3 font-medium">VM ID</th>
                      <th className="px-4 py-3 font-medium">Status</th>
                      <th className="px-4 py-3 font-medium">Profile / Image</th>
                      <th className="px-4 py-3 font-medium">Runtime</th>
                      <th className="px-4 py-3 font-medium text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800">
                    {vms.map((vm) => (
                      <tr key={vm.id} className="hover:bg-slate-800/40">
                        <td className="px-4 py-3 font-mono text-xs">
                          <Link to={`/vms/${vm.id}`} className="text-sky-400 hover:underline">
                            {vm.id}
                          </Link>
                        </td>
                        <td className="px-4 py-3">
                          <StatusBadge status={vm.status} />
                        </td>
                        <td className="px-4 py-3 text-slate-300 text-xs">
                          {vm.profile} / {vm.image}
                        </td>
                        <td className="px-4 py-3 text-xs text-slate-300">
                          {vm.runtime_mode}
                          {vm.is_simulated ? " (simulated)" : ""}
                        </td>
                        <td className="px-4 py-3 text-right space-x-2 whitespace-nowrap">
                          <Link
                            to={`/vms/${vm.id}`}
                            className="inline-block rounded-md border border-slate-700 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-800"
                          >
                            Inspect
                          </Link>
                          {STOPPABLE_STATUSES.has(vm.status) && (
                            <button
                              type="button"
                              onClick={() => void handleStopVm(vm.id)}
                              disabled={stoppingId === vm.id}
                              className="rounded-md border border-rose-700/60 bg-rose-950/50 px-2.5 py-1 text-xs font-medium text-rose-200 hover:bg-rose-900/60 disabled:opacity-50"
                            >
                              {stoppingId === vm.id ? "Stopping…" : "Stop"}
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {nextCursor && (
                <div className="border-t border-slate-800 p-4 text-center">
                  <button
                    type="button"
                    onClick={() => void handleLoadMore()}
                    disabled={loadingMore}
                    className="rounded-md border border-slate-700 bg-slate-900 px-4 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
                  >
                    {loadingMore ? "Loading…" : "Load more"}
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </Layout>
  );
}
