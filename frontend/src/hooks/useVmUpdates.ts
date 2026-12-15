import { useEffect, useRef, useState } from "react";
import { getStoredTokens } from "../api/client";
import type { VmStatusWebSocketEvent } from "../types";

export type LiveConnectionMode = "connecting" | "websocket" | "polling";

interface UseVmUpdatesOptions {
  enabled?: boolean;
  vmId?: string;
  pollIntervalMs?: number;
  onRefresh: () => void | Promise<void>;
  onEvent?: (event: VmStatusWebSocketEvent) => void;
}

export function useVmUpdates({
  enabled = true,
  vmId,
  pollIntervalMs = 2500,
  onRefresh,
  onEvent,
}: UseVmUpdatesOptions) {
  const [connectionMode, setConnectionMode] = useState<LiveConnectionMode>("connecting");
  const [lastEvent, setLastEvent] = useState<VmStatusWebSocketEvent | null>(null);

  const onRefreshRef = useRef(onRefresh);
  onRefreshRef.current = onRefresh;
  const onEventRef = useRef(onEvent);
  onEventRef.current = onEvent;

  useEffect(() => {
    if (!enabled) {
      return;
    }

    let disposed = false;
    let ws: WebSocket | null = null;
    let pollTimer: number | null = null;
    let reconnectTimer: number | null = null;
    let pingTimer: number | null = null;
    let reconnectAttempt = 0;

    const clearPolling = () => {
      if (pollTimer !== null) {
        window.clearInterval(pollTimer);
        pollTimer = null;
      }
    };

    const startPolling = () => {
      if (disposed || pollTimer !== null) return;
      setConnectionMode("polling");
      pollTimer = window.setInterval(() => {
        if (!disposed) {
          void onRefreshRef.current();
        }
      }, pollIntervalMs);
    };

    const connect = () => {
      if (disposed) return;
      const tokens = getStoredTokens();
      if (!tokens?.access_token || typeof WebSocket === "undefined") {
        startPolling();
        return;
      }

      const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
      const wsUrl = `${protocol}//${window.location.host}/api/v1/ws/vms?token=${encodeURIComponent(tokens.access_token)}`;

      try {
        setConnectionMode((prev) => (prev === "polling" ? "polling" : "connecting"));
        ws = new WebSocket(wsUrl);
      } catch {
        startPolling();
        return;
      }

      ws.onopen = () => {
        if (disposed) {
          ws?.close();
          return;
        }
        reconnectAttempt = 0;
        clearPolling();
        setConnectionMode("websocket");
        pingTimer = window.setInterval(() => {
          if (ws && ws.readyState === WebSocket.OPEN) {
            ws.send("ping");
          }
        }, 25000);
      };

      ws.onmessage = (message) => {
        if (disposed || typeof message.data !== "string") return;
        try {
          const parsed = JSON.parse(message.data) as VmStatusWebSocketEvent;
          if (parsed.type === "vm.status_changed") {
            if (!vmId || parsed.vm_id === vmId) {
              setLastEvent(parsed);
              onEventRef.current?.(parsed);
              void onRefreshRef.current();
            }
          }
        } catch {
          // Ignore malformed frames
        }
      };

      ws.onerror = () => {
        if (!disposed) {
          startPolling();
        }
      };

      ws.onclose = () => {
        if (pingTimer !== null) {
          window.clearInterval(pingTimer);
          pingTimer = null;
        }
        if (disposed) return;
        startPolling();
        const delayMs = Math.min(2000 * 2 ** reconnectAttempt, 15000);
        reconnectAttempt += 1;
        reconnectTimer = window.setTimeout(() => {
          connect();
        }, delayMs);
      };
    };

    connect();

    return () => {
      disposed = true;
      clearPolling();
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      if (pingTimer !== null) window.clearInterval(pingTimer);
      if (ws) {
        ws.onopen = null;
        ws.onmessage = null;
        ws.onerror = null;
        ws.onclose = null;
        if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) {
          ws.close();
        }
      }
    };
  }, [enabled, vmId, pollIntervalMs]);

  return { connectionMode, lastEvent };
}
