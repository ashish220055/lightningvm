export type VmStatus =
  | "queued"
  | "provisioning"
  | "starting"
  | "ready"
  | "stopping"
  | "stopped"
  | "expired"
  | "failed";

export type ExecutionStatus =
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "timed_out"
  | "cancelled";

export interface ApiErrorEnvelope {
  error: {
    code: string;
    message: string;
    request_id: string;
  };
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: "bearer";
  expires_in: number;
}

export interface UserQuotas {
  active_vm_count: number;
  max_concurrent_vms: number;
  min_vm_ttl_seconds: number;
  default_vm_ttl_seconds: number;
  max_vm_ttl_seconds: number;
  max_execution_command_bytes: number;
  max_execution_output_bytes: number;
}

export interface UserResponse {
  id: string;
  email: string;
  role: string;
  status: string;
  created_at: string;
  quotas?: UserQuotas;
}

export interface DashboardSummary {
  active_vm_count: number;
  total_vm_count: number;
  total_execution_count: number;
  succeeded_execution_count: number;
  failed_execution_count: number;
  provisioning_latency_p50_ms: number | null;
  provisioning_latency_p95_ms: number | null;
  provisioning_sample_count: number;
  runtime_mode: string;
  is_simulated: boolean;
  compute_hosts_online?: number;
  compute_hosts_total?: number;
}

export interface ApiKeyMetadata {
  id: string;
  name: string;
  key_prefix: string;
  last_used_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
  created_at: string;
}

export interface ApiKeyCreateResponse extends ApiKeyMetadata {
  api_key: string;
}

export interface VmProfile {
  id: string;
  name: string;
  vcpu: number;
  memory_mb: number;
  disk_mb: number;
  max_runtime_seconds: number;
  max_execution_seconds: number;
  enabled: boolean;
  created_at: string;
}

export interface VmImage {
  id: string;
  name: string;
  version: string;
  kernel_digest: string;
  rootfs_digest: string;
  architecture: string;
  enabled: boolean;
  created_at: string;
}

export interface VmDetail {
  id: string;
  status: VmStatus;
  profile: string;
  image: string;
  host_id: string | null;
  host_vm_id: string | null;
  requested_at: string;
  provisioning_started_at: string | null;
  ready_at: string | null;
  stopped_at: string | null;
  expires_at: string;
  failure_code: string | null;
  failure_message: string | null;
  created_at: string;
  updated_at: string;
  runtime_mode: string;
  is_simulated: boolean;
}

export interface VmAccepted {
  id: string;
  status: VmStatus;
  status_url: string;
  created_at: string;
  runtime_mode: string;
  is_simulated: boolean;
}

export interface VmListResponse {
  items: VmDetail[];
  next_cursor: string | null;
}

export interface VmEvent {
  id: string;
  vm_id: string;
  event_type: string;
  from_status: string | null;
  to_status: string;
  details: Record<string, unknown> | null;
  created_at: string;
}

export interface ExecutionAccepted {
  id: string;
  vm_id: string;
  status: ExecutionStatus;
  status_url: string;
  created_at: string;
  runtime_mode: string;
  is_simulated: boolean;
}

export interface ExecutionDetail {
  id: string;
  vm_id: string;
  status: ExecutionStatus;
  command: string;
  exit_code: number | null;
  stdout: string | null;
  stderr: string | null;
  duration_ms: number | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  runtime_mode: string;
  is_simulated: boolean;
}

export interface VmStatusWebSocketEvent {
  type: "vm.status_changed" | "connected" | "pong";
  vm_id?: string;
  status?: VmStatus;
  from_status?: string | null;
  event_type?: string;
  runtime_mode?: string;
  is_simulated?: boolean;
  timestamp?: string;
  user_id?: string;
}
