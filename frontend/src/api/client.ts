import type {
  ApiErrorEnvelope,
  ApiKeyCreateResponse,
  ApiKeyMetadata,
  DashboardSummary,
  ExecutionAccepted,
  ExecutionDetail,
  TokenResponse,
  UserResponse,
  VmAccepted,
  VmDetail,
  VmEvent,
  VmImage,
  VmListResponse,
  VmProfile,
} from "../types";

const TOKEN_STORAGE_KEY = "lightningvm.tokens";

export class ApiClientError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId: string | null;

  constructor(message: string, status: number, code = "UNKNOWN_ERROR", requestId: string | null = null) {
    super(message);
    this.name = "ApiClientError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
  }
}

export function getStoredTokens(): TokenResponse | null {
  try {
    const raw = localStorage.getItem(TOKEN_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<TokenResponse>;
    if (!parsed.access_token || !parsed.refresh_token) return null;
    return parsed as TokenResponse;
  } catch {
    return null;
  }
}

export function setStoredTokens(tokens: TokenResponse | null): void {
  if (!tokens) {
    localStorage.removeItem(TOKEN_STORAGE_KEY);
    return;
  }
  localStorage.setItem(TOKEN_STORAGE_KEY, JSON.stringify(tokens));
}

function createIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `lvm-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

let refreshPromise: Promise<TokenResponse | null> | null = null;
let onUnauthorizedCallback: (() => void) | null = null;

export function setOnUnauthorized(cb: (() => void) | null): void {
  onUnauthorizedCallback = cb;
}

async function parseErrorResponse(response: Response): Promise<ApiClientError> {
  const text = await response.text();
  if (text) {
    try {
      const json = JSON.parse(text) as Partial<ApiErrorEnvelope>;
      if (json.error?.message) {
        return new ApiClientError(
          json.error.message,
          response.status,
          json.error.code ?? "API_ERROR",
          json.error.request_id ?? null,
        );
      }
    } catch {
      // fall through to generic message
    }
  }
  return new ApiClientError(
    `Request failed (${response.status} ${response.statusText || "Error"})`,
    response.status,
  );
}

async function attemptTokenRefresh(): Promise<TokenResponse | null> {
  const existing = getStoredTokens();
  if (!existing?.refresh_token) {
    return null;
  }
  if (!refreshPromise) {
    refreshPromise = (async () => {
      try {
        const res = await fetch("/api/v1/auth/refresh", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ refresh_token: existing.refresh_token }),
        });
        if (!res.ok) {
          setStoredTokens(null);
          return null;
        }
        const nextTokens = (await res.json()) as TokenResponse;
        setStoredTokens(nextTokens);
        return nextTokens;
      } catch {
        return null;
      } finally {
        refreshPromise = null;
      }
    })();
  }
  return refreshPromise;
}

interface RequestOptions extends RequestInit {
  auth?: boolean;
  retryOnUnauthorized?: boolean;
}

async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { auth = true, retryOnUnauthorized = true, headers, ...init } = options;
  const requestHeaders = new Headers(headers);
  if (init.body && !requestHeaders.has("Content-Type")) {
    requestHeaders.set("Content-Type", "application/json");
  }

  if (auth) {
    const tokens = getStoredTokens();
    if (tokens?.access_token) {
      requestHeaders.set("Authorization", `Bearer ${tokens.access_token}`);
    }
  }

  const response = await fetch(path, {
    ...init,
    headers: requestHeaders,
  });

  if (response.status === 401 && auth && retryOnUnauthorized) {
    const refreshed = await attemptTokenRefresh();
    if (refreshed) {
      return apiRequest<T>(path, {
        ...options,
        retryOnUnauthorized: false,
      });
    }
    setStoredTokens(null);
    onUnauthorizedCallback?.();
  }

  if (!response.ok) {
    throw await parseErrorResponse(response);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export const apiClient = {
  register(email: string, password: string): Promise<UserResponse> {
    return apiRequest<UserResponse>("/api/v1/auth/register", {
      method: "POST",
      auth: false,
      body: JSON.stringify({ email, password }),
    });
  },

  async login(email: string, password: string): Promise<TokenResponse> {
    const tokens = await apiRequest<TokenResponse>("/api/v1/auth/login", {
      method: "POST",
      auth: false,
      body: JSON.stringify({ email, password }),
    });
    setStoredTokens(tokens);
    return tokens;
  },

  async logout(): Promise<void> {
    const tokens = getStoredTokens();
    try {
      if (tokens?.access_token) {
        await apiRequest<void>("/api/v1/auth/logout", {
          method: "POST",
          retryOnUnauthorized: false,
          body: JSON.stringify(
            tokens.refresh_token ? { refresh_token: tokens.refresh_token } : {},
          ),
        });
      }
    } finally {
      setStoredTokens(null);
    }
  },

  getMe(): Promise<UserResponse> {
    return apiRequest<UserResponse>("/api/v1/users/me");
  },

  getDashboardSummary(): Promise<DashboardSummary> {
    return apiRequest<DashboardSummary>("/api/v1/dashboard/summary");
  },

  listProfiles(): Promise<VmProfile[]> {
    return apiRequest<VmProfile[]>("/api/v1/vm-profiles");
  },

  listImages(): Promise<VmImage[]> {
    return apiRequest<VmImage[]>("/api/v1/vm-images");
  },

  listVms(limit = 50, cursor?: string): Promise<VmListResponse> {
    const params = new URLSearchParams({ limit: String(limit) });
    if (cursor) params.set("cursor", cursor);
    return apiRequest<VmListResponse>(`/api/v1/vms?${params.toString()}`);
  },

  createVm(payload: {
    profile: string;
    image: string;
    ttl_seconds?: number;
  }): Promise<VmAccepted> {
    return apiRequest<VmAccepted>("/api/v1/vms", {
      method: "POST",
      headers: { "Idempotency-Key": createIdempotencyKey() },
      body: JSON.stringify(payload),
    });
  },

  getVm(vmId: string): Promise<VmDetail> {
    return apiRequest<VmDetail>(`/api/v1/vms/${vmId}`);
  },

  stopVm(vmId: string): Promise<VmAccepted> {
    return apiRequest<VmAccepted>(`/api/v1/vms/${vmId}`, {
      method: "DELETE",
    });
  },

  getVmEvents(vmId: string): Promise<VmEvent[]> {
    return apiRequest<VmEvent[]>(`/api/v1/vms/${vmId}/events`);
  },

  listVmExecutions(vmId: string): Promise<ExecutionDetail[]> {
    return apiRequest<ExecutionDetail[]>(`/api/v1/vms/${vmId}/executions`);
  },

  createExecution(
    vmId: string,
    payload: { command: string; timeout_seconds: number },
  ): Promise<ExecutionAccepted> {
    return apiRequest<ExecutionAccepted>(`/api/v1/vms/${vmId}/executions`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  getExecution(executionId: string): Promise<ExecutionDetail> {
    return apiRequest<ExecutionDetail>(`/api/v1/executions/${executionId}`);
  },

  cancelExecution(executionId: string): Promise<ExecutionDetail> {
    return apiRequest<ExecutionDetail>(`/api/v1/executions/${executionId}/cancel`, {
      method: "POST",
    });
  },

  listApiKeys(): Promise<ApiKeyMetadata[]> {
    return apiRequest<ApiKeyMetadata[]>("/api/v1/api-keys");
  },

  createApiKey(payload: {
    name: string;
    expires_in_days?: number;
  }): Promise<ApiKeyCreateResponse> {
    return apiRequest<ApiKeyCreateResponse>("/api/v1/api-keys", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  revokeApiKey(keyId: string): Promise<void> {
    return apiRequest<void>(`/api/v1/api-keys/${keyId}`, {
      method: "DELETE",
    });
  },
};
