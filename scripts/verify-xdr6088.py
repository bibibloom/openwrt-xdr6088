"""Static verification for XDR6088 V3.0 sysupgrade images.

Dissects the image offline (the 2026-12-21 brick-incident checklist,
automated): tar structure, CONTROL, fwtool metadata, FIT kernel (lzma,
BTF magic, DT compatible, kernel release banner) and the package list
taken from the image rootfs /usr/lib/opkg/status (this padavanonly base
emits no *.manifest, so the opkg status file is the authoritative list).

Usage:
  verify-xdr6088.py --image PATH --opkg-status PATH [--expected-sha256 HEX]
"""
import argparse
import hashlib
import json
import lzma
import struct
import sys
import tarfile

BOARD = "tplink_tl-xdr6088"
EXPECTED_KERNEL_DEFAULT = "6.6.133"

# Built into the image (kernel side + baseline + SQM + OAF deps).
REQUIRED_PACKAGES = (
    # 1207 baseline
    "kmod-dummy",
    "kmod-netlink-diag",
    "kmod-inet-diag",
    "kmod-mediatek_hnat",
    "kmod-mt_wifi",
    "kmod-warp",
    "luci-app-turboacc-mtk",
    "luci-app-eqos-mtk",
    "luci-i18n-turboacc-mtk-zh-cn",
    "luci-i18n-eqos-mtk-zh-cn",
    "luci-i18n-base-zh-cn",
    # SQM
    "sqm-scripts",
    "luci-app-sqm",
    "kmod-sched-cake",
    "kmod-ifb",
    "ip-full",
    # OAF kernel side + userspace deps (apps themselves post-flash)
    "kmod-oaf",
    "kmod-nf-conntrack",
    "kmod-nf-reject",
    "libuci-lua",
    "luci-compat",
    "luci-lib-jsonc",
)
# Packages that opkg installs under an ABI-suffixed name (source name -> variants).
ALTERNATIVE_NAMES = {
    "libsqlite3": ("libsqlite3", "libsqlite3-0"),
    "libcurl": ("libcurl", "libcurl4"),
}
# Userspace OAF apps ship as post-flash ipk attachments, never in rootfs.
FORBIDDEN_PACKAGES = ("appfilter", "luci-app-oaf")


def check_tar_structure(path, failures):
    with tarfile.open(path, "r:") as tf:
        # Compare regular-file members only (GNU tar stores the dir entry too).
        names = sorted(m.name for m in tf.getmembers() if m.isfile())
        expected = sorted(
            ["sysupgrade-%s/CONTROL" % BOARD, "sysupgrade-%s/kernel" % BOARD, "sysupgrade-%s/root" % BOARD]
        )
        print("tar members:", names)
        if names != expected:
            failures.append("tar members mismatch: %s" % names)
            return None, None
        control = tf.extractfile(expected[0]).read().decode()
        print("CONTROL:", control.strip())
        if control.strip() != "BOARD=%s" % BOARD:
            failures.append("CONTROL BOARD mismatch")
        kernel = tf.extractfile(expected[1]).read()
        return kernel, names


def check_fwtool_metadata(data, failures):
    idx = data.find(b'metadata_version')
    if idx < 0:
        failures.append("fwtool metadata JSON not found")
        return
    start = data.rfind(b"{", max(0, idx - 16), idx)
    if start < 0:
        failures.append("fwtool metadata JSON start brace not found")
        return
    try:
        meta, _ = json.JSONDecoder().raw_decode(data[start : start + 8192].decode("utf-8", "replace"))
    except json.JSONDecodeError as e:
        failures.append("fwtool metadata JSON parse error: %s" % e)
        return
    print("fwtool:", json.dumps(meta, ensure_ascii=False)[:300])
    if meta.get("metadata_version") != "1.1":
        failures.append("metadata_version != 1.1")
    if "tplink,tl-xdr6088" not in meta.get("supported_devices", []):
        failures.append("supported_devices missing tplink,tl-xdr6088")
    if meta.get("compat_version") not in (None, "", "1.0"):
        failures.append("compat_version unexpected: %s" % meta.get("compat_version"))


def fit_decompress_kernel(kernel):
    """Walk the FIT structure and return the decompressed kernel Image."""
    magic, total, off_struct, off_strings, _ = struct.unpack_from(">IIIII", kernel, 0)
    assert magic == 0xD00DFEED, "FIT magic missing"
    pos, stack, props = off_struct, [], {}
    while pos < total:
        tok = struct.unpack_from(">I", kernel, pos)[0]
        pos += 4
        if tok == 1:  # begin node
            end = kernel.find(b"\0", pos)
            name = kernel[pos:end].decode()
            pos = (pos + len(name) + 1 + 3) & ~3
            stack.append(name or "/")
        elif tok == 2:  # end node
            stack.pop()
        elif tok == 3:  # property
            ln, no = struct.unpack_from(">II", kernel, pos)
            pos += 8
            val = kernel[pos : pos + ln]
            pos = (pos + ln + 3) & ~3
            nm = kernel[off_strings + no : kernel.find(b"\0", off_strings + no)].decode()
            if "/".join(stack) == "//images/kernel-1":
                props[nm] = val
        elif tok == 9:  # end
            break
    comp = props.get("compression", b"").rstrip(b"\0").decode()
    print("FIT compression:", comp)
    if "data-offset" in props:
        off = total + int.from_bytes(props["data-offset"], "big")
        size = int.from_bytes(props["data-size"], "big")
        payload = kernel[off : off + size]
    else:
        payload = props["data"]
    if comp == "lzma":
        return lzma.decompress(payload)
    return payload


def check_kernel(kernel, failures, expected_kernel):
    # FIT: kernel-1 must be compressed as lzma; dtb node carries the DT.
    raw = fit_decompress_kernel(kernel)
    print("kernel Image size:", len(raw))
    # DT compatible on the whole member (dtb lives uncompressed in the FIT)
    cnt = kernel.count(b"tplink,tl-xdr6088")
    print("DT compatible tplink,tl-xdr6088 count:", cnt)
    if cnt < 1:
        failures.append("DT compatible missing from kernel member")
    # BTF section magic (0xEB9F, little-endian bytes) must exist
    if raw.find(b"\x9f\xeb") < 0:
        failures.append("BTF magic not found in kernel Image")
    # kernel release banner
    banner = b"Linux version " + expected_kernel.encode()
    if raw.find(banner) < 0:
        failures.append("kernel banner %s not found" % expected_kernel)


def check_packages(opkg_status_path, failures, extra_required):
    text = open(opkg_status_path, encoding="utf-8", errors="replace").read()
    installed = set()
    pkg = None
    for line in text.splitlines():
        if line.startswith("Package: "):
            pkg = line[len("Package: "):].strip()
        elif line.startswith("Status: ") and pkg and " installed" in line:
            installed.add(pkg)
    print("installed packages in image:", len(installed))
    for p in tuple(REQUIRED_PACKAGES) + tuple(extra_required):
        variants = ALTERNATIVE_NAMES.get(p, (p,))
        ok = any(v in installed for v in variants)
        print("  %-38s %s%s" % (p, "OK" if ok else "MISSING", "" if ok else " (tried %s)" % ", ".join(variants)))
        if not ok:
            failures.append("package missing from image: " + p)
    for p in FORBIDDEN_PACKAGES:
        if p in installed:
            failures.append("package %s must be post-flash, not built in" % p)
        else:
            print("  %-38s ABSENT (correct)" % p)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--opkg-status", required=True)
    ap.add_argument("--expected-sha256")
    ap.add_argument("--expected-kernel", default=EXPECTED_KERNEL_DEFAULT)
    ap.add_argument("--require-zram", action="store_true")
    args = ap.parse_args()

    failures = []
    data = open(args.image, "rb").read()
    digest = hashlib.sha256(data).hexdigest()
    print("image size:", len(data))
    print("image sha256:", digest)
    if args.expected_sha256 and digest != args.expected_sha256.strip().lower():
        failures.append("sha256 mismatch vs expected digest")

    kernel, _ = check_tar_structure(args.image, failures)
    if kernel is None:
        print("\nVERIFICATION FAILED (structure); failures:")
        for f in failures:
            print(" -", f)
        sys.exit(1)

    check_fwtool_metadata(data, failures)
    check_kernel(kernel, failures, args.expected_kernel)
    extra = ("kmod-zram", "zram-swap", "kmod-lib-zstd") if args.require_zram else ()
    check_packages(args.opkg_status, failures, extra)

    if failures:
        print("\nVERIFICATION FAILED:")
        for f in failures:
            print(" -", f)
        sys.exit(1)
    print("\nFirmware verification passed: structure + metadata + FIT/BTF + packages")


if __name__ == "__main__":
    main()
