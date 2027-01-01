# XDR6088 V4.9 方案（上游底座升级 907179cb / kernel 6.12.122）

基于 ImmortalWrt 25.12 / `chasey-dev/immortalwrt-mt798x-rebase` @ `907179cbd514dc1eb4e23b9f31908fe651c57e62` / kernel **6.12.122** / `mt_wifi` **7.6.7.3 闭源** / 原厂分区 `sysupgrade-tar` 布局。

V4.9 完整保留 V4.8 全部已验证成果（012 升级校验+写入路由、LAN CIDR `/24`、WiFi 默认启动与紧急刹车、015 fw4 HNAT 守卫、原生 LuCI `zones.js`、185+ kmod、zram-swap zstd 256MB、BTF/FTRACE、上游 65 + 本地 065/066/067 共 68 个 mtwifi 补丁），仅做上游底座升级与随之而来的 CVE 缓解退场：

1. BASE_REV `6b6cb49719cc3ec228ee373fe767ddf48c525a70`（2026-12-16）→ `907179cbd514dc1eb4e23b9f31908fe651c57e62`（2026-12-29），共 159 个上游提交。
2. 内核 `6.12.118` → `6.12.122`（依次 6.12.119 / 120 / 121 / 122）。
3. 移除 V4.8 的 `10-xdr6088-cve-2026-139281.nft` IPv6 分片丢弃规则：CVE-2026-139281 已由上游 6.12.119+ 内核在 `nf_conntrack_reasm` 内修复，继续保留 `-450` 丢弃规则会误伤正常 IPv6 分片流量。

---

## 一、上游底座主要变化（159 commits）

| 类别 | 内容 |
|---|---|
| 内核 | 6.12.119 / 6.12.120 / 6.12.121 / 6.12.122（含 CVE-2026-139281 修复与大量稳定批次） |
| 基础系统 | OpenWrt v25.12.7 同步、Merge ImmortalWrt Source、MTK OpenWrt Feeds 2026-12-18 |
| 安全 | hostapd w1.fi 2026-2~5 安全修复、dnsmasq CVE 批次（12-12 / 12-17）、dropbear 2026.95（含 root 认证修复与 ECC P-384/P-521） |
| MTK HNAT | `mtk: hnat-detect` 允许交换端口与 GMAC 共享 LAN 前缀、`mediatek: hnat` HQoS 下行排除 WAN 端口 |
| mt_wifi | 删除 SDK 7.6.7.2 与遗留固件；MT7981 默认固件切到 `20261117`；**7.6.7.3 SDK 与 `patches-7673` 65 个补丁不变**，MT7986 默认固件仍为 `mt7986-fw-20260601` |

> 注意：上游 `0c2e3fe2`（2026-12-20）已 revert `6b6cb497` 中的 dropbear ECDSA timing 补丁；XDR6088 配方从未单独打该补丁，不受影响。

---

## 二、配方侧改动

| 文件 | 改动 |
|---|---|
| `scripts/prepare-xdr6088-v4.sh` | `BASE_REV` 更新；step 1 新增 `LINUX_VERSION-6.12 = .122` 断言；删除 CVE-2026-139281 nftables 缓解文件生成，改为断言旧文件不存在 |
| `.github/workflows/build-xdr6088-v4.yml` | `BASE_REV`、工作流名称、`--expected-kernel 6.12.122`、产物名 `xdr6088-v4.9-firmware`、校验和 `sha256sums-v4.9.txt`、cache key `xdr6088-v49-*`；删除 `--cve-nft` 传参，改为断言内核 .122 且旧规则不存在 |
| `scripts/verify-xdr6088-v4.py` | 默认 `--expected-kernel 6.12.122`；`check_cve_nft` → `check_no_cve_nft`（断言旧缓解规则不存在） |
| `scripts/verify-v43-artifact.py` | 删除固件内 CVE 规则正向断言，改为 squashfs 内不存在该文件的负向断言 |
| `configs/xdr6088-v4.config` | 头部版本/底座/内核注释更新；编译选项零变更 |

---

## 三、验证与发布纪律

- 本地以干净 `907179cb` 源码树执行完整 `prepare-xdr6088-v4.sh` 与 post-prepare bake-in 断言。
- GitHub Actions 编译验证：`xdr6088-v4.9-firmware` 构建产物 + `verify-xdr6088-v4.py` + `verify-v43-artifact.py`。
- 按既定纪律：**仅产出 Actions artifacts，不创建 Release 或 tag**。
