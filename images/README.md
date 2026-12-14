# LightningVM Guest Images

LightningVM uses **pinned, reproducible Linux kernel and root-filesystem artifacts**. Public API callers never supply raw filesystem paths or custom kernel arguments.

## Artifacts (`python-slim-v1`)

Built by [`images/scripts/build_guest_image.sh`](scripts/build_guest_image.sh):
- **Kernel (`vmlinux-6.1.155`):** Pinned Firecracker CI Linux 6.1 LTS `x86_64` kernel with `CONFIG_VIRTIO_VSOCKETS=y` and `CONFIG_EXT4_FS=y`.
- **Rootfs (`python-slim-v1.ext4`):** Minimal Alpine 3.21 + Python 3.12.8 ext4 filesystem containing `/opt/lightningvm/guest_agent.py` and `/sbin/init`.
- **Manifest (`manifest.json`):** Records exact `kernel_digest`, `rootfs_digest`, and local filenames verified by the Host Agent on every VM boot.

## Build Command (Ubuntu 24.04 / WSL2)

```bash
bash images/scripts/build_guest_image.sh /var/lib/lightningvm/images
```
