#!/usr/bin/env bash
set -euo pipefail

# Build reproducible guest kernel and python-slim-v1 ext4 rootfs image.
# Requires: curl, docker, mke2fs (e2fsprogs), sha256sum, tar, python3.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

OUTPUT_DIR="${1:-/var/lib/lightningvm/images}"
IMAGE_NAME="python-slim-v1"
IMAGE_VERSION="1.0.0"
ROOTFS_SIZE_MB="${ROOTFS_SIZE_MB:-192}"

KERNEL_FILENAME="vmlinux-6.1.155"
KERNEL_URL="https://s3.amazonaws.com/spec.ccfc.min/firecracker-ci/v1.15/x86_64/${KERNEL_FILENAME}"
# Pinned Python 3.12 Alpine base image
BASE_DOCKER_IMAGE="python:3.12.8-alpine3.21"
GUEST_AGENT_SRC="${REPO_ROOT}/guest-agent/src/guest_agent.py"

if [ ! -f "${GUEST_AGENT_SRC}" ]; then
  echo "ERROR: Missing guest agent source at ${GUEST_AGENT_SRC}" >&2
  exit 1
fi

mkdir -p "${OUTPUT_DIR}"
WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT

KERNEL_PATH="${OUTPUT_DIR}/${KERNEL_FILENAME}"
if [ ! -f "${KERNEL_PATH}" ]; then
  echo "Downloading pinned Firecracker kernel ${KERNEL_FILENAME}..."
  curl -fsSL -o "${KERNEL_PATH}" "${KERNEL_URL}"
fi
chmod 0644 "${KERNEL_PATH}"

ROOTFS_TREE="${WORK_DIR}/rootfs"
mkdir -p "${ROOTFS_TREE}"

echo "Exporting minimal ${BASE_DOCKER_IMAGE} rootfs..."
CONTAINER_ID="$(docker create --platform linux/amd64 "${BASE_DOCKER_IMAGE}")"
trap 'docker rm -f "$CONTAINER_ID" >/dev/null 2>&1 || true; rm -rf "$WORK_DIR"' EXIT
docker export "${CONTAINER_ID}" | tar -xf - -C "${ROOTFS_TREE}"
docker rm -f "${CONTAINER_ID}" >/dev/null 2>&1 || true

# Strip container marker and inject minimal init + guest readiness agent
chmod u+rwx "${ROOTFS_TREE}" "${ROOTFS_TREE}/sbin" "${ROOTFS_TREE}/opt" 2>/dev/null || true
rm -f "${ROOTFS_TREE}/.dockerenv" "${ROOTFS_TREE}/sbin/init"
mkdir -p "${ROOTFS_TREE}/opt/lightningvm" "${ROOTFS_TREE}/sbin" "${ROOTFS_TREE}/proc" "${ROOTFS_TREE}/sys" "${ROOTFS_TREE}/dev" "${ROOTFS_TREE}/tmp" "${ROOTFS_TREE}/run"

cp "${GUEST_AGENT_SRC}" "${ROOTFS_TREE}/opt/lightningvm/guest_agent.py"
chmod 0755 "${ROOTFS_TREE}/opt/lightningvm/guest_agent.py"

cat > "${ROOTFS_TREE}/sbin/init" <<'INIT_EOF'
#!/bin/sh
export PATH=/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mkdir -p /dev/pts /dev/shm /tmp /run
mount -t devtmpfs devtmpfs /dev 2>/dev/null || true
mount -t devpts devpts /dev/pts 2>/dev/null || true
mount -t tmpfs -o size=64m,nosuid,nodev tmpfs /tmp
hostname lightningvm-guest
exec /usr/local/bin/python3 /opt/lightningvm/guest_agent.py
INIT_EOF
chmod 0755 "${ROOTFS_TREE}/sbin/init"

ROOTFS_IMG="${OUTPUT_DIR}/${IMAGE_NAME}.ext4"
rm -f "${ROOTFS_IMG}"

echo "Building ${ROOTFS_SIZE_MB}M ext4 rootfs image at ${ROOTFS_IMG}..."
/usr/sbin/mke2fs -q -d "${ROOTFS_TREE}" -t ext4 -L lightningvm-root "${ROOTFS_IMG}" "${ROOTFS_SIZE_MB}M"
chmod 0644 "${ROOTFS_IMG}"

KERNEL_DIGEST="sha256:$(sha256sum "${KERNEL_PATH}" | awk '{print $1}')"
ROOTFS_DIGEST="sha256:$(sha256sum "${ROOTFS_IMG}" | awk '{print $1}')"

MANIFEST_PATH="${OUTPUT_DIR}/manifest.json"
python3 - <<PY
import json
from pathlib import Path

manifest = {
    "images": [
        {
            "name": "${IMAGE_NAME}",
            "version": "${IMAGE_VERSION}",
            "architecture": "x86_64",
            "kernel_path": "${KERNEL_FILENAME}",
            "rootfs_path": "${IMAGE_NAME}.ext4",
            "kernel_digest": "${KERNEL_DIGEST}",
            "rootfs_digest": "${ROOTFS_DIGEST}",
        }
    ]
}
Path("${MANIFEST_PATH}").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
PY
chmod 0644 "${MANIFEST_PATH}"

echo "Guest image build complete:"
cat "${MANIFEST_PATH}"
