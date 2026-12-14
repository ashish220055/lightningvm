#!/usr/bin/env bash
set -euo pipefail

# Pinned Firecracker installation script for Ubuntu 24.04 LTS (x86_64).
# Verifies SHA-256 checksum before installing binaries into /usr/local/bin.

FIRECRACKER_VERSION="${FIRECRACKER_VERSION:-v1.18.0}"
ARCH="x86_64"
EXPECTED_SHA256="${EXPECTED_SHA256:-1ac8eec866dd5eea14efecf6323e22b23eea24054545338a5b34bc5bca6623cd}"
INSTALL_DIR="${INSTALL_DIR:-/usr/local/bin}"

TARBALL="firecracker-${FIRECRACKER_VERSION}-${ARCH}.tgz"
DOWNLOAD_URL="https://github.com/firecracker-microvm/firecracker/releases/download/${FIRECRACKER_VERSION}/${TARBALL}"

if [ "$(uname -m)" != "x86_64" ]; then
  echo "ERROR: Expected x86_64 architecture, found $(uname -m)" >&2
  exit 1
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "Downloading Firecracker ${FIRECRACKER_VERSION} (${ARCH})..."
curl -fsSL -o "${TMP_DIR}/${TARBALL}" "${DOWNLOAD_URL}"

echo "Verifying SHA-256 checksum..."
echo "${EXPECTED_SHA256}  ${TMP_DIR}/${TARBALL}" | sha256sum -c -

echo "Extracting binaries..."
tar -xzf "${TMP_DIR}/${TARBALL}" -C "${TMP_DIR}"

RELEASE_DIR="${TMP_DIR}/release-${FIRECRACKER_VERSION}-${ARCH}"
install -m 0755 "${RELEASE_DIR}/firecracker-${FIRECRACKER_VERSION}-${ARCH}" "${INSTALL_DIR}/firecracker"
install -m 0755 "${RELEASE_DIR}/jailer-${FIRECRACKER_VERSION}-${ARCH}" "${INSTALL_DIR}/jailer"

echo "Installed:"
"${INSTALL_DIR}/firecracker" --version
"${INSTALL_DIR}/jailer" --version
