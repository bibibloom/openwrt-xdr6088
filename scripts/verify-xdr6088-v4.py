#!/usr/bin/env python3
"""XDR6088 V4.0 firmware verification.

Checks manifest (apk world), artifacts and marker strings:
  - kernel 6.12.118 (expected-kernel)
  - required package closure (closed wifi stack, accel, zram inert,
    SQM deps, honk deps, LuCI, fullconenat)
  - forbidden: sqm-scripts / luci-app-sqm / honk / luci-app-honk
               / appfilter stack must NOT be installed
  - artifacts exist and non-empty
  - LZMA guard marker in filogic.mk (fit lzma ... external-with-rootfs)

Exit code 0 = all green.
"""
import argparse
import re
import sys
from pathlib import Path

REQUIRED = [
    # closed wifi stack
    "kmod-mt_wifi", "kmod-conninfra", "kmod-mediatek_hnat", "kmod-warp",
    "mtwifi-cfg-ucode", "luci-app-mtwifi-cfg",
    # external rootfs / fitblk image mechanism
    "fitblk",
    # accel UI
    "luci-app-turboacc-mtk", "luci-app-eqos-mtk",
    # fullconenat (25.12: kernel nft fullcone; firewall option fullcone 1)
    "kmod-nft-fullcone",
    # zram 1207 default (inert)
    "kmod-zram", "zram-swap",
    # SQM dependency closure (app itself must be absent)
    "tc-tiny", "ip-full", "kmod-sched-cake", "kmod-ifb",
    "iptables-nft", "kmod-ipt-ipopt",
    # honk dependency closure (app itself must be absent)
    "kmod-nfnetlink-queue", "kmod-nft-queue", "kmod-sched-bpf", "kmod-tun",
    "curl", "ca-bundle",
    # LuCI base
    "luci", "luci-compat", "luci-mod-admin-full",
]

FORBIDDEN = [
    "sqm-scripts", "luci-app-sqm",
    "honk", "luci-app-honk",
    "kmod-oaf", "appfilter", "luci-app-appfilter",
]

ARTIFACT_PATTERNS = [
    "*xdr6088*squashfs-sysupgrade.itb",
    "*xdr6088*initramfs-recovery.itb",
    "*xdr6088*preloader.bin",
    "*xdr6088*bl31-uboot.fip",
]


def parse_manifest(path: Path) -> set:
    pkgs = set()
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        # `make manifest` lines look like "<name> - <version>" (apk/opkg style)
        name = line.split(" ")[0]
        if name:
            pkgs.add(name)
    return pkgs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True, help="make manifest output")
    ap.add_argument("--expected-kernel", default="6.12.118")
    ap.add_argument("--kernel-version-file", default=None,
                    help="target/linux/generic/kernel-6.12 style file to confirm version")
    ap.add_argument("--filogic-mk", default=None,
                    help="target/linux/mediatek/image/filogic.mk for LZMA marker")
    ap.add_argument("--artifacts-dir", default=None,
                    help="bin/targets/mediatek/filogic directory")
    args = ap.parse_args()

    rc = 0
    pkgs = parse_manifest(Path(args.manifest))

    missing = [p for p in REQUIRED if p not in pkgs]
    if missing:
        print("FAIL missing required packages:", ", ".join(missing))
        rc = 1
    present_forbidden = [p for p in FORBIDDEN if p in pkgs]
    if present_forbidden:
        print("FAIL forbidden packages installed:", ", ".join(present_forbidden))
        rc = 1

    if args.kernel_version_file:
        kv = Path(args.kernel_version_file).read_text()
        want = f"LINUX_VERSION-6.12 = .{args.expected_kernel.split('.')[-1]}"
        if want not in kv:
            print(f"FAIL kernel version marker '{want}' not found")
            rc = 1

    if args.filogic_mk:
        mk = Path(args.filogic_mk).read_text(encoding="utf-8", errors="replace")
        # The 011 patch modifies the shared Device/tplink_tl-xdr-common macro
        # (the xdr6088 block only inherits it), so scope checks to that block.
        m = re.search(
            r"define Device/tplink_tl-xdr-common\b.*?\bendef", mk, re.S)
        block = m.group(0) if m else ""
        x = re.search(
            r"define Device/tplink_tl-xdr6088\b.*?\bendef", mk, re.S)
        xdr_block = x.group(0) if x else ""
        if "fit lzma $$(KDIR)/image-$$(firstword $$(DEVICE_DTS)).dtb external-with-rootfs" not in block:
            print("FAIL LZMA guard marker missing in filogic.mk (xdr-common block)")
            rc = 1
        elif "fit gzip $$(KDIR)/image-$$(firstword $$(DEVICE_DTS)).dtb external-with-rootfs" in block \
                or "fit gzip $$(KDIR)/image-$$(firstword $$(DEVICE_DTS)).dtb external-with-rootfs" in xdr_block:
            print("FAIL gzip still present for sysupgrade.itb (xdr-common/xdr6088)")
            rc = 1

    if args.artifacts_dir:
        d = Path(args.artifacts_dir)
        for pat in ARTIFACT_PATTERNS:
            hits = list(d.glob(pat))
            real = [h for h in hits if h.stat().st_size > 1024]
            if not real:
                print(f"FAIL artifact missing or too small: {pat}")
                rc = 1

    if rc == 0:
        print(f"VERIFY-OK kernel={args.expected_kernel} "
              f"packages={len(pkgs)} required={len(REQUIRED)} forbidden=0")
    return rc


if __name__ == "__main__":
    sys.exit(main())
