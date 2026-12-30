#!/usr/bin/env python3
"""XDR6088 V4.1 firmware verification.

V4.1 = V4.0 feature set on the V3-lineage stock UBI layout:
  - image format: sysupgrade-tar (.bin), NOT fitblk .itb (12-23 brick lesson)
  - upgrade route: platform.sh xdr6088 -> nand_do_upgrade(kernel/rootfs volumes)
  - DTS: stock partition/volume map, no fitblk chosen/rootdisk

Checks:
  - kernel 6.12.118 (expected-kernel)
  - required package closure / forbidden packages (apk manifest)
  - filogic.mk xdr-common: tar recipe + lzma FIT kernel, no external-with-rootfs
  - platform.sh: xdr6088 routes to nand_do_upgrade with kernel/rootfs volumes
  - dtsi: fitblk artifacts gone, ubi partition plain
  - sysupgrade.bin tar structure: CONTROL board + FIT kernel + squashfs root
  - artifacts exist and non-empty

Exit code 0 = all green.
"""
import argparse
import re
import sys
import tarfile
from pathlib import Path

REQUIRED = [
    # closed wifi stack
    "kmod-mt_wifi", "kmod-conninfra", "kmod-mediatek_hnat", "kmod-warp",
    "mtwifi-cfg-ucode", "luci-app-mtwifi-cfg",
    # wifi-dats with first_card_name=MT7986 (V4.1 freeze root cause:
    # default card name MT7981 ships the wrong l1profile/dat set)
    "wifi-dats",
    # accel UI
    "luci-app-turboacc-mtk", "luci-app-eqos-mtk",
    # fullconenat (25.12: kernel nft fullcone; firewall option fullcone 1)
    "kmod-nft-fullcone",
    # V4.5: zram-swap active with zstd backend (256MB) + ip-full (nikki-rs dep)
    "kmod-zram", "zram-swap", "kmod-lib-zstd", "ip-full",
    # SQM dependency closure (app itself must be absent)
    "kmod-sched-cake", "kmod-ifb",
    "kmod-ipt-ipopt",
    # honk dependency closure (app itself must be absent); kmod-veth is the
    # only kmod not shipped by any 25.12 feed -> must be baked (2026-12-24)
    # kmod-oaf: same "no kmods in 25.12 feeds" rule -> baked for appfilter
    "kmod-veth", "kmod-oaf",
    "kmod-nfnetlink-queue", "kmod-nft-queue", "kmod-sched-bpf", "kmod-tun",
    # common kmods baked because no 25.12 feed ships kmods at all
    # (names validated against build-tree modules/*.mk, 2026-12-24)
    "kmod-wireguard", "kmod-nft-tproxy", "kmod-ipt-tproxy",
    "kmod-ipsec", "kmod-ipsec4", "kmod-ipsec6",
    "kmod-sit", "kmod-ip6-tunnel", "kmod-gre", "kmod-gre6",
    "kmod-usb-net", "kmod-usb-net-cdc-ether", "kmod-usb-net-cdc-mbim",
    "kmod-usb-net-qmi-wwan", "kmod-usb-net-rndis", "kmod-usb-net-rtl8152",
    "kmod-usb-serial", "kmod-usb-serial-option", "kmod-usb-serial-qualcomm",
    "kmod-usb-serial-wwan", "kmod-bonding", "kmod-inet-diag",
    # nikki/mihomo dep closure (2026-12-24 real-hw)
    "kmod-netlink-diag", "kmod-nft-socket",
    # the closed mt_wifi stack and the HNAT engine it depends on
    "kmod-mt_wifi", "kmod-mediatek_hnat",
    # common kmods round 2 (2026-12-24 research, names validated in tree)
    "kmod-fuse", "kmod-fs-f2fs", "kmod-fs-hfsplus", "kmod-fs-cifs",
    "kmod-fs-nfs-common", "kmod-fs-nfs", "kmod-usb-net-asix",
    "kmod-usb-serial-ch341", "kmod-usb-serial-cp210x", "kmod-usb-serial-ftdi",
    "kmod-usb-serial-pl2303", "kmod-usb-printer", "kmod-pptp", "kmod-l2tp",
    "kmod-pppol2tp",
    # iptables / ip6tables / ebtables legacy kernel modules, borrowed from
    # the 7dr7299 recipe on the same upstream base (2026-12-24).
    "kmod-ipt-extra", "kmod-ipt-nat-extra", "kmod-ipt-filter",
    "kmod-ipt-hashlimit", "kmod-ipt-tee", "kmod-ipt-u32", "kmod-ipt-raw6",
    "kmod-ipt-offload", "kmod-ipt-iprange", "kmod-ipt-conntrack-extra",
    "kmod-ip6tables-extra",
    "kmod-ebtables", "kmod-ebtables-ipv4", "kmod-ebtables-ipv6",
    # xtables-nft kernel compat layer (V4.4: was orange "unavailable" in LuCI)
    "kmod-nft-compat",
    # NAS / share filesystems (from 7dr7299)
    "kmod-fs-ksmbd", "kmod-fs-nfs-v3", "kmod-fs-autofs4", "kmod-fs-smbfs-common",
    # V4.6: Docker + BTRFS + common kmod closure (full 28-package closure,
    # including the 4 HIDDEN deps auto-pulled from build-tree modules/*.mk)
    "kmod-br-netfilter", "kmod-ipt-physdev", "kmod-nf-ipvs",
    "kmod-ipt-nat6", "kmod-nf-nat6",
    "kmod-fs-btrfs", "kmod-lib-raid6", "kmod-lib-xor",
    "kmod-crypto-blake2b", "kmod-crypto-xxhash",
    "kmod-dm", "kmod-dax", "kmod-ikconfig", "kmod-vxlan",
    "kmod-ipt-ipset", "kmod-nf-nathelper-extra",
    "kmod-scsi-core", "kmod-usb-storage", "kmod-usb-storage-uas",
    "kmod-fs-ext4", "kmod-lib-crc16", "kmod-fs-ntfs3", "kmod-fs-exfat",
    "kmod-fs-vfat", "kmod-fs-msdos",
    # V4.7: luci-app-diskman hard-depends on all three NLS codepages
    "kmod-nls-cp932", "kmod-nls-cp936", "kmod-nls-cp950",
    "kmod-loop",
    # LuCI base
    "luci", "luci-compat", "luci-mod-admin-full",
    "luci-i18n-base-zh-cn",
    # base-tree userspace that no public feed ships (2026-12-24)
    "wifi-dats", "mtwifi-cfg-ucode", "luci-app-mtwifi-cfg",
    "luci-i18n-mtwifi-cfg-zh-cn", "luci-app-turboacc-mtk",
    "luci-i18n-turboacc-mtk-zh-cn", "luci-app-eqos-mtk",
    "luci-i18n-eqos-mtk-zh-cn",
]

FORBIDDEN = [
    "sqm-scripts", "luci-app-sqm",
    "honk", "luci-app-honk",
    # kmod-oaf moved to REQUIRED (baked kmod, no kmods in 25.12 feeds);
    # the userspace appfilter parts stay forbidden-in-image, install at runtime
    "appfilter", "luci-app-appfilter",
    # ip-tiny conflicts with the baked ip-full variant (/sbin/ip)
    "ip-tiny",
    # V4.6: iptables fullconenat is a legacy duplicate of kmod-nft-fullcone
    "kmod-ipt-fullconenat", "iptables-mod-fullconenat", "ip6tables-mod-fullconenat",
]

ARTIFACT_PATTERNS = [
    "*xdr6088*squashfs-sysupgrade.bin",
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
        name = line.split(" ")[0]
        if name:
            pkgs.add(name)
    return pkgs


def check_filogic_mk(path: Path) -> list:
    errs = []
    mk = path.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"define Device/tplink_tl-xdr-common\b.*?\bendef", mk, re.S)
    if not m:
        return ["xdr-common block not found in filogic.mk"]
    block = m.group(0)
    if "IMAGE/sysupgrade.bin := sysupgrade-tar | append-metadata" not in block:
        errs.append("filogic.mk: tar image marker missing in xdr-common block")
    if "KERNEL := kernel-bin | lzma | fit lzma" not in block:
        errs.append("filogic.mk: lzma FIT kernel line missing in xdr-common block")
    if "external-with-rootfs" in block:
        errs.append("filogic.mk: fitblk external-with-rootfs still present")
    if "sysupgrade.itb" in block:
        errs.append("filogic.mk: sysupgrade.itb recipe still present")
    if "fit gzip" in block:
        errs.append("filogic.mk: fit gzip still present")
    return errs


def check_platform_sh(path: Path) -> list:
    errs = []
    sh = path.read_text(encoding="utf-8", errors="replace")
    idx = sh.find("tplink,tl-xdr6088")
    if idx < 0:
        return ["platform.sh: tplink,tl-xdr6088 not found"]
    end = sh.find(";;", idx)
    route = sh[idx:end]
    if "nand_do_upgrade" not in route:
        errs.append("platform.sh: xdr6088 case does not route to nand_do_upgrade")
    if 'CI_KERNPART="kernel"' not in route:
        errs.append('platform.sh: CI_KERNPART="kernel" missing in xdr route')
    if 'CI_ROOTPART="rootfs"' not in route:
        errs.append('platform.sh: CI_ROOTPART="rootfs" missing in xdr route')
    # the fit_do_upgrade case must NOT contain any xdr device anymore
    fit_end = sh.find('fit_do_upgrade "$1"')
    fit_start = sh.rfind("case", 0, fit_end) if fit_end > 0 else -1
    if fit_start >= 0 and "tplink,tl-xdr6088" in sh[fit_start:fit_end]:
        errs.append("platform.sh: xdr6088 still listed in the fit_do_upgrade case")

    # platform_check_image must check the tar magic for xdr6088, not the FIT
    # magic: the image we ship is a sysupgrade-tar, and fit_check_image()
    # rejects it with "Invalid image type" before nand_do_upgrade runs.
    chk = sh.find("platform_check_image()")
    if chk < 0:
        errs.append("platform.sh: platform_check_image() not found")
        return errs
    chk_body = sh[chk:chk + 8000]
    # the xdr entry must sit in the tar-magic branch, right after the
    # creatlentem,clt-r30b1 entry that starts it
    tar_anchor = chk_body.find("creatlentem,clt-r30b1|")
    if tar_anchor < 0:
        errs.append("platform.sh: tar-magic branch not found in platform_check_image")
    else:
        window = chk_body[tar_anchor:tar_anchor + 400]
        if "tplink,tl-xdr6088" not in window:
            errs.append("platform.sh: xdr6088 missing from the tar-magic branch "
                        "of platform_check_image (a tar image would be rejected "
                        "as 'Invalid image type')")
    # and it must NOT be in the fit_check_image list any more
    fit_chk = chk_body.find("fit_check_image")
    if fit_chk > 0:
        before = chk_body[:fit_chk]
        # look at the case-entry list that precedes this fit_check_image
        tail = before[max(0, len(before) - 4000):]
        if "tplink,tl-xdr6088" in tail:
            errs.append("platform.sh: xdr6088 still listed in the "
                        "fit_check_image branch of platform_check_image")
    return errs


def check_dtsi(path: Path) -> list:
    errs = []
    dts = path.read_text(encoding="utf-8", errors="replace")
    for bad in ("root=/dev/fit0", "rootdisk", "ubi-volume-fit", 'volname = "fit"'):
        if bad in dts:
            errs.append(f"dtsi: fitblk artifact still present: {bad}")
    if 'label = "ubi"' not in dts:
        errs.append("dtsi: ubi partition missing")
    return errs


def check_wifi_hotplug(path: Path) -> list:
    # V4.4: /etc/wifi-enabled ships in the rootfs.  Hotplug must clear any
    # persisted disabled=1 when the flag is present (so WiFi is on by
    # default), and force disabled=1 when the flag is removed (emergency brake).
    errs = []
    sh = path.read_text(encoding="utf-8", errors="replace")
    if "/etc/wifi-enabled" not in sh:
        errs.append("wifi hotplug: /etc/wifi-enabled gate missing")
    if 'uci -q delete "wireless.$r.disabled"' not in sh:
        errs.append("wifi hotplug: active enable path missing")
    if 'uci -q set "wireless.$r.disabled=1"' not in sh:
        errs.append("wifi hotplug: emergency brake missing")
    if "wifi config" not in sh:
        errs.append("wifi hotplug: `wifi config` call missing")
    return errs


def check_fw4_hnat_guard(path: Path) -> list:
    # 2026-12-24 real-hw root cause: the generic nftables hardware offload
    # path (flow_offloading_hw -> flowtable with "flags offload") and the
    # MediaTek HNAT/PPE engine drive the same hardware engine on MT7986.
    # Running both hard-locks the kernel 1-2 min after a cold boot.
    # fw4 must therefore refuse the nftables hw path while HNAT is present.
    errs = []
    try:
        sh = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return [f"fw4 guard: cannot read {path}: {e}"]
    if "MTK HNAT is active" not in sh:
        errs.append("fw4 guard: HNAT conflict guard marker missing")
    if '/sys/kernel/debug/hnat' not in sh:
        errs.append("fw4 guard: HNAT presence check missing")
    if "this.state.defaults.flow_offloading_hw = false" not in sh:
        errs.append("fw4 guard: flow_offloading_hw downgrade missing")
    return errs


def check_sae_patch(path: Path) -> list:
    # V4.8: 067 must fall back to SAE instance validation on PMKID cache miss
    # instead of returning MLME_INVALID_PMKID(53), while keeping 047's checks.
    errs = []
    try:
        sh = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return [f"sae patch: cannot read {path}: {e}"]
    for needle in ("sae_assoc_check:", "goto sae_assoc_check;",
                   "pSecConfig->pmkid = NULL;", "pSecConfig->pmk_cache = NULL;",
                   "SAE PMKID cache miss for STA",
                   "if (!pSecConfig->sae_authenticated)"):
        if needle not in sh:
            errs.append(f"sae patch: missing {needle!r}")
    return errs


def check_cve_nft(path: Path) -> list:
    # V4.8: CVE-2026-139281 mitigation must drop IPv6 fragments in prerouting
    # before the conntrack defrag hook (-400).
    errs = []
    try:
        sh = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return [f"cve nft: cannot read {path}: {e}"]
    for needle in ("CVE-2026-139281", "priority -450",
                   "meta nfproto ipv6 exthdr frag exists", "counter drop"):
        if needle not in sh:
            errs.append(f"cve nft: missing {needle!r}")
    return errs


def check_luci_zones_stock(path: Path) -> list:
    # V4.4: 016 was removed (uci.commit / L.reload do not exist in LuCI 25.12
    # and broke Save & Apply).  Stock zones.js must be intact; 015 fw4 guard
    # alone prevents the nftables flags-offload / HNAT freeze.
    errs = []
    try:
        sh = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return [f"luci zones: cannot read {path}: {e}"]
    if "Hardware flow offloading (MediaTek HNAT)" in sh:
        errs.append("luci zones: stale 016 patch detected")
    if "uci.commit(" in sh or "L.reload(" in sh:
        errs.append("luci zones: non-existent LuCI API call detected")
    if "uci.set('firewall', section_id, 'flow_offloading_hw', value === '2' ? '1' : null)" not in sh:
        errs.append("luci zones: stock flow_offloading_hw write missing")
    return errs


def check_config(path: Path) -> list:
    """V4.5 confirmed compile-time options: zram-zstd, memory shrink, BTF/FTRACE."""
    errs = []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    must = [
        "CONFIG_PACKAGE_ip-full=y",
        "CONFIG_PACKAGE_zram-swap=y",
        "CONFIG_KERNEL_ZRAM_BACKEND_ZSTD=y",
        "CONFIG_KERNEL_ZRAM_DEF_COMP_ZSTD=y",
        "CONFIG_KERNEL_ZRAM_BACKEND_LZO=y",
        "CONFIG_MTK_MEMORY_SHRINK=y",
        "CONFIG_MTK_MEMORY_SHRINK_AGGRESS=y",
        "CONFIG_KERNEL_DEBUG_INFO=y",
        "CONFIG_KERNEL_DEBUG_INFO_BTF=y",
        "CONFIG_KERNEL_FTRACE=y",
        "CONFIG_KERNEL_FUNCTION_TRACER=y",
        "CONFIG_KERNEL_DYNAMIC_FTRACE=y",
    ]
    for sym in must:
        if sym not in lines:
            errs.append(f"config: missing {sym}")
    if "CONFIG_PACKAGE_ip-tiny=y" in lines:
        errs.append("config: ip-tiny must not coexist with ip-full")
    # V4.6: verify the explicit 24 kmod symbols survived defconfig.  The 4
    # HIDDEN deps (lib-raid6/lib-xor/dax/crc16) are auto-pulled and must NOT
    # be asserted here (defconfig drops HIDDEN symbols).
    v46 = [
        "CONFIG_PACKAGE_kmod-br-netfilter=y",
        "CONFIG_PACKAGE_kmod-ipt-physdev=y",
        "CONFIG_PACKAGE_kmod-nf-ipvs=y",
        "CONFIG_PACKAGE_kmod-ipt-nat6=y",
        "CONFIG_PACKAGE_kmod-nf-nat6=y",
        "CONFIG_PACKAGE_kmod-fs-btrfs=y",
        "CONFIG_PACKAGE_kmod-crypto-blake2b=y",
        "CONFIG_PACKAGE_kmod-crypto-xxhash=y",
        "CONFIG_PACKAGE_kmod-dm=y",
        "CONFIG_PACKAGE_kmod-ikconfig=y",
        "CONFIG_PACKAGE_kmod-vxlan=y",
        "CONFIG_PACKAGE_kmod-ipt-ipset=y",
        "CONFIG_PACKAGE_kmod-nf-nathelper-extra=y",
        "CONFIG_PACKAGE_kmod-scsi-core=y",
        "CONFIG_PACKAGE_kmod-usb-storage=y",
        "CONFIG_PACKAGE_kmod-usb-storage-uas=y",
        "CONFIG_PACKAGE_kmod-fs-ext4=y",
        "CONFIG_PACKAGE_kmod-fs-ntfs3=y",
        "CONFIG_PACKAGE_kmod-fs-exfat=y",
        "CONFIG_PACKAGE_kmod-fs-vfat=y",
        "CONFIG_PACKAGE_kmod-fs-msdos=y",
        "CONFIG_PACKAGE_kmod-nls-cp936=y",
        "CONFIG_PACKAGE_kmod-nls-cp950=y",
        "CONFIG_PACKAGE_kmod-loop=y",
    ]
    for sym in v46:
        if sym not in lines:
            errs.append(f"config: missing V4.6 kmod {sym}")
    if "CONFIG_PACKAGE_kmod-ipt-fullconenat=y" in lines:
        errs.append("config: kmod-ipt-fullconenat must stay excluded (nft fullcone only)")
    # V4.7: luci-app-diskman hard-depends on kmod-nls-cp932 (23.05/25.12 feeds
    # ship no kmods -> must be baked).  Usbip is deliberately NOT baked.
    if "CONFIG_PACKAGE_kmod-nls-cp932=y" not in lines:
        errs.append("config: missing V4.7 kmod CONFIG_PACKAGE_kmod-nls-cp932=y (diskman dep)")
    return errs


def check_sysupgrade_bin(path: Path) -> list:
    errs = []
    try:
        with tarfile.open(path) as t:
            members = {m.name.split("/")[-1]: m for m in t.getmembers() if "/" in m.name}
            if "CONTROL" not in members:
                return ["sysupgrade.bin: CONTROL member missing"]
            ctrl = t.extractfile(members["CONTROL"]).read().decode(errors="replace")
            if "BOARD=tplink_tl-xdr6088" not in ctrl:
                errs.append(f"sysupgrade.bin: CONTROL board mismatch: {ctrl.strip()}")
            if "kernel" not in members:
                return ["sysupgrade.bin: kernel member missing"]
            if "root" not in members:
                return ["sysupgrade.bin: root member missing"]
            k = t.extractfile(members["kernel"]).read(4)
            if k != bytes.fromhex("d00dfeed"):
                errs.append(f"sysupgrade.bin: kernel member is not a FIT image (magic={k.hex()})")
            r = t.extractfile(members["root"]).read(4)
            if r != bytes.fromhex("68737173"):
                errs.append(f"sysupgrade.bin: root member is not squashfs (magic={r.hex()})")
    except tarfile.TarError as e:
        return [f"sysupgrade.bin: not a valid tar: {e}"]
    return errs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--expected-kernel", default="6.12.118")
    ap.add_argument("--kernel-version-file", default=None)
    ap.add_argument("--filogic-mk", default=None)
    ap.add_argument("--platform-sh", default=None)
    ap.add_argument("--xdr-dtsi", default=None)
    ap.add_argument("--wifi-hotplug", default=None)
    ap.add_argument("--fw4-uc", default=None)
    ap.add_argument("--fw4-patch", default=None)
    ap.add_argument("--sae-patch", default=None)
    ap.add_argument("--cve-nft", default=None)
    ap.add_argument("--luci-zones", default=None)
    ap.add_argument("--sysupgrade-bin", default=None)
    ap.add_argument("--artifacts-dir", default=None)
    ap.add_argument("--config", default=None)
    args = ap.parse_args()

    rc = 0
    errs = []

    pkgs = parse_manifest(Path(args.manifest))
    missing = [p for p in REQUIRED if p not in pkgs]
    if missing:
        errs.append("missing required packages: " + ", ".join(missing))
    present_forbidden = [p for p in FORBIDDEN if p in pkgs]
    if present_forbidden:
        errs.append("forbidden packages installed: " + ", ".join(present_forbidden))

    if args.kernel_version_file:
        kv = Path(args.kernel_version_file).read_text()
        want = f"LINUX_VERSION-6.12 = .{args.expected_kernel.split('.')[-1]}"
        if want not in kv:
            errs.append(f"kernel version marker '{want}' not found")

    if args.filogic_mk:
        errs += check_filogic_mk(Path(args.filogic_mk))
    if args.platform_sh:
        errs += check_platform_sh(Path(args.platform_sh))
    if args.xdr_dtsi:
        errs += check_dtsi(Path(args.xdr_dtsi))
    if args.wifi_hotplug:
        errs += check_wifi_hotplug(Path(args.wifi_hotplug))
    if args.fw4_uc:
        errs += check_fw4_hnat_guard(Path(args.fw4_uc))
    if args.fw4_patch:
        # firewall4 is git-fetched; its fw4.uc only exists in build_dir, so
        # check the staged 015 patch in the source tree instead.
        errs += check_fw4_hnat_guard(Path(args.fw4_patch))
    if args.sae_patch:
        errs += check_sae_patch(Path(args.sae_patch))
    if args.cve_nft:
        errs += check_cve_nft(Path(args.cve_nft))
    if args.luci_zones:
        errs += check_luci_zones_stock(Path(args.luci_zones))
    if args.config:
        errs += check_config(Path(args.config))
    if args.sysupgrade_bin:
        errs += check_sysupgrade_bin(Path(args.sysupgrade_bin))

    if args.artifacts_dir:
        d = Path(args.artifacts_dir)
        for pat in ARTIFACT_PATTERNS:
            hits = [h for h in d.glob(pat) if h.stat().st_size > 1024]
            if not hits:
                errs.append(f"artifact missing or too small: {pat}")

    if errs:
        for e in errs:
            print("FAIL", e)
        rc = 1
    else:
        print(f"VERIFY-OK kernel={args.expected_kernel} "
              f"packages={len(pkgs)} required={len(REQUIRED)} forbidden=0 "
              "format=sysupgrade-tar(stock-ubi)")
    return rc


if __name__ == "__main__":
    sys.exit(main())
