# CoreMotion `gyro` / `mag` 虚拟 HID 桥接可行性与设计边界（DU-131）

日期：2026-12-11（UTC+8）  
承接：`DU-102`（40 Hz 跨深睡传感器实测）与 `DU-111`（CoreMotion 多轴源码级定界）

## 1. 现状与已验证事实

1. **内核 SLPI 侧已完整产出 7 路传感器**：
   - `drivers/PongPower/ZizhanSlpi.cpp` 在 `zizhan_slpi=4 zizhan_sensors_all=1` 下通过 FastRPC 持续采集并调用 `zizhan_sensor_post()` 写入 `/dev/zizhan-sensors`：
     - `16` (`ZIZHAN_SENSOR_ACCEL`)：三轴加速度（`mm/s^2`，Android 坐标系）
     - `17` (`ZIZHAN_SENSOR_LIGHT`)：环境光（`millilux`）
     - **`18` (`ZIZHAN_SENSOR_GYRO`)**：三轴角速度（`mrad/s`，`ZizhanSlpi.cpp:512`）
     - **`19` (`ZIZHAN_SENSOR_MAG`)**：三轴磁场（`milli-uT`，`ZizhanSlpi.cpp:532`）
     - `20` 气压（`Pa`）、`21` 铰链角度（`mdeg`）、`22` 接近传感（`0/1`）
2. **用户态 `userland/touch.c` 当前仅桥接 3 路虚拟 HID 服务**：
   - `sensors_thread()`（`userland/touch.c:548-675`）当前注册并持续派发：
     - `{0x20, 0x8a}`：`Zizhan device orientation`（`IOHIDEventCreateDeviceOrientationEventWithUsage` + `0xff15/2` 运动协处理器时钟子事件）
     - `{0xff00, 0x04}`：`Zizhan ambient light`（`IOHIDEventCreateAmbientLightSensorEvent`）
     - `{0xff00, 0x03}`：`Zizhan accelerometer`（`IOHIDEventCreateAccelerometerEvent`，40 Hz 持续向 `CMMotionManager` 供数，跨 15 s 深睡恢复率 100%）
   - 而 `userland/touch.c:633-639` 对 `ZIZHAN_SENSOR_GYRO (18)` 与 `ZIZHAN_SENSOR_MAG (19)` 仅打印前 16 条诊断日志即 `continue` 丢弃，尚未注册对应虚拟 HID 服务。

## 2. 桥接设计方案与风险边界

1. **推荐采用严格 Opt-in 门控（`zizhan_hid_gyro_mag=1`，默认 `0`）**：
   - 历史经验（`sens-9` / `userland/touch.c:544-547`）表明，`iPad7,12` 上的 `CoreMotion` 对虚拟 HID 服务的注册时序与属性极为敏感；若服务晚于首次显示亮灭才出现或缺少期望字段，可能引发 `backboardd` / `SpringBoard` 在 `CoreMotion` 回调内崩溃。
   - 因此必须在 `sensors_thread()` 初始建服务循环内**与 `orientation`/`als`/`accel` 同步一次性注册**，且默认关闭（`zizhan_hid_gyro_mag=0`），零风险保护现有 40 Hz `accel` + 旋转检测 + `<1 W` 深睡基线。
2. **IOKit 私有事件构造与 HID Usage Pair**：
   - **陀螺仪（Gyro）**：
     - Usage Pair：`HID_PAGE_APPLE_VENDOR (0xff00)` / `HID_USAGE_GYRO (0x09)`；
     - 动态解析 `dlsym(RTLD_DEFAULT, "IOHIDEventCreateGyroEvent")`（缺失时安全降级为 SKIP）；
     - 单位换算：`ZIZHAN_SENSOR_GYRO` 为 `mrad/s`，iOS `IOHIDEventCreateGyroEvent` 接收 `deg/s`（或按 `CoreMotion` 标定系数 `rad/s -> deg/s = (val / 1000.0) * (180.0 / M_PI)`，且轴向与 `accel` 保持同号翻转校验）。
   - **磁力计（Compass / Magnetometer）**：
     - Usage Pair：`HID_PAGE_APPLE_VENDOR (0xff00)` / `HID_USAGE_COMPASS (0x08)`（或 `{0xff00, 0x05}` 视 22H374 `CoreMotion` 匹配表而定）；
     - 动态解析 `dlsym(RTLD_DEFAULT, "IOHIDEventCreateCompassEvent")`；
     - 单位换算：`ZIZHAN_SENSOR_MAG` 为 `milli-uT`，换算至 `uT`（`val / 1000.0`）。
3. **验证门槛**：
   - 先在 22H374 真机 `dlsym` 探测确认 `IOHIDEventCreateGyroEvent` / `IOHIDEventCreateCompassEvent` 符号与参数原型；
   - 仅在 `zizhan_hid_gyro_mag=1` 下通过 `zizhancompat://sensors40` 核验 `CMMotionManager` 的 `gyr > 0`、`mag > 0`、`dm > 0` 且跨深睡 0 `backboardd`/`locationd` 崩溃，再评估是否转正。

## 3. 结论

- **可行性**：技术路径清晰，内核数据零改动即可直接复用 `/dev/zizhan-sensors` 的 `type=18/19` 流；
- **风险与优先级**：考虑到日常使用中绝大多数应用依赖加速度计与屏幕旋转（已 100% 稳定），`gyro`/`mag` 桥接按 **opt-in 实验项**推进，避免在未验证 `CoreMotion` `iPad7,12` 消费原型前引入任何 `backboardd` 启动/休眠回归。
