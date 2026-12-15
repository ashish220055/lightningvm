import { FormEvent, useCallback, useEffect, useState } from "react";
import { ApiClientError, apiClient } from "../api/client";
import { Layout } from "../components/Layout";
import type { ApiKeyCreateResponse, ApiKeyMetadata } from "../types";

export function ApiKeysPage() {
  const [keys, setKeys] = useState<ApiKeyMetadata[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [expiresInDays, setExpiresInDays] = useState("30");
  const [creating, setCreating] = useState(false);
  const [createdKey, setCreatedKey] = useState<ApiKeyCreateResponse | null>(null);
  const [revokingId, setRevokingId] = useState<string | null>(null);

  const loadKeys = useCallback(async () => {
    try {
      const list = await apiClient.listApiKeys();
      setKeys(list);
      setError(null);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load API keys.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadKeys();
  }, [loadKeys]);

  async function handleCreate(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setCreating(true);
    try {
      const daysNum = expiresInDays.trim() ? Number(expiresInDays) : undefined;
      const res = await apiClient.createApiKey({
        name: name.trim(),
        expires_in_days: daysNum && Number.isFinite(daysNum) ? daysNum : undefined,
      });
      setCreatedKey(res);
      setName("");
      await loadKeys();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to create API key.");
    } finally {
      setCreating(false);
    }
  }

  async function handleRevoke(keyId: string) {
    setError(null);
    setRevokingId(keyId);
    try {
      await apiClient.revokeApiKey(keyId);
      await loadKeys();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to revoke API key.");
    } finally {
      setRevokingId(null);
    }
  }

  return (
    <Layout>
      <div className="mb-6">
        <h1 className="text-2xl font-bold text-white">API Keys</h1>
        <p className="text-sm text-slate-400">
          Create scoped <code className="font-mono text-slate-300">lvm_...</code> bearer keys for
          CLI or programmatic access. Keys are shown only once upon creation.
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

      {createdKey && (
        <div
          role="status"
          className="mb-6 rounded-xl border border-emerald-700/60 bg-emerald-950/50 p-4 text-sm text-emerald-100"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
            <span className="font-semibold">
              API key created for &ldquo;{createdKey.name}&rdquo; — copy it now!
            </span>
            <button
              type="button"
              onClick={() => setCreatedKey(null)}
              className="text-xs text-emerald-300 hover:underline"
            >
              Dismiss
            </button>
          </div>
          <code
            data-testid="revealed-api-key"
            className="block rounded-lg border border-emerald-800 bg-slate-950 px-3 py-2 font-mono text-xs text-emerald-300 break-all"
          >
            {createdKey.api_key}
          </code>
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <form
          onSubmit={handleCreate}
          className="rounded-xl border border-slate-800 bg-slate-900/70 p-5 space-y-4 h-fit"
        >
          <h2 className="text-sm font-semibold text-white">Create API Key</h2>

          <div>
            <label htmlFor="key-name" className="block text-xs font-medium text-slate-300 mb-1">
              Key Name
            </label>
            <input
              id="key-name"
              type="text"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="ci-runner"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white placeholder-slate-500 focus:border-sky-500 focus:outline-none"
            />
          </div>

          <div>
            <label htmlFor="key-expiry" className="block text-xs font-medium text-slate-300 mb-1">
              Expires In (days, optional)
            </label>
            <input
              id="key-expiry"
              type="number"
              min={1}
              max={365}
              value={expiresInDays}
              onChange={(e) => setExpiresInDays(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white focus:border-sky-500 focus:outline-none"
            />
          </div>

          <button
            type="submit"
            disabled={creating}
            className="w-full rounded-lg bg-sky-500 px-4 py-2 text-sm font-semibold text-slate-950 hover:bg-sky-400 disabled:opacity-50"
          >
            {creating ? "Generating…" : "Generate API Key"}
          </button>
        </form>

        <div className="lg:col-span-2 rounded-xl border border-slate-800 bg-slate-900/70 overflow-hidden">
          <div className="px-5 py-4 border-b border-slate-800">
            <h2 className="text-sm font-semibold text-white">Existing Keys</h2>
          </div>

          {loading ? (
            <div className="p-8 text-center text-sm text-slate-400">Loading API keys…</div>
          ) : keys.length === 0 ? (
            <div className="p-8 text-center text-sm text-slate-400">
              No API keys yet. Generate one to authenticate scripts or CI pipelines.
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="bg-slate-950/60 text-xs uppercase text-slate-400">
                  <tr>
                    <th className="px-5 py-3 font-medium">Name</th>
                    <th className="px-5 py-3 font-medium">Prefix</th>
                    <th className="px-5 py-3 font-medium">Status</th>
                    <th className="px-5 py-3 font-medium">Expires</th>
                    <th className="px-5 py-3 font-medium text-right">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800">
                  {keys.map((item) => {
                    const isRevoked = Boolean(item.revoked_at);
                    return (
                      <tr key={item.id}>
                        <td className="px-5 py-3 font-medium text-white">{item.name}</td>
                        <td className="px-5 py-3 font-mono text-xs text-slate-300">
                          {item.key_prefix}…
                        </td>
                        <td className="px-5 py-3 text-xs">
                          {isRevoked ? (
                            <span className="text-rose-400">Revoked</span>
                          ) : (
                            <span className="text-emerald-400">Active</span>
                          )}
                        </td>
                        <td className="px-5 py-3 text-xs text-slate-400">
                          {item.expires_at ? new Date(item.expires_at).toLocaleDateString() : "Never"}
                        </td>
                        <td className="px-5 py-3 text-right">
                          {!isRevoked && (
                            <button
                              type="button"
                              onClick={() => void handleRevoke(item.id)}
                              disabled={revokingId === item.id}
                              className="rounded-md border border-rose-700/60 bg-rose-950/50 px-2.5 py-1 text-xs font-medium text-rose-200 hover:bg-rose-900/60 disabled:opacity-50"
                            >
                              {revokingId === item.id ? "Revoking…" : "Revoke"}
                            </button>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </Layout>
  );
}
