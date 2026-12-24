# XDR6088 V4.3 变更说明

基于 ImmortalWrt 25.12 / kernel 6.12.118 / mt_wifi 7.6.7.3 闭源 / 原厂分区 tar.bin 布局。

本轮主线：**硬件卸载安全化**（根治冷启动冻死）+ **WiFi 默认自启跨重启持久化** + **kmod 依赖补齐**。

---

## 一、硬件卸载冷启动冻死（根治）

### 现象
`flow_offloading_hw=1` 持久化在 `/etc/config/firewall` 后，冷启动约 1~2 分钟整机冻死：
ping / SSH / HTTP / IPv6 链路本地 / ARP 全部静默。

### 根因
两套硬件卸载路径同时驱动同一块 MTK PPE 引擎：

| 路径 | 实现 | 状态 |
|---|---|---|
| A：turboacc / MediaTek HNAT | 写 `/sys/kernel/debug/hnat/hook_toggle=1` + `ppd`/`wan`/`lan`/`lan2` | 出厂默认一直开启，硬件加速实际在跑 |
| B：LuCI「硬件流量卸载」 | fw4 生成 nft flowtable 带 `flags offload`，由 `nft_flow_offload` 绑 PPE 表项 | 手动开启后才生效 |

两条路径表项状态不一致 → 内核死锁。

关键证据：
- 依赖**并不缺**：`kmod-mediatek_hnat` 已装、`mtkhnat` 已加载、`nft_flow_offload`/`nf_flow_table_inet` 都在 lsmod 里，25.12 底座还有 45 个 `999-ppe-*` 补丁（比 237 树更全）。
- 237 源码树**根本没有** `flow_offloading_hw` 选项（全树 grep 零命中），V3 实机 `/etc/config/firewall` 里两个开关都是 0 —— V3 只走路径 A，因此从未触发。
- 25.12 新增 `hnat-detect`（chasey-dev 2026 年新增，ucode 实现），负责 firewall reload / iface hotplug 时配置 HNAT 并管理 `hook_toggle`。

### 修复（双层）
1. **015-xdr6088-firewall4-hnat-guard.patch** —— 改 firewall4 的 `root/usr/share/ucode/fw4.uc`：
   `resolve_hw_offload_devices()` 检测到 `/sys/kernel/debug/hnat` 存在即拒绝 nftables 硬件卸载路径，
   置 `state.defaults.flow_offloading_hw = false` 并告警，自动降级为软件卸载。
   **即使配置里写着 `flow_offloading_hw=1`，也永远不会生成 `flags offload`**，HNAT 照常做硬件加速。

2. **016-xdr6088-luci-firewall-offload-hnat.patch** —— 改 luci-app-firewall 的 `zones.js`：
   - 选项文案改为「Hardware flow offloading (MediaTek HNAT)」
   - 选中时写 `turboacc.config.fastpath='mediatek_hnat'`（真正在跑的硬件引擎）
   - **永不写** `flow_offloading_hw`，冲突路径不可能被启用
   - 显示状态从 turboacc 的 fastpath 反推，页面永远反映真实运行情况

### 运维红线
本机型**不要开 LuCI 的「硬件流量卸载」**。硬件加速请用
`网络 → 网络加速 → 快速转发引擎 = MediaTek HNAT`。
（V4.3 起即使误开也会被自动降级，不再有冻死风险。）

---

## 二、WiFi 默认自启跨重启持久化

### 问题
配方用一次性 `uci-defaults` 脚本 `touch /etc/wifi-enabled`，而 **uci-defaults 脚本首启后即被删除** →
下次重启标志消失 → 014 补丁的「应急刹车门禁」按设计生效，把两个 radio 全部禁用
（`disabled=1` + `retry_setup_failed`）。

### 修复
- 删除一次性 uci-defaults，改为**永久标记文件 `/etc/xdr6088-wifi-default`**。
- `xdr-safe-wifi` init 脚本每次开机检查该标记，存在且 `/etc/wifi-enabled` 缺失时自动补回标志。
- 应急刹车功能完好：`rm /etc/wifi-enabled` 即可让 radio 强制关闭（V4.2 式安全启动）。

---

## 三、kmod 依赖补齐（59 个新增，共 71 个）

### 背景
ImmortalWrt 全版本（24.10.x / 25.12 SNAPSHOT / 25.12.x 正式版）公共源**均不发布任何 kmod 包**，
内核模块只随固件出厂，chasey 仓库也没有 release。
**凡是不烤进固件的 kmod，永远无法运行期补装。**

因此 honk / nikki / appfilter 这类插件所需的 kmod 只能预先烤入。

> 注：固件里最终有 **71 个 kmod**。其中一部分是基座默认带入的（crypto 全家、fs-exfat/ext4/ntfs3/vfat、
> nls-\*、usb-storage\*、tcp-bbr、dummy、nft-compat、sched-core、scsi-core 等，V4.2 实机实测已有 83 个），
> 下表是本次**显式新增**的部分。

### 分组（全部 =y 烤入）
| 场景 | kmod |
|---|---|
| 代理 / VPN | wireguard、nft-tproxy、ipt-tproxy、ipsec、ipsec4、ipsec6 |
| 隧道 | sit、ip6-tunnel、gre、gre6 |
| USB 网卡 / 4G·5G 模块 | usb-net、usb-net-cdc-ether、usb-net-cdc-mbim、usb-net-qmi-wwan、usb-net-rndis、usb-net-rtl8152、usb-net-asix |
| USB 串口调试 | usb-serial、usb-serial-option、usb-serial-qualcomm、usb-serial-wwan、ch341、cp210x、ftdi、pl2303 |
| 挂载 / 存储 | fuse、fs-f2fs、fs-hfsplus、fs-cifs、fs-nfs-common、fs-nfs |
| **iptables 匹配集** | ipt-extra、ipt-nat-extra、ipt-filter、ipt-hashlimit、ipt-tee、ipt-u32、ipt-raw6、ipt-offload、ipt-iprange、ipt-conntrack-extra |
| **ip6tables** | ip6tables-extra |
| **ebtables** | ebtables、ebtables-ipv4、ebtables-ipv6 |
| **共享文件系统** | fs-ksmbd（Samba）、fs-nfs-v3、fs-autofs4、fs-smbfs-common |
| 其他 | bonding、inet-diag、**netlink-diag**、**nft-socket**、usb-printer、pptp、l2tp、pppol2tp |
| 专用 | **veth**（honk 唯一缺口）、**oaf**（应用过滤） |

> 后 18 个（iptables/ip6tables/ebtables/共享文件系统）借鉴自 **7dr7299 配方**
> （`bibibloom/openwrt-7dr7299`，同一上游基座），包名全部对构建基座的 1002 个
> `KernelPackage/` 逐一验证存在。
>
> 25.12 已把 `ipt-iface` / `ipt-ipmark` / `ipt-proto` / `ipt-ipv4options` / `ipt-compat-xtables`
> **并入 `kmod-ipt-extra`**，所以只断言聚合包，不写不存在的符号。

### 依赖闭包教训
- honk 需要 7 个 kmod，V4.2 已装 6 个，唯一缺 `kmod-veth`。
- nikki 需要 inet-diag，而 inet-diag **传递依赖** `kmod-netlink-diag` —— 烤 kmod 必须查闭包，不能只看顶层。
- `kmod-iptables`（LuCI 曾提示的 UPnP 依赖）**在上游根本不存在**（构建基座、ImmortalWrt master 的 netfilter.mk 均无该符号），
  是官方源打包的幽灵依赖，无法烤入。

---

## 四、固件最小化：只烤 kmod，用户态一律后装

### 原则
- **kmod** → 必须烤（25.12 任何公共源都不发布 kmod）。
- **用户态包** → 源里有的就不烤，需要时 `apk add`。

### 从镜像中移除（后装）
| 包 | 源 |
|---|---|
| `miniupnpd-nftables` | packages feed |
| `luci-app-upnp` | luci feed |
| `iptables-nft` | base feed |
| `ip-full` / `ip-tiny` | base feed |
| `tc-tiny` | base feed |
| `curl` | packages feed |
| `ca-bundle` | base feed |
| `zram-swap` | base feed |

### 保留（公共源**没有**，无法后装）
| 包 | 原因 |
|---|---|
| `wifi-dats` | MT7986 的 l1profile/`.dat` 校准数据，mt_wifi 加载硬件校准的来源；且已在 `/etc/upgrade/keep.d/wifi-dats` 保留 |
| `mtwifi-cfg-ucode`、`luci-app-mtwifi-cfg`(+i18n) | 底座自带（`package/mtk/applications/`），WiFi 配置界面 |
| `luci-app-turboacc-mtk`(+i18n) | 底座自带，**硬件加速入口**（驱动 HNAT 的就是它） |
| `luci-app-eqos-mtk`(+i18n) | 底座自带，QoS 界面（其 kmod 已烤） |
| `luci`、`luci-compat`、`luci-mod-admin-full`、`luci-i18n-base-zh-cn` | LuCI 框架本体 |

> 底座 `package/mtk/applications/` 自带的包任何公共源都没有 → 无法后装。
> 这也是为什么这几个的 **i18n 衍生包也必须留**。

### `ip-full` 不会与 `ip-tiny` 冲突
两者是 variant 包，但走 apk **alternatives** 机制而非互斥共存：
```
/sbin/ip -> /usr/libexec/ip-full
alternatives: 300:/sbin/ip:/usr/libexec/ip-full
```
V4.2 实机 `ip-tiny` 根本没装（count=0）。现在两个都不预装，`apk add ip-full` 干净安装。

---

## 五、常用插件的安装方式

刷完 V4.3 后按需安装（内核依赖已在固件里）：

```sh
apk update

# UPnP
apk add miniupnpd-nftables luci-app-upnp

# 应用过滤（内核模块 kmod-oaf 已烤入）
apk add appfilter luci-app-appfilter

# honk / nikki（eBPF 代理）
apk add honk@daeuniverse luci-app-honk@daeuniverse luci-i18n-daeuniverse-zh-cn@daeuniverse
apk add nikki
```

> `kmod-veth` / `kmod-nft-socket` / `kmod-netlink-diag` / `kmod-ipt-extra` 等依赖已全部烤入固件，
> 所以上面这些命令不会再报 "no such package"。

---

## 六、软件源死源清理

`distfeeds.list` 里的 `video` 源在上游 ImmortalWrt 25.12 **不存在**
（vsean 302 → mirrors.pku.edu.cn 404，官方 downloads.immortalwrt.org 同样 404），
每次 `apk update` 都会报错。首启自动删除该行（`98-xdr6088-fix-feeds`）。

---

## 七、其他既有修复（沿用）

| 提交 | 内容 |
|---|---|
| 3025bc2 | WiFi 默认自启（本次已修好跨重启问题） |
| 6c95cf6 | LAN 地址改 CIDR 写法 + 断言（V4.2 的 `/32` → DHCP 静默失效） |
| 011 | 镜像格式改 tar/bin（原厂布局） |
| 012 | 升级路由改 `nand_do_upgrade` |
| 013 | DTS 恢复原厂布局 |
| 014 | WiFi 安全启动门禁（保留为应急刹车） |

---

## 八、CI 侧（不影响固件，只省额度）

- 删除失败后的 `make -j1` **全量重编**（原逻辑每次失败额外烧 100+ 分钟），改为原地重试后 fail fast。
- 缓存 `dl/`（源码包 + 工具链下载）与 `ccache`，第二次编译起显著加速。
- `concurrency` 串行锁，避免重复触发并行双烧。
- 产物上传移到验收之前，验收失败不再连固件一起丢。
- 新增 `scripts/verify-v43-artifact.py`：**在构建出的固件 payload 里**逐项核对本说明中的每个修复
  （比查源码树可靠 —— 验的是真正会装进设备的东西）。

---

## 九、刷机后自检

```sh
# 硬件加速走 HNAT
cat /sys/kernel/debug/hnat/hook_toggle          # 期望 enabled
cat /sys/kernel/debug/hnat/all_entry | grep -c BIND

# 危险开关即使开着也不会生成 flags offload
uci get firewall.@defaults[0].flow_offloading_hw
nft list ruleset | grep -c 'flags offload'      # 期望 0

# WiFi 跨重启标志
ls -l /etc/wifi-enabled /etc/xdr6088-wifi-default

# kmod 数量（基座默认 + 本次新增，期望 71+）
grep -c '^P:kmod-' /lib/apk/db/installed

# 新增的 18 个 kmod 是否就位
for k in ipt-extra ip6tables-extra ebtables fs-ksmbd fs-nfs-v3 veth oaf; do
    grep -q "^P:kmod-$k\$" /lib/apk/db/installed && echo "ok   $k" || echo "MISS $k"
done

# LAN 地址是 CIDR 形式（不是裸地址，裸地址会导致 DHCP 静默失效）
grep ipaddr /etc/uci-defaults/99-xdr6088-lan-ip 2>/dev/null || uci get network.lan.ipaddr

# 软件源（video 死源已清理）
apk update                                      # 期望 OK，无 video 源报错
```

刷机后若想开硬件加速：**网络 → 网络加速 → 快速转发引擎 = MediaTek HNAT**（不是防火墙页的「硬件流量卸载」）。

插件按需安装（内核依赖已在固件里，见第五节）：
```sh
apk update
apk add miniupnpd-nftables luci-app-upnp
apk add appfilter luci-app-appfilter
apk add honk@daeuniverse luci-app-honk@daeuniverse luci-i18n-daeuniverse-zh-cn@daeuniverse
apk add nikki
```
