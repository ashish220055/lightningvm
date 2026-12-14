"""Prometheus metrics registry and HTTP metrics definitions."""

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
