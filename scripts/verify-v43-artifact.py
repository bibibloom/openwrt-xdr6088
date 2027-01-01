#!/usr/bin/env python3
"""Acceptance check for the V4.3+ firmware artifact (V4.6 payload acceptance).

Extracts the squashfs rootfs out of the sysupgrade-tar and greps the real
payload for the fixes that went in on 2026-12-24, so we never have to trust
that a patch "should" have landed:

  015 firewall4 HNAT guard      -> /usr/share/ucode/fw4.uc
  stock LuCI zones.js (no 016)  -> /www/luci-static/resources/view/firewall/zones.js
  wifi default-on rootfs flag   -> /etc/wifi-enabled + /etc/init.d/xdr-safe-wifi
  lan ipaddr CIDR               -> /etc/uci-defaults/99-xdr6088-lan-ip
  dead video feed cleanup       -> /etc/uci-defaults/98-xdr6088-fix-feeds
  baked kmods (V4.5 + V4.6)     -> /lib/apk/db/installed

Usage:
  python3 verify-v43-artifact.py <sysupgrade.bin> [--out DIR]
"""
import io
import lzma
import os
import re
import subprocess
import sys
import tarfile

try:
    from PySquashfsImage import SquashFsImage
except ImportError:
    SquashFsImage = None

OUT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "work"))
DEFAULT_OUT = os.path.join(OUT, "v43-artifact-check")


def log(msg):
    print(msg, flush=True)


def extract_rootfs(tar_path, workdir):
    """sysupgrade-tar -> CONTROL + kernel(fit) + root(squashfs-lzma)."""
    os.makedirs(workdir, exist_ok=True)
    root_path = os.path.join(workdir, "rootfs.squashfs")
    with tarfile.open(tar_path) as t:
        members = {m.name.split("/")[-1]: m for m in t.getmembers() if "/" in m.name}
        for key in ("CONTROL", "kernel", "root"):
            if key not in members:
                raise SystemExit(f"FAIL: tar member {key!r} missing (have {sorted(members)})")
        ctrl = t.extractfile(members["CONTROL"]).read().decode(errors="replace")
        log(f"  CONTROL: {ctrl.strip()}")
        raw = t.extractfile(members["root"]).read()
        kernel = t.extractfile(members["kernel"]).read(4)
        log(f"  kernel magic: {kernel.hex()} ({'FIT ok' if kernel == bytes.fromhex('d00dfeed') else 'NOT FIT'})")
        log(f"  root member: {len(raw)} bytes")
    # The root member is either a bare squashfs (hsqs) or an lzma-wrapped one.
    try:
        if raw[:4] == b"hsqs":
            log("  root member: bare squashfs")
            data = raw
        else:
            data = lzma.decompress(raw)
            log("  root member: lzma-compressed")
        with open(root_path, "wb") as fh:
            fh.write(data)
        log(f"  squashfs size: {len(data)} bytes")
    except lzma.LZMAError as e:
        raise SystemExit(f"FAIL: root member is neither squashfs nor lzma: {e}")
    return root_path, ctrl


def read_files_from_squashfs(sqfs, wanted):
    """Read the given files out of the squashfs and look for the markers.

    The payload is xz compressed, so grepping the raw blob only ever finds
    file *names* (which live uncompressed in the directory table).  Use
    PySquashfsImage to actually decompress and read the file contents.
    """
    if SquashFsImage is None:
        raise SystemExit("FAIL: PySquashfsImage is required "
                         "(pip install PySquashfsImage) to inspect the payload")
    img = SquashFsImage.from_file(sqfs)

    def read(path):
        node = img.root
        for part in [p for p in path.split("/") if p]:
            if not hasattr(node, "children") or part not in node.children:
                return None
            node = node.children[part]
        for meth in ("read_bytes", "read_file", "get_bytes"):
            if hasattr(node, meth):
                try:
                    r = getattr(node, meth)()
                    if callable(r):
                        r = r()
                    if isinstance(r, bytes):
                        return r
                except Exception:
                    pass
        return None

    out = {}
    for path, needles in wanted.items():
        hits = []
        data = read(path)
        if data is not None:
            for needle in needles:
                nb = needle.encode() if isinstance(needle, str) else needle
                if nb in data:
                    hits.append(needle if isinstance(needle, str)
                                else needle.decode(errors="replace"))
        out[path] = hits
    return out


def read_file_bytes(sqfs, path):
    """Return raw bytes of one file inside the squashfs, or b'' if missing."""
    img = SquashFsImage.from_file(sqfs)
    node = img.root
    for part in [p for p in path.split("/") if p]:
        if not hasattr(node, "children") or part not in node.children:
            return b""
        node = node.children[part]
    for meth in ("read_bytes", "read_file", "get_bytes"):
        if hasattr(node, meth):
            try:
                r = getattr(node, meth)()
                if callable(r):
                    r = r()
                if isinstance(r, bytes):
                    return r
            except Exception:
                pass
    return b""


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    target = sys.argv[1]
    workdir = DEFAULT_OUT
    if "--out" in sys.argv:
        workdir = os.path.abspath(sys.argv[sys.argv.index("--out") + 1])

    log(f"== V4.3 artifact check: {target}")
    if target.endswith(".bin") and "rootfs-content" not in target:
        sqfs, ctrl = extract_rootfs(target, workdir)
    else:
        # already an extracted rootfs payload
        sqfs = os.path.abspath(target)
        ctrl = "(already extracted)"
        log(f"  using extracted payload: {sqfs} ({os.path.getsize(sqfs)} bytes)")

    # Markers must be unique to the patches we added: generic strings such
    # as "/sys/kernel/debug/hnat" or "mediatek_hnat" already exist in V4.2
    # (turboacc and the fullcone patch ship them), so they prove nothing.
    checks = [
        # 015 firewall4 HNAT guard
        ("/usr/share/ucode/fw4.uc", ["ignoring flow_offloading_hw"]),
        # V4.4: stock LuCI firewall zones.js (016 removed)
        ("/www/luci-static/resources/view/firewall/zones.js",
         ["flow_offloading_hw',value==='2'?'1':null"]),
        # WiFi default-on rootfs flag + emergency brake
        ("/etc/init.d/xdr-safe-wifi", ["START=09", "/etc/wifi-enabled"]),
        ("/etc/wifi-enabled", [""]),
        ("/etc/hotplug.d/net/10-mtwifi-detect",
         ['uci -q delete "wireless.$r.disabled"']),
        ("/etc/xdr6088-wifi-default", [""]),
        # dead 'video' feed removal
        ("/etc/uci-defaults/98-xdr6088-fix-feeds", ["video"]),
        ("/etc/uci-defaults/99-xdr6088-lan-ip", ["ipaddr='192.168.6.1/24'"]),
        # V4.5: zram-swap 256MB zstd activated at S15
        ("/etc/uci-defaults/97-xdr6088-zram.sh",
         ["zram_size_mb='256'", "zram_comp_algo='zstd'"]),
        ("/etc/init.d/zram", ["START=15"]),
    ]
    results = read_files_from_squashfs(sqfs, {p: n for p, n in checks})
    fails = []

    # Negative assertion: no 016 LuCI patch and no non-existent LuCI APIs
    zones = read_file_bytes(sqfs, "/www/luci-static/resources/view/firewall/zones.js")
    for bad in (b"Hardware flow offloading (MediaTek HNAT)", b"uci.commit(", b"L.reload("):
        if bad in zones:
            log(f"  FAIL  /www/luci-static/resources/view/firewall/zones.js contains {bad!r}")
            fails.append("stale-016:" + bad.decode())

    # V4.9: kernel 6.12.122 includes the CVE-2026-139281 fix; the old V4.8
    # nftables IPv6-fragment drop rule must not be baked into the payload.
    stale_cve = "/usr/share/nftables.d/ruleset-post/10-xdr6088-cve-2026-139281.nft"
    if read_file_bytes(sqfs, stale_cve):
        log(f"  FAIL  {stale_cve} still present on fixed kernel 6.12.122")
        fails.append("stale-cve-nft")

    log("\n== payload checks ==")
    for path, needles in checks:
        if needles == [""]:
            # Empty marker file: presence is verifiable via the directory tree.
            try:
                img = SquashFsImage.from_file(sqfs)
                node = img.root
                for part in [p for p in path.split("/") if p]:
                    node = node.children[part]
                log(f"  ok    {path}  (marker file present)")
            except (KeyError, AttributeError):
                log(f"  FAIL  {path}  (marker file missing)")
                fails.append(path)
            continue
        found = results.get(path, [])
        missing = [n for n in needles if n not in found]
        if missing:
            log(f"  FAIL  {path}")
            for n in missing:
                log(f"          missing: {n!r}")
            fails.append(path)
        else:
            log(f"  ok    {path}  ({len(found)} marker(s))")

    # baked kmods live in the apk installed db inside the rootfs
    log("\n== baked kmods (from rootfs /lib/apk/db/installed) ==")
    if SquashFsImage is not None:
        img = SquashFsImage.from_file(sqfs)
        node = img.root
        for part in ["lib", "apk", "db", "installed"]:
            node = node.children[part]
        blob = None
        for meth in ("read_bytes", "read_file", "get_bytes"):
            if hasattr(node, meth):
                try:
                    r = getattr(node, meth)()
                    if callable(r):
                        r = r()
                    if isinstance(r, bytes):
                        blob = r
                        break
                except Exception:
                    pass
        if blob is None:
            blob = b""
    else:
        blob = b""
    expect_kmods = [
        "kmod-veth", "kmod-oaf", "kmod-wireguard", "kmod-nft-tproxy",
        "kmod-nft-socket", "kmod-inet-diag", "kmod-netlink-diag",
        "kmod-ipsec", "kmod-usb-net", "kmod-usb-serial", "kmod-bonding",
        "kmod-fuse", "kmod-fs-cifs", "kmod-fs-nfs", "kmod-ipt-tproxy",
        "kmod-nft-compat",
        # V4.5: zstd zram backend + ip-full (nikki-rs dep)
        "kmod-zram", "kmod-lib-zstd", "zram-swap", "ip-full",
        # V4.6: Docker + BTRFS + USB-NAS 28-kmod closure (24 explicit + 4 HIDDEN)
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
    ]
    found_pkgs = set()
    for m in re.finditer(rb"P:([a-z0-9-]+)\n", blob):
        found_pkgs.add(m.group(1).decode())
    for k in expect_kmods:
        mark = "ok  " if k in found_pkgs else "FAIL"
        if k not in found_pkgs:
            fails.append(k)
        log(f"  {mark} {k}")
    for bad in ("ip-tiny", "kmod-ipt-fullconenat",
                "iptables-mod-fullconenat", "ip6tables-mod-fullconenat"):
        if bad in found_pkgs:
            log(f"  FAIL  {bad} (must not be baked into the image)")
            fails.append("forbidden:" + bad)
    log(f"  total packages in apk installed db: {len(found_pkgs)}")

    log("\n== result ==")
    if fails:
        log(f"ARTIFACT-CHECK-FAILED: {len(fails)} item(s): {fails}")
        return 1
    log("ARTIFACT-CHECK-OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
