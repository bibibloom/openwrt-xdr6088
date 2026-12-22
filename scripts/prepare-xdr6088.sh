#!/usr/bin/env bash
# XDR6088 V3 recipe application.
# Run with working-directory = OpenWrt source tree (padavanonly
# openwrt-24.10-6.6 pinned by the workflow). Env:
#   RECIPE_DIR       - path to this recipe checkout
#   LAN_IP           - LAN address to preset (default 192.168.1.1)
#   CONFIG_FILE      - recipe config path relative to RECIPE_DIR
#                      (default configs/xdr6088-v3.config)
#   EXPECTED_KERNEL  - kernel release to assert (default 6.6.133)
#   UPSTREAM_REV     - if set: sync include/kernel-6.6 + generic patches from
#                      immortalwrt/immortalwrt @ this commit (Run2 kernel bump)
set -euo pipefail

RECIPE_DIR="${RECIPE_DIR:?RECIPE_DIR must be set}"
LAN_IP="${LAN_IP:-192.168.1.1}"
CONFIG_FILE="${CONFIG_FILE:-configs/xdr6088-v3.config}"
EXPECTED_KERNEL="${EXPECTED_KERNEL:-6.6.133}"
OAF_REV="282ea051b10a4c0ffc67037d631793b655c50b9d"   # destan19/OpenAppFilter master 2026-12-02, pinned

echo "== 1. Clone OpenAppFilter @ pin =="
rm -rf package/OpenAppFilter
git init -q package/OpenAppFilter
git -C package/OpenAppFilter remote add origin https://github.com/destan19/OpenAppFilter.git
git -C package/OpenAppFilter fetch -q --depth=1 origin "$OAF_REV"
git -C package/OpenAppFilter checkout -q --detach FETCH_HEAD
rm -rf package/OpenAppFilter/.git
ls package/OpenAppFilter
test -f package/OpenAppFilter/oaf/Makefile
test -f package/OpenAppFilter/open-app-filter/Makefile
test -f package/OpenAppFilter/luci-app-oaf/Makefile

echo "== 1b. Upstream kernel sync (EXPECTED_KERNEL=$EXPECTED_KERNEL) =="
if [ -n "${UPSTREAM_REV:-}" ]; then
    rm -rf /tmp/ups
    git init -q /tmp/ups
    git -C /tmp/ups remote add origin https://github.com/immortalwrt/immortalwrt.git
    git -C /tmp/ups fetch -q --depth=1 origin "$UPSTREAM_REV"
    git -C /tmp/ups checkout -q --detach FETCH_HEAD
    grep -F "LINUX_VERSION-6.6 = ${EXPECTED_KERNEL#6.6}" /tmp/ups/include/kernel-6.6 || {
        echo "upstream kernel mismatch"; exit 1; }
    # Union sync of generic kernel patches: upstream files win on same name.
    # fork-only patches are preserved per directory:
    #  - pending-6.6: all kept EXCEPT a verified drop-list (below)
    #  - hack-6.6: all kept
    #  - backport-6.6: NONE kept (all baked into stable 6.6.159; see below)
    # Drop-list rationale, each verified individually (runs 50930763838 /
    # 50942306435 / 50951167029 lessons + local patch dry-run vs v6.6.159):
    #  - backport fork-only (624 ppp IFF_NO_QUEUE, 700 dummy-netdev-allocator,
    #    702 aquantia split, 713 at803x->qcom move, 790-41 mt7530 rename,
    #    750-01 ext_abilities orphan): already in stable 6.6.159 or dead code
    #  - pending 360/361 MIPS TLB reverts: revert the OLD uniquification
    #    implementation; 6.6.159 rewrote it (r4k_tlb_uniquify_read/tlbent) and
    #    upstream ImmortalWrt dropped these reverts when moving to 6.6.159.
    #    XDR6088 is ARM64 - MIPS-only patches have no effect on this target.
    #  - pending 980 thermal tmon: fix already present in v6.6.159 sources
    # Verified applicable on 6.6.159 via local dry-run: 650 pppoe GRO,
    # 682 fullconenat, 763 motorcomm LED (hack).
    for dir in backport-6.6 pending-6.6 hack-6.6; do
        mkdir -p "/tmp/keep/$dir"
        for f in "target/linux/generic/$dir"/*.patch; do
            b=$(basename "$f")
            [ -e "/tmp/ups/target/linux/generic/$dir/$b" ] || cp "$f" "/tmp/keep/$dir/"
        done
        rm -rf "target/linux/generic/$dir"
        cp -r "/tmp/ups/target/linux/generic/$dir" "target/linux/generic/$dir"
        if [ "$dir" = "pending-6.6" ]; then
            for f in "/tmp/keep/$dir"/*.patch; do
                case "$(basename "$f")" in
                    360-*|361-*|980-*) ;; # drop-list
                    *) cp "$f" "target/linux/generic/$dir/" ;;
                esac
            done
        elif [ "$dir" = "hack-6.6" ]; then
            cp "/tmp/keep/$dir"/*.patch "target/linux/generic/$dir/" 2>/dev/null || true
        fi
        # Upstream-only hack drop: 780-usb-net-MeigLink_modem_support cannot
        # apply on 6.6.159 - upstream backport 787-v7.3 (Quectel EG120K-EA)
        # rewrites qmi_wwan.c in the same region (CI run 50963525250 hunks
        # FAILED @1090/@1098, confirmed locally). Fork never shipped it and
        # XDR6088 has no MeigLink modem use case. 781 rndis-asr and 952
        # conntrack-events verified applicable (dry-run vs v6.6.159, full
        # backport/pending/hack collision sweep: only 600/661/740/787 touch
        # fork-patched files).
        rm -f "target/linux/generic/hack-6.6/780-usb-net-MeigLink_modem_support.patch"
        echo "  $dir: $(ls "target/linux/generic/$dir" | wc -l) patches ($(ls "/tmp/keep/$dir" 2>/dev/null | wc -l) fork-only found, $(ls "/tmp/keep/$dir" 2>/dev/null | grep -c . || true) scanned)"
    done
    cp /tmp/ups/include/kernel-6.6 include/kernel-6.6
    grep -F "LINUX_VERSION-6.6 = ${EXPECTED_KERNEL#6.6}" include/kernel-6.6
    echo "upstream kernel sync done"
fi
grep -F "LINUX_VERSION-6.6 = ${EXPECTED_KERNEL#6.6}" include/kernel-6.6 || {
    echo "ASSERTION FAILED: include/kernel-6.6 is not $EXPECTED_KERNEL"; exit 1; }

echo "== 1b. Mediatek patch overlay (rebased for 6.6.159) =="
# 999-2710 RSS and 999-2719 napi-weight were authored against the fork's
# 6.6.133 tree where eth->dummy_dev is an embedded struct net_device; the
# upstream patch chain (alloc_netdev_dummy backport) turns it into a pointer.
# Rebasing required for hunk contexts + fixes the residual &eth->dummy_dev
# in the hwlro branch that would not compile. Verified by full-chain local
# dry-run (6.6.159 sources + all upstream backport/pending/hack patches +
# fork mediatek predecessors in CI order). See runs 50951167029/50976415427.
for f in "$RECIPE_DIR"/patches/mediatek/*.patch; do
    [ -e "$f" ] || continue
    b=$(basename "$f")
    cp "$f" "target/linux/mediatek/patches-6.6/$b"
    echo "  overlay: $b"
done

echo "== 2. Feeds =="
./scripts/feeds update -a
./scripts/feeds install -a
# Record feed revisions so every artifact is traceable.
{
    for d in feeds/packages feeds/luci feeds/routing feeds/telephony; do
        if git -C "$d" rev-parse HEAD >/dev/null 2>&1; then
            printf '%s %s %s\n' "$d" "$(git -C "$d" log -1 --format=%H)" "$(git -C "$d" log -1 --format=%cs)"
        fi
    done
} > feeds-commits.txt
cat feeds-commits.txt

echo "== 3. Rootfs overlay: NTP + LAN preset + zram + memory sysctl =="
mkdir -p files/etc/uci-defaults files/etc/sysctl.d
cat > files/etc/uci-defaults/99-xdr6088 <<EOF
#!/bin/sh
uci -q batch <<'UCI'
set system.@system[0].timezone='CST-8'
set system.@system[0].zonename='Asia/Shanghai'
delete system.ntp.server
add_list system.ntp.server='ntp.aliyun.com'
add_list system.ntp.server='time.cloudflare.com'
set system.ntp.enabled='1'
set system.ntp.enable_server='1'
set network.lan.ipaddr='${LAN_IP}'
set system.@system[0].zram_size_mb='256'
set system.@system[0].zram_comp_algo='zstd'
commit
UCI
EOF
cat > files/etc/sysctl.d/10-xdr6088-mem.conf <<'EOF'
# XDR6088 V3 memory tuning (512MB RAM + 256MB zstd zram swap)
vm.swappiness=150
vm.page-cluster=0
vm.dirty_background_bytes=16777216
vm.dirty_bytes=50331648
vm.watermark_scale_factor=50
EOF

echo "== 4. Config =="
cp "$RECIPE_DIR/$CONFIG_FILE" .config
make defconfig

echo "== 5. Assertions (fail fast before a 90-min build) =="
while IFS= read -r sym; do
    grep -qx "$sym" .config || { echo "ASSERTION FAILED: missing $sym"; exit 1; }
done <<'EOF'
CONFIG_TARGET_DEVICE_mediatek_filogic_DEVICE_tplink_tl-xdr6088=y
CONFIG_PACKAGE_kmod-dummy=y
CONFIG_PACKAGE_kmod-mediatek_hnat=y
CONFIG_PACKAGE_kmod-mt_wifi=y
CONFIG_PACKAGE_kmod-warp=y
CONFIG_PACKAGE_luci-app-turboacc-mtk=y
CONFIG_PACKAGE_luci-app-eqos-mtk=y
CONFIG_PACKAGE_kmod-oaf=y
CONFIG_PACKAGE_appfilter=m
CONFIG_PACKAGE_luci-app-oaf=m
CONFIG_PACKAGE_sqm-scripts=y
CONFIG_PACKAGE_luci-app-sqm=y
CONFIG_PACKAGE_kmod-sched-cake=y
CONFIG_PACKAGE_ip-full=y
CONFIG_PACKAGE_libcurl=y
CONFIG_PACKAGE_libsqlite3=y
CONFIG_PACKAGE_luci-compat=y
CONFIG_PACKAGE_luci-lib-jsonc=y
CONFIG_KERNEL_DEBUG_INFO_BTF=y
CONFIG_KERNEL_DYNAMIC_FTRACE=y
CONFIG_PACKAGE_kmod-zram=y
CONFIG_PACKAGE_zram-swap=y
CONFIG_PACKAGE_kmod-lib-zstd=y
EOF
if [ -n "${UPSTREAM_REV:-}" ]; then
    grep -qx "CONFIG_ZRAM_DEF_COMP_ZSTD=y" .config || {
        echo "ASSERTION FAILED: missing CONFIG_ZRAM_DEF_COMP_ZSTD=y"; exit 1; }
fi
echo "All config assertions passed."
