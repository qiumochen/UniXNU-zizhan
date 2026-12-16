# Carbon R10 诊断归档：`OBS-15`（旋转屏幕/传感器方向错乱）与 `OBS-16`（首次下拉控制中心首屏空白）22H374 根因与最小可逆修复方案

日期：2026-12-17（UTC+8）  
适用目标：Xiaomi MIX Fold 2（`zizhan`, SM8475）— iPadOS 18.7.10 / `22H374` / Darwin 24  
对应缺陷：`OBS-15`（P0 · 阻塞交付）、`OBS-16`（P0 · 阻塞交付）  
对应实现阶段：Phase 86（`v62` 双核 + `fix-phase86-obs15-16-v89-64g` 增量 OS 窗口）

---

## 一、背景

2026-12-16 23:33（UTC+8）维护者人工体验 `v59` 在场候选镜像时，复现两项阻断日常可用的 P0 缺陷：

1. **`OBS-15`**：真机物理旋转屏幕时传感器方向错乱、屏幕显示方向不正确。
2. **`OBS-16`**：冷启动后想解除方向锁定时，**第一次**从右上角下拉控制中心，第一页控制中心模块完全空白，但上下滑动仍可切至第 2 页媒体播放器。

Carbon R10（100% 只读，结合 `22H374` dyld shared cache 反汇编与 Phase 85 实机 klog 正反对照）完整定位了两项缺陷的全部叠加根因，并给出了最小可逆修复方案与定量验收判据。

---

## 二、`OBS-15`（旋转屏幕/传感器方向错乱）三大叠加根因与修复

### 2.1 根因 1（`15-A`）：折叠态持久化方向锁 `lock_ori=1` 在展开态冷启后形成侧向死锁

- **源码位置**：`userland/ui_compat18.c`（`cover_orient_lock_watch()`）与 `userland/zizhan-scene-orient18.h`（`zizhan_cover_orient_lock_step()`）。
- **机制**：
  - MIX Fold 2 外屏（`1080×2520`）物理扫描方向原生对应 UIKit Portrait（`wori=1`），而展开内屏（`2160×1916`）物理正竖对应 `UIInterfaceOrientationLandscapeLeft`（`wori=4`，`bounds=958×1080`，`saf=[0,-1,1,0]`）。
  - 折叠合盖时 `cover_orient_lock_watch()` 调用 `[SBOrientationLockManager lock:1L]`，该操作会持久化写入根卷 SpringBoard 偏好设置。
  - 若设备在折叠锁定态重启并以展开态（`closed == 0`）冷启，进程内存态 `was_closed == 0`、`saved_state == 0`，旧逻辑直接走入稳态快路径永不解锁，导致展开内屏被持久化死锁在 `wori=1`（`1080×958`，物理顺时针横歪 90°）。
- **最小可逆修复（回退开关 `zizhan_unlock_fold_ori=0`）**：
  - 在 `userland/zizhan-scene-orient18.h` 定义持久标志路径 `ZIZHAN_FOLD_ORIENT_LOCK_FLAG`（`/private/var/mobile/Library/Preferences/com.zizhan.fold_orient_lock.flag`）与一次性迁移清理标志 `ZIZHAN_FOLD_LOCK1_CLEANED_FLAG`（`/private/var/mobile/Library/Preferences/.zizhan_fold_lock1_cleaned`），以及纯 C 决策函数 `zizhan_cover_orient_boot_heal_action()`。
  - 折叠自动上锁时创建 `fold_orient_lock.flag`，展开自动解锁或恢复用户手动锁时删除之（不干涉用户在展开态主动锁定的任何方向）。
  - 首次展开态轮询（`!boot_heal_done && !closed`）若检测到 `[mgr isUserLocked] == YES && [mgr userLockOrientation] == 1` 且存在 `fold_orient_lock.flag` 或尚未创建 `.zizhan_fold_lock1_cleaned`，立即调用 `[mgr unlock]`、清除 `fold_orient_lock.flag` 并落盘 `.zizhan_fold_lock1_cleaned`。

### 2.2 根因 2（`15-B`）：虚拟 HID 陀螺仪/磁力计误乘 `-1` 极性反转 + 折叠态 `imu_rot` 未同步

- **源码位置**：`userland/zizhan-hid-gyro-mag.h`、`userland/touch.c`、`drivers/PongPower/ZizhanSlpiSensors.h`、`drivers/PongPower/ZizhanSlpi.cpp`。
- **机制**：
  - Android SLPI 加速度计报告比力（向上支撑力，平放面朝上 `+1g`），而 iOS HID 加速度计报告重力方向（`-1g`），因此**仅加速度计**需要三轴符号取反。
  - 陀螺仪（右手定则角速度 `mrad/s`）与磁力计（磁场矢量 `milli-uT`）在 Android SLPI 与 Apple CoreMotion 右手系下同号。旧实现 `zizhan_gyro_mrad_to_dps()` 与 `zizhan_mag_milli_ut_to_ut()` 误乘 `-1`，导致 CoreMotion 六轴融合中角速度与重力矢量 180° 对抗。
  - 同时 `drivers/PongPower/ZizhanSlpi.cpp` 的 `gyro`/`mag` 分支在折叠态仍沿用内屏 `gImuRot=1`，未与折叠态外屏原生竖屏坐标（`imu_rot=0`）同步。
- **最小可逆修复（回退开关 `zizhan_gyro_invert=1`）**：
  - `zizhan_gyro_mrad_to_dps_signed()` / `zizhan_mag_milli_ut_to_ut_signed()` 默认取正号 `sign = +1.0`，仅当 boot-arg `zizhan_gyro_invert=1` 时取 `-1.0`。
  - `ZizhanSlpiSensors.h` 新增 `effective_imu_rot(base_rot, lid_closed)`，`ZizhanSlpi.cpp` 的 `gyro` 与 `mag` 分支统一使用 `effective_imu_rot(gImuRot, lid_closed)`（折叠态取 `0`，展开态取 `gImuRot`）。

### 2.3 根因 3（`15-C`）：倾斜旋转门限过高（`0.60g = 36.9°`）

- **源码位置**：`userland/touch.c`（`held_orientation()`）与 `userland/zizhan-hid-gyro-mag.h`（抽离纯 C 状态机 `zizhan_orient_filter_step()`）。
- **机制**：旧门限要求单轴分量 `> 0.60g`（`36.9°`）且 `az > 0.85`（`< 31.8°`）优先拦截，导致平板正常桌面/腿上 `22°–30°` 倾斜时长时间不触发旋转。
- **最小可逆修复（回退开关 `zizhan_orient_low_tilt=0`）**：
  - 默认低倾角平板模式优先判定主轴倾角：`ay > 0.36 && ay > ax + 0.15`（`21.1°` 触发 + `0.15g` 主次轴回差防 45° 对角抖动），再判定平放 `az > 0.90`（确保 `22°–25°` 倾角 `sin 25° = 0.423g, cos 25° = 0.906g` 稳定触发旋转而平放 `< 21°` 与 45° 对角死区零误跳）。
  - 显式 `zizhan_orient_low_tilt=0` 可一键回退至原 `0.85 / 0.60 / 0.25` 门限。

---

## 三、`OBS-16`（首次下拉控制中心首屏空白）22H374 根因与修复

### 3.1 22H374 `ControlCenterUI` 精确根因

结合 `22H374` `ControlCenterUI.framework` 与 `SpringBoard.framework` 反汇编（`CCUIMainViewController`、`CCUIPagingViewController`、`CCUIOverlayTransitionState`、`SBControlCenterController`）：

1. **冷启动模块容器 `alpha = 0` 遗留竞态**：
   - 冷启动后首次下拉前，`CCUIPagingViewController` 未经历 `viewWillAppear:`。
   - 首次下拉开始时 `+[CCUIOverlayTransitionState fullyDismissedState]` 先将 `caAnimationContainerView.alpha` 置 `0.0`，随后下拉 `~48–64 pt` 使 `snappedPresentationProgress` 一次性跳变 `0 -> 1` 触发 `isSignificantTransitionFrom:to:`。
   - 冷启动延迟加入的第 1 页模块触发 `-[CCUIMainViewController pagingViewControllerDidAddModuleView:]` 时，在 `presenting (1)` / `presented (2)` 状态下恒返回 `nil`（仅匹配 `dismissing == 3`），致使第 1 页模块容器停留在 `alpha = 0` 而整页空白；第 2 页媒体播放器随后走分页路径渲染，故上下滑可看到播放器页。
2. **首次下拉过早串入分页器 + `wori=1` 纵横态错位**：
   - 展开屏若叠加上文 `15-A` 残留的 `wori=1`（`1080×958` 宽 > 高），会触发 `_CCUILayoutShouldBePortrait` 纵横脑裂，引发 `Unbalanced calls to begin/end appearance transitions` 与 `trying to set state of nil layer.`。
   - 同时首次展示周期中 `-[CCUIMainViewController _evaluatePresentationContinuationIntoPagingWithLocation:]` 可能在首屏尚未稳态呈现前过早串入垂直分页器。

### 3.2 最小可逆修复（全部位于 `SpringBoard` 进程，回退开关 `zizhan_cc_first_pull_fix=0`）

纯 C 状态机抽离至 `userland/zizhan-cc-fix18.h`（ASan/UBSan 主机单测全覆盖），ObjC 钩子落地于 `userland/ui_compat18.c`（仅 `SpringBoard` 进程生效，全部调用受 `method_abi()` 守卫）：

1. **钩子 `16-1`（一次性冷启动预热）**：
   - `SpringBoard` 主界面就绪后（启动 `8.5 s`，若尚未就绪每 `1.5 s` 重试最多 6 次），经 `+[SBControlCenterController sharedInstanceIfExists]` -> `viewController`（`CCUIMainViewController`）-> `pagingViewController`（`CCUIPagingViewController`），仅当 `presentationState == 0` 时，在 `[UIView performWithoutAnimation:]` 中安全调用 `loadViewIfNeeded` / `willBecomeActive` / `layoutIfNeeded` / `willResignActive`。
2. **钩子 `16-2`（`CCUIMainViewController` 4 方法 Swizzle）**：
   - `-[CCUIMainViewController _beginPresentationAnimated:interactive:]`：首次展示周期强制调用 `[pvc scrollToDefaultPageAnimated:NO completion:nil]`。
   - `-[CCUIMainViewController _evaluatePresentationContinuationIntoPagingWithLocation:]`（ARM64 `CGPoint` 传参）：仅在**首次**展示周期（`first_presentation_active && !first_presentation_completed`）抑制过早串入分页；完整展示（`presentationState == 2`）后自动释放，保留用户正常上下滑切至第 2 页媒体播放器的能力。
   - `-[CCUIMainViewController _updatePresentationForTransitionState:withCompletionHander:]`（注意 22H374 原版方法名拼写 `withCompletionHander:`）与 `-[CCUIMainViewController _endPresentationWithUUID:]`：当 `snappedPresentationProgress >= 0.999` 或 `presentationState == 2` 且 `expandedModuleCount == 0` 时，经 `enumerateOverlayModuleViewsWithBlock:`（2 参 block `(id modView, struct zizhan_cc_layout_rect rect)`）检查每个模块的 `caAnimationContainerView` 与 `c2AnimationContainerView`，若 `alpha < 0.99` 或 transform 非 identity，则在 `[UIView performWithoutAnimation:]` 中恢复 `alpha = 1.0`、`transform = CGAffineTransformIdentity` 并 `setNeedsLayout`（并在主队列下一 tick 复检一次以防晚到的 completion block 覆写）。

---

## 四、定量验收判据（`tools/zizhan/mac/run-wave-obs15-16.py`）

1. **冷启动持久锁自愈**：展开态冷启后 `isUserLocked == 0`、`sb_wori == 4`、`gyro_invert=0, low_tilt=1`。
2. **首次下拉控制中心首屏非空**：冷启后第 1 次从 `wori=4` 视觉右上角（`ZizhanDebugBridge` 原始 `2160×1916` 坐标 `x: 24 -> 640, y: 180`）下拉，首屏 ROI 定量像素校验 **`white_pct > 3.5%`** 且 **`blue_pixels > 400`**，`cc_state == 2`。
3. **方向锁定双向翻转**：点击方向锁定按钮（`wori=4` 原始坐标 `(584, 642)`）两次，`isUserLocked` 严格经历 `0 -> 1 -> 0`。
4. **第 2 页媒体播放器可达**：视觉上滑（原始 `x: 1500 -> 400, y: 500`）切至媒体播放器页，`mean_abs_diff > 2.0` 且非黑占比 `> 5%`，逐帧目视复核 PASS。
5. **四姿态 25° 倾角旋转**：经 `:8089 /api/input?op=accel` 依次注入 4 向 25° 倾角（`sin 25° = 4145, cos 25° = 8888 mm/s²`），`sb_wori` 严格按 **`4 -> 1 -> 3 -> 2 -> 4`** 切换且每步截屏方向与物理一致。
6. **折叠持久锁闭环与内核洁净度**：虚拟合盖 `locked==1, fold_flag==1` -> 展开 `locked==0, fold_flag==0`；`Unbalanced calls == 0`、`klog-doctor --strict` `0/12` 红线、`crash-triage` `blocking == 0`。
