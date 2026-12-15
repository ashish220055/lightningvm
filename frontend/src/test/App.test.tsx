import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App";
import { setStoredTokens } from "../api/client";
import { AuthProvider } from "../context/AuthContext";

class MockWebSocket {
  static OPEN = 1;
  static CONNECTING = 0;
  static CLOSED = 3;
  static instances: MockWebSocket[] = [];

  url: string;
  readyState = MockWebSocket.CONNECTING;
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: (() => void) | null = null;
  sent: string[] = [];

  constructor(url: string) {
    this.url = url;
    MockWebSocket.instances.push(this);
  }

  send(data: string) {
    this.sent.push(data);
  }

  close() {
    this.readyState = MockWebSocket.CLOSED;
    this.onclose?.();
  }

  triggerOpen() {
    this.readyState = MockWebSocket.OPEN;
    this.onopen?.();
  }

  triggerMessage(payload: unknown) {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }

  triggerClose() {
    this.readyState = MockWebSocket.CLOSED;
    this.onclose?.();
  }
}

function jsonResponse(body: unknown, status = 200): Response {
  if (status === 204) {
    return new Response(null, { status: 204 });
  }
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function renderApp(initialPath = "/dashboard") {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </MemoryRouter>,
  );
}

describe("LightningVM Frontend", () => {
  beforeEach(() => {
    localStorage.clear();
    MockWebSocket.instances = [];
    vi.stubGlobal("WebSocket", MockWebSocket as unknown as typeof WebSocket);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("redirects unauthorized users from protected routes to login", async () => {
    renderApp("/dashboard");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /sign in/i })).toBeInTheDocument();
    });
  });

  it("displays API error envelopes clearly on failed login", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/auth/login") {
        return jsonResponse(
          {
            error: {
              code: "INVALID_CREDENTIALS",
              message: "Invalid email or password",
              request_id: "req-err-123",
            },
          },
          401,
        );
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    const user = userEvent.setup();
    renderApp("/login");

    await user.type(screen.getByLabelText(/email/i), "bad@example.com");
    await user.type(screen.getByLabelText(/password/i), "wrongpassword123");
    await user.click(screen.getByRole("button", { name: /sign in/i }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Invalid email or password");
    expect(alert).toHaveTextContent("INVALID_CREDENTIALS");
    expect(alert).toHaveTextContent("req-err-123");
  });

  it("completes main user journey E2E and shows simulated runtime banner when is_simulated=true", async () => {
    const vmId = "vm-1111-2222";
    const execId = "exec-9999";
    const apiKeyId = "key-777";

    let vmStatus: "ready" | "stopped" = "ready";
    let executions: Array<Record<string, unknown>> = [];
    let apiKeys: Array<Record<string, unknown>> = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";

      if (url === "/api/v1/auth/register" && method === "POST") {
        return jsonResponse(
          {
            id: "user-1",
            email: "alice@example.com",
            role: "user",
            status: "active",
            created_at: "2026-12-15T10:00:00Z",
          },
          201,
        );
      }

      if (url === "/api/v1/auth/login" && method === "POST") {
        return jsonResponse({
          access_token: "access-tok-1",
          refresh_token: "refresh-tok-1",
          token_type: "bearer",
          expires_in: 900,
        });
      }

      if (url === "/api/v1/users/me") {
        return jsonResponse({
          id: "user-1",
          email: "alice@example.com",
          role: "user",
          status: "active",
          created_at: "2026-12-15T10:00:00Z",
          quotas: {
            active_vm_count: vmStatus === "ready" ? 1 : 0,
            max_concurrent_vms: 5,
            min_vm_ttl_seconds: 30,
            default_vm_ttl_seconds: 600,
            max_vm_ttl_seconds: 3600,
            max_execution_command_bytes: 4096,
            max_execution_output_bytes: 65536,
          },
        });
      }

      if (url === "/api/v1/dashboard/summary") {
        return jsonResponse({
          active_vm_count: vmStatus === "ready" ? 1 : 0,
          total_vm_count: 1,
          total_execution_count: executions.length,
          succeeded_execution_count: executions.length,
          failed_execution_count: 0,
          provisioning_latency_p50_ms: 42.5,
          provisioning_latency_p95_ms: 85.0,
          provisioning_sample_count: 1,
          runtime_mode: "mock",
          is_simulated: true,
        });
      }

      if (url === "/api/v1/vm-profiles") {
        return jsonResponse([
          {
            id: "prof-1",
            name: "small",
            vcpu: 1,
            memory_mb: 256,
            disk_mb: 1024,
            max_runtime_seconds: 3600,
            max_execution_seconds: 60,
            enabled: true,
            created_at: "2026-12-15T10:00:00Z",
          },
        ]);
      }

      if (url === "/api/v1/vm-images") {
        return jsonResponse([
          {
            id: "img-1",
            name: "python-slim-v1",
            version: "1.0.0",
            kernel_digest: "abc",
            rootfs_digest: "def",
            architecture: "x86_64",
            enabled: true,
            created_at: "2026-12-15T10:00:00Z",
          },
        ]);
      }

      if (url.startsWith("/api/v1/vms?") && method === "GET") {
        return jsonResponse({
          items: [
            {
              id: vmId,
              status: vmStatus,
              profile: "small",
              image: "python-slim-v1",
              host_id: "host-1",
              host_vm_id: "fc-123",
              requested_at: "2026-12-15T10:00:00Z",
              provisioning_started_at: "2026-12-15T10:00:00.010Z",
              ready_at: "2026-12-15T10:00:00.045Z",
              stopped_at: vmStatus === "stopped" ? "2026-12-15T10:05:00Z" : null,
              expires_at: "2026-12-15T10:10:00Z",
              failure_code: null,
              failure_message: null,
              created_at: "2026-12-15T10:00:00Z",
              updated_at: "2026-12-15T10:00:00Z",
              runtime_mode: "mock",
              is_simulated: true,
            },
          ],
          next_cursor: null,
        });
      }

      if (url === "/api/v1/vms" && method === "POST") {
        return jsonResponse(
          {
            id: vmId,
            status: "queued",
            status_url: `/api/v1/vms/${vmId}`,
            created_at: "2026-12-15T10:00:00Z",
            runtime_mode: "mock",
            is_simulated: true,
          },
          202,
        );
      }

      if (url === `/api/v1/vms/${vmId}` && method === "GET") {
        return jsonResponse({
          id: vmId,
          status: vmStatus,
          profile: "small",
          image: "python-slim-v1",
          host_id: "host-1",
          host_vm_id: "fc-123",
          requested_at: "2026-12-15T10:00:00Z",
          provisioning_started_at: "2026-12-15T10:00:00.010Z",
          ready_at: "2026-12-15T10:00:00.045Z",
          stopped_at: vmStatus === "stopped" ? "2026-12-15T10:05:00Z" : null,
          expires_at: "2026-12-15T10:10:00Z",
          failure_code: null,
          failure_message: null,
          created_at: "2026-12-15T10:00:00Z",
          updated_at: "2026-12-15T10:00:00Z",
          runtime_mode: "mock",
          is_simulated: true,
        });
      }

      if (url === `/api/v1/vms/${vmId}/events`) {
        return jsonResponse([
          {
            id: "ev-1",
            vm_id: vmId,
            event_type: "vm.ready",
            from_status: "starting",
            to_status: "ready",
            details: null,
            created_at: "2026-12-15T10:00:00.045Z",
          },
        ]);
      }

      if (url === `/api/v1/vms/${vmId}/executions` && method === "GET") {
        return jsonResponse(executions);
      }

      if (url === `/api/v1/vms/${vmId}/executions` && method === "POST") {
        const execItem = {
          id: execId,
          vm_id: vmId,
          status: "succeeded",
          command: "echo hi",
          exit_code: 0,
          stdout: "hi from guest\n",
          stderr: "",
          duration_ms: 12,
          created_at: "2026-12-15T10:01:00Z",
          started_at: "2026-12-15T10:01:00.002Z",
          completed_at: "2026-12-15T10:01:00.014Z",
          runtime_mode: "mock",
          is_simulated: true,
        };
        executions = [execItem];
        return jsonResponse(
          {
            id: execId,
            vm_id: vmId,
            status: "succeeded",
            status_url: `/api/v1/executions/${execId}`,
            created_at: execItem.created_at,
            runtime_mode: "mock",
            is_simulated: true,
          },
          202,
        );
      }

      if (url === `/api/v1/vms/${vmId}` && method === "DELETE") {
        vmStatus = "stopped";
        return jsonResponse(
          {
            id: vmId,
            status: "stopped",
            status_url: `/api/v1/vms/${vmId}`,
            created_at: "2026-12-15T10:00:00Z",
            runtime_mode: "mock",
            is_simulated: true,
          },
          202,
        );
      }

      if (url === "/api/v1/api-keys" && method === "GET") {
        return jsonResponse(apiKeys);
      }

      if (url === "/api/v1/api-keys" && method === "POST") {
        const created = {
          id: apiKeyId,
          name: "ci-runner",
          key_prefix: "lvm_abc1",
          last_used_at: null,
          expires_at: "2027-01-15T10:00:00Z",
          revoked_at: null,
          created_at: "2026-12-15T10:02:00Z",
          api_key: "lvm_secret_key_shown_once",
        };
        apiKeys = [created];
        return jsonResponse(created, 201);
      }

      if (url === `/api/v1/api-keys/${apiKeyId}` && method === "DELETE") {
        apiKeys = apiKeys.map((k) => ({ ...k, revoked_at: "2026-12-15T10:03:00Z" }));
        return jsonResponse(null, 204);
      }

      throw new Error(`Unhandled fetch ${method} ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    const user = userEvent.setup();
    renderApp("/register");

    // 1. Register -> Lands on Dashboard
    await user.type(screen.getByLabelText(/email/i), "alice@example.com");
    await user.type(screen.getByLabelText(/password/i), "strongpass123456");
    await user.click(screen.getByRole("button", { name: /create account/i }));

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /control plane overview/i })).toBeInTheDocument();
    });

    // Simulated runtime banner must be visible when is_simulated=true
    const banner = await screen.findByTestId("simulated-runtime-banner");
    expect(banner).toHaveTextContent("Simulated Runtime Mode");
    expect(banner).toHaveTextContent("MockRuntimeAdapter");

    // 2. Go to VMs page and launch a VM
    await user.click(screen.getByRole("link", { name: /launch microvm/i }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /^microvms$/i })).toBeInTheDocument();
    });
    await user.click(screen.getByRole("button", { name: /launch microvm/i }));

    // 3. VM Detail page -> run bounded execution -> verify output -> stop VM
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /vm-1111-2222/i })).toBeInTheDocument();
    });

    const cmdInput = screen.getByLabelText(/command/i);
    await user.clear(cmdInput);
    await user.type(cmdInput, "echo hi");
    await user.click(screen.getByRole("button", { name: /run command/i }));

    const stdoutPre = await screen.findByTestId("execution-stdout");
    expect(stdoutPre).toHaveTextContent("hi from guest");

    await user.click(screen.getByRole("button", { name: /stop vm/i }));
    await waitFor(() => {
      expect(screen.getByText(/^stopped$/i)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /vm is stopped/i })).toBeDisabled();
    });

    // 4. API Keys page -> create key -> verify shown once -> revoke
    await user.click(screen.getByRole("link", { name: /api keys/i }));
    await user.type(screen.getByLabelText(/key name/i), "ci-runner");
    await user.click(screen.getByRole("button", { name: /generate api key/i }));

    const revealedKey = await screen.findByTestId("revealed-api-key");
    expect(revealedKey).toHaveTextContent("lvm_secret_key_shown_once");

    await user.click(screen.getByRole("button", { name: /revoke/i }));
    await waitFor(() => {
      expect(screen.getByText(/revoked/i)).toBeInTheDocument();
    });
  });

  it("switches to polling fallback when WebSocket closes and updates live via WebSocket messages", async () => {
    setStoredTokens({
      access_token: "access-ws-test",
      refresh_token: "refresh-ws-test",
      token_type: "bearer",
      expires_in: 900,
    });

    let summaryCalls = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/users/me") {
        return jsonResponse({
          id: "user-ws",
          email: "ws@example.com",
          role: "user",
          status: "active",
          created_at: "2026-12-15T10:00:00Z",
          quotas: {
            active_vm_count: 1,
            max_concurrent_vms: 5,
            min_vm_ttl_seconds: 30,
            default_vm_ttl_seconds: 600,
            max_vm_ttl_seconds: 3600,
            max_execution_command_bytes: 4096,
            max_execution_output_bytes: 65536,
          },
        });
      }
      if (url === "/api/v1/dashboard/summary") {
        summaryCalls += 1;
        return jsonResponse({
          active_vm_count: 1,
          total_vm_count: 1,
          total_execution_count: 0,
          succeeded_execution_count: 0,
          failed_execution_count: 0,
          provisioning_latency_p50_ms: 15,
          provisioning_latency_p95_ms: 25,
          provisioning_sample_count: 1,
          runtime_mode: "firecracker",
          is_simulated: false,
        });
      }
      if (url.startsWith("/api/v1/vms")) {
        return jsonResponse({ items: [], next_cursor: null });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderApp("/dashboard");

    await waitFor(() => {
      expect(MockWebSocket.instances.length).toBeGreaterThan(0);
    });

    // Real firecracker mode must NOT display the simulated mock banner
    await waitFor(() => {
      expect(screen.getByText("Runtime: firecracker")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("simulated-runtime-banner")).not.toBeInTheDocument();

    const ws = MockWebSocket.instances[0];
    act(() => {
      ws.triggerOpen();
    });
    expect(screen.getByTestId("live-connection-indicator")).toHaveTextContent("Live (WebSocket)");

    const callsBeforeEvent = summaryCalls;
    act(() => {
      ws.triggerMessage({
        type: "vm.status_changed",
        vm_id: "vm-ws-1",
        status: "ready",
        from_status: "starting",
        event_type: "vm.ready",
        runtime_mode: "firecracker",
        is_simulated: false,
        timestamp: "2026-12-15T10:00:01Z",
      });
    });

    await waitFor(() => {
      expect(summaryCalls).toBeGreaterThan(callsBeforeEvent);
    });

    // Closing WebSocket must switch UI into Polling fallback and poll periodically
    vi.useFakeTimers();
    const callsBeforeDisconnect = summaryCalls;
    act(() => {
      ws.triggerClose();
    });
    expect(screen.getByTestId("live-connection-indicator")).toHaveTextContent("Polling fallback");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2600);
    });
    expect(summaryCalls).toBeGreaterThan(callsBeforeDisconnect);
  });

  it("displays clear Compute Host Offline status and banner when compute_hosts_online is 0", async () => {
    setStoredTokens({
      access_token: "jwt-offline-token",
      refresh_token: "refresh-offline-token",
      token_type: "bearer",
      expires_in: 900,
    });
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/users/me") {
        return jsonResponse({
          id: "u-off",
          email: "demo@lightningvm.dev",
          role: "user",
          status: "active",
          created_at: "2026-12-15T10:00:00Z",
          quotas: {
            active_vm_count: 0,
            max_concurrent_vms: 2,
            min_vm_ttl_seconds: 30,
            default_vm_ttl_seconds: 600,
            max_vm_ttl_seconds: 600,
            max_execution_command_bytes: 16384,
            max_execution_output_bytes: 65536,
          },
        });
      }
      if (url === "/api/v1/dashboard/summary") {
        return jsonResponse({
          active_vm_count: 0,
          total_vm_count: 0,
          total_execution_count: 0,
          succeeded_execution_count: 0,
          failed_execution_count: 0,
          provisioning_latency_p50_ms: null,
          provisioning_latency_p95_ms: null,
          provisioning_sample_count: 0,
          runtime_mode: "firecracker",
          is_simulated: false,
          compute_hosts_online: 0,
          compute_hosts_total: 1,
        });
      }
      if (url.startsWith("/api/v1/vms?")) {
        return jsonResponse({ items: [], next_cursor: null });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    renderApp("/dashboard");

    await waitFor(() => {
      expect(screen.getByTestId("compute-host-indicator")).toHaveTextContent("Compute: Offline");
    });
    expect(screen.getByTestId("compute-offline-banner")).toHaveTextContent(
      /Compute Host Offline/i,
    );
    expect(screen.queryByTestId("simulated-runtime-banner")).not.toBeInTheDocument();
  });
});
