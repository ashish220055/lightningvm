"""Prometheus metrics exported by the LightningVM Host Agent."""

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

AGENT_METRICS_REGISTRY = CollectorRegistry(auto_describe=True)

HOST_AGENT_RUNNING_VMS = Gauge(
    "lightningvm_host_agent_running_vms",
    "Number of active Firecracker microVMs currently managed by this Host Agent",
    registry=AGENT_METRICS_REGISTRY,
)

HOST_AGENT_VM_STARTS_TOTAL = Counter(
    "lightningvm_host_agent_vm_starts_total",
    "Total Firecracker VM boot attempts by outcome",
    labelnames=("outcome",),
    registry=AGENT_METRICS_REGISTRY,
)

HOST_AGENT_VM_BOOT_DURATION = Histogram(
    "lightningvm_host_agent_vm_boot_duration_seconds",
    "Firecracker process launch to guest vsock readiness duration in seconds",
    registry=AGENT_METRICS_REGISTRY,
)

HOST_AGENT_EXECUTIONS_TOTAL = Counter(
    "lightningvm_host_agent_executions_total",
    "Total guest command executions handled by this Host Agent",
    labelnames=("outcome",),
    registry=AGENT_METRICS_REGISTRY,
)
