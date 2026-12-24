#!/bin/bash
# XDR6088 V4 prepare — runs INSIDE the pinned chasey-dev 25.12 build tree.
# Recipe repo is checked out by CI at ../openwrt-xdr6088 (or set RECIPE_DIR).
set -e

RECIPE_DIR="${RECIPE_DIR:-../openwrt-xdr6088}"
CONFIG_FILE="${CONFIG_FILE:-configs/xdr6088-v4.config}"
LAN_IP="${LAN_IP:-192.168.6.1}"
BASE_REV="6b6cb49719cc3ec228ee373fe767ddf48c525a70"

fail() { echo "PREPARE-FAILED: $*"; exit 1; }

echo "== 1/6 pin check =="
[ "$(git rev-parse HEAD)" = "$BASE_REV" ] || fail "base tree pin mismatch: $(git rev-parse HEAD) != $BASE_REV"

echo "== 2/6 target patches =="
# CGROUP_BPF for honk TC backend (not exposed in Config-kernel.in)
patch -p1 --forward < "$RECIPE_DIR/patches/target/010-xdr6088-cgroup-bpf.patch" || fail "cgroup-bpf patch"
grep -qx "CONFIG_CGROUP_BPF=y" target/linux/mediatek/filogic/config-6.12 || fail "CGROUP_BPF not in filogic config"

# V4.1 image format: sysupgrade-tar (.bin) on the V3-lineage stock UBI layout
# (V2-recipe 001/002 port; V1 booted on hardware with this layout).
MK=target/linux/mediatek/image/filogic.mk
TAR_MARKER='IMAGE/sysupgrade.bin := sysupgrade-tar | append-metadata'
xdr_block() { sed -n '/define Device\/tplink_tl-xdr-common/,/^endef/p' "$MK"; }
if ! xdr_block | grep -qF "$TAR_MARKER"; then
    patch -p1 --forward < "$RECIPE_DIR/patches/target/011-xdr6088-stock-image-tar.patch" || fail "stock-image-tar patch"
fi
xdr_block | grep -qF "$TAR_MARKER" || fail "tar image marker missing in xdr-common block"
xdr_block | grep -qF 'KERNEL := kernel-bin | lzma | fit lzma' || fail "lzma FIT kernel line missing in xdr-common block"
xdr_block | grep -qF 'external-with-rootfs' && fail "fitblk external rootfs still present in xdr-common"
xdr_block | grep -qF 'sysupgrade.itb' && fail "sysupgrade.itb recipe still present in xdr-common"

# 012 = platform.sh: xdr group -> nand_do_upgrade tar route (12-21 brick lesson:
# upgrade routing MUST match the image format; canary = apply failure stops CI)
PSH=target/linux/mediatek/filogic/base-files/lib/upgrade/platform.sh
xdr_route() { awk '/tplink,tl-xdr6088/,/;;/' "$PSH"; }
if ! xdr_route | grep -q 'nand_do_upgrade'; then
    patch -p1 --forward < "$RECIPE_DIR/patches/target/012-xdr6088-nand-upgrade-route.patch" || fail "nand-upgrade-route patch"
fi
xdr_route | grep -q 'nand_do_upgrade' || fail "platform.sh xdr6088 nand route missing"
xdr_route | grep -qF 'CI_KERNPART="kernel"' || fail "CI_KERNPART=kernel missing in xdr route"
xdr_route | grep -qF 'CI_ROOTPART="rootfs"' || fail "CI_ROOTPART=rootfs missing in xdr route"

# 013 = DTS: drop fitblk chosen/rootdisk + ubi 'fit' volume node (stock layout)
DTSI=target/linux/mediatek/dts/mt7986a-tplink-tl-xdr-common.dtsi
if grep -q 'root=/dev/fit0' "$DTSI" || grep -q 'ubi-volume-fit' "$DTSI"; then
    patch -p1 --forward < "$RECIPE_DIR/patches/target/013-xdr6088-stock-dts-layout.patch" || fail "stock-dts-layout patch"
fi
grep -q 'root=/dev/fit0' "$DTSI" && fail "fitblk bootargs still present in dtsi"
grep -q 'rootdisk' "$DTSI" && fail "rootdisk property still present in dtsi"
grep -q 'ubi-volume-fit' "$DTSI" && fail "fit volume node still present in dtsi"
grep -q 'label = "ubi"' "$DTSI" || fail "ubi partition missing in dtsi"

# 014 = wifi safe boot (V4.1 real-hw lesson 2026-12-23: boot -> DHCP OK ->
# hotplug 10-mtwifi-detect auto-runs `wifi up` -> closed driver hard-freezes
# the whole kernel; ICMP/SSH/HTTP all dead, only DHCP had worked).
# Gate auto-up + generated radios behind /etc/wifi-enabled flag file.
WIFI_HOTPLUG=package/mtk/applications/mtwifi-cfg-ucode/files/etc/hotplug.d/net/10-mtwifi-detect
if ! grep -q '/etc/wifi-enabled' "$WIFI_HOTPLUG"; then
    patch -p1 --forward < "$RECIPE_DIR/patches/target/014-xdr6088-wifi-safe-boot.patch" || fail "wifi-safe-boot patch"
fi
grep -q '/etc/wifi-enabled' "$WIFI_HOTPLUG" || fail "wifi-enabled gate missing in hotplug detect"
grep -qF '[ "$need_up" = "1" ] && /sbin/wifi up' "$WIFI_HOTPLUG" && fail "unconditional wifi up still present"
sh -n "$WIFI_HOTPLUG" || fail "hotplug detect syntax broken"

# 015 = firewall4 HNAT guard. 2026-12-24 real-hw root cause: the generic
# nftables hardware offload path (flow_offloading_hw -> flowtable with
# "flags offload") and the MTK HNAT/PPE engine must not run at the same time.
# On this box both drive the same hardware engine, which hard-locks the
# kernel 1-2 min after a cold boot (no ping/SSH/HTTP/ARP at all).
# The guard makes fw4 downgrade flow_offloading_hw to software offloading
# whenever a live HNAT instance is present, so the dangerous path can never
# be armed.  HNAT keeps performing the actual hardware acceleration.
FW4_UC=package/network/config/firewall4/root/usr/share/ucode/fw4.uc
FW4_DIR=package/network/config/firewall4
if [ -d "$FW4_DIR/patches" ]; then
    if ! grep -rq 'MTK HNAT is active' "$FW4_DIR"/patches/*.patch 2>/dev/null; then
        cp "$RECIPE_DIR/patches/target/015-xdr6088-firewall4-hnat-guard.patch" \
           "$FW4_DIR/patches/015-xdr6088-hnat-guard.patch" || fail "copy 015 fw4 guard"
    fi
    grep -rq 'MTK HNAT is active' "$FW4_DIR"/patches/*.patch \
        || fail "fw4 HNAT guard patch not staged"
fi

# 016 = LuCI firewall page: the "Hardware flow offloading" option drives
# turboacc's mediatek_hnat fastpath (the engine that really works here)
# instead of the conflicting nftables flow_offloading_hw path.
LUCI_ZONES=feeds/luci/applications/luci-app-firewall/htdocs/luci-static/resources/view/firewall/zones.js
if [ -f "$LUCI_ZONES" ]; then
    if ! grep -q 'Hardware flow offloading (MediaTek HNAT)' "$LUCI_ZONES"; then
        # Resolve the patch path BEFORE cd: RECIPE_DIR is relative to the
        # buildroot, so it would break once we are inside the luci feed.
        LUCI_PATCH=$(cd "$RECIPE_DIR" && pwd)/patches/target/016-xdr6088-luci-firewall-offload-hnat.patch
        test -f "$LUCI_PATCH" || fail "016 luci patch missing: $LUCI_PATCH"
        # The luci feed floats, so a context patch can stop matching after a
        # feed update.  Fall back to an anchor-based rewrite that survives
        # cosmetic changes, and only fail if the anchor is gone as well.
        ( cd feeds/luci/applications/luci-app-firewall && \
          patch -p1 --forward < "$LUCI_PATCH" ) \
            || python3 - "$LUCI_ZONES" <<'PYEOF' || fail "luci firewall offload HNAT patch"
import io, sys
path = sys.argv[1]
src = io.open(path, encoding="utf-8").read()
old_load = """				const flow_offloading = uci.get('firewall', section_id, 'flow_offloading');
				const flow_offloading_hw = uci.get('firewall', section_id, 'flow_offloading_hw');
				return (flow_offloading === '1')
					? (flow_offloading_hw === '1' ? '2' : '1')
					: '0';"""
new_load = """				const flow_offloading = uci.get('firewall', section_id, 'flow_offloading');
				const fastpath = uci.get('turboacc', 'config', 'fastpath');
				return (flow_offloading === '1')
					? (fastpath === 'mediatek_hnat' ? '2' : '1')
					: '0';"""
old_write = """				uci.set('firewall', section_id, 'flow_offloading_hw', value === '2' ? '1' : null);"""
new_write = """				uci.set('firewall', section_id, 'flow_offloading_hw', null);
				uci.set('turboacc', 'config', 'fastpath', value === '2' ? 'mediatek_hnat' : 'disabled');
				uci.commit('turboacc');
				L.reload();"""
old_label = """o.value('2', _("Hardware flow offloading"),"""
new_label = """o.value('2', _("Hardware flow offloading (MediaTek HNAT)"),"""
if "Hardware flow offloading (MediaTek HNAT)" in src:
    sys.exit(0)
for o, n in ((old_load, new_load), (old_write, new_write), (old_label, new_label)):
    if o not in src:
        sys.stderr.write("luci zones.js anchor missing: %r\n" % o[:60])
        sys.exit(1)
    src = src.replace(o, n, 1)
io.open(path, "w", encoding="utf-8").write(src)
PYEOF
    fi
    grep -q 'Hardware flow offloading (MediaTek HNAT)' "$LUCI_ZONES" \
        || fail "luci firewall offload HNAT patch not applied"
    grep -q "flow_offloading_hw" "$LUCI_ZONES" \
        || fail "luci zones.js lost flow_offloading_hw reference"
    grep -q "mediatek_hnat" "$LUCI_ZONES" \
        || fail "luci zones.js missing turboacc mediatek_hnat fastpath"
fi

echo "== 3/6 mt_wifi patch deck (65 base + 065 fix2 = 66) =="
cp "$RECIPE_DIR/patches/mtwifi/065-fix-saenguine-2.patch" package/mtk/drivers/mt_wifi/patches-7673/ || fail "copy 065"
n=$(ls package/mtk/drivers/mt_wifi/patches-7673/*.patch | wc -l)
[ "$n" -eq 66 ] || fail "expected 66 mt_wifi patches-7673, got $n"
grep -q "Refusing to send Msg1 with all-zero PMK" package/mtk/drivers/mt_wifi/patches-7673/065-fix-saenguine-2.patch \
    || fail "fix2 zero-PMK marker missing"
grep -q "x coordinate is not on curve" package/mtk/drivers/mt_wifi/patches-7673/065-fix-saenguine-2.patch \
    || fail "fix2 owe off-curve marker missing"

echo "== 4/6 rootfs overlay =="
mkdir -p files/etc/uci-defaults files/etc/sysctl.d files/etc/apk/keys \
         files/etc/init.d files/etc/rc.d files/lib/upgrade/keep.d

# LAN IP + timezone
# NOTE: 25.12 config_generate writes lan ipaddr as a CIDR list entry
# ('192.168.1.1/24'), there is NO separate netmask option. Setting a bare
# ipaddr here overwrites the /24 prefix -> netifd applies /32 -> dnsmasq
# DHCPv4 range falls outside the interface subnet -> no DHCP (V4.2 real-hw
# bug, fixed live via ubus on 2026-12-23). Always write the CIDR form.
cat > files/etc/uci-defaults/99-xdr6088-lan-ip <<EOF
#!/bin/sh
uci -q batch <<'UCI'
set network.lan.ipaddr='${LAN_IP}/24'
set system.@system[0].timezone='CST-8'
set system.@system[0].zonename='Asia/Shanghai'
commit
UCI
EOF
chmod 0755 files/etc/uci-defaults/99-xdr6088-lan-ip

# WiFi auto-up enabled by default (2026-12-23 real-hw verified: closed
# mt_wifi 7.6.7.3 on 6.12.118 brings up cleanly once wifi-dats ships the
# MT7986 profile). The /etc/wifi-enabled gate stays as an emergency brake:
# remove the flag to restore V4.2-style safe boot.
#
# 2026-12-24 regression fix: a uci-defaults script runs ONCE and is then
# deleted, so the flag it created vanished after the next reboot and the
# safe-boot gate switched WiFi off again (both radios ended up
# disabled=1 / retry_setup_failed). The factory marker file below is
# permanent, and the xdr-safe-wifi init script re-creates /etc/wifi-enabled
# on every boot while the marker is present. Removing the marker (or the
# flag) still gives the emergency safe-boot behaviour.
: > files/etc/xdr6088-wifi-default
test -f files/etc/xdr6088-wifi-default || fail "xdr6088-wifi-default marker"
grep -F "set network.lan.ipaddr='${LAN_IP}/24'" files/etc/uci-defaults/99-xdr6088-lan-ip >/dev/null \
    || fail "lan-ip uci-defaults missing CIDR /24 (netifd /32 regression)"

# Remove the dead 'video' feed line shipped in distfeeds.list. 2026-12-24
# real-hw lesson: upstream ImmortalWrt 25.12(-SNAPSHOT) has NO video feed at
# all (mirrors.pku.edu.cn 404), so every first-boot `apk update` errors with
# "unexpected end of file" and LuCI shows a red package-manager banner.
cat > files/etc/uci-defaults/98-xdr6088-fix-feeds <<'EOF'
#!/bin/sh
sed -i '/video\/packages.adb/d' /etc/apk/repositories.d/distfeeds.list
EOF
chmod 0755 files/etc/uci-defaults/98-xdr6088-fix-feeds
test -f files/etc/uci-defaults/98-xdr6088-fix-feeds || fail "fix-feeds uci-default"

# Memory sysctl tuning only (zram stays at 1207 default: packages, inert)
cat > files/etc/sysctl.d/10-xdr6088-mem.conf <<'EOF'
# XDR6088 V4 memory tuning (512MB RAM, zram packages installed but not activated)
vm.swappiness=150
vm.page-cluster=0
vm.dirty_background_bytes=16777216
vm.dirty_bytes=50331648
vm.watermark_scale_factor=50
EOF

# NTP preset + daeuniverse apk feed (25.12 path hardcoded; kmods feed NOT used —
# its vermagic does not match this kernel)
cat > files/etc/uci-defaults/96-xdr6088-ntp-feed.sh <<'EOF'
#!/bin/sh
uci -q delete system.ntp.server
uci add_list system.ntp.server='ntp.aliyun.com'
uci add_list system.ntp.server='time.cloudflare.com'
uci set system.ntp.enabled='1'
uci set system.ntp.enable_server='1'
uci commit system

mkdir -p /etc/apk/repositories.d /etc/apk/keys
cat > /etc/apk/repositories.d/daeuniverse.list <<'FEED'
@daeuniverse https://openwrt.daeuniverse.org/25.12/packages/aarch64_cortex-a53/packages.adb
FEED
exit 0
EOF
chmod 0755 files/etc/uci-defaults/96-xdr6088-ntp-feed.sh
grep -q 'ntp.aliyun.com' files/etc/uci-defaults/96-xdr6088-ntp-feed.sh || fail "NTP preset missing"
grep -q '@daeuniverse https://openwrt.daeuniverse.org/25.12/' files/etc/uci-defaults/96-xdr6088-ntp-feed.sh || fail "daeuniverse feed missing"

# Offline first-boot clock floor (apk HTTPS cert needs a sane clock before WAN)
build_epoch=$(date -u +%s)
build_stamp=$(date -u '+%Y-%m-%d %H:%M:%S')
cat > files/etc/init.d/95-xdr6088-clock-floor <<EOF
#!/bin/sh /etc/rc.common
START=01
STOP=99
start() {
  now=\$(date -u +%s)
  if [ "\$now" -lt "$build_epoch" ]; then
    logger -t clock-floor "RTC-less clock \$now < $build_epoch; setting to build time $build_stamp UTC"
    date -u -s "$build_stamp" >/dev/null 2>&1 || date -s "$build_stamp" >/dev/null 2>&1 || true
  fi
}
EOF
chmod 0755 files/etc/init.d/95-xdr6088-clock-floor
grep -q "START=01" files/etc/init.d/95-xdr6088-clock-floor || fail "clock floor START"
# OpenWrt only runs /etc/init.d scripts with an /etc/rc.d/S* symlink
ln -sfn ../init.d/95-xdr6088-clock-floor files/etc/rc.d/S0195-xdr6088-clock-floor
test -L files/etc/rc.d/S0195-xdr6088-clock-floor || fail "clock floor rc.d symlink"

# Second line of defense for wifi safe boot (runs S15, network is S20):
# force every wifi-device section disabled unless the operator flag exists.
# Covers later boots where /etc/config/wireless persists and netifd would
# otherwise bring up radios before the hotplug hook re-disables them.
cat > files/etc/init.d/xdr-safe-wifi <<'EOF'
#!/bin/sh /etc/rc.common
START=15
boot() {
	# Factory default is "WiFi on". The gate file /etc/wifi-enabled is the
	# emergency brake: remove it to get the V4.2-style safe boot (radios
	# forced off). /etc/xdr6088-wifi-default marks a factory image, so the
	# flag is re-created on every boot instead of only on the first boot.
	if [ -f /etc/xdr6088-wifi-default ] && [ ! -f /etc/wifi-enabled ]; then
		touch /etc/wifi-enabled
		logger -t xdr-safe-wifi "factory default: re-enabled WiFi (remove /etc/wifi-enabled for safe boot)"
	fi

	[ -f /etc/wifi-enabled ] && return 0
	[ -f /etc/config/wireless ] || return 0
	for r in $(uci -q show wireless | sed -n "s/^wireless\.\([^.=]*\)=wifi-device.*/\1/p"); do
		uci -q set "wireless.$r.disabled=1"
	done
	uci -q commit wireless
	logger -t xdr-safe-wifi "radios disabled (no /etc/wifi-enabled); enable with: touch /etc/wifi-enabled && wifi up"
}
EOF
chmod 0755 files/etc/init.d/xdr-safe-wifi
sh -n files/etc/init.d/xdr-safe-wifi || fail "xdr-safe-wifi syntax"
grep -q "xdr6088-wifi-default" files/etc/init.d/xdr-safe-wifi \
    || fail "xdr-safe-wifi missing factory-default re-enable logic"
ln -sfn ../init.d/xdr-safe-wifi files/etc/rc.d/S15xdr-safe-wifi
test -L files/etc/rc.d/S15xdr-safe-wifi || fail "xdr-safe-wifi rc.d symlink"

# daeuniverse feed public key (https://openwrt.daeuniverse.org/public-key.pem)
cat > files/etc/apk/keys/daeuniverse.pem <<'EOF'
-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAERf20tmNBwLDuBwz+xqRCdbC2ZaRb
NFtMWyDs1/vKUNWxLZ0gfHU0jxR9TV8vs6dGFXaoMeOBxD4S5ZYCYpMicQ==
-----END PUBLIC KEY-----
EOF
chmod 0644 files/etc/apk/keys/daeuniverse.pem
printf '%s\n' /etc/apk/keys/daeuniverse.pem > files/lib/upgrade/keep.d/apkkeys

echo "== 5/6 config =="
cp "$RECIPE_DIR/$CONFIG_FILE" .config || fail "copy config"
make defconfig

echo "== 6/6 defconfig assertions (grep -qx; defconfig silently drops some) =="
while IFS= read -r sym; do
    case "$sym" in ''|\#*) continue;; esac
    case "$sym" in
      '!'*)
        grep -qxF "${sym#!}" .config && fail "FORBIDDEN selection present: ${sym#!}"
        continue;;
    esac
    grep -qxF "$sym" .config || fail "defconfig dropped $sym"
done <<'EOF'
CONFIG_TARGET_mediatek=y
CONFIG_TARGET_mediatek_filogic=y
CONFIG_TARGET_DEVICE_mediatek_filogic_DEVICE_tplink_tl-xdr6088=y
CONFIG_PACKAGE_kmod-mt_wifi=y
CONFIG_PACKAGE_kmod-conninfra=y
# wifi-dats root-cause fix (V4.1 freeze): first_card_name defaults to MT7981,
# shipping mt7981 l1profile+dat on a 7986 board -> driver init freeze.
CONFIG_PACKAGE_wifi-dats=y
CONFIG_first_card=y
CONFIG_first_card_name="MT7986"
# honk needs veth but no 25.12 feed ships kmods -> bake (2026-12-24 real-hw)
CONFIG_PACKAGE_kmod-veth=y
# oaf appfilter kmod: same "no kmods in feeds" rule -> bake; appfilter and
# luci-app-appfilter stay =m (runtime-installable from official feeds)
CONFIG_PACKAGE_kmod-oaf=y
# common kmods baked (no kmods in any 25.12 feed; names validated against
# build-tree package/kernel/linux/modules/*.mk)
CONFIG_PACKAGE_kmod-wireguard=y
CONFIG_PACKAGE_kmod-nft-tproxy=y
CONFIG_PACKAGE_kmod-ipt-tproxy=y
CONFIG_PACKAGE_kmod-ipsec=y
CONFIG_PACKAGE_kmod-ipsec4=y
CONFIG_PACKAGE_kmod-ipsec6=y
CONFIG_PACKAGE_kmod-sit=y
CONFIG_PACKAGE_kmod-ip6-tunnel=y
CONFIG_PACKAGE_kmod-gre=y
CONFIG_PACKAGE_kmod-gre6=y
CONFIG_PACKAGE_kmod-usb-net=y
CONFIG_PACKAGE_kmod-usb-net-cdc-ether=y
CONFIG_PACKAGE_kmod-usb-net-cdc-mbim=y
CONFIG_PACKAGE_kmod-usb-net-qmi-wwan=y
CONFIG_PACKAGE_kmod-usb-net-rndis=y
CONFIG_PACKAGE_kmod-usb-net-rtl8152=y
CONFIG_PACKAGE_kmod-usb-serial=y
CONFIG_PACKAGE_kmod-usb-serial-option=y
CONFIG_PACKAGE_kmod-usb-serial-qualcomm=y
CONFIG_PACKAGE_kmod-usb-serial-wwan=y
CONFIG_PACKAGE_kmod-bonding=y
CONFIG_PACKAGE_kmod-inet-diag=y
# nikki/mihomo dep closure (inet-diag -> netlink-diag, plus nft-socket)
CONFIG_PACKAGE_kmod-netlink-diag=y
CONFIG_PACKAGE_kmod-nft-socket=y
# common kmods round 2 (2026-12-24 research)
CONFIG_PACKAGE_kmod-fuse=y
CONFIG_PACKAGE_kmod-fs-f2fs=y
CONFIG_PACKAGE_kmod-fs-hfsplus=y
CONFIG_PACKAGE_kmod-fs-cifs=y
CONFIG_PACKAGE_kmod-fs-nfs-common=y
CONFIG_PACKAGE_kmod-fs-nfs=y
CONFIG_PACKAGE_kmod-usb-net-asix=y
CONFIG_PACKAGE_kmod-usb-serial-ch341=y
CONFIG_PACKAGE_kmod-usb-serial-cp210x=y
CONFIG_PACKAGE_kmod-usb-serial-ftdi=y
CONFIG_PACKAGE_kmod-usb-serial-pl2303=y
CONFIG_PACKAGE_kmod-usb-printer=y
CONFIG_PACKAGE_kmod-pptp=y
CONFIG_PACKAGE_kmod-l2tp=y
CONFIG_PACKAGE_kmod-pppol2tp=y
# iptables/ip6tables/ebtables legacy kernel modules (borrowed from the
# 7dr7299 recipe on the same upstream base).  25.12 folded ipt-iface /
# ipt-ipmark / ipt-proto / ipt-ipv4options / ipt-compat-xtables into
# kmod-ipt-extra, so only the aggregate is asserted here.
CONFIG_PACKAGE_kmod-ipt-extra=y
CONFIG_PACKAGE_kmod-ipt-nat-extra=y
CONFIG_PACKAGE_kmod-ipt-filter=y
CONFIG_PACKAGE_kmod-ipt-hashlimit=y
CONFIG_PACKAGE_kmod-ipt-tee=y
CONFIG_PACKAGE_kmod-ipt-u32=y
CONFIG_PACKAGE_kmod-ipt-raw6=y
CONFIG_PACKAGE_kmod-ipt-offload=y
CONFIG_PACKAGE_kmod-ipt-iprange=y
CONFIG_PACKAGE_kmod-ipt-conntrack-extra=y
CONFIG_PACKAGE_kmod-ip6tables-extra=y
CONFIG_PACKAGE_kmod-ebtables=y
CONFIG_PACKAGE_kmod-ebtables-ipv4=y
CONFIG_PACKAGE_kmod-ebtables-ipv6=y
# NAS / share filesystems (from 7dr7299)
CONFIG_PACKAGE_kmod-fs-ksmbd=y
CONFIG_PACKAGE_kmod-fs-nfs-v3=y
CONFIG_PACKAGE_kmod-fs-autofs4=y
CONFIG_PACKAGE_kmod-fs-smbfs-common=y
# UPnP baked: published feed iptables-nft references non-existent
# kmod-iptables -> feed chain broken; build-time chain is self-consistent
CONFIG_PACKAGE_kmod-mediatek_hnat=y
CONFIG_PACKAGE_kmod-warp=y
# warp v2 chain (run6 fix): WARP_VERSION has no filogic default in 25.12 -> was 1
CONFIG_WARP_VERSION=2
CONFIG_WARP_CHIPSET="mt7986"
CONFIG_MTK_WLAN_HOOK=y
CONFIG_MTK_FAST_NAT_SUPPORT=y
CONFIG_MTK_WHNAT_SUPPORT=m
CONFIG_MTK_WARP_V2=y
# mt_wifi 20250408 tarball required features (run7 fix; full block in config)
CONFIG_MTK_APCLI_SUPPORT=y
CONFIG_MTK_DOT11K_RRM_SUPPORT=y
CONFIG_MTK_MAP_SUPPORT=y
CONFIG_MTK_MT_AP_SUPPORT=m
CONFIG_MTK_WIFI_MODE_AP=m
CONFIG_MTK_MBSS_SUPPORT=y
CONFIG_MTK_MT_WIFI_DRIVER_VERSION_7673=y
CONFIG_WED_HW_RRO_SUPPORT=y
# forbidden: precal/rlm flash path — constants undefined in 20250408 tarball (run8)
!CONFIG_MTK_PRE_CAL_TRX_SET1_SUPPORT=y
!CONFIG_MTK_PRE_CAL_TRX_SET2_SUPPORT=y
!CONFIG_MTK_RLM_CAL_CACHE_SUPPORT=y
# mtwifi-cfg (lua) conflicts with mtwifi-cfg-ucode — ucode variant only
CONFIG_PACKAGE_mtwifi-cfg-ucode=y
!CONFIG_PACKAGE_mtwifi-cfg=y
CONFIG_PACKAGE_luci-app-mtwifi-cfg=y
CONFIG_PACKAGE_luci-i18n-mtwifi-cfg-zh-cn=y
CONFIG_PACKAGE_luci-app-turboacc-mtk=y
CONFIG_PACKAGE_luci-i18n-turboacc-mtk-zh-cn=y
CONFIG_PACKAGE_luci-app-eqos-mtk=y
CONFIG_PACKAGE_luci-i18n-eqos-mtk-zh-cn=y
# fullconenat in 25.12 = kernel module kmod-nft-fullcone (no userspace pkg); 
# firewall default config already sets "option fullcone 1" (firewall fullconenat.patch)
CONFIG_PACKAGE_kmod-nft-fullcone=y
CONFIG_PACKAGE_kmod-zram=y
# 'tc' and 'ip' are variant packages.  ip-tiny is the default and stays
# (ip-full is installed on demand with apk add, they are alternatives
# managed, not conflicting), so nothing is forbidden here.
CONFIG_PACKAGE_kmod-sched-cake=y
CONFIG_PACKAGE_kmod-ifb=y
# 'iptables' is a variant package (iptables-nft / iptables-zz-legacy)
CONFIG_PACKAGE_kmod-ipt-ipopt=y
CONFIG_PACKAGE_kmod-nfnetlink-queue=y
CONFIG_PACKAGE_kmod-nft-queue=y
CONFIG_PACKAGE_kmod-sched-bpf=y
CONFIG_PACKAGE_kmod-tun=y
CONFIG_PACKAGE_luci=y
CONFIG_PACKAGE_luci-compat=y
CONFIG_PACKAGE_luci-mod-admin-full=y
CONFIG_PACKAGE_luci-i18n-base-zh-cn=y
# kmod-oaf asserted =y above; userspace appfilter parts stay =m (runtime feed)
CONFIG_PACKAGE_appfilter=m
CONFIG_PACKAGE_luci-app-appfilter=m
CONFIG_KERNEL_CGROUPS=y
CONFIG_KERNEL_DEBUG_INFO=y
# CONFIG_KERNEL_DEBUG_INFO_REDUCED is not set
CONFIG_KERNEL_DEBUG_INFO_BTF=y
# KERNEL_FTRACE has no kconfig default (=n); FUNCTION_TRACER depends on it
CONFIG_KERNEL_FTRACE=y
CONFIG_KERNEL_FUNCTION_TRACER=y
CONFIG_KERNEL_DYNAMIC_FTRACE=y
# forbidden: sqm / honk must NOT be baked in
!CONFIG_PACKAGE_sqm-scripts=y
!CONFIG_PACKAGE_luci-app-sqm=y
!CONFIG_PACKAGE_honk=y
!CONFIG_PACKAGE_luci-app-honk=y
# NOTE: CONFIG_KERNEL_DEBUG_INFO is implicit-select by BTF — never assert it.
EOF

echo "PREPARE-OK"
