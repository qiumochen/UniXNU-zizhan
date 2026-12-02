# VPU-ENC Phase 5A：SM8475 编码器 ARP 走安全非像素上下文（`zizhan_vpu_probe=5`）

- 日期：2026-12-03（UTC+8）
- 分支：`wip/2026-12-03-vpu-enc-phase5`（实现提交 `fdd36265`，基于 `main` `c52aa60b`，迁入 `a7ebe047` 的 probe5 三个提交）
- 验证级别：**`HOST_VERIFIED`**（主机 ASan/UBSan + iOS 18 `-mkernel` 双配置）；真机 `zizhan_vpu_probe=5` **尚未运行**
- 默认行为：`zizhan_vpu_probe=0`（以及 VPU-05 默认开启的解码和深睡）代码路径零改动；以下内容全部只在 `zizhan_vpu_probe=5` 时执行

## 1. 结论

1. **`MP_VIDEO_VAR` 不是缺的那一块。** `0x42000c08`（SMC64 标准调用，SiP，`svc 0x0c / cmd 0x08`，4 个 VAL 参数 `arginfo=0x4`），参数 `(0, 0x25800000, 0x01000000, 0x24800000)`。VPU-01 起 bringup 的 Step 7 就已在 `PAS_AUTH_AND_RESET(9)` 之后发出，VPU-01..05 的全部真机解码轮次都执行过这一步。piano 的线索 A 属实，但我方早已实现。Phase 5A 只是让 probe5 改用经主机测试的打包器生成同一组寄存器值，并多打一行日志。
2. **SM8475（vpu20 / waipio HFI）的编码器 ARP 必须走 `venus_sec_non_pixel`。** 下游 waipio `msm_vidc` 对**非安全**编码会话也把 `MSM_VIDC_BUF_ARP` 归入 `MSM_VIDC_SECURE_NONPIXEL`：从 `qcom,secure-non-pixel` 堆分配（页面经 hyp_assign 交给 `VMID_CP_NON_PIXEL=0xb`），通过 `SID 0x2184` 的上下文映射到 `[0x01000000, 0x25800000)`。上游 iris 和 piano 用非安全 ARP 加 buffer flag `0x200`，但那是 vpu3x 的 HFI。waipio 的 `hfi_command.h` 里根本没有 `0x200` 这个 buffer flag，只有 `RELEASE=1 / READONLY=0x10 / CODEC_CONFIG=0x100`。旧 probe5 正是照 piano 的模型做的（ARP 放在 `SID 0x2180` 的 `0x27600000`，带 `0x200`），结果在 `START` 后复位。
3. **`SID 0x2184` 是“安全 VMID”上下文，不是 TZ 持有的寄存器。** 下游 `arm-smmu.c` 由 HLOS 自己编程这个 apps SMMU bank，同时用 `arm_smmu_assign_table()` 把**每一页页表** hyp_assign 成 `HLOS → {HLOS RW, 0xb R}`，拆除时再用 `arm_smmu_unassign_table()` 归还 `{HLOS, 0xb} → HLOS RWX`。因此 Phase 5A 写的只有普通 apps SMMU 的 CB/SMR/S2CR（与已真机验证的 `0x2180` 路径同一套寄存器、同一套回读校验），**不写任何 TZ/hyp 寄存器**。如果 hypervisor 不允许 HLOS 装 `0x2184` 的 SMR，回读会不一致，探针在发出任何 HFI 之前就整体回滚。
4. **ARP 生命周期**（与 piano 线索 B 一致，并按 waipio 收紧）：每个会话只入队一次（`PORT_NONE`，204,800 B，host flags 为 0），**永不通过 HFI 释放**，保活到 `HFI_CMD_CLOSE` 之后。Step 10 在 `PAS_SHUTDOWN(9)` 之后、RPMh `PM_OFF` 之前，依次撤掉 `SID 0x2184`、把 ARP 从 `0xb` 归还 `HLOS`、把页表从 `{HLOS, 0xb}` 归还 `HLOS`。只有 TZ 确认归还成功的页才会交还给 XNU，其余一律钉住（隔离），绝不释放。

## 2. 一手来源

| 事实 | 来源 |
| --- | --- |
| 非安全编码会话 `BUF_ARP → SECURE_NONPIXEL` | [`msm_vidc_driver.c:949-987`](https://github.com/LowTension/android_kernel_xiaomi_sm8475/blob/39382bf760cc/techpack/video/driver/vidc/src/msm_vidc_driver.c#L949-L987) |
| 安全区域 → `qcom,secure-non-pixel` 堆；`alloc->secure = is_secure_region()` | [`msm_vidc_memory.c:360-367`](https://github.com/LowTension/android_kernel_xiaomi_sm8475/blob/39382bf760cc/techpack/video/driver/vidc/src/msm_vidc_memory.c#L360-L367)、`msm_vidc_driver.c:3691-3709` |
| 首次 streamon：`set_codec → set_secure_mode → ARP` | [`msm_vidc_vb2.c:188-212`](https://github.com/LowTension/android_kernel_xiaomi_sm8475/blob/39382bf760cc/techpack/video/driver/vidc/src/msm_vidc_vb2.c#L188-L212)、`venus_hfi.c:3099-3130`、`hfi_property.h:71`（`HFI_PROP_SECURE=0x03000102`） |
| ARP 只在关闭会话后的 `msm_vidc_destroy_buffers()` 中销毁，不发 HFI release | `msm_vidc_driver.c:5303-5320`、`3832-3870`（release 只针对已排队的端口内部缓冲） |
| waipio HFI 包级 CB flag（`0x10..0x100`），buffer flag 中没有 `0x200` | [`hfi_command.h:46-57,105-110`](https://github.com/LowTension/android_kernel_xiaomi_sm8475/blob/39382bf760cc/techpack/video/driver/vidc/inc/hfi_command.h#L46-L110)；`hfi_packet.c:get_hfi_buffer()` 只设 READONLY/RELEASE/CODEC_CONFIG |
| 安全 VMID 页表 hyp_assign / unassign | [`arm-smmu.c:2134-2185`](https://github.com/LowTension/android_kernel_xiaomi_sm8475/blob/39382bf760cc/drivers/iommu/arm/arm-smmu/arm-smmu.c#L2134-L2185) |
| `VMID_HLOS=0x3`、`VMID_CP_NON_PIXEL=0xB`、`PERM_READ=4 / WRITE=2` | `include/soc/qcom/secure_buffer.h:19-45`（同一 commit） |
| live DT `secure_non_pixel_cb`：`iommus=<0x2184 0x400>`、`qcom,secure-context-bank`、`qcom,iommu-vmid=<0xb>`、池 `<0x1000000 0x24800000>`、无 `dma-coherent` | 本机 `zizhan-live.dts` 第 32299 行附近（与 [11-29 记录](../research/2026-11-29-upstream-delta-and-vpu01.md) 的 32270–32325 行同一节点） |
| `MP_VIDEO_VAR` / `MP_ASSIGN` 的 SMC 与参数表布局 | [`qcom_scm.c:1207-1256`](https://github.com/torvalds/linux/blob/0df89587a56e0f0392a9d5380334fb87ec4f2690/drivers/firmware/qcom/qcom_scm.c#L1207-L1256)，`qcom_scm_assign_mem()` 的 64 B 对齐表、`qcom_scm.h:117-123` |
| `cp_size` = `venus_ns` 池起点，`nonpixel` = `venus_sec_non_pixel` 池 | [`venus/firmware.c:247-261`](https://github.com/torvalds/linux/blob/0df89587a56e0f0392a9d5380334fb87ec4f2690/drivers/media/platform/qcom/venus/firmware.c#L247-L261) |
| 上游 iris（vpu3x）给所有 buffer 置 `HFI_BUF_HOST_FLAGS_CB_NON_SECURE=0x200` | `iris_hfi_gen2_command.c:1306`、`iris_hfi_gen2_defines.h:231`（同上 commit） |
| piano（SM8750，vpu35）：`MP_VIDEO_VAR` 在 auth 之后；ARP 204,800 B 放在端口表之外，保留到 CLOSE 成功 | [`video.md:72,158`](https://github.com/lenzhang/UniXNU-xiaomipad8pro/blob/5ba8df86d8957842d5f6e7a26b22b492b1e2746e/docs/drivers/video.md)、`VideoFirmware.h:230-231`、`PianoVideo.cpp:547-552`、`VideoEncode.h:56-60,197-207`、`VideoEncodeSession.h:128-130` |
| 本机 `MP_ASSIGN`（`0x42000c16`、7 参数、`x5` 指向扩展参数）已有真机成功先例 | `drivers/PongPower/ZizhanRmtfs.h`，[11-19 记录](2026-11-19-evening-daily-default.md) modem-10/11 |

尚未证实的部分：42 s PSHOLD 复位的**根因**没有读真机日志核对（本次不碰 Mac 工作区和手机）。“vpu20 固件对编码 ARP 固定走 `0x2184` 通路”与下游实现以及旧 probe5 的现象一致，但目前只是最强假设，要靠下面第 5 节的真机轮次来证实或证伪。

## 3. 冲突与边界核对

- **SID**：`0x2184/0x400` 和 `0x2180/0x400`、`0x2187/0x400` 的异或分别是 `0x4`、`0x3`，都不在掩码内，三者不重叠。安装前会扫描全部有效 SMR，任何一条覆盖 `0x2184` 都按冲突处理并拒绝。
- **Bank/SMR**：从高往低选一个空闲 bank，要求 `SCTLR.M=0`、没有被任何 S2CR 引用、且不是 `venus_ns/pixel` 的 bank；SMR 只用无效槽位；ASID `0x2184` 在所有已启用 bank 上都没有被占用。相机、显示、GPU、UFS、Wi-Fi 的 bank 都处于启用或被引用状态，不会被选中。VPU-05 服务在 `zizhan_vpu_probe!=0` 时自动让出，它的 bank 和槽位不会与 probe5 同时存在。
- **IOVA**：ARP 位于 `0x01000000`，即 `venus_sec_non_pixel` 池的起点；非安全 UC/解码/编码窗口都 `>= 0x25800000`。ARP 用独立页表（L1/L2/L3 共 3 页），不进入 `venus_ns` 的页表，主机测试逐项断言不重叠。
- **内存**：ARP 的后备内存是 212,992 B（13 个完整的 16 KiB XNU 页），页表是 16 KiB 的完整页。离开 HLOS 的页都不和其他数据共享同一个 XNU 页。ARP 在 assign 前清零并 `dc civac` 到 PoC，之后 CPU 不再访问。安全 bank 用 `coherent_walk=0`（DT 无 `dma-coherent`），页表也清到 PoC。

## 4. 实现（全部在 `zizhan_vpu_probe=5` 内）

- `drivers/PongPower/ZizhanVpuSecureArp.h`（新，纯 C）：
  - `MP_VIDEO_VAR` / `MP_ASSIGN` 打包器，参数表布局与 Linux `qcom_scm_assign_mem()` 逐字节一致：`src | mem | dest` 各按 64 B 对齐，扩展参数 `{src_sz, dest, dest_sz, 0…}` 放在 `x5`。
  - ARP IOVA 校验。
  - 所有权状态机：每个区域的归属只有 `HLOS / ASSIGNED / UNKNOWN` 三种；只有 `HLOS` 才允许释放，其余全部隔离。
- `ZizhanVpuEncodePlan.h`：
  - ARP 从 `venus_ns` 布局中移出：剩 11 段，128×128 AVC 为 2,547,712 B；`ly->arp` 只作描述符（`SID 0x2184`，`0x01000000`）。
  - 在 CODEC 之后发送 `HFI_PROP_SECURE=0`。
  - ARP 的 host flags 为 0，每个会话只能入队一次，禁止 HFI release。
  - E8 删掉 ARP release。
  - 新增 `arp_secure_ready` 门控：未就绪时返回 `ERR_ARP_SECURE`（`enc-arp-secure-not-ready`），一个 HFI 包都不写。
- `ZizhanVpuBringup.h`：
  - Step 4 主 bank 装好后，依次执行：清零并清 ARP 缓存 → 构建私有页表 → 页表 `HLOS→{HLOS RW,0xb R}` → ARP `HLOS→{0xb RW}` → 装 `SID 0x2184` 的 bank 与 SMR（回读校验）。任一步失败都回滚，再走主 SMMU 拆除，HFI 写入为 0。
  - `opSmmuUnmapQueues` 开头先做安全拆除（Step 10 中它位于 `PAS_SHUTDOWN` 之后、RPMh 关闭之前）。
  - 收尾兜底：Step 10 没拿到 SMMU lease 时自己取 lease 再拆；仍无法证明归还 HLOS 的页一律钉住，并置 `gVpuSecArpQuarantined`，本次开机后续 probe5 直接 SKIP。

ARP 数据页归还的前提：`SID 0x2184` 已成功撤除，并且下列任一条件成立：
- ARP 从未入队；
- 固件已确认 CLOSE；
- `PAS_SHUTDOWN` 成功；
- 固件从未启动。

页表只要 bank 撤除成功就归还。

## 5. 真机 `zizhan_vpu_probe=5` 验证要点（待用户安排）

单次 `fastboot boot` 临时启动，保持 `pong_autoreset`，不写 OS。按顺序应看到：

1. `SEC assign r=0 src=3,0 dst=3:6,11:4 … x0=0`、`SEC assign r=1 src=3,0 dst=11:6,0:0 … x0=0`、`SEC SMMU bank=… sid=0x2184 asid=0x2184 walk=nc`、`SEC ARP rc=0 iova=0x1000000 len=204800`；
2. `MP_VIDEO_VAR fn=0x42000c08 cp=0x0+0x25800000 np=0x1000000+0x24800000 x0=0`；
3. E1..E3 无错误，E4 `START(BITSTREAM)`/`START(RAW)` 收到 ACK，**不复位**，进入 E6 出 IDR，并回环硬解 `PASS`；
4. `SEC TEARDOWN rc=0 … q=0/0`，紧跟 `SEC step=8(done)`；随后 `TEARDOWN … quarantine=0`、深睡与 `WAIT_ANDROID` 正常。

分支判读：

- `SEC SMR/S2CR readback mismatch`：hypervisor 不允许 HLOS 装 `0x2184`，HFI 写入为 0，下一步改查 hyp 对 CP SID 的处理方式；
- `SEC assign … x0≠0`：TZ 拒绝 HLOS 内存做 CP_NON_PIXEL，下一步评估 no-map carveout 作为 ARP 后备；
- 仍在 `START` 后复位：说明 H1 不成立，转查 DPB/RAW 的像素 SID 与 `0x200` flag；
- 任意一行出现 `q=1/…` 或 `SEC quarantine`：受保护的页已被钉住，没有交还 XNU；本次开机不要再跑 probe5，记录 `x0` 后回 Android。

## 6. 主机验证

`python3 tools/zizhan/tests/zizhan-vpu-encode.py`（Mac `/tmp` 隔离目录，ASan/UBSan，加 iOS 18 `-mkernel -Werror -Wframe-larger-than=768`，`XNU_PONG_ADRENO_PLATFORM=0/1` 两种配置都编译 `ZizhanVpuBringup.h`）：

- 48 组缓冲公式和新布局数值；
- 两类 SMC 的逐字节寄存器镜像，以及 14 类拒绝用例；
- 安全 ARP 状态机：7 个故障点 × {拒绝, 已生效但报错} × 4 种固件生命周期，共 38 个场景。断言：只有 TZ 模型确认 `HLOS` 独占的页才允许释放；拆除先于任何归还，数据先于页表归还；固件未静默时绝不归还数据页；拆除可重复调用。
- `arp_secure_ready=0` 时零 HFI 写入，Step 10 干净。

另外，`zizhan-vpu-plan/decode/service`、`zizhan-vt-pv` 和 `check-daily-use-host.py` 都通过。

GitHub Actions（`3e4eb471`）：Daily-use `46945041066`、Display `46945046094`、Wi-Fi `46945051338` 全部通过（手动 dispatch）。该次 push 事件 GitHub 未投递，Porting record 由后续记录提交的 push 补跑；本地 `porting-record.py check`（结构，以及 `--base c52aa60b`）通过。
