# 协议 v2 构思（草案，待拍板）

状态：**已拍板（P1–P13 全部按建议，含 5 条细节修订），正式合同已产出** → [`UDP Control Protocol v2.0.md`](./UDP%20Control%20Protocol%20v2.0.md)。

本文保留作为**决策记录**：它回答了"为什么是这些形状"，以及每个选项被否决的理由。实现以正式合同为准，不以本文为准。

范围：从今以后只维护两个仓库——`drone_server`（Hub + 网页）和 `sim_uav`（参考 agent）。`drone_ws` 里的实机桥接降级为"第三方实现之一"，不再是我们的协议参照物，也不阻塞 v2。

> 与 `ARCHITECTURE_V2.md` 的关系：那份文件讲的是"代码怎么拆"。这份文件讲的是"**线上跑的那份合同**"。两处不一致时以本文为准，本文已修正两处：取消 `command_progress` 报文（进度并入 `state.task`），消息从 6 族 14 种收敛为 6 族 12 种。

---

## 0. 一句话定位

我们交付三样东西：

1. **一份合同文本**（人读，规范性："必须/禁止"）
2. **一份机器可读的 schema + 向量**（校验器、CI 用）
3. **一份可执行的验收脚本**（第三方拿它自证对齐）

判定"对齐"只认一件事：**跑得过验收脚本**。飞控内部是 PX4 还是 ArduPilot，是 ROS1 还是 ROS2，是大疆还是自组，合同不管，也不该管——那是他们的实现细节。

---

## 1. 合同管什么，不管什么

| 合同**定义**（规范性） | 合同**不定义**（实现自由） |
|---|---|
| 报文形状、字段、单位、取值范围 | 飞控内部模式（OFFBOARD / POSCTRL / GUIDED…） |
| 时序：窗口、租约、重传、超时、看门狗 | ROS 话题 / MAVSDK 调用 / DJI OSDK 接口 |
| 方向与权限：谁能发什么、谁必须回什么 | 航线规划、避障、视觉（YOPO 之类） |
| 故障时的**最低**行为（归零、悬停、拒绝） | 自动返航/自动降落的具体策略（可声明，不可强制） |
| 状态与事件的语义、新鲜度 | 载荷：云台、相机、RTK、探照灯 |
| 扩展与版本规则 | 认证、加密、公网穿透 |

一句话取舍：**合同只管边界上看得见的行为**。飞控怎么把"向北 1 m/s"变成四个电机的转速，合同不管。

---

## 2. 三条链路，只规范一条

```
   网页/App                 Hub (drone_server)                agent (sim_uav / 任意实机)
  ┌─────────┐  WS JSON    ┌───────────────────┐    UDP 8081   ┌──────────────────────┐
  │ operator│ ──────────► │ 授权、命令编排     │ ────────────► │ 窗口、判据、执行      │
  │         │ ◄────────── │ 状态、事件聚合     │ ◄──────────── │ 状态、事件、结果      │
  └─────────┘             └───────────────────┘               └──────────┬───────────┘
                                                                         │ 不归合同管
                                                              ┌──────────▼───────────┐
                                                              │ PX4 / ArduPilot / DJI │
                                                              └──────────────────────┘
```

| 链路 | 规范性 | 绑定 |
|---|---|---|
| **H↔A** Hub ↔ agent | **强制**，这是"别人对齐"的部分 | UDP，UTF-8 JSON，1 数据报 1 报文，≤1200 B |
| O↔H operator ↔ Hub | **待定 P1**（倾向不纳入） | WebSocket JSON |
| A↔F agent ↔ 飞控 | 不归合同 | 各实现自便 |

---

## 3. 一条报文长什么样

信封 7 个字段。v1 这套是对的，v2 原样保留、只收紧语义：

```json
{
  "version": 2,
  "type": "state",
  "drone_id": "sim-drone-01",
  "session_id": "0d6f8f0e-6a1f-4a3e-8f7e-2f6f0b9a1c33",
  "sequence": 1287,
  "timestamp_ms": 1796129000123,
  "data": { }
}
```

| 字段 | 类型 | 规则 |
|---|---|---|
| `version` | int | 主版本，v2 报文必须是 `2`。不符 → `UNSUPPORTED_VERSION`，**不猜、不降级、不兼容解析** |
| `type` | string | 12 种之一（§4）。未知 → 静默丢弃并记日志，**不回 error**（否则两端会打乒乓） |
| `drone_id` | string | `^[a-z0-9][a-z0-9._-]{0,63}$`，全系统唯一，由部署方分配 |
| `session_id` | uuid4 | **发送方**本进程的会话。agent 每次启动新生成；重启必然换新，旧会话请求永久作废 |
| `sequence` | int | 每个 (sender, session) 从 1 起 `+1`，到 2^31-1 回绕到 1。只用于丢包检测、日志排序、报文去重 |
| `timestamp_ms` | int | 发送方本地时钟（epoch ms），**允许不准**。任何一方不得用它判断新鲜度或跨设备排序 |
| `data` | object | 按 `type` 定，见下 |

补充规则：

- 单条编码后 ≤ **1200 B**。超了是设计错误，不做分片。
- H→A 报文必须在 `data` 里带 `target_session_id`（agent 用它拒绝串台，回 `SESSION_MISMATCH`）。A→H 不需要，Hub 从源地址认。
- `sequence` **不再用于命令关联**（v1 用 `request_session_id + request_sequence`，v2 改用客户端生成的 `id`，见 §5）。

---

## 4. 12 种报文，6 个族

| 族 | 报文 | 方向 | 频率 | 一句话 |
|---|---|---|---|---|
| 会话 | `hello` | A→H | 1 Hz 直到被回应，之后变化时 | 我是谁、我会什么 |
| 会话 | `bye` | A→H | 一次 | 我要走了 |
| 授权 | `window` | A→H | 10 Hz（可协商 P10） | 我现在接受这个时间窗内的命令 |
| 授权 | `heartbeat` | H→A | 1 Hz | 我还活着；顺带确认我收到了你的窗口 |
| 授权 | `authority` | H→A | 变化时 | 把控制权给某个操作者，或收回 |
| 命令 | `command` | H→A | 按需 | 瞬时动作 / 任务 / 速度通道开关 |
| 命令 | `ack` | A→H | 每条一条 | 已受理，别重传了 |
| 命令 | `result` | A→H | 每条一条 | 终态结论（含拒绝） |
| 连续控制 | `velocity` | H→A | ≤10 Hz | 机体速度样本，无 ack、无 id |
| 状态 | `state` | A→H | ≤10 Hz | 事实 / 位姿 / 电池 / GPS / Home / 任务 |
| 事件 | `event` | A→H | 变化时 | 边：状态迁移与告警 |
| 错误 | `error` | 双向 | 异常时 | 非命令类错误 |

和 v1 的 14 种比：`vehicle_state` + `telemetry` + `battery` → `state`；`control_acquire` + `control_release` → `authority`；新增 `bye`。**`reboot` 已在 v1.1 移除，v2 不再出现**（维护走带外通道）。

### 4.1 `hello` —— 能力即数据

```json
{
  "version": 2, "type": "hello", "drone_id": "sim-drone-01",
  "session_id": "0d6f8f0e-6a1f-4a3e-8f7e-2f6f0b9a1c33",
  "sequence": 1, "timestamp_ms": 1796129000000,
  "data": {
    "role": "vehicle_agent",
    "vehicle": { "model": "SimUAV", "firmware": "sim-2.0.0", "serial": "SIM-0001" },
    "hostname": "sim-uav-01",
    "capabilities": {
      "arm": {}, "disarm": {},
      "takeoff": { "relative_altitude_m": { "min": 0.5, "max": 20.0 } },
      "land": {},
      "velocity": { "max_forward_m_s": 3.0, "max_right_m_s": 3.0,
                    "max_up_m_s": 1.0, "max_yaw_rate_deg_s": 90.0 },
      "goto": { "frames": ["wgs84"], "max_distance_m": 500.0,
                "max_speed_m_s": 5.0, "acceptance_radius_m": 1.0 },
      "abort": {}
    },
    "reports": ["facts", "pose", "battery", "gps", "home"],
    "events": true,
    "timing": { "window_ms": 300, "window_period_ms": 100, "lease_ttl_ms": 3000 }
  }
}
```

规则：

- `capabilities` 的**键就是 `command.action` 的取值**，没有第二份限值表。声明了就必须能执行，没声明就不许被调用。这一条消灭了 v1 "capabilities 与 limits 两套结构手工对齐"的病根。
- `reports` 声明它会发哪些状态组；`facts` 与 `pose` 必填（P5）。
- `events: true` 表示会发事件（P11）。
- `timing` 见 P10：可以放宽，不可以收紧到危险值。
- `capabilities.arm` 这类无参数能力写 `{}`；**任何能力都不许出现在 `capabilities` 之外的地方**。
- 厂商私有能力一律 `x-` 前缀（如 `"x-dji-gimbal": {...}`），接收方必须忽略不认识的键。

### 4.2 `window` / `heartbeat` —— 抗重放

```json
{ "type": "window", "data": { "window_id": "7b1c...uuid4", "valid_for_ms": 300 } }
```

```json
{ "type": "heartbeat", "data": { "target_session_id": "0d6f...",
  "window_id": "7b1c...", "lease_id": "91ab...uuid4" } }
```

- agent **发窗口**，Hub **用窗口**：agent 每 `window_period_ms` 发一个新 `window_id`，`valid_for_ms` 后作废。任何 `command` / `velocity` / `authority` 都必须引用一个**仍然有效**的 `window_id`，否则 `WINDOW_EXPIRED`。
- 这保证了重放的旧报文在 300 ms 后自动失效，不需要序号单调性假设。
- `heartbeat` 回带它最近收到的 `window_id`：agent 由此知道"Hub 确实在收我的包"，单向链路不会被误判为正常。
- `lease_id` 在未持有控制权时是 `null`。

### 4.3 `authority` —— 谁是飞行员

```json
{ "type": "authority", "data": {
  "target_session_id": "0d6f...", "id": "a-7", "op": "grant",
  "operator_id": "web-alice", "lease_id": "91ab...uuid4",
  "lease_ttl_ms": 3000, "window_id": "7b1c..." } }
```

- `op ∈ {grant, revoke}`。**`grant` 立即取代旧租约**（Hub 是唯一裁判，不做仲裁、不排队）：旧操作者之后的命令一律 `LEASE_INVALID`。这样不会因为某个客户端掉线而出现"没人能接管"的死锁。
- 租约靠 `heartbeat` 续期，`lease_ttl_ms` 内没有心跳 → 到期。
- 到期时 agent **必须**做三件事（这也是验收项）：
  1. 若速度通道开着，**100 ms 内归零**；
  2. 保持悬停（不自动降落、不自动返航）；
  3. 发 `event: AUTHORITY_LOST`，并在 `state.facts.control.active` 置 `false`。
- `operator_id` 是**不透明字符串**，合同不定义格式，只要求不超 64 字符。

### 4.4 `command` —— 两种生命周期

```json
{ "version": 2, "type": "command", "drone_id": "sim-drone-01",
  "session_id": "5a2e...", "sequence": 42, "timestamp_ms": 1796129000100,
  "data": {
    "target_session_id": "0d6f...",
    "id": "c-9f3a",
    "kind": "task",
    "action": "goto",
    "params": {
      "position": { "frame": "wgs84", "latitude_deg": 32.042, "longitude_deg": 118.782,
                    "relative_altitude_m": 5.0 },
      "speed_m_s": 2.0
    },
    "window_id": "7b1c...", "lease_id": "91ab..." } }
```

| `kind` | 含义 | 结果时限 |
|---|---|---|
| `discrete` | 瞬时动作（arm/disarm/takeoff/land/velocity 开关/abort） | ack 后 **8 s** 内必须给 `result` |
| `task` | 长任务（goto，将来航点、区域扫描） | 无固定时限；ack 后必须持续更新 `state.task`（≤2 s 一次），终态给 `result` |

- `id` 由**发起方**生成，`^[A-Za-z0-9._-]{1,48}$`，全局唯一（建议 `c-` + 8 位随机/自增）。
- 去重键 = `session_id + id`。同 id 同参数 → 直接回缓存的 `ack`/`result`；同 id 不同参数 → `REQUEST_CONFLICT`。
- 去重缓存 ≥256 条、≥60 s，其中至少 16 条额度留给 `stop/abort/land`（v1 已验证的参数，沿用）。
- **同一时刻只允许一个"占用型"命令在执行**。新命令到达时的行为见 P7：默认（A）运动类命令抢占，旧任务回 `cancelled`；其余情况回 `BUSY`。

`ack` 与 `result`：

```json
{ "type": "ack", "data": { "id": "c-9f3a" } }
```

```json
{ "type": "result", "data": { "id": "c-9f3a", "status": "success",
  "code": "ACCEPTED", "message": "arrived" } }
```

**关键简化**：`ack` 只在**已受理**时发；被拒的请求不发 ack，直接回 `result{status:"rejected"}`，Hub 收到 result 即停止重传。`ack` 的唯一作用是"别重传了，我在做"，不做状态汇报。

| `status` | 含义 | Hub 该做什么 |
|---|---|---|
| `success` | 目标已达成 | 正常 |
| `already_satisfied` | 目标本来就成立，未动作 | 正常 |
| `rejected` | 执行前被拒（权限/参数/前置条件） | 显示原因，不重试 |
| `failed` | 尝试过但没达成 | 显示原因，不自动重试 |
| `cancelled` | 被操作者或被抢占中止 | 显示，回 idle |
| `unknown` | 结论未知（超时/链路断） | **不自动重试**，用新 id 重新发起 |

### 4.5 `velocity` —— 连续控制样本

```json
{ "type": "velocity", "data": {
  "target_session_id": "0d6f...", "window_id": "7b1c...", "lease_id": "91ab...",
  "forward_m_s": 0.5, "right_m_s": 0.0, "up_m_s": 0.0, "yaw_rate_deg_s": 12.0 } }
```

- 无 `id`、无 ack、无去重——它是**采样**，不是请求。重发无害，丢了下一帧补上。
- 样本只在其 `window_id` 的有效期内有效；最旧样本超过 `window_ms` 未刷新 → agent 归零。
- 开关是命令：`command{action:"velocity", params:{op:"start"|"stop"}}`（离散）。
- 坐标系：机体系 FRD 约定 → `forward`（机头）/ `right`（右）/ `up`（上），单位 m/s；`yaw_rate_deg_s` 顺时针为正。
- 限值在 `capabilities.velocity` 里，超限 → `OUT_OF_RANGE`（**拒绝整条，不裁剪**）。

### 4.6 `state` —— 一条消息、六组

```json
{ "version": 2, "type": "state", "drone_id": "sim-drone-01",
  "session_id": "0d6f...", "sequence": 1287, "timestamp_ms": 1796129000123,
  "data": {
    "facts": { "age_ms": 0, "connected": true, "armed": true, "in_air": true,
               "landed": false, "armable": false, "failsafe": false,
               "mode": "OFFBOARD", "relative_altitude_m": 2.04,
               "control": { "active": true, "ready": true } },
    "pose":  { "age_ms": 0, "heading_deg": 137.5,
               "position_enu_m": { "east": 0.4, "north": 0.9, "up": 2.04 },
               "velocity_enu_m_s": { "east": 0.0, "north": 1.0, "up": 0.0 },
               "roll_deg": 1.2, "pitch_deg": -0.8 },
    "battery": { "age_ms": 420, "remaining_percent": 99.2, "voltage_v": 16.7,
                 "current_a": 3.4, "temperature_c": 31.0 },
    "gps": { "age_ms": 180, "latitude_deg": 32.041233, "longitude_deg": 118.781002,
             "absolute_altitude_m": 14.0, "fix_type": 3, "satellites": 14, "hdop": 0.8 },
    "home": { "age_ms": null, "latitude_deg": 32.040991, "longitude_deg": 118.780881,
              "altitude_m": 12.0 },
    "task": { "age_ms": 120, "id": "c-9f3a", "action": "goto",
              "phase": "executing", "percent": 62, "started_at_ms": 1796128994200 }
  } }
```

规则：

- 每条 `state` 必须包含 `facts` 与 `pose`（各自 `age_ms ≤ 1000`），以及所有**当前有效**的可选组。**省略某组 = 该组当前不可用**，客户端立即显示为空，不许沿用旧值。
- 每组自带 `age_ms`（相对发送时刻的整数毫秒）；`home` 这类静态参考可为 `null`。
- 去掉 v1 的 `sample_timestamp_ms`：发送时刻已有 `timestamp_ms`，采样时刻 ≈ `timestamp_ms - age_ms`，少一个字段少一处打架。
- 新鲜度上限（agent 必须保证，Hub 必须校验）：

| 组 | 最大 `age_ms` | 超时后 Hub |
|---|---|---|
| `facts` / `pose` / `gps` | 1000 | 灰化，禁止新命令 |
| `battery` | 5000 | 灰化 |
| `task` | 2000 | 标"进度未知"，不中止任务 |
| `home` | 不过期 | — |

- 未知值一律 `null`，**永远不许编造**（v1 的核心红线，保留）。
- 上限 10 Hz；连续 3 s 未收到 `state` → Hub 判离线，禁止新命令，控制权失效。
- `facts.control.active` = 速度通道开着；`ready` = 具备开通道的前置条件（已解锁、空中、非 failsafe）。
- `task.phase ∈ {starting, executing, finishing}`；细节（"正在爬升"）走 `event`。

### 4.7 `event` —— 边

```json
{ "type": "event", "data": { "id": "e-17", "code": "TASK_ARRIVED",
  "severity": "info", "at_ms": 1796129000456, "task_id": "c-9f3a",
  "detail": { "distance_m": 0.4 } } }
```

- 只发一次，**不重传、不确认、可丢**。丢了的后果必须能靠 `state` 补上：**任何事件都不得是唯一的信息来源**（硬规则）。
- 码表封闭（P11 待定），首批 21 个：
  - 会话：`HELLO_ACCEPTED`、`LINK_LOST`、`LINK_RESTORED`
  - 授权：`AUTHORITY_GRANTED`、`AUTHORITY_LOST`
  - 飞行：`ARMED`、`DISARMED`、`TAKEOFF_STARTED`、`TAKEOFF_COMPLETED`、`LANDING_STARTED`、`LANDING_COMPLETED`
  - 任务：`TASK_STARTED`、`TASK_ARRIVED`、`TASK_FAILED`、`TASK_CANCELLED`
  - 告警与恢复：`LOW_BATTERY`、`FAILSAFE_ENGAGED`、`FAILSAFE_CLEARED`、`GPS_DEGRADED`、`GPS_RESTORED`、`CONTROL_OVERRUN`
- `severity ∈ {info, warning, critical}`；Hub 只对 `warning/critical` 弹窗。

### 4.8 `error` / `bye`

```json
{ "type": "error", "data": { "code": "BAD_MESSAGE", "message": "unknown field type",
  "request_id": "c-9f3a" } }
```

```json
{ "type": "bye", "data": { "reason": "shutdown" } }
```

- `error` 只用于**非命令类**错误（解析失败、版本不符、串台）。命令类错误一律走 `result`，不双写。
- `bye` 是正常退出：收到后 Hub 立即置离线，不等 3 s 超时。异常退出没有 `bye`，靠超时发现。

---

## 5. 命令生命周期（一张图）

```
                    ┌── ack（已受理）──┬─ discrete → result（≤8 s）
 command ───────────┤                  └─ task     → state.task* 循环 → result（终态）
                    └─ result（rejected，直接给结论）

 抢占 / abort ──────────────────────────► 旧任务 result{cancelled} + 归零
```

不变的部分（v1 已验证，v2 一个字都不改）：每条命令都要有效窗口 + 持有租约；都走去重；占用型命令串行。

变的部分：`result` 什么时候来，以及"任务"这个新种类。

---

## 6. 单位与坐标（全协议统一，一张表）

| 量 | 字段 | 单位 | 约定 |
|---|---|---|---|
| 航向 | `heading_deg` | 度 | **0 = 正北，顺时针为正**，`[0,360)`。纯显示，**永不参与安全判断** |
| 姿态 | `roll_deg` / `pitch_deg` | 度 | 可选组；右倾/抬头为正 |
| 角速度 | `yaw_rate_deg_s` | 度/秒 | 顺时针为正。**v1 用 `rad_s`，v2 统一改度** |
| 线速度 | `*_m_s` | 米/秒 | body: forward/right/up；ENU: east/north/up |
| 距离、高度 | `*_m` | 米 | 相对起飞点/降落点 |
| 地理坐标 | `latitude_deg` / `longitude_deg` | 度 | WGS84 |
| 时间 | `*_ms` | 整数毫秒 | `epoch` 与"时长"靠字段名区分（`at_ms` / `age_ms` / `ttl_ms`） |
| 电压/电流/温度/电量 | `voltage_v` / `current_a` / `temperature_c` / `remaining_percent` | V / A / °C / % | |

**为什么全用度**：PX4、ROS 内部是弧度，但地图、罗盘、操作者认知都是度。协议里只出现度，转换在 adapter 里做**一次**。v1 出现"航向度、角速度弧度"并存，是没法向第三方解释的。

---

## 7. 扩展与版本规则（"别人对齐"最容易翻车的一节）

1. `version` 是**整数主版本**。v2 内部只允许三种加法：加可选字段、加动作、加事件码。不改已有字段的语义与单位。
2. **未知 `type`** → 静默丢弃 + 记日志。不回 `error`（否则新旧节点会互相打乒乓）。
3. **未知 `data` 字段** → 忽略。
4. **已知字段的未知枚举值** → 拒绝，回 `BAD_MESSAGE`。枚举变化会改语义，不能猜。
5. **未在 `capabilities` 声明的 `action`** → `UNSUPPORTED_ACTION`，不发命令也不硬试。
6. **厂商扩展**一律 `x-` 前缀（字段名、动作名、事件码）。接收方必须忽略所有 `x-` 内容，不得因此拒绝报文。
7. 破坏性变更 = 换主版本 = 换端口/换端点，**不做双栈、不做按字段猜版本**。

第 2 条和第 4 条是刻意不对称的：**不认识的类型可以忽略，不认识的枚举不行**。理由：前者是"新东西"，后者是"老东西变了意思"。

---

## 8. 一致性验收：怎么才算"对齐了"

三级，只有前两级是**必过**：

| 级别 | 内容 | 判据 | 必过 |
|---|---|---|---|
| **L1 报文级** | schema + 向量：合法必须通过、非法必须拒绝 | `validate_contract.py` 全绿（v1 是 93 条，v2 目标 ≥120 条） | ✅ |
| **L2 会话级** | 脚本场景：注册 → 授权 → 7 个动作 → 状态/事件 → 租约超时 → 抢占 → 重连 | `conformance.py --agent <ip:port>` 退出码 0 | ✅ |
| **L3 行为级** | 时序容差：窗口 300 ms、超时归零、8 s 结果、10 Hz 状态 | 报告，允许 warning | ❌（网络抖动会误杀） |

L2 的场景清单（每个都是可自动判定的一句话）：

1. 发 `hello`，5 s 内收到 `heartbeat`；`capabilities` 与实测行为一致
2. 未持有租约发命令 → `LEASE_INVALID`
3. 用过期窗口发命令 → `WINDOW_EXPIRED`
4. 同 id 重发 → 不重复执行，回同一结论
5. 同 id 不同参数 → `REQUEST_CONFLICT`
6. 7 个动作逐个：成功路径 + 前置条件不满足时的拒绝码
7. `goto` 任务：`state.task` 进度单调、终态 `success`
8. 任务中 `abort` → `cancelled` + 归零 + 悬停
9. 停心跳 3 s → 归零、`AUTHORITY_LOST`、新命令被拒
10. 速度超限 → `OUT_OF_RANGE` 且**不裁剪执行**
11. 拔线 3 s → Hub 判离线；恢复后旧会话请求作废
12. `x-` 扩展字段/动作不导致拒绝

对齐结果进 `docs/COMPATIBILITY.md`：

| 实现 | arm | takeoff | land | velocity | goto | 事件 | L1 | L2 |
|---|---|---|---|---|---|---|---|---|
| sim_uav (参考) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 12/12 |
| 待第三方填写 | | | | | | | | |

---

## 9. 相对 v1.1 的增删改

| 项目 | v1.1 | v2 | 理由 |
|---|---|---|---|
| 报文种类 | 14 | 12 | 合并状态三件套、合并授权两件套、加 `bye` |
| 能力表达 | `capabilities[]` + `limits{}` 两套 | `capabilities{}` 一个对象，键=动作名 | 消灭手工对齐；顺带解掉 `maxItems: 8` 的死限制 |
| 命令关联 | `request_session_id` + `request_sequence` | 客户端生成 `id`（`sequence` 只做丢包检测） | 断线重连后仍可关联；sequence 不再承载语义 |
| 命令生命周期 | 只有"提交→8 s 出结果" | `discrete` / `task` 两种 | `goto` 这类几十秒的动作原来无处安放 |
| 进度反馈 | 无 | `state.task`（不新增报文） | 少一种报文、少一套超时 |
| 抢占 | 无 | `abort` + 运动命令抢占 | P7 |
| 状态 | `vehicle_state` + `telemetry` + `battery` 三条 | `state` 一条六组，每组 `age_ms` | 客户端合并逻辑砍掉 |
| 新鲜度字段 | `sample_timestamp_ms` + `sample_age_ms` | 只留 `age_ms` | 少一个冗余字段 |
| 新增状态内容 | — | `home`、`gps.fix_type/satellites/hdop`、`task`、`roll/pitch` | 地图能画 Home；能判断 GPS 能不能用 |
| 事件通道 | 无 | `event`（21 类码 + `x-` 扩展） | UI 不再靠"上一次高度"猜起飞完没完 |
| 角速度单位 | `rad/s` | `deg/s` | 全协议统一 |
| 结果状态 | `accepted` | `success`（语义同）+ 新增 `cancelled` | 任务需要"被中止"这个终态 |
| 窗口/租约参数 | 硬编码 300/100/3000 | 默认同值，`hello.timing` 可放宽 | P10 |
| 维护类 | `reboot`（v1.1 已删） | 不设 | 带外通道 |

---

## 10. 待拍板的 13 个问题

**默认策略：只回你不同意的，其余按"我的建议"执行。**

| 编号 | 问题 | 选项 | 我的建议 | 影响 |
|---|---|---|---|---|
| **P1** | 合同覆盖哪几条链路？ | A 只规范 H↔A（O↔H 是 Hub 内部实现）<br>B 两条都规范，同一信封 | **A** | B 会让合同厚 40%，且每次改网页都要改合同。别人要对齐的是飞行器侧，不是我们的 UI |
| **P2** | 传输绑定 | A 只写 UDP，写死<br>B UDP 为规范绑定，另立"绑定无关条款"（1200 B、不可靠前提、可靠传输时保留哪些语义） | **B** | 将来上 4G/TCP 不用重写合同；代价是多一节文字 |
| **P3** | 认证与加密 | A v2 不做，靠"只接受配置的 Hub 地址 + 300 ms 窗口"，`auth` 字段位置预留<br>B 加可选 HMAC | **A** | B 会把"对齐"门槛抬到密钥分发；但合同必须**明写未认证**，禁止直接暴露公网 |
| **P4** | `state` 形态 | A 一条，每次发全部有效组（每组带 `age_ms`）<br>B 一条，只发变化的组<br>C 保留三条 | **A** | 10 Hz × ~600 B ≈ 6 kB/s，UDP 完全够；B 省的带宽抵不上合并逻辑的复杂度 |
| **P5** | 状态必填底线 | A `facts` + `pose` 必填；其余用 `reports` 声明<br>B 全部必填<br>C 只有 `facts` 必填 | **A** | 很多飞控没有 `home`/`hdop`；"必填 + 可选声明"是唯一能让第三方对齐落地的做法 |
| **P6** | 独立 `command_progress` 报文 | A 要<br>B 不要，进度只放 `state.task` | **B** | `state` 已经 10 Hz；多一种报文就多一套超时与抢占边界 |
| **P7** | 抢占语义 | A 新运动类命令自动中止运行中的任务（旧任务 `cancelled`）<br>B 必须先 `abort`，否则 `BUSY`<br>C 命令带 `preempt:true` 才抢占 | **A**（限运动类：takeoff/land/velocity/goto/abort；arm/disarm 不抢占） | 拿租约的人就是飞行员，强制两步容易在紧急时卡住；但 arm/disarm 抢占会制造状态机混乱 |
| **P8** | `goto` 坐标 | A 只用 WGS84<br>B 只用 ENU<br>C `position:{frame:"wgs84"\|"enu", ...}` 判别式 | **C** | 室外用经纬、室内用 ENU，判别式比"两套命令名"干净；能力里声明支持的 `frames` |
| **P9** | 能力集边界 | A 封闭核心 7 个（arm/disarm/takeoff/land/velocity/goto/abort）+ `x-` 扩展<br>B 完全开放<br>C 只保留 v1 那 6 个动作 | **A** | 能力集越大，对齐越难。`hold`/`rtl`/`orbit` 等有真实需求再加 |
| **P10** | 授权参数是常量还是协商 | A 硬常量 300 ms / 10 Hz / 3000 ms<br>B `hello.timing` 声明，只许放宽（`window_ms ≤ 1000`、`lease_ttl_ms ≤ 10000`） | **B** | LTE/远距链路做不出 10 Hz、100 ms 的包；硬常量会把整类实现挡在门外 |
| **P11** | 事件 | A 必做，码表封闭<br>B 可选（`hello.events` 声明），码表封闭 + `x-` 扩展<br>C 不做 | **B** | 没有事件 UI 只能猜；强制又会挡住能力弱的实现 |
| **P12** | 版本与 v1 处置 | A 断代 v2 单栈；v1 文档移 `docs/legacy/v1/`；Hub 不再解析 v1<br>B 双栈一段 | **A** | 三端都在我们手里，双栈成本 > 收益；前提是先给 v1.1 打 tag |
| **P13** | 角速度单位 | A 全协议用度（`deg/s`）<br>B 全 SI（`rad/s`，航向也 rad） | **A** | v1 是"航向度 + 角速度弧度"混用，第三方第一次见必问 |

---

## 11. 拍板后我会产出什么（顺序固定，每步可独立验收）

| 步骤 | 产出 | 判定 |
|---|---|---|
| 1 | `docs/UDP Control Protocol v2.0.md`（正式合同，规范性语言） | 人读一遍无歧义 |
| 2 | `docs/protocol/v2/message.schema.json` + `fixtures.json`（≥120 向量） | `validate_contract.py` 全绿 |
| 3 | `docs/protocol/v2/behavior.md`（schema 表达不了的时序规则，v1 那份的 v2 版） | 每条都能写成验收项 |
| 4 | `sim_uav` 实现 v2（参考实现，先于 Hub） | L1 + L2 全绿 |
| 5 | `drone_server` Hub 实现 v2 + 网页适配 | 闭环 20 项改写成 v2 版，全绿 |
| 6 | `sim_uav/tools/conformance.py` + `docs/COMPATIBILITY.md` | 拿 sim 自己跑一遍，退出码 0 |
| 7 | v1 文档移入 `docs/legacy/v1/`，`V1 协议图解.html` 保留作历史读物 | 链接不 404 |

**合同/实现/验收三件套同源**：schema 生成校验器，校验器被 Hub 和 sim 共同 import，两端不再各写一遍（v1 出过两次漂移）。

---

## 12. 明确不做（v2 范围外）

- 地理围栏、自动返航、航线规划算法（用 `goto` 序列组合）。
- 云台/相机/RTK 载荷协议（另一条通道）。
- 多机协同编排（Hub 侧逻辑，`session`+`lease` 已够）。
- 认证、加密、公网穿透（预留，不实现）。
- 飞控参数读写、固件升级、日志回传（维护走带外）。
- 二进制编码、分片重组（1200 B 够用就不做）。
