# XDR6088 V4.4 方案（基于 V4.3 的三项实机回归修复）

基于 ImmortalWrt 25.12 / kernel 6.12.118 / mt_wifi 7.6.7.3 闭源 / 原厂分区 `sysupgrade-tar` 布局。
V4.4 沿用 V4.3 的全部已验证成果（012 升级校验+写入路由、LAN CIDR `/24`、video 死源清理、71+ kmod、015 fw4 HNAT 守卫），只针对 2026-12-24 实机反馈的三项问题做定向修复。

---

## 一、补入 `kmod-nft-compat`（截图 1 橙色「不可用」）

**现象**：LuCI 软件页安装 `xtables-nft` 时，依赖树里 `kmod-nft-compat` 显示「不可用」，`xtables-nft` 显示「未安装」。

**根因**：25.12 公共源不发布任何 kmod，`kmod-nft-compat` 只能随固件预置；V4.3 去掉 `iptables-nft`/`xtables-nft` 后，defconfig 不再自动选中它。
（`kmod-nft-reject` 已由 `kmod-nft-core` 提供 `nft_reject.ko`，`nft_reject` 包本身在 6.12 源码树中不存在；`kmod-nft-compat` 的两个依赖 `kmod-nft-core`、`kmod-nf-ipt` 在 V4.3 中已烤入。）

**改动**：
- `configs/xdr6088-v4.config` 新增 `CONFIG_PACKAGE_kmod-nft-compat=y`（`DEPENDS=+kmod-nft-core +kmod-nf-ipt`，两者已在位）。
- `scripts/prepare-xdr6088-v4.sh`、`scripts/verify-xdr6088-v4.py`、`scripts/verify-v43-artifact.py` 增加断言。
- `xtables-nft` 属于可从公共源后装的用户态 apk，按「能后装的不烤入」原则**不预装**；刷入 V4.4 后直接 `apk add xtables-nft` 即可。

---

## 二、WiFi 出厂默认启动（修掉 V4.3 的启动时序竞态）

**根因**（V4.3 实机证据链）：
1. `/etc/init.d/boot`（S10）先调用 `/sbin/wifi config` 创建 `/etc/config/wireless`，随后 `kmodloader` 加载 mt_wifi → 触发 `ra0` 的 `10-mtwifi-detect` hotplug。
2. V4.3 的 `/etc/wifi-enabled` 由 `xdr-safe-wifi`（S15）创建，**晚于 S10 的 hotplug**。
3. hotplug 看到标志不存在 → 执行 `uci set wireless.<radio>.disabled=1` 并 commit → netifd（S20）读到 `disabled=1` → 两个 radio 均不起，且该配置写入 overlay，**重启后依旧 disabled=1**。
4. 另外 hotplug 的 `need_up=1` 仅在 `/etc/config/wireless` 不存在时为真，而 S10 的 `wifi config` 早已 touch 该文件，因此 `wifi up` 也从来没有自动触发过。

**改动**：
- `files/etc/wifi-enabled` 随 rootfs 出厂（squashfs 内），开机第一个 hotplug 之前就存在。
- `014-xdr6088-wifi-safe-boot.patch` 重写 `10-mtwifi-detect`：标志存在时主动 `uci -q delete wireless.<radio>.disabled` 并 commit，清掉历史残留的 `disabled=1`，让 netifd 在 S20 正常拉起；标志不存在时才强制 `disabled=1`。
- `xdr-safe-wifi` 改为 **S09**（早于 S10boot/kmodloader），只保留应急刹车（标志被删时强制关 radio），不再反向补建标志，因此 `rm /etc/wifi-enabled` 的关机/重启后禁用效果可持久保持。
- `/etc/xdr6088-wifi-default` 保留为出厂标记。

**应急刹车**：`rm /etc/wifi-enabled` → 重启后 WiFi 强制关闭；恢复默认：`touch /etc/wifi-enabled && wifi up`（或恢复出厂/`sysupgrade -n`）。

---

## 三、恢复防火墙页「流量卸载」正常应用（移除 016）

**现象**：V4.3 下拉选项文案变了，但选「软件流量卸载」或「硬件流量卸载」都不弹「等待配置应用」窗口，刷新后仍显示「无」；上一版固件实验正常。

**根因**：**016 LuCI 联动补丁**（不是 015 守卫）。
- 016 的 `o.write` 调用了 `uci.commit('turboacc')` 和 `L.reload()`，但本构建 LuCI 25.12 的 `uci.js` **没有 `commit()` 方法**，全局 `L` 也**没有 `reload()`**。
- 选中任意选项 → `write()` 抛 `TypeError` → `Map.save()` 中断 → 不会进入 `ui.changes.apply()`（即不弹「等待配置应用」窗口）→ UCI 改动未落盘 → 刷新回到「无」。
- 015 守卫经源码核验无误：ucode 的 `fs.access()` 成功返回布尔 `true`，`resolve_hw_offload_devices()` 在 `/sys/kernel/debug/hnat` 存在时置 `flow_offloading_hw=false` 并返回 `null`，只屏蔽 nftables `flags offload`，**不影响软件卸载**。

**改动**：
- 删除 `patches/target/016-xdr6088-luci-firewall-offload-hnat.patch` 及 prepare/CI/验收脚本中全部 016 相关逻辑，恢复上游原生 `zones.js`（软件/硬件卸载选项与保存应用流程与上一版一致）。
- **保留 015 fw4 HNAT 守卫**：即使配置里写入 `flow_offloading_hw=1`，也不会生成与 HNAT 冲突的 `flags offload`，冷启动冻死风险依旧被根除；硬件加速仍由默认开启的 turboacc MediaTek HNAT 提供。

---

## 四、V4.4 验收清单（CI 自动执行）

- [x] `CONFIG_PACKAGE_kmod-nft-compat=y` 在 defconfig 与固件 `/lib/apk/db/installed` 中均存在
- [x] 固件 rootfs 含 `/etc/wifi-enabled`，`xdr-safe-wifi` 为 S09，`10-mtwifi-detect` 有清理 `disabled` 的启用分支
- [x] `/www/luci-static/resources/view/firewall/zones.js` 为原生版本，无 `Hardware flow offloading (MediaTek HNAT)` / `uci.commit(` / `L.reload(`
- [x] `/usr/share/ucode/fw4.uc` 含 015 守卫 `ignoring flow_offloading_hw`
- [x] 012 升级校验+写入路由、tar FIT kernel、LAN `/24`、video 死源清理、185+ kmod 保持

---

## 五、刷机提示

V4.4 仍是 `sysupgrade-tar` 原厂分区布局（`kernel` / `rootfs` UBI 卷），与 V4.3 互刷一致。
若当前设备已按之前临时修复过 `/lib/upgrade/platform.sh`，可直接 `sysupgrade -n /tmp/firmware.bin`；若不放心，先 `sysupgrade -T /tmp/firmware.bin` 确认返回 0。
刷入后默认 WiFi 开启、LAN 为 `192.168.6.1/24`；软件卸载与硬件卸载选项均可正常保存并弹出应用窗口。
