# UDP Control Protocol v2.1

状态：**当前权威合同**。线版本 `version = 2`（整数）——v2.1 是 v2.0 的**纯加法**次版本，不改信封、不改既有字段语义，未携带新字段的 v2.0 agent 必须零改动接入。
适用范围：局域网 IPv4 UDP。适用对象：任何想让自己的飞行器被我们的 Hub 控制的实现——PX4、ArduPilot、大疆 OSDK、ROS1/ROS2 桥，都一样。

> 本协议只定义**边界上的行为**。飞控内部怎么把"向北 1 m/s"变成四个电机的转速，不属于本协议，也不该属于。
>
> v2.0 → v2.1 的 6 项变更见 §13 的对照表；新增行为规则为 `B418`、`B419`，且 `B405`/`B406`/`B704` 做了**追加式**澄清（编号不变）。
>
> 文件名保留 `UDP Control Protocol v2.0.md` 以维持既有链接（`v2.0` 指线路版本代际），**内容以本文件为准 = v2.1**。

---

## 1. 规范材料

权威性从高到低，四份材料必须同时成立；任何一份不符即视为不合规：

| 材料 | 内容 | 谁读 |
|---|---|---|
| **本文** | 规范性要求（"必须/禁止"），人读 | 实现者 |
| [协议图解](<./protocol/V2 协议图解.html>) | 单文件可视化导读（拓扑/时序/状态机），与本文冲突时以本文为准 | 第一遍读的人 |
| [`protocol/v2/message.schema.json`](./protocol/v2/message.schema.json) | 报文结构、枚举、取值范围（JSON Schema 2020-12） | 校验器、CI |
| [`protocol/v2/behavior.md`](./protocol/v2/behavior.md) | 时序、时限、故障行为；每条带 `B` 编号 | 实现者、验收脚本 |
| [`protocol/v2/fixtures.json`](./protocol/v2/fixtures.json) | 249 条合法/非法向量，每条标明必须死在哪一层 | 一致性验收 |

配套工具：

- `protocol/v2/validate.py` — 离线校验（wire / schema / semantics 三层），不联网、不碰飞控。
- `protocol/v2/make_fixtures.py` — 向量生成器；改 schema 后重新生成，避免手改漂移。
- `sim_uav` — **参考实现**。本文有歧义时，以参考实现的行为为准，然后修本文（见 §15）。

运行：

```bash
python3 docs/protocol/v2/validate.py          # 期望 PASS: 249 vectors
python3 docs/protocol/v2/make_fixtures.py     # 仅在改 schema 后需要
```

---

## 2. 角色、边界与安全声明

| 角色 | 谁 | 职责 |
|---|---|---|
| **operator client** | 网页 / App / 第三方地面站 | 显示状态、发起意图。**只与 Hub 说话**，不直连飞行器 |
| **control hub** | 我方 `drone_server` | 注册、授权（租约）、命令关联与重传、状态聚合、网页接入 |
| **vehicle agent** | `sim_uav` 或任何第三方实现 | 发窗口、做判据、执行动作、限幅、超时归零、上报状态与事件 |

规则：

- **Hub 是唯一允许发起控制报文的组件**。agent 只发采样与确认，不发命令。
- **agent 是唯一接触飞控的组件**。Hub 永不直接连飞控。
- agent 控制来源必须限制为配置的 Hub 地址/端口；地址变更只通过配置或重连流程完成，**禁止**接受任意收包改写控制目标。
- 同一个 `drone_id` 只应有一个 agent 实例在跑；身份冲突按 B104 处理。

### 安全声明（必须遵守）

v2 **不提供**认证、加密、完整性保护。防线只有三条：

1. agent 只接受配置的 Hub 源地址；
2. 每条控制报文必须引用一个**300 ms 内发出**的窗口（抗重放）；
3. 控制权由租约独占，且 3 s 不续即到期归零。

因此：**禁止**把 agent 的 UDP 端口暴露到公网、公共 WiFi 或任何不可信链路。跨公网必须走 Edge 隧道 / VPN / 网关，且网关自己承担认证。报文中预留了 `auth` 字段位置，v2 不校验、不要求；出现时必须忽略（§12）。

---

## 3. 传输与绑定

- IPv4 UDP，一个数据报承载一条报文，UTF-8 编码的 JSON。
- Hub 默认监听 **8081**；agent 使用配置的 `controller_host/controller_port`，本地端口建议 **8090**。
- 编码后 ≤ **1200 bytes**（收发两端都必须检查）。超限是设计错误，**禁止分片**。
- 不允许 BOM，不允许非有限数（`NaN`/`Infinity`），不允许重复键。
- UDP 没有"连接关闭"事件：对端丢失由 3 s 超时发现（B105）；正常退出用 `bye`（B106）。
- 任何一端都必须容忍乱序、重复与丢失（B801）。

**绑定无关条款**：若将来改用 TCP/WebSocket 承载同一套报文，§4–§12 一字不改；只有两处随传输变化——1200 B 上限可放宽，B404 的"75 ms × 4 次"由传输层重传替代。

---

## 4. 统一信封

所有报文七个顶层字段必填：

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

| 字段 | 类型 | 约束 | 语义 |
|---|---|---|---|
| `version` | int | 必须等于 `2` | 主版本。不符 → `UNSUPPORTED_VERSION`（B702），**禁止**猜测或降级解析 |
| `type` | string | §5 的 12 个值之一 | 未知 → 静默丢弃（B703）。**禁止**回 `error` |
| `drone_id` | string | `^[a-z0-9][a-z0-9._-]{0,63}$` | 全系统唯一，部署方分配 |
| `session_id` | uuid4 | 小写 | **发送方**本进程会话。agent 每次启动新生成（B107） |
| `sequence` | int | `1..2^31-1`，+1 递增，回绕到 1 | 仅用于诊断、日志排序、去重辅助（B108）。**不承载语义** |
| `timestamp_ms` | int | `0..2^53-1` | 发送方本地时钟（epoch ms）。**允许不准**；禁止用它判断新鲜度或跨设备排序（B204） |
| `data` | object | 按 `type` 定 | 每类报文的结构见 §5 |

补充：

- 未知的顶层字段必须忽略（前向兼容）。
- **H→A 报文必须在 `data` 里带 `target_session_id`**；A 用它拒绝串台（`SESSION_MISMATCH`）。**A→H 报文禁止携带** `target_session_id`。
- 没有 `heartbeat_response`：A→H 的存活由 `window` 与 `state` 证明。

---

## 5. 报文目录

12 种报文，6 个族。

| 族 | 报文 | 方向 | 触发/频率 |
|---|---|---|---|
| 会话 | `hello` | A→H | 启动立即，1 Hz 重发直到被回应（B101） |
| 会话 | `bye` | A→H | 正常退出时一次 |
| 授权 | `window` | A→H | 每 `window_period_ms`（默认 100 ms） |
| 授权 | `heartbeat` | H→A | 每秒，会话有效期间 |
| 授权 | `authority` | H→A | 授予/撤销控制权时 |
| 命令 | `command` | H→A | 按需 |
| 命令 | `ack` | A→H | 每条已受理请求一条 |
| 命令 | `result` | A→H | 每条请求一条终态结论 |
| 连续控制 | `velocity` | H→A | ≤10 Hz，通道打开期间 |
| 状态 | `state` | A→H | ≤10 Hz |
| 事件 | `event` | A→H | 状态迁移与告警时 |
| 错误 | `error` | 双向 | 非命令类错误时 |

以下示例只列 `data`；完整报文见 §4 与 `fixtures.json`。

### 5.1 `hello` — 身份与能力

```json
{
  "role": "vehicle_agent",
  "vehicle": { "model": "SimUAV", "firmware": "sim-2.0.0", "serial": "SIM-0001" },
  "hostname": "sim-uav-01",
  "capabilities": {
    "arm": { "timeout_ms": 5000 }, "disarm": {},
    "takeoff": { "relative_altitude_m": { "min": 0.5, "max": 20.0 }, "timeout_ms": 30000 },
    "land": { "timeout_ms": 30000 },
    "velocity": { "max_forward_m_s": 3.0, "max_right_m_s": 3.0,
                  "max_up_m_s": 1.0, "max_yaw_rate_deg_s": 90.0 },
    "goto": { "frames": ["wgs84", "enu"], "max_distance_m": 500.0,
              "max_speed_m_s": 5.0, "acceptance_radius_m": 1.0,
              "relative_altitude_m": { "min": 0.5, "max": 120.0 } },
    "abort": {}
  },
  "reports": ["facts", "pose", "battery", "gps", "home"],
  "events": true,
  "timing": { "window_ms": 300, "window_period_ms": 100, "lease_ttl_ms": 3000 }
}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `role` | ✓ | 固定 `"vehicle_agent"` |
| `vehicle.model` / `.firmware` | ✓ | ≤32 字符；`.serial` 可选 |
| `hostname` | ✓ | ≤64 字符，运维用 |
| `capabilities` | ✓ | 见下 |
| `reports` | ✓ | 实际会发的状态组；必须含 `facts` 与 `pose`；可含 `x-` 自定义组 |
| `events` | ✓ | 是否会发 `event` |
| `timing` | ✓ | 窗口/租约参数，默认值见 §9 |

**能力即数据**（核心设计）：

- `capabilities` 的**键就是 `command.action` 的取值**，限值直接挂在该键下。没有第二份"限值表"，"声明了却没限值"在结构上不可能出现。
- 核心能力 7 个：`arm` `disarm` `takeoff` `land` `velocity` `goto` `abort`。`abort` 必须声明。
- 未声明 `goto` 的实现就是不会 `goto`，Hub 不显示该按钮，调用即 `UNSUPPORTED_ACTION`。
- **禁止**出现未声明能力的命令尝试（`UNSUPPORTED_ACTION`）。
- 厂商私有能力一律 `x-` 前缀（如 `"x-gimbal": {...}`），接收方必须接受其存在、忽略其语义（§11）。

**v2.1 两个可选能力字段**：

| 字段 | 适用 | 语义 |
|---|---|---|
| `capabilities.<离散动作>.timeout_ms` | `arm` `disarm` `takeoff` `land` `velocity` `abort` | 该动作 `result` 的时限（`1000–120000` ms，缺省 `8000`）。Hub 必须按声明值等待（B418）。`goto` 是任务，不用它 |
| `capabilities.goto.relative_altitude_m` | `goto` | 目标相对高度的安全包络 `{min,max}`；越界整条拒绝（`OUT_OF_RANGE`，B417） |

### 5.2 `bye` — 正常退出

```json
{ "reason": "shutdown" }
```

`reason ∈ {shutdown, restart, fatal, operator}`。收到立即判离线（B106）。**没有 `reboot` 命令**：维护走带外通道，不属于本协议。

### 5.3 `window` — 我愿意接受命令的时间窗

```json
{ "window_id": "7b1c9d2e-3f4a-4b5c-8d6e-9f0a1b2c3d4e", "valid_for_ms": 300 }
```

- `valid_for_ms` 范围 100–1000，应等于或小于 `hello.timing.window_ms`。
- **`window_id` 不是一次性令牌**：有效期内可被任意多条报文复用（连续 `velocity`、并发 `command`、`authority`）。请求幂等由 `session_id + id` 保证（B202）。
- 过期窗口发来的**请求**（`command`/`authority`）必须被拒（`WINDOW_EXPIRED`）且**不产生任何状态变化**（B203）；过期窗口发来的 **`velocity`** 直接丢弃，不发 `error`——它没有 `result` 可回。

### 5.4 `heartbeat` — Hub 还活着

```json
{ "target_session_id": "0d6f…", "window_id": "7b1c…", "lease_id": "91ab…" }
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `target_session_id` | ✓ | 指向 A 的会话 |
| `window_id` | ✓ | H **最近收到的**窗口 id；还没收到过时为 `null`（B206） |
| `lease_id` | ✓ | 当前持有的租约；未持有时 `null` |

- 心跳是**唯一**的租约续期手段（B302）。
- 回带 `window_id` 是 A 判断"回程链路通"的唯一依据（B205）。
- 心跳里的 `window_id` **可能已过期**（发出时有效、到达时已轮换）。A **禁止**因此拒绝心跳或判定租约失效（B207）——这是最容易踩的坑。

### 5.5 `authority` — 谁是飞行员

```json
{
  "target_session_id": "0d6f…", "id": "a-7", "op": "grant",
  "operator_id": "web-alice", "lease_id": "91ab…",
  "lease_ttl_ms": 3000, "window_id": "7b1c…"
}
```

| `op` | 必填字段 | 含义 |
|---|---|---|
| `grant` | `operator_id`、`lease_id`、`lease_ttl_ms`、`window_id`、`id` | 授予租约；**立即取代**旧租约（B301） |
| `revoke` | `lease_id`、`window_id`、`id` | 撤销租约，立即执行归零与悬停（B305） |

- `authority` 是**请求**：与 `command` 走同一套确认与去重（`ack` / `result`，键 `session_id + id`）。成功时 `result{status:"success", code:"ACCEPTED"}`。
- `lease_id` 由 Hub 生成（uuid4），`operator_id` 是不透明字符串（≤64），协议不定义其格式。
- 到期或被撤销时 A 必须执行 B303：100 ms 归零 → 悬停（不自动降落/返航）→ `event{AUTHORITY_LOST}` → `control.active=false`。

### 5.6 `command` — 命令与任务

```json
{
  "target_session_id": "0d6f…", "id": "c-0005", "kind": "task", "action": "goto",
  "params": {
    "position": { "frame": "wgs84", "latitude_deg": 32.042,
                  "longitude_deg": 118.782, "relative_altitude_m": 5.0 },
    "speed_m_s": 2.0
  },
  "window_id": "7b1c…", "lease_id": "91ab…"
}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | ✓ | 发起方生成，`^[A-Za-z0-9][A-Za-z0-9._-]{0,47}$`，全局唯一 |
| `kind` | ✓ | `discrete`（在该动作 `timeout_ms` 内出结果，默认 8 s）或 `task`（长任务，靠 `state.task` 报进度） |
| `action` | ✓ | 7 个动作之一，且必须在 `capabilities` 里声明过 |
| `params` | ✓ | 按 action 定；无参数动作为 `{}` |
| `window_id` / `lease_id` | ✓ | 必须有效（§6） |

`kind` 与 `action` 的对应是强制的：`goto` 必须是 `task`，其余必须是 `discrete`。

**7 个动作**：

| action | kind | `params` | 前置条件 | 典型拒绝码 |
|---|---|---|---|---|
| `arm` | discrete | `{}` | 已连接、未解锁、在地面、可解锁 | `NOT_CONNECTED` `NOT_ARMABLE` `ALREADY_AIRBORNE` |
| `disarm` | discrete | `{}` | 已落地 | `NOT_LANDED` |
| `takeoff` | discrete | `relative_altitude_m` | 已解锁、在地面 | `NOT_ARMED` `ALREADY_AIRBORNE` `OUT_OF_RANGE` |
| `land` | discrete | `{}` | 在空中 | `NOT_AIRBORNE` `LANDING_IN_PROGRESS` |
| `velocity` | discrete | `{op:"start"\|"stop"}` | `start`：在空中、非 failsafe；`stop`：通道开着 | `NOT_AIRBORNE` `CONTROL_NOT_READY` `CONTROL_INACTIVE` |
| `goto` | **task** | `position`（必填）、`speed_m_s`、`yaw_deg` | 在空中、有可用定位 | `NOT_AIRBORNE` `STATE_UNAVAILABLE` `OUT_OF_RANGE` |
| `abort` | discrete | `{}` | 无 | 总是成功或 `already_satisfied` |

**`x-` 扩展动作**（v2.1）：`action` 允许符合 `^x-[a-z0-9][a-z0-9._-]{0,31}$` 的厂商动作，**但必须先在 `capabilities` 中声明**。已声明的 `x-` 动作 `kind` 可为 `discrete` 或 `task`，`params` 为任意对象，不参与 7 个核心动作的 `kind`/`params` 约束。未声明的 `x-` 动作回 `result{rejected, UNSUPPORTED_ACTION}`，**不是** `BAD_MESSAGE`（B704）。

**`x-` 扩展事件与上报组**（v2.1）：`event.code` 允许 `^x-[A-Z0-9][A-Z0-9_]{0,61}$`（如 `x-GIMBAL_LOCKED`）；`hello.reports` 允许 `^x-[a-z0-9][a-z0-9._-]{0,31}$`，agent 以 `state.x-<组名>` 上报（B419）。

`position` 是一个**判别式对象**：

```json
{ "frame": "wgs84", "latitude_deg": 32.042, "longitude_deg": 118.782, "relative_altitude_m": 5.0 }
```

```json
{ "frame": "enu", "east_m": 40.0, "north_m": -10.0, "up_m": 5.0 }
```

- `wgs84`：`latitude_deg` / `longitude_deg` 必填，`relative_altitude_m` 可选（缺省=当前相对高度）。
- `enu`：`east_m` / `north_m` / `up_m` 必填，相对**起飞点**。
- Hub 必须只用 `capabilities.goto.frames` 里声明过的 frame。
- 参数超限必须整条拒绝（`OUT_OF_RANGE`），**禁止**静默裁剪（B417）。

### 5.7 `ack` / 5.8 `result` — 确认与结论

```json
{ "id": "c-0005" }
```

```json
{ "id": "c-0005", "status": "success", "code": "ACCEPTED",
  "message": "arrived", "elapsed_ms": 24110 }
```

- `ack` **只表示"已受理，别重传"**。被拒绝的请求**不发 ack**，直接发 `result{status:"rejected"}`（B407）。
- `result` 是终态结论，也是"停止重传"的信号。

| `status` | 含义 | 合法 `code` | Hub 该做什么 |
|---|---|---|---|
| `success` | 目标已达成 | 只能是 `ACCEPTED` | 正常 |
| `already_satisfied` | 目标本来就成立 | 只能是 `ALREADY_SATISFIED` | 正常 |
| `rejected` | 执行前被拒 | 除成功码外的任意码 | 显示原因，**不重试** |
| `failed` | 尝试了但没达成 | 除成功码外的任意码 | 显示原因，**不自动重试** |
| `cancelled` | 被抢占或主动中止 | 只能是 `TASK_PREEMPTED` | 显示，回 idle |
| `unknown` | 结论未知 | 只能是 `RESULT_UNKNOWN` | **不重试**；如需重来用新 `id` |

- `message` ≤160 字符，UTF-8，**仅供人读**，接收方禁止解析内容做判断。
- `elapsed_ms` 可选，用于诊断。

### 5.9 `velocity` — 连续控制采样

```json
{
  "target_session_id": "0d6f…", "window_id": "7b1c…", "lease_id": "91ab…",
  "forward_m_s": 0.5, "right_m_s": 0.0, "up_m_s": 0.0, "yaw_rate_deg_s": 12.0
}
```

- **是采样不是请求**：无 `id`、无 ack、无去重。重发无害，丢一帧只丢一帧（B803）。
- 坐标系：机体系 FRD，`forward`=机头方向，`right`=右，`up`=上，单位 m/s；`yaw_rate_deg_s` 顺时针为正。
- 打开/关闭通道用命令：`command{action:"velocity", params:{op:"start"|"stop"}}`。
- 通道关闭时收到 `velocity` → **静默丢弃**（记日志），不发 `error`：`stop` 与在途采样必然在网络上交叉，回 error 只会制造噪声（B509）。
- 样本只在其 `window_id` 有效期内有效；过期必须归零（B802）。
- **超限整条拒绝，不裁剪**：`command` 走 `result{rejected, OUT_OF_RANGE}`；`velocity` 没有 `result` 可回，走**限频** `error{OUT_OF_RANGE}`（≤1 条/秒）并丢弃该帧（B417）。

### 5.10 `state` — 状态（一条消息、六组 + 一个可选组）

```json
{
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
  "task": { "age_ms": 120, "id": "c-0005", "action": "goto", "phase": "executing",
            "percent": 62, "started_at_ms": 1796128994200 }
}
```

| 组 | 必填 | 内容 |
|---|---|---|
| `facts` | ✓ | `connected`（bool）、`armed`/`in_air`/`landed`/`armable`/`failsafe`（bool\|null）、`mode`（str\|null）、`relative_altitude_m`（num\|null）、`flight_phase`（v2.1 可选）、`control{active,ready}` |
| `pose` | ✓ | `heading_deg`（num\|null，`[0,360)`）、`position_enu_m`（obj\|null）、`velocity_enu_m_s`（obj\|null）、`roll_deg`/`pitch_deg`（可选） |
| `battery` | 声明即发 | `remaining_percent`、`voltage_v`、`current_a`、`temperature_c`；至少一个非 null |
| `gps` | 声明即发 | `latitude_deg`、`longitude_deg`、`absolute_altitude_m`、`fix_type`(0–6)、`satellites`、`hdop` |
| `home` | 声明即发 | `latitude_deg`、`longitude_deg`、`altitude_m`；`age_ms` 必须为 `null` |
| `task` | 任务运行时 | `id`、`action`（`goto` 或已声明的 `x-` 动作）、`phase`、`percent`、`started_at_ms` |
| `link` | 可选 | `rssi_dbm`、`latency_ms`、`loss_percent`；v2 参考实现不产出 |

**硬规则**：

- 每条 `state` 必须含 `facts` 与 `pose`；其余组只在**当前有效**时出现。**省略 = 不可用**，客户端禁止沿用旧值（B505）。
- **禁止**用 `"task": null` 这类写法表示整组缺失——缺失就省略该组。`null` 只在**字段**级别表示"这个值未知"。
- 每组自带 `age_ms`（相对发送时刻）。上限：`facts`/`pose`/`gps` 1000 ms，`battery` 5000 ms，`task` 2000 ms，`link` 5000 ms；超限必须省略该组（B502）。
- **未知一律 `null`**，禁止编造、禁止用 `0` 顶替（B503）。
- `facts.connected = false` 时，其余事实必须全 `null`，`control` 必须 `{active:false, ready:false}`（B504）。
- `facts.in_air` 与 `facts.landed` 禁止同时为 `true`。
- **`facts.flight_phase`（v2.1 可选）**：`ground` / `taking_off` / `airborne` / `landing` / `null`。它是真实飞控四态着陆检测的直通字段，**推荐优先使用**；`in_air`/`landed` 保留以兼容 v2.0，计划在 v3.0 精简。约束：`ground` 时 `in_air` 不得为 `true`；`airborne` 时 `landed` 不得为 `true`；`connected=false` 时必须为 `null`。缺失时接收方回退到 `in_air`/`landed`。
- **室内无定位**：`position_enu_m` 与 `velocity_enu_m_s` 允许为 `null`（键必须存在），`heading_deg` 也必须存在（值可为 `null`）；接收方禁止因此判非法（B507）。
- `task.phase ∈ {starting, executing, finishing}`；`percent` 到 100 必须是 `finishing`。
- 上限 10 Hz；连续 3 s 无 `state` 判离线（B506）。

### 5.11 `event` — 边

```json
{ "id": "e-17", "code": "TASK_ARRIVED", "severity": "info",
  "at_ms": 1796129000456, "task_id": "c-0005", "detail": { "distance_m": 0.4 } }
```

- 只发一次，不重传、不确认、可丢（B601）。
- **任何事件都不得是唯一信息来源**：结论必须同时能从 `state` 推出（B602）。
- `severity ∈ {info, warning, critical}`。

21 个事件码：

| 类别 | 码 |
|---|---|
| 会话 | `HELLO_ACCEPTED` `LINK_LOST` `LINK_RESTORED` |
| 授权 | `AUTHORITY_GRANTED` `AUTHORITY_LOST` |
| 飞行 | `ARMED` `DISARMED` `TAKEOFF_STARTED` `TAKEOFF_COMPLETED` `LANDING_STARTED` `LANDING_COMPLETED` |
| 任务 | `TASK_STARTED` `TASK_ARRIVED` `TASK_FAILED` `TASK_CANCELLED` |
| 告警与恢复 | `LOW_BATTERY` `FAILSAFE_ENGAGED` `FAILSAFE_CLEARED` `GPS_DEGRADED` `GPS_RESTORED` `CONTROL_OVERRUN` |

劣化与恢复必须成对出现（B604）。

### 5.12 `error` — 非命令类错误

```json
{ "code": "BAD_MESSAGE", "message": "unknown field type", "request_id": "c-0005" }
```

- 只用于**非命令类**错误：解析失败、版本不符、串台、未知枚举。命令类错误一律走 `result`（B705）。
- **收到 `error` 时任何情况下禁止回 `error`**（B701）。
- 未知 `type` 静默丢弃，**不回**任何报文（B703）。

---

## 6. 接收窗口与租约

两个机制解决两个不同问题：**窗口抗重放**，**租约定控制者**。

```
   A: window(window_id=W, 300ms) ──┐
                                   │  H 在 300 ms 内用 W 发命令，命令才有效
   H: command(window_id=W) ────────┘

   H: authority(grant, lease_id=L)  ──► A 记住 L
   H: heartbeat(lease_id=L) 每秒      ──► 续期；3 s 无心跳 ⇒ 到期归零
```

- 窗口由 **A 发**（10 Hz），租约由 **H 发**（每秒心跳续期）。方向相反，各有各的用处：窗口防重放，租约防"两个人同时开飞机"。
- 窗口用**接收端本地单调时钟**判断，不看 `timestamp_ms`（B204）。
- 租约是**独占**的：`grant` 立即取代旧的，旧持有者后续请求 `LEASE_INVALID`（B301）。
- 未持租约：无租约 → `LEASE_NOT_HELD`；持有但不是当前 → `LEASE_INVALID`（B304）。

完整规则见 `behavior.md` §2–§3。

---

## 7. 命令生命周期

```
                     ┌── ack（已受理）──┬─ discrete → result（≤ 该动作 timeout_ms）
 command/authority ──┤                  └─ task     → state.task* 循环 → result（终态）
                     └── result（rejected，直接给结论，不发 ack）

 新运动命令 / abort ─────────────────────► 旧任务 result{cancelled} + 归零
```

| 环节 | 规则 |
|---|---|
| 去重 | 键 = `session_id + id`；同键同内容 → 重放缓存，不重复执行；同键不同内容 → `REQUEST_CONFLICT`（B401/B402） |
| 缓存 | ≥256 条、≥60 s；其中 ≥16 条额度留给 `abort`/`land`/`velocity(stop)`（B403） |
| 重传 | Hub 未收到 ack/result 前每 75 ms 重发，最多 4 次；仍无则等待 result（B404） |
| discrete 时限 | `ack` 后必须在**该动作声明的 `timeout_ms`**（默认 8000 ms）内出 result；超时 Hub 记 `RESULT_UNKNOWN`，禁止用新序列号自动重试（B405/B418） |
| 任务时限 | 无固定上限；`state.task` 每 ≤2 s 更新，否则标"进度未知"，不中止（B414） |
| 并发 | 同时只有一个占用型命令；`arm`/`disarm` 不算占用型（B408） |
| 抢占 | 运动类命令抢占运行中的任务（B409）；`arm`/`disarm` 遇任务运行返回 `BUSY`（B410） |
| 通道互斥 | `takeoff`/`land`/`goto` 自动关闭速度通道（B412）；`velocity(start)` 自动抢占并取消任务（B413） |

**为什么抢占不做成"先 abort 再发命令"**：拿租约的人就是飞行员，紧急时强制两步会在最需要的时候卡住。用 `cancelled` + `TASK_PREEMPTED` 留下明确记录，比拒绝更安全。

---

## 8. 命令结果状态机（agent 视角）

```
        ┌────────────┐  参数/权限/前置不满足
        │  received  ├───────────────────────► result{rejected, code}
        └─────┬──────┘   （不发 ack）
              │ 通过判据
              ▼
        ┌────────────┐  ack
        │  accepted  ├───────────────────────► 执行中
        └─────┬──────┘
              ├── 达成 ─────────────► result{success, ACCEPTED}
              ├── 未达成 ───────────► result{failed, code}
              ├── 被抢占/abort ─────► result{cancelled, TASK_PREEMPTED}
              └── 无法判定 ─────────► result{unknown, RESULT_UNKNOWN}
```

任何路径都必须以**一条** `result` 结束（B415）。**禁止沉默**（B406）。

---

## 9. 参数与默认值

| 参数 | 默认 | 范围 | 声明方 | 规则 |
|---|---|---|---|---|
| `window_ms` | 300 | 100–1000 | agent（`hello.timing`） | B201–B204 |
| `window_period_ms` | 100 | 20–500 且 < `window_ms` | agent | B201 |
| `lease_ttl_ms` | 3000 | 500–10000 | Hub（`authority`） | B302 |
| 重传间隔/次数 | 75 ms × 4 | 固定 | — | B404 |
| discrete 结果时限 | 8000 ms | 1000–120000，按动作 | agent（`capabilities.<action>.timeout_ms`） | B405, B418 |
| 任务进度更新 | ≤2000 ms | 固定 | — | B414 |
| 离线判定 | 3000 ms | 固定 | — | B105 |
| 归零时限 | 100 ms | 固定 | — | B303 |
| 状态上限 | 10 Hz | 固定 | — | B501 |
| 去重缓存 | 256 / 60 s | 下限 | — | B403 |

**协商边界**：agent 在 `hello.timing` 里可以声明更宽松的值（更长窗口、更长租约），Hub **必须**按 agent 声明的值执行，不得按自己的默认值执行——否则弱网链路会被误判为违规。

---

## 10. 单位与坐标

| 量 | 字段 | 单位 | 约定 |
|---|---|---|---|
| 航向 | `heading_deg` | 度 | **0 = 正北，顺时针为正**，`[0, 360)`。纯显示，**永不参与安全判断** |
| 姿态 | `roll_deg` / `pitch_deg` | 度 | 右倾 / 抬头为正 |
| 角速度 | `yaw_rate_deg_s` | 度/秒 | 顺时针为正 |
| 线速度 | `*_m_s` | 米/秒 | body: forward/right/up；ENU: east/north/up |
| 距离/高度 | `*_m` | 米 | 相对起飞点 |
| 地理坐标 | `latitude_deg` / `longitude_deg` | 度 | WGS84 |
| 时间 | `*_ms` | 整数毫秒 | `at_ms` 时刻、`age_ms` 年龄、`ttl_ms` 存活 |
| 电压/电流/温度/电量 | `voltage_v` / `current_a` / `temperature_c` / `remaining_percent` | V / A / °C / % | |

**全协议用度，不用弧度**。PX4/ROS 内部是弧度，转换在 adapter 里做一次。v1 曾出现"航向用度、角速度用弧度"并存，那是没法向第三方解释的。

---

## 11. 扩展与版本规则

1. `version` 是整数主版本。v2 内只允许三种加法：加可选字段、加动作、加事件码。**禁止**改已有字段的语义或单位。
2. **未知 `type`** → 静默丢弃 + 记日志（B703）。
3. **未知 `data` 字段** → 忽略。
4. **已知字段的未知枚举值** → 拒绝，回 `error{BAD_MESSAGE}`（B704）。符合命名规范的 `x-` 动作/事件码/上报组**不算**未知枚举（见第 6 条）。
5. **未在 `capabilities` 声明的 action** → `UNSUPPORTED_ACTION`；已声明的 `x-` 动作同样照此执行。
6. **厂商扩展**一律 `x-` 前缀，且必须匹配规范给定的正则：

   | 位置 | 正则 | 例子 |
   |---|---|---|
   | 字段名 / 能力名 | `^x-[a-z0-9][a-z0-9._-]{0,31}$` | `x-gimbal`、`x-survey` |
   | 动作名（`command.action`、`state.task.action`） | `^x-[a-z0-9][a-z0-9._-]{0,31}$` | `x-gimbal-tilt` |
   | 事件码（`event.code`） | `^x-[A-Z0-9][A-Z0-9_]{0,61}$` | `x-GIMBAL_LOCKED` |
   | 上报组（`hello.reports`、`state.x-*`） | `^x-[a-z0-9][a-z0-9._-]{0,31}$` | `x-gimbal` |

   接收方必须容忍全部 `x-` 内容：不认识的字段忽略、不认识的事件码照常记录、未声明的 `x-` 动作回 `UNSUPPORTED_ACTION`。
7. 破坏性变更 = 换主版本 = 换端口/端点。**不做双栈**、不做"按字段猜版本"。次版本（2.0 → 2.1）只做加法，`version` 保持 `2`。

第 2 条与第 4 条刻意不对称：**不认识的类型可以忽略，不认识的枚举不行**——前者是"新东西"，后者意味着"老东西变了意思"。

---

## 12. 一致性验收

三级，前两级**必过**：

| 级别 | 内容 | 判据 |
|---|---|---|
| **L1 报文级** | 249 条向量：合法必须通过，非法必须死在指定层 | `validate.py` 全绿 |
| **L2 会话级** | `behavior.md` §10 的 12 个场景 | `sim_uav/tools/conformance.py --agent <ip:port>` 退出码 0 |
| L3 行为级 | 频率、重传次数、归零时限的时序容差 | 只出报告，允许 warning（弱网会误杀） |

"对齐"的定义只有一句：**L1 + L2 全绿，并在兼容矩阵里加一行**。

```bash
python3 docs/protocol/v2/validate.py
python3 sim_uav/tools/conformance.py --agent 192.168.1.20:8090 --drone-id px4-01
```

---

## 13. 相对 v1.1 的变化

| 项目 | v1.1 | v2.0 | 原因 |
|---|---|---|---|
| 报文种类 | 14 | 12 | 状态三合一、授权二合一、去 `heartbeat_response`、加 `bye` |
| 能力表达 | `capabilities[]` + `limits{}` | `capabilities{}`（键=动作名，限值挂在键下） | 消灭手工对齐；解掉 `maxItems: 8` 死限制 |
| 命令关联 | `request_session_id` + `request_sequence` | 客户端生成 `id` | 重连后仍可关联 |
| 命令生命周期 | 只有"提交→8 s 结果" | `discrete` / `task` | `goto` 这类几十秒动作原来无处安放 |
| 进度反馈 | 无 | `state.task`（不新增报文） | 少一种报文、少一套超时 |
| 抢占 | 无 | `abort` + 运动命令抢占 | 可用性 |
| 状态 | `vehicle_state` + `telemetry` + `battery` | 一条 `state` 六组 + 每组 `age_ms` | 客户端不再合并三条流 |
| 新鲜度字段 | `sample_timestamp_ms` + `sample_age_ms` | 只留 `age_ms` | 少一个冗余字段 |
| 新增状态 | — | `home`、`gps.fix_type/satellites/hdop`、`task`、`roll/pitch`、可选 `link` | 地图能画 Home；能判 GPS 可用性 |
| 事件 | 无 | 21 个码 | UI 不再靠"上一次高度"猜状态 |
| 角速度单位 | `rad/s` | `deg/s` | 全协议统一 |
| 结果状态 | `accepted` 等 5 个 | 6 个（`success` 取代 `accepted`，新增 `cancelled`） | 任务需要"被中止"终态 |
| 窗口/租约 | 硬编码 300/100/3000 | 默认同值，可通过 `hello.timing` 放宽 | 弱网链路 |
| 维护 | `reboot`（v1.1 已删） | 不设 | 带外通道 |
| 认证 | 无 | 无（预留 `auth` 字段，不校验） | 网络层解决 |

v1 的文档已从仓库删除（避免两套合同并存）。需要查阅时用 `git show v1.1:'docs/UDP Control Protocol v1.0.md'`，两个仓库都保留了 `v1.1` tag。

### 13.1 v2.0 → v2.1（本次升级）

**全部为可选项与加法：不带这些字段的 v2.0 报文一字不改即可通过校验，`version` 仍是 `2`。**

| # | 变更 | 位置 | 可选/默认 | 为什么 |
|---|---|---|---|---|
| 1 | 离散动作超时可按能力声明 | `hello.capabilities.<action>.timeout_ms` | 可选；缺省 `8000` ms，范围 `1000–120000` | 真机 `takeoff`/`land` 常需 10–30 s，硬编码 8 s 会把正常动作判成 `RESULT_UNKNOWN`（B418） |
| 2 | `x-` 命名空间全链路放行 | `command.action`、`state.task.action`、`event.code`、`hello.reports` | 加法；核心枚举不变 | v2.0 只在能力名上放了 `x-`，动作/事件/上报组仍是封闭枚举，等于承诺了扩展却做不到（B704/B419） |
| 3 | `goto` 目标高度安全包络 | `capabilities.goto.relative_altitude_m` | 可选；缺省不做高度门禁 | 只有水平 `max_distance_m` 时，0.01 m 触地或超高航点都能下发（B417） |
| 4 | 飞行阶段枚举 | `state.facts.flight_phase` | 可选；缺省用 `in_air`/`landed` | PX4 `landed_state` 是四态；只靠两个布尔在过渡态有竞态（B504 家族） |
| 5 | 验收工具适配实机 | `conformance.py`、测试 harness | 工具侧，不影响线格式 | 真实机减速要 3.5–5 s；`--profile real` 放宽等待；Python 3.8 注解兼容 |
| 6 | 文档/Web/矩阵同步 | 本文、`AGENT_INTEGRATION.md`、`COMPATIBILITY.md`、Web 控制台 | 加法 | 让"照着文档做"的机载团队不再踩上述坑 |

**明确不做（留待 v3.0）**：删除 `command.kind`；删除 `facts.in_air` / `landed`；把 `takeoff`/`land` 改成 `task`；把 `velocity` 的机体轴复用成 ENU 世界系；改 `uuid4` 格式或推翻 B505 的"省略组"语义。

---

## 14. 合同维护

**改一处必须改四处**，否则 CI 应该失败：

1. 改 `message.schema.json` → 跑 `make_fixtures.py` 重新生成向量 → 跑 `validate.py` 必须全绿。
2. 改时序/故障行为 → 改 `behavior.md`，并给新规则分配新的 `B` 编号（**禁止复用旧编号**）。
3. 改本文 → 同步 §13 的差异表。
4. 改任何规则 → 跑 `sim_uav` 全套测试 + `conformance.py`。

**新增一个动作的标准步骤**（以 `hold` 为例）：

1. `capabilities` 加 `hold` 的限值；
2. `command.action` 枚举加 `hold`，`kind` 与 `params` 加对应分支；
3. `fixtures.json` 加合法向量 + 至少 3 条非法向量；
4. `behavior.md` 加前置条件、拒绝码、抢占关系；
5. `sim_uav` 实现 → Hub 与网页放开按钮；
6. 本文 §5.6 的动作表加一行。

**谁能改**：合同由 `drone_server` 维护者与 `sim_uav` 维护者共同评审。第三方实现只能通过 `x-` 扩展，或提交变更建议——不能私自扩大核心集，否则"对齐"就没有统一判据了。
