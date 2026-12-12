# MIX Fold 2 (`zizhan`) UEFI 图形启动菜单选型与资源预算分析：`GOP 自绘卡片` vs `LVGL / SimpleInit` (`DU-776`)

- **日期**：2026-12-12
- **状态**：纯主机架构对比与几何布局原型完成（**零修改密封锚点 `uefi-zizhan`、零分区刷写**）
- **关联实现**：`userland/zizhan-bootshim-policy.h`、`userland/zizhan-gop-menu-layout.h`、`tools/zizhan/tests/zizhan-bootshim-policy.c`
- **一句话结论**：首版 M4 菜单强烈推荐 **UEFI GOP 极简自绘卡片菜单**（代码增量 `< 48 KiB`、零外部依赖、单帧全屏刷新 `< 12 ms`、音量键+电源键零风险交互、同时原生兼容外屏 `1080×2520` 与内屏 `2160×1916`），将触摸支持作为可插拔的 M4b 阶段演进，而非一次性引入 1.5–2.0 MiB 的 `LVGL / SimpleInit` 渲染栈。

---

## 一、双面板 GOP 帧缓冲客观预算（MIX Fold 2 / SM8475）

| 面板形态 | GOP 分辨率 | 像素格式 | 单帧 RGBX32 体积 | 整帧清屏/重绘带宽耗时（LPDDR5 ~12 GB/s 实测保守按 2 GB/s 计） |
| --- | --- | --- | ---: | ---: |
| 外屏（合盖默认启动屏） | `1080 × 2520` | `RGBX8888` (4 B/px) | `10,886,400 B` (`10.38 MiB`) | `~5.4 ms`（仅重绘单张选中卡片约 `0.4 ms`） |
| 内屏（展开启动屏） | `2160 × 1916` | `RGBX8888` (4 B/px) | `16,554,240 B` (`15.79 MiB`) | `~8.3 ms`（仅重绘单张选中卡片约 `0.7 ms`） |

> 注：UEFI 阶段内屏可能以物理 90° CCW 扫描序输出；GOP 自绘菜单通过单一 `zgm_layout_t` 逻辑坐标计算与可选旋转 blit 即可透明兼容双屏，且与 `ZIZHAN_GOP_MENU_LAYOUT_H` 共享同一套卡片命中矩形。

---

## 二、方案定量对比：`GOP 自绘卡片菜单` vs `LVGL / SimpleInit`

| 对比维度 | 方案 1：UEFI GOP 极简自绘卡片（**推荐 M4a**） | 方案 2：UEFI `LVGL` / `SimpleInit`（M4b 备选） |
| --- | --- | --- |
| EFI 二进制体积增量 | **`~32–48 KiB`**（纯 C 矩形/圆角/位图字体） | **`~1.2–2.0 MiB`**（LVGL 核心 + 字体引擎 + 图标 + 驱动桥接） |
| 运行期 RAM 需求 | 仅使用既有 GOP 帧缓冲 + `< 64 KiB` 栈/状态（0 `malloc`） | 需 `>= 16–32 MiB` 双缓冲 + 动态对象堆 |
| 第三方依赖与维护面 | **0 外部依赖**，单文件 C 头文件可直接过 Clang/GCC 14 + ASan/UBSan | 依赖外部子模块/EDK2 `SimpleInit` 移植与定期安全/编译维护 |
| 硬件输入可靠性 | **100% 纯按键确定性**（Vol+ 上移 / Vol- 下移 / Power 确认），不依赖 I2C/SPI 触摸 DXE | 依赖内/外屏不同触摸控制器（Goodix / FocalTech）UEFI DXE 驱动；任一屏失灵即退化 |
| 启动延迟（从按住 Vol+ 到画面可见） | **`< 150 ms`**（UEFI GOP 就绪后单帧直绘） | `~400–800 ms`（主题/字体/输入驱动初始化） |
| 崩溃/挂死爆炸半径 | 极小（静态数组、无指针图、配合 BootShim 120 s Gunyah WDT 兜底） | 中等（动态内存/字体解码/触摸 IRQ 竞态均可能卡死在 UEFI） |
| 视觉美观度 | 现代深色高对比卡片 UI（大字号位图字体 + 选中高亮框 + 顶部电量/倒计时条 + 底部按键提示） | 动画/圆角阴影/触控滑动体验最丰富 |

---

## 三、推荐分阶段演进路线

1. **M4a（首选稳妥交付：倒置 BootShim + GOP 自绘 5 卡片菜单）**：
   - 日常冷启：**0 ms 直接跳过 UEFI 与菜单进 Android**（零体感延迟、彻底根除旧 M3 4–8 分钟循环）。
   - 仅当用户通过 Android 快捷方式写 PMIC SDAM 触发位或开机按住 Vol+ 才进入 UEFI。
   - 5 张标准卡片（由 `userland/zizhan-gop-menu-layout.h` 统一布局，经主机单测覆盖 `1080×2520` 与 `2160×1916` 零重叠、零越界）：
     1. `Android (Stock)`（默认高亮项，倒计时自动确认或随时取消）
     2. `iPadOS 18 (UniXNU)`（从 UFS ESP 动态加载 `\EFI\UniXNU\unixnu.toml`）
     3. `Diagnostics & Logs`（安全只读 ramoops / UFS klog 导出）
     4. `Fastboot Mode`（写 `BR_REBOOT_BOOTLOADER` 进 ABL Fastboot）
     5. `Power Off`（PSCI `SYSTEM_OFF`）
2. **M4b（可选触控增强）**：
   - 复用同一套 `zgm_hit_test(lay, px, py)` 命中矩形：若后续验证外屏/内屏触摸 DXE 稳定，只需接入极薄的指针事件转 `zgm_hit_test` 即可支持点击卡片，仍无需背负 2 MiB 的整套 `LVGL` 依赖栈。
