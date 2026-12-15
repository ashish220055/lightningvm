"""Prometheus metrics registry and control-plane metric definitions."""

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

METRICS_REGISTRY = CollectorRegistry(auto_describe=True)

HTTP_REQUESTS_TOTAL = Counter(
    "lightningvm_http_requests_total",
    "Total HTTP requests handled by the control plane",
    labelnames=("method", "path", "status_code"),
    registry=METRICS_REGISTRY,
)

HTTP_REQUEST_DURATION = Histogram(
    "lightningvm_http_request_duration_seconds",
    "HTTP request duration in seconds",
    labelnames=("method", "path"),
    registry=METRICS_REGISTRY,
)

CONTROL_PLANE_BUILD_INFO = Gauge(
    "lightningvm_control_plane_info",
    "Static control-plane runtime metadata (no sensitive values)",
    labelnames=("environment", "vm_runtime"),
    registry=METRICS_REGISTRY,
)

VM_CREATE_REQUESTS_TOTAL = Counter(
    "lightningvm_vm_create_requests_total",
    "Total VM creation requests by profile and outcome",
    labelnames=("profile", "outcome"),
    registry=METRICS_REGISTRY,
)

VM_TRANSITIONS_TOTAL = Counter(
    "lightningvm_vm_transitions_total",
    "Total VM lifecycle state transitions",
    labelnames=("from_status", "to_status"),
    registry=METRICS_REGISTRY,
)

VM_PROVISIONING_DURATION = Histogram(
    "lightningvm_vm_provisioning_duration_seconds",
    "Elapsed seconds from VM acceptance to ready state",
    labelnames=("runtime_mode",),
    registry=METRICS_REGISTRY,
)

EXECUTIONS_TOTAL = Counter(
    "lightningvm_executions_total",
    "Total guest command executions by final status and runtime mode",
    labelnames=("status", "runtime_mode"),
    registry=METRICS_REGISTRY,
)

EXECUTION_DURATION = Histogram(
    "lightningvm_execution_duration_seconds",
    "Guest command execution duration in seconds",
    labelnames=("runtime_mode",),
    registry=METRICS_REGISTRY,
)

SCHEDULER_PLACEMENTS_TOTAL = Counter(
    "lightningvm_scheduler_placements_total",
    "Total host scheduling attempts by outcome",
    labelnames=("outcome",),
    registry=METRICS_REGISTRY,
)

VM_EXPIRATIONS_TOTAL = Counter(
    "lightningvm_vm_expirations_total",
    "Total VMs cleaned up by the TTL expiry worker",
    registry=METRICS_REGISTRY,
)

VM_RECONCILIATIONS_TOTAL = Counter(
    "lightningvm_vm_reconciliations_total",
    "Total orphaned VMs or capacity drifts repaired by reconciliation",
    labelnames=("reason",),
    registry=METRICS_REGISTRY,
)

VM_POOL_CHECKOUTS_TOTAL = Counter(
    "lightningvm_vm_pool_checkouts_total",
    "Total VM creation pool lookup outcomes (hit vs miss)",
    labelnames=("outcome",),
    registry=METRICS_REGISTRY,
)

VM_POOL_READY_VMS = Gauge(
    "lightningvm_vm_pool_ready_vms",
    "Number of ready microVMs currently available in the prewarmed pool",
    registry=METRICS_REGISTRY,
)

HOSTS_COUNT = Gauge(
    "lightningvm_hosts_count",
    "Registered compute hosts by status (online vs offline)",
    labelnames=("status",),
    registry=METRICS_REGISTRY,
)

HOST_VCPU_TOTAL = Gauge(
    "lightningvm_host_vcpu_total",
    "Total vCPUs across online compute hosts",
    registry=METRICS_REGISTRY,
)

HOST_VCPU_RESERVED = Gauge(
    "lightningvm_host_vcpu_reserved",
    "Reserved vCPUs across compute hosts",
    registry=METRICS_REGISTRY,
)

HOST_MEMORY_MB_TOTAL = Gauge(
    "lightningvm_host_memory_mb_total",
    "Total memory (MiB) across online compute hosts",
    registry=METRICS_REGISTRY,
)

HOST_MEMORY_MB_RESERVED = Gauge(
    "lightningvm_host_memory_mb_reserved",
    "Reserved memory (MiB) across compute hosts",
    registry=METRICS_REGISTRY,
)

DEPENDENCY_HEALTHY = Gauge(
    "lightningvm_dependency_healthy",
    "Control-plane dependency health (1=ok, 0=unavailable)",
    labelnames=("dependency",),
    registry=METRICS_REGISTRY,
)
