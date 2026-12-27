# XDR6088 V4.5 方案（SAEnguine 纵深防御 + 开机可用内存最大化）

基于 ImmortalWrt 25.12 / kernel 6.12.118 / mt_wifi 7.6.7.3 闭源 / 原厂分区 `sysupgrade-tar` 布局。
V4.5 完整保留 V4.4 全部已验证成果（012 升级校验+写入路由、LAN CIDR `/24`、WiFi 默认启动、015 fw4 HNAT 守卫、原生 LuCI `zones.js`、185+ kmod、BTF/FTRACE/Nikki/honk 全套依赖），并按用户确认落实三项决策：

1. 启用 `CONFIG_MTK_MEMORY_SHRINK_AGGRESS`
2. 补入 `066-fix-sae-instance-cleanup-delete.patch`
3. 保留 BTF/FTRACE 等 Nikki 与 honk 官方要求的全套内核依赖

---

## 一、SAEnguine 漏洞闭环：补 066 补丁

恩山 `thread-8501624` 所述漏洞为 **SAEnguine**（`mt_wifi` 7.6.7.x 闭源驱动，含 7.6.7.3），WPA2/WPA3 均受影响；禁用 WPS / 强制 PMF / 隐藏 SSID 均无效，缺陷位于驱动内核态。

V4.4 已有的 65 个上游补丁（`042` RNG、`043` 零 PMK/过早四次握手、`044` WPS/RSN、`045` EAPOL-Key、`046` OWE、`053` PMF category、`055` SAE 实例等）+ 自制 `065-fix-saenguine-2.patch` 已覆盖 Ostorlab 四个必备修复点与主要 DoS。

**剩余纵深防御缺口**：`mgmt_entrytb.c:MacTableDeleteEntry()` 未调用 `delete_saeinstance_entry()`（上游 `055` 只在 deauth 路径标 removable），STA 表项被直接删除时 SAE 实例可能残留并被复用。

**改动**：新增 `patches/mtwifi/066-fix-sae-instance-cleanup-delete.patch`，在 `mac_entry_disconn_act()` 之后、`NdisAcquireSpinLock()` 之前插入（与 hanwckf `022-fix-saenguine.patch` 同一修复点）：

```c
#ifdef DOT11_SAE_SUPPORT
	if (IS_ENTRY_CLIENT(pEntry) && MAC_ADDR_EQUAL(pEntry->Addr, pAddr))
		delete_saeinstance_entry(&pAd->SaeCfg, pEntry);
#endif /* DOT11_SAE_SUPPORT */
```

已在本地 7.6.7.3 驱动源码上以 `patch -p1 --fuzz=0` 验证可干净应用；65 个上游补丁与 065 均未触及 `mgmt_entrytb.c`，无行号漂移风险。补丁总数 65 + 065 + 066 = **67**，prepare / CI / 验收脚本全部同步为 67 并断言 066 标记。

> 风险提示：研究者在 7.6.7.3 上另报 47 个未上机验证问题（17 个内存安全），闭源驱动无法保证零残留；彻底根治只能换 `mt76` + hostapd（需另行验证 XDR6088 的 mt76 支持，不在本次闭源方案范围）。

---

## 二、开机可用内存最大化

静态核对：DTS `memory@40000000` 为 512MB，无 CMA/reserved-memory 预留，MemTotal 487580 kB 属正常；V4.4 可用率 ~44–45% 主要来自 6.12 内核/模块增大及未启用 zram。V4.5 打开两个编译期杠杆：

| 杠杆 | 改动 | 预期 |
|---|---|---|
| mt_wifi RX token 收缩 | `CONFIG_MTK_MEMORY_SHRINK=y` + `CONFIG_MTK_MEMORY_SHRINK_AGGRESS=y`（上游 `012` 补丁 token_rx_cnt 12288→4592） | 开机即省数 MB 驱动 DMA/token 内存 |
| zram-swap + zstd 256MB | `CONFIG_PACKAGE_zram-swap=y`、`CONFIG_KERNEL_ZRAM_BACKEND_ZSTD=y`、`CONFIG_KERNEL_ZRAM_DEF_COMP_ZSTD=y`、`CONFIG_KERNEL_ZRAM_BACKEND_LZO=y`、uci-defaults `zram_size_mb=256` / `zram_comp_algo=zstd` | 冷匿名页压缩回收，长期可用率提升约 4–6 个百分点 |

`zstd` 后端是编译期内核选项（`KernelPackage/zram/config` 定义 `KERNEL_ZRAM_BACKEND_ZSTD`，并自动拉入 `kmod-lib-zstd`、`kmod-crypto-acompress`、`kmod-lib-xxhash`），25.12 公共源不发布 kmod，因此必须烤入；保留 `lzo` 后端作为回退。S15 `zram` 自启，`vm.swappiness=150` 随之真正生效。

---

## 三、编译期烤入 `ip-full`（nikki-rs 依赖）

`ip-tiny` 与 `ip-full` 是 `/sbin/ip` 的互斥变体包（ALTERNATIVES 200 vs 300），`nikki-rs` 强依赖 `ip-full`。V4.5 将 `CONFIG_PACKAGE_ip-full=y` 烤入并断言 `!CONFIG_PACKAGE_ip-tiny=y`，以后安装 nikki-rs 不再需要手动删除 `ip-tiny` 做替换。

---

## 四、按确认保留 BTF/FTRACE 全套依赖

完整保留 `CONFIG_KERNEL_DEBUG_INFO=y`、`!CONFIG_KERNEL_DEBUG_INFO_REDUCED`、`CONFIG_KERNEL_DEBUG_INFO_BTF=y`、`CONFIG_KERNEL_FTRACE=y`、`CONFIG_KERNEL_FUNCTION_TRACER=y`、`CONFIG_KERNEL_DYNAMIC_FTRACE=y` 以及 `patches/target/010` 的 `CONFIG_CGROUP_BPF=y`，确保 honk 与 nikki-rs 的官方内核要求全部满足，可直接从公共源后装。同时保留 185+ kmod 全集（25.12 源不提供任何 kmod 后装）。

---

## 五、V4.5 验收清单（CI 自动执行）

- [x] 67 个 `patches-7673`，含 `065` 与 `066` 标记
- [x] `.config` 与固件 `/lib/apk/db/installed` 含 `ip-full`、`zram-swap`、`kmod-lib-zstd`，无 `ip-tiny`
- [x] rootfs 含 `/etc/uci-defaults/97-xdr6088-zram.sh`（256MB/zstd）与 `/etc/init.d/zram`（S15）
- [x] `CONFIG_MTK_MEMORY_SHRINK_AGGRESS=y`、BTF/FTRACE 全套断言通过
- [x] V4.4 全部验收项保持：`kmod-nft-compat`、`/etc/wifi-enabled`、S09 应急刹车、原生 `zones.js`、015 守卫、012 升级路由、LAN `/24`、video 死源清理

---

## 六、刷机提示

V4.5 仍是 `sysupgrade-tar` 原厂分区布局（`kernel` / `rootfs` UBI 卷），与 V4.3/V4.4 互刷一致。`sysupgrade -T /tmp/firmware.bin` 返回 0 后直接 `sysupgrade -n /tmp/firmware.bin` 即可；默认 WiFi 开启、LAN `192.168.6.1/24`、zram 256MB zstd 自动启用。
