# Xiaomi MIX Fold 2（zizhan / iPadOS 18.7.10）冷启 6 s 全路径耗时剖析与 klog 刷屏基线（DU-74 / DU-75）

日期：2026-12-10（UTC+8）  
实机样本：`out/daily-use-tier2-1210`（冷启全量 klog 1.37 MB）与 `out/carbon-batch7-1210`（15 分钟活跃会话 klog 2.02 MB）

---

## 一、6 s 冷启全路径阶段耗时拆解（`DU-74`）

基准：`epoch=1796898031`（`18:20:31.000` XNU 入口），所有时间戳取自同一实机冷启 klog：

| 阶段 | 时间戳（相对 XNU 入口） | 区间耗时 | 关键工作负载与证据 |
| --- | --- | --- | --- |
| 1. XNU 早期初始化 + 多 Bank RAM + UFS/APFS 挂载 + 4 核 CS4K 验签 | `0.00 s → +4.31 s`（`18:20:35.312` `hello, launchd`） | **`4.31 s`** | 11 banks `10,207 MiB`（或默认 Tier 1 `9,983.94 MiB`）、`PONG_UFS` SMMU 迁移、APFS `OS`/`SystemOS`/`Data` 三卷挂载、**33 份 CS4K 镜像共 `4,338.4 MiB`** 经 `0052` 4 核并行 SHA-256 校验（`error=0`）、`ZIZHAN_AMFI_CACHE` 命中率 `256/261 (98.1%)`、Adreno GPU `1024 MiB` BO 池就绪 |
| 2. `launchd` 域名引导 + 核心系统服务拉起 | `+4.31 s → +5.45 s` | **`1.14 s`** | `+4.90 s` `ZIZHAN_DEBUGD: READY`、`+5.27 s` `SpringBoard[7]`、`+5.29 s` `wifid[26]`、`+5.38 s` `bluetoothd[66]`、`+5.45 s` `backboardd[43]` |
| 3. 首帧桌面合成（`SpringBoard` + Turnip Metal） | `+5.45 s → ~6.0 s` | **`~0.55 s`** | `backboardd`（slot 0, 768 MiB）与 `SpringBoard`（slot 5, 128 MiB）提交首帧至内屏 120 Hz 零拷贝管线 |
| 4. 异步后台外设与 Wi-Fi 入网（不阻塞桌面） | `+5.3 s → +19.0 s` | 异步 | SLPI 共享 ADSP worker `ready=1`、ADSP IPCC `event-2000ms-guard`、Wi-Fi `ath11k` 固件加载 + 5 GHz 扫描 + WPA2 + DHCP `direct`（`~2.5–4.5 s`） |

### 安全可优化点评估（结论）
1. **已兑现主红利**：`0052` 已将 4.34 GiB CS4K 验签从 ~13.7 s 压至 `4.2 s`（-69%），当前 **`6.0 s` 冷启**中 72% 耗时是 4.34 GiB dyld shared cache 真实 UFS 读取 + 4 核 SHA-256 计算，接近 SM8475 UFS 顺序吞吐与 4 核 SHA2 指令物理下限。
2. **低风险微调空间（~0.2–0.4 s）**：
   - 将 `ZIZHAN_CS4K` 并发线程从 4 评估升至 6（仅在 8 核且未触及内存带宽瓶颈前实测 A/B，预期收益有限 `~0.2–0.3 s`）；
   - 在 `launchd` 启动阶段消除 `lskdd` / `wifip2pd` 等无效高频重拉（见第二节），减少前 10 s 无用 `fork/exec` 抖动。
3. **结论**：`6.0 s` 冷启已达到主力日用高标准，无需冒险裁剪签名校验或跳过服务初始化，重点转向运行时 `klog` 刷屏与待机唤醒治理（`DU-75`）。

---

## 二、`klog` 2 MiB 环形缓冲 Top-10 刷屏源基线审计（`DU-75`）

样本：15 分钟活跃会话 `batch7-clean` klog（`17,735` 行、`2,018,932 B`）：

| 排名 | 字节占用 | 占比 | 行数 | 日志源 | 根因与安全治理建议 |
| --- | ---: | ---: | ---: | --- | --- |
| 1 | `921,626 B` | **`45.6%`** | `7,450` | `launchd:com.apple.lskdd` | 每 1.0 秒 `spawn -> exit(92)` 循环（无 Apple 硬件配件守护条件），**单源占近半个 ramoops**；可评估在 `EXCLUDED18` 或 launchd override 静默节流 |
| 2 | `106,334 B` | `5.3%` | `779` | `launchd:com.apple.spaceattributiond` | 周期短命 XPC 退出日志，低危 |
| 3 | `98,952 B` | `4.9%` | `779` | `launchd:com.apple.wifip2pd` | 每 10 秒 `exit(1)`（无 AWDL 硬件），可安全节流 |
| 4 | `44,275 B` | `2.2%` | `480` | `launchd:system` | 伴随上述 `removing child` 回收日志 |
| 5 | `29,722 B` | `1.5%` | `376` | `kernel:PongWifi` | 正常运行时每 15 s 遥测（保留用于诊断） |
| 6 | `15,827 B` | `0.8%` | `117` | `kernel:ZIZHAN_SLPI` | 正常传感器心跳（保留） |
| 7 | `15,677 B` | `0.8%` | `399` | `wifid:WiFiUsageApplicationSession` | 每次切 App 打印多行 App 集合 |

**关键发现**：仅 `lskdd` + `wifip2pd` + 伴随 `removing child` 即占 **>52%** 的 2 MiB ramoops 空间；治理这两项可将 ramoops 有效留存时间窗翻倍以上（2×+）并消除每秒一次无意义进程创建！

---

## 三、Phase 10 零风险冷启优化深度复核（`DU-222` — 2026-12-11）

在 `0056-zizhan-ramoops-spam-throttle.patch` 实机生效后（`lskdd` 刷屏已从 `44.4%` 压至 `5` 行，`ring_wrapped=False` 覆盖 271 s+ 完整冷启窗口），复核剩余冷启关键路径：

1. **CS4K 并行验签（`0052`：`4.2 s` / `4,338.4 MiB`）**：
   - 当前有效综合吞吐达 **`~1,033 MiB/s`**（涵盖 UFS 3.1 读取 + APFS 元数据页 + ARMv8 SHA-256 硬件计算 + 页表建立），已非常接近 SM8475 16 KiB/4 KiB 混合顺序读取与 LPDDR5 带宽平衡点。
   - **评估结论（不盲目增核）**：将并发工作线程从 4 增至 6–8 理论极限收益 `<0.25 s`，但会显著抬高冷启瞬时 SOC 峰值电流并竞争早期 I/O 队列；在已实现 **`6.0 s` 冷启**的背景下维持 4 核默认配置最稳健。
2. **早期 `launchd` 服务集（`1.14 s`：`+4.31 s → +5.45 s`）**：
   - 核心服务 `ZIZHAN_DEBUGD`、`SpringBoard`、`wifid`、`bluetoothd`、`backboardd` 均在 `1.14 s` 内并行就绪，无单点同步阻塞；`0056` 已安全节流无害后台重试日志。
   - **评估结论（零风险保持现状）**：不建议冒险禁用 Apple 系统守护进程或放宽 AMFI/CS4K 验签来换取毫秒级收益；当前 6.0 s 冷启与 100% `DU-84` 5/5 连续冷启通过率已是兼顾速度与安全的最优平衡点。
