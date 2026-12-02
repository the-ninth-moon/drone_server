# 实机接入指南（写给写机载端的人）

你要做的东西只有一件：**让一台飞行器成为合同里的 `vehicle_agent`**。
飞控是 PX4、ArduPilot、大疆 OSDK，还是 ROS1/ROS2 桥，合同不管——它只管边界上看得见的行为。

参考实现是 `sim_uav`：**9 个模块、约 2800 行 Python、零第三方依赖**，其中 `contract.py`（762 行）是两端共享的合同实现，把它拷走就能开工。

> 建议先花十分钟看 [协议图解](<./protocol/V2 协议图解.html>)：拓扑、一次完整会话、窗口时间轴、租约状态机、命令生命周期都是图。再读本文对实现细节。

---

## 0. 先跑一遍，再写代码

```bash
# 1) 合同自检（离线，不需要任何服务）
python3 docs/protocol/v2/validate.py        # 期望 PASS: 249 vectors

# 2) 用一个假 Hub 验收你自己（不启动 drone_server）
python3 sim_uav/tools/conformance.py --agent <你的IP>:8090 --listen 0.0.0.0:8081
```

`conformance.py` 是**黑盒**的：它只讲 UDP 和 `contract.py`，不 import 我们的实现。它跑 12 个场景，全绿就算对齐。

---

## 1. 你要实现的报文

| 方向 | 报文 | 频率 | 一句话 |
|---|---|---|---|
| A→H | `hello` | 1 Hz 直到收到第一个 `heartbeat` | 我是谁、我会什么 |
| A→H | `window` | 每 100 ms | 我接受这个时间窗内的命令 |
| A→H | `state` | ≤10 Hz | 事实/位姿/电池/GPS/Home/任务 |
| A→H | `ack` | 每条受理的请求 | 已受理，别重传 |
| A→H | `result` | 每条请求一次 | 终态结论 |
| A→H | `event` | 变化时 | 边：状态迁移与告警 |
| A→H | `error` | 异常时 | 非命令类错误 |
| A→H | `bye` | 退出时一次 | 我要走了 |
| H→A | `heartbeat` | 1 Hz | 租约续期 |
| H→A | `authority` | 变化时 | 授予/撤销控制权 |
| H→A | `command` | 按需 | 瞬时动作或任务 |
| H→A | `velocity` | ≤10 Hz | 机体速度样本 |

字段级定义见合同 §5；结构见 `docs/protocol/v2/message.schema.json`。

---

## 2. 启动时序

```
进程启动
  ├─ 生成新的 session_id（uuid4）           ← 重启必须换新（B107）
  ├─ 立即发 hello，之后每 1 s 重发一次
  │    直到收到第一个 target_session_id 指向本会话的 heartbeat（B101）
  ├─ 开始每 100 ms 发 window                 ← 没有窗口，Hub 发不出任何命令
  ├─ 开始发 state（≤10 Hz）
  └─ 收 heartbeat 后停发 hello
```

三种"掉线"要分清：

| 现象 | 你的动作 |
|---|---|
| 3 s 没有 heartbeat | **租约到期**：100 ms 内归零速度 → 悬停 → 发 `AUTHORITY_LOST` → `control.active=false`（B303）。**不要降落、不要返航** |
| 3 s 没有 heartbeat 之后又来了 | 直接按正常心跳处理；但**旧租约已经失效**，新命令会带旧 `lease_id`，必须回 `LEASE_INVALID` |
| 3 s 收不到 Hub 任何报文 | 没有任何特殊动作——你只按"有没有 heartbeat 续租"来判断 |

心跳里的 `window_id` **可能是过期的**（Hub 发出时有效、你收到时已轮换）：**不要**因为窗口过期就拒绝心跳或丢租约（B207）。这是最容易写错的一条。

---

## 3. 命令处理骨架

```
收到 command
 ├─ target_session_id 不是本会话        → error{SESSION_MISMATCH}
 ├─ 同 (session,id) 已处理过
 │    ├─ 内容相同 → 重放缓存的 ack/result，不执行（B401）
 │    └─ 内容不同 → result{rejected, REQUEST_CONFLICT}（B402）
 ├─ window_id 无效/过期                → result{rejected, WINDOW_EXPIRED}（B203）
 ├─ 没有租约                           → result{rejected, LEASE_NOT_HELD}（B304）
 ├─ lease_id 不是当前                  → result{rejected, LEASE_INVALID}
 ├─ action 没在 capabilities 里声明     → result{rejected, UNSUPPORTED_ACTION}
 ├─ 前置条件不满足                      → result{rejected, 具体码}（不发 ack）
 └─ 通过 → 发 ack → 执行
      ├─ discrete：8 s 内必须发 result（B405）。判不出来也要发 unknown，不许沉默
      └─ task：ack 后持续更新 state.task；终态发一次 result
```

**ack 只在受理时发**；被拒的请求**直接发 result**，不要先 ack（B407）。

### 7 个动作的判据

| action | kind | 前置条件 | 常见拒绝码 |
|---|---|---|---|
| `arm` | discrete | 已连接、未解锁、在地面、可解锁 | `NOT_ARMABLE` `ALREADY_AIRBORNE` |
| `disarm` | discrete | 已落地 | `NOT_LANDED` |
| `takeoff` | discrete | 已解锁、在地面、高度在能力范围 | `NOT_ARMED` `ALREADY_AIRBORNE` `OUT_OF_RANGE` |
| `land` | discrete | 在空中 | `NOT_AIRBORNE` |
| `velocity` | discrete | `start`：已解锁、在空中、非 failsafe、稳定 500 ms | `NOT_AIRBORNE` `CONTROL_NOT_READY` |
| `goto` | **task** | 已解锁、在空中、有定位 | `STATE_UNAVAILABLE` `OUT_OF_RANGE` |
| `abort` | discrete | 无 | 无（无事可中止时回 `already_satisfied`） |

参数超限**整条拒绝**，不要裁剪后执行（B417）。

### 抢占

新运动命令（`takeoff`/`land`/`velocity(start)`/`goto`/`abort`）到达时，若已有任务在跑：

```
旧任务 → result{status:"cancelled", code:"TASK_PREEMPTED"}   ← 先收尾
再执行新命令
```

`arm`/`disarm` **不抢占**，有任务在跑时回 `BUSY`（B409/B410）。
`takeoff`/`land`/`goto` 开始时必须自动关闭速度通道；`velocity(start)` 必须取消当前任务（B412/B413）。

---

## 4. `state` 怎么填

```json
{"facts": {...}, "pose": {...}, "battery": {...}, "gps": {...}, "home": {...}, "task": {...}}
```

规则只有四条，但每条都会被验收：

1. **`facts` 和 `pose` 必发**；其余组只在当前有效时出现。**省略 = 不可用**，不要发旧数据（B502/B505）。
2. **每组自带 `age_ms`**：`facts`/`pose`/`gps` ≤1000，`battery` ≤5000，`task` ≤2000，`home` 固定 `null`。超了就省略该组。
3. **未知一律 `null`**，禁止编造、禁止用 `0` 顶替（B503）。`connected=false` 时其他事实必须全 `null`。
4. **室内无定位**：`position_enu_m` 和 `velocity_enu_m_s` 可以是 `null`（键必须在），`heading_deg` 也必须在（值可为 `null`）。接收方不会因此判你非法（B507）。

**不要**用 `"task": null` 表示"没有任务"——缺失就省略整组，`null` 只在字段级表示"这个值未知"。

---

## 5. 三个最容易写错的坑

我们在参考实现里全部踩过，都是 conformance 抓出来的：

| 坑 | 错误写法 | 正确写法 |
|---|---|---|
| **窗口只能复用 300 ms 内的任意一个** | 只认最新那个 `window_id`，Hub 落后 150 ms 就被判 `WINDOW_EXPIRED` | 保存最近所有未过期的窗口 id，任一个命中都算有效（B202） |
| **样本停了要归零** | 保留最后一条 `velocity` 一直飞 | 超过 `window_ms` 没有新样本 → 归零，通道可以继续开着（B802） |
| **心跳窗口竞态** | 心跳里的窗口过期就丢租约 | 心跳只证明回程链路通，窗口过期不影响续租（B207） |

还有一条：`velocity` 没有 `id`、没有 `result`。超限时**不能静默裁剪**，但也没有 `result` 可回——发一条**限频**的 `error{OUT_OF_RANGE}`（≤1 条/秒），其余情况（通道没开、窗口过期）静默丢弃（B417/B509）。

---

## 6. 弱网

- 报文会乱序、重复、丢失。**去重键是 `session_id + id`**，同键同内容必须重放结果而不是重执行。
- 去重缓存至少留 256 条、60 s，其中至少 16 条额度给 `abort`/`land`/`velocity(stop)`（B403）。
- 你的窗口每 100 ms 一个；Hub 发命令前会等一个新鲜的窗口。链路延迟超过 300 ms 时，把 `hello.timing.window_ms` 调大（最大 1000），**不要**自己放宽判断。

---

## 7. 对齐流程

```bash
# 1) 静态：把你的报文灌进校验器
python3 docs/protocol/v2/validate.py --case <你的用例>

# 2) 动态：黑盒 12 场景
python3 sim_uav/tools/conformance.py --agent <IP>:8090 --drone-id <你的 drone_id>

# 3) 联调：真 Hub + 真网页（均在 drone_server/ 目录下）
./scripts/run_hub.sh
PYTHONPATH=sim_uav python3 -m sim_uav --hub-host <Hub IP>    # 先拿模拟机验一遍链路，再换你的 agent
```

12 个场景覆盖：握手、无租约、过期窗口、重复请求、id 冲突、7 个动作成功路径、goto 任务进度、abort、租约到期归零、超限不裁剪、重连、`x-` 扩展。

**全绿后**在 `docs/COMPATIBILITY.md` 里加一行，注明机型与固件版本。

---

## 8. 适配层要写多少

参考实现把协议和物理切开，你也应该这样：

```python
class VehicleAdapter:            # 你的飞控胶水，约 200 行
    def snapshot(self) -> dict: ...      # 事实 + 位姿 + 电池 + GPS
    def arm(self): ...
    def disarm(self): ...
    def takeoff(self, altitude_m): ...
    def land(self): ...
    def go(self, east_m, north_m, up_m, speed_m_s): ...
    def velocity(self, forward, right, up, yaw_rate_deg_s): ...
    def abort(self): ...
```

上面的**协议逻辑**（窗口、租约、去重、重传、状态组、事件）全部由 `contract.py` + 你的主循环承担，不要在 adapter 里重复实现。

## 9. v2.1：真机适配清单（PX4 / 大疆）

这一节的每一项都是**可选**的——不写也能过 v2.0 校验，但在真机上会踩坑。每项都对应一条合同规则。

### 9.1 给 `takeoff` / `land` 声明超时

```json
"takeoff": { "relative_altitude_m": { "min": 0.5, "max": 20.0 }, "timeout_ms": 30000 },
"land":    { "timeout_ms": 30000 }
```

PX4 从解锁到 3–10 m 常要 10–30 s，降落触地并锁桨也要十几秒。不声明时 Hub 按 8 s 判 `RESULT_UNKNOWN`（B405/B418），结果跟踪被截断——这不是飞机的问题，是旧默认值太紧。范围 `1000–120000`，`goto` 不适用（它走 `state.task`）。

### 9.2 上报 `facts.flight_phase`

| PX4 `ExtendedState.landed_state` | `facts.flight_phase` |
|---|---|
| `LANDED_STATE_ON_GROUND` (1) | `ground` |
| `LANDED_STATE_TAKEOFF` (2) | `taking_off` |
| `LANDED_STATE_IN_AIR` (3) | `airborne` |
| `LANDED_STATE_LANDING` (4) | `landing` |
| 其余 / 未知 (0) | `null` |

`in_air` / `landed` **仍必须发**（v2.0 兼容，v3.0 才会精简），但 Hub 与网页优先显示 `flight_phase`。约束：`ground` 时 `in_air` 不得为 `true`，`airborne` 时 `landed` 不得为 `true`，`connected=false` 时必须为 `null`。

### 9.3 给 `goto` 声明高度包络

```json
"goto": { "frames": ["wgs84"], "max_distance_m": 500.0, "max_speed_m_s": 5.0,
          "acceptance_radius_m": 1.0, "relative_altitude_m": { "min": 1.0, "max": 50.0 } }
```

不声明时，操作端可以下发 0.01 m（触地）或 500 m（超高）的航点。声明后 **Hub 与 agent 双重门禁**：发出前拒绝，执行前再查一次，都回 `OUT_OF_RANGE`，绝不裁剪。

### 9.4 用 `--profile real` 验收

```bash
python3 sim_uav/tools/conformance.py --agent <IP>:8090 --drone-id px4-01 --profile real
```

`real` 只放宽两处等待：刹停判定 5 s（真机从 3 m/s 减速要 3.5–5 s）、所有声明的动作超时 ×1.5。**不改变任何判据**；也可以用 `--stop-timeout` / `--timeout-scale` 单独覆盖。

### 9.5 云台这类并行载荷走 `x-`

不要塞进 `state.task`——那是**独占运动任务**的槽位（B419）。用 `x-` 命名空间独立上报：

```json
"capabilities": { "abort": {}, "x-gimbal": { "timeout_ms": 5000 } },
"reports": ["facts", "pose", "x-gimbal"]
```

- 动作：`command{action:"x-gimbal-tilt", kind:"discrete", params:{...}}`，照常 `ack` / `result`；
- 事件：`event.code` 用大写下划线形式，如 `x-GIMBAL_LOCKED`；
- 状态：`state.x-gimbal`。

未声明的 `x-` 动作必须回 `result{rejected, UNSUPPORTED_ACTION}`，**不是** `BAD_MESSAGE`、更不能静默丢包（B704）。

---

## 10. 明确不归合同管

- 飞控模式（OFFBOARD/POSCTRL/GUIDED…）怎么切换
- 自动返航、地理围栏、避障、航线规划
- 云台、相机、RTK 载荷
- 认证与加密（见 [PUBLIC_EDGE.md](./PUBLIC_EDGE.md)）
- 维护类操作（重启、固件升级）：走带外通道
