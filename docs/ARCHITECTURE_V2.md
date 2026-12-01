# V2 架构提案：把无人机抽象成"能力 + 任务 + 事件"

状态：**提案，未实现**。目标读者：维护 `drone_server`、`drone_ws`、`sim_uav` 的人。

> **线上合同的形状以 [协议 v2 构思](./PROTOCOL_V2_CONCEPT.md) 为准**。本文讲"代码怎么拆"，那份讲"线上跑什么"。二者冲突时以后者为准（已修正两处：取消 `command_progress` 报文，消息收敛为 12 种）。

---

## 1. 为什么现在要动手术

V1 是"能用"的：窗口、租约、去重三件事做对了，闭环 20 项全过。但有七个反复咬人的地方，都是结构性的，不是补丁能解决的。

| # | 症状 | 证据（本仓库里真实发生过的） |
|---|---|---|
| 1 | **加/改一个功能要动四处**：schema、fixtures、行为验收、两端实现 | heading_deg 改一次，动了 6 个文件 + 3 个测试文件 |
| 2 | **命令只有一种生命周期**（提交 → 8 s 内出结果） | reboot 被迫换 session、清 pending；goto 这类几十秒的动作完全放不进去 |
| 3 | **能力与限值是两套平行结构，必须手工保持一致** | schema 里有"能力与限值不一致就拒绝"的补丁规则；客户端的按钮显隐要同时读两处 |
| 4 | **没有事件通道** | "起飞完成""到达""降落完成"只能靠轮询状态去猜；地图没航向时只能由位移反推 |
| 5 | **状态散在三处**（vehicle_state / telemetry / battery），各有一套采样戳规则 | 客户端要合并三条流；heading 该放哪一度成为争论 |
| 6 | **三份校验器各写一遍**（Hub 用 jsonschema、真实 agent 手写、模拟机手写） | 我们修过两次漂移：`1.0` 是否算整数、带 reboot 的 hello 被判非法 |
| 7 | **模拟机和真实 agent 没有共享代码** | 时序逻辑在两边各实现一次，只能靠 fixtures 事后对齐 |

## 2. 无人机到底"有什么"

先把领域模型摊开。任何 agent 都只有这几类东西，协议只是给它们起名字。

| 类别 | 内容 | V1 现状 |
|---|---|---|
| **身份** | drone_id、session、机型、固件版本、序列号 | 只有 drone_id/session/vehicle |
| **能力** | 会做什么：arm、takeoff、land、速度、goto、返航、云台、探照灯……**每项自带限值** | capabilities 与 limits 分离，且限值只有两项 |
| **飞行事实** | connected、armed、in_air、landed、mode、failsafe、armable、health | 有，缺"哪类告警" |
| **测量** | 位置、速度、姿态、航向、GPS 质量、电池、链路、温度 | 有位置/速度/航向/GPS/电池，缺质量与链路 |
| **参考点** | Home、起飞面、ENU 原点 | 完全没有（相对高度靠约定） |
| **控制权** | lease、operator、接收窗口 | ✓ 完整 |
| **动作与任务** | 瞬时动作；长时间任务（goto、航线、自动降落） | 只有瞬时动作 |
| **事件** | 状态迁移、告警、任务节点 | 完全没有 |
| **配置** | 限值、failsafe 策略、地理围栏 | 只有 hello.limits |
| **维护** | 重启、固件、参数 | 已移出协议（上轮决定） |
| **载荷** | 相机、云台、RTK | 不做（另一条通道） |

## 3. 设计原则

1. **一份合同，一份代码**。协议层只写一次，Hub / 真实 agent / 模拟机共享，不再各写一遍校验器。
2. **能力即数据**。capability 与它的限值是一体的；客户端按它渲染，服务端按它校验，不存在"声明了但没限值"。
3. **两种命令生命周期**：瞬时（discrete）与任务（task），共用 id 空间与同一套租约/窗口/去重。
4. **状态是流，事件是边**。高频状态持续覆盖，低频事件只发一次；UI 不再靠猜。
5. **模拟机是标准**。它跑的就是参考行为；别人靠"跑同一套 conformance 全绿"来证明对齐。
6. **渐进演进**。每个阶段都能单独合入、单独回退；不追求一次改完。

## 4. 目标架构

```
drone_contract/            唯一合同
  ├── schema/*.json        消息结构（生成 validator，不再手写）
  ├── fixtures/*.json      合法/非法向量
  └── behavior.md          时序与故障规则

drone_core/                stdlib-only 运行时（无 ROS、无第三方）
  ├── codec.py             编解码 + 生成的校验
  ├── authority.py         窗口 / 租约 / 去重
  ├── lifecycle.py         瞬时命令 + 任务状态机
  ├── telemetry.py         采样戳、新鲜度、分组
  └── adapter.py           VehicleAdapter 抽象接口

sim_uav/   = drone_core + SimAdapter（物理模型）      ← 参考实现
drone_ws/  = drone_core + Px4Adapter（ROS/MAVSDK）    ← 实机
drone_server/ = drone_core + Hub 状态与网页            ← 服务端
```

**关键变化**：`drone_core` 是三端共享的**同一个包**（stdlib-only，Python 3.8+）。模拟机和实机的差别被压到 `VehicleAdapter` 的 8 个方法里：

```python
class VehicleAdapter(Protocol):
    def snapshot(self) -> VehicleSnapshot: ...      # 事实 + 测量 + 新鲜度
    def arm(self) -> None: ...
    def disarm(self) -> None: ...
    def takeoff(self, altitude_m: float) -> Task: ...
    def land(self) -> Task: ...
    def go(self, target: GeoPoint | EnuPoint, speed: float) -> Task: ...
    def velocity(self, body: BodyVelocity) -> None: ...
    def abort(self) -> None: ...                     # 立即停止当前任务
```

## 5. 合同 v2 长什么样

消息从 14 种收敛成 **6 个族**。信封仍然是 7 个字段（这个设计是对的，保留）。

| 族 | 消息 | 方向 | 说明 |
|---|---|---|---|
| 生命周期 | `hello` / `bye` | agent→Hub | hello 携带**能力描述符**（含限值） |
| 授权 | `window` / `heartbeat` / `authority` | 双向 | window 单向；heartbeat 双向；authority 取代 acquire/release |
| 命令 | `command` / `command_ack` / `command_progress` / `command_result` | 双向 | 瞬时与任务共用；progress 仅任务 |
| 状态 | `state` | agent→Hub | 按组上报（facts / pose / battery / link），替代三条消息 |
| 事件 | `event` | agent→Hub | 状态迁移、告警、任务节点 |
| 错误 | `error` | 双向 | 保持 |

### 5.1 hello：能力即数据

```json
{
  "version": 2, "type": "hello", "drone_id": "sim-drone-01", "session_id": "…",
  "sequence": 1, "timestamp_ms": 1796129000000,
  "data": {
    "role": "vehicle_agent",
    "vehicle": {"model": "SimUAV", "firmware": "sim-2.0.0", "serial": "SIM-0001"},
    "hostname": "sim-uav-01",
    "capabilities": {
      "arm": {},
      "takeoff": {"min_altitude_m": 0.5, "max_altitude_m": 20.0},
      "velocity_body": {"max_forward_m_s": 3.0, "max_right_m_s": 3.0,
                        "max_up_m_s": 1.0, "max_yaw_rate_rad_s": 1.5},
      "goto": {"max_distance_m": 500, "max_speed_m_s": 5, "acceptance_radius_m": 1.0}
    }
  }
}
```

一个对象取代了原来的 `capabilities[]` + `limits{}` 两份结构，**"声明了却没限值"这类不一致在结构上不再可能**。新能力 = 加一个键；老客户端忽略不认识的键，新客户端按 `capabilities` 渲染按钮。

### 5.2 命令：两种生命周期，一个形状

```json
// 瞬时：takeoff（结果必然很快）
{"type":"command","data":{"id":"c-1","kind":"discrete","action":"takeoff",
  "params":{"relative_altitude_m":2.0},"window_id":"…","lease_id":"…"}}

// 任务：goto（几十秒，需要进度）
{"type":"command","data":{"id":"c-2","kind":"task","action":"goto",
  "params":{"latitude_deg":32.041,"longitude_deg":118.781,"relative_altitude_m":5.0,
            "speed_m_s":2.0},"window_id":"…","lease_id":"…"}}
```

对应的回包：

```json
{"type":"command_ack",    "data":{"id":"c-2"}}
{"type":"command_progress","data":{"id":"c-2","phase":"climbing","percent":15}}
{"type":"command_progress","data":{"id":"c-2","phase":"enroute","percent":62}}
{"type":"command_result", "data":{"id":"c-2","status":"accepted","code":"ACCEPTED","message":"arrived"}}
```

规则：

- `command` 的 `id` 是**客户端生成**的字符串（取代原来的序列号关联），去重键变成 `drone_id + session + id`，仍然比较整个请求对象。
- `kind=discrete`：`ack` 后 8 s 内必须给最终 `result`（沿用现值）。
- `kind=task`：`ack` 表示"已受理"，`result` 只在**终态**（成功/失败/取消）发；期间必须每 ≤2 s 发一次 `progress`，否则 Hub 判 `TASK_STALE` 并提示操作者。
- 任务**可以被新命令抢占**：发一个 `abort`（`kind=discrete, action=abort`）或任何新的运动命令；被抢占的任务回 `status:unknown`，不再动。
- 窗口/租约规则不变：任务执行期间不续租仍然会让 agent 归零并中止任务（3 s 无心跳）。

### 5.3 状态：一条消息、四个组

```json
{"type":"state","data":{
  "sample_timestamp_ms": 1796129000123, "sample_age_ms": 0,
  "facts":   {"connected":true,"armed":true,"in_air":true,"landed":false,
              "mode":"OFFBOARD","failsafe":false,"armable":false,
              "relative_altitude_m":2.0},
  "pose":    {"heading_deg":137.5,
              "position_enu_m":{"east":0.4,"north":0.9,"up":2.0},
              "velocity_enu_m_s":{"east":0.0,"north":1.0,"up":0.0}},
  "battery": {"remaining_percent":99.2,"voltage_v":16.7,"current_a":3.4},
  "gps":     {"latitude_deg":32.04,"longitude_deg":118.78,"absolute_altitude_m":14.0,
              "fix_type":3,"satellites":14,"hdop":0.8},
  "home":    {"latitude_deg":32.04,"longitude_deg":118.78,"altitude_m":12.0}
}}
```

- 10 Hz 上限；每组独立 `age`（放组内），没变化的组可以省略。
- 取代 `vehicle_state` / `telemetry` / `battery` 三条消息 → 客户端不再合并三条流，Hub 也不再维护三份快照。
- 新增 **home**、**gps.fix_type/satellites/hdop**、**link**（RSSI/丢包/延迟，可选）。

### 5.4 事件：状态是流，事件是边

```json
{"type":"event","data":{
  "id":"e-7","severity":"info","code":"TAKEOFF_COMPLETED",
  "at_ms":1796129000456,"detail":{"altitude_m":2.0}}}
```

首批事件码：`TAKEOFF_STARTED/COMPLETED`、`LANDING_STARTED/COMPLETED`、`TASK_STARTED/ARRIVED/TIMEOUT/CANCELLED`、`LOW_BATTERY`、`FAILSAFE_ENGAGED`、`GPS_DEGRADED`、`LINK_LOST/RESTORED`。

UI 用事件写日志/弹提示，用状态画表盘——不再需要用"上一次高度"推断"是不是起飞完了"。

## 6. 命令生命周期与抢占

```
        ┌────────── ack ──────────┐
command ─┤                         ├─→ discrete: result（≤8 s）
        └─ accepted ─→ progress* ─┴─→ task: 终态 result
                          │
        新命令 / abort ───┴──→ 旧任务：unknown + 停止
```

不变的部分：所有命令仍要求有效窗口、holder/lease，仍走去重，仍受"每机同时一个普通动作"约束（任务占一个槽）。变的只是"结果什么时候来"。

## 7. sim_uav 作为参考标准

**定义**：`sim_uav` 不只是测试工具，它是**参考实现**。判断一个 agent 是否合规，不看它自称，看它能不能跑过同一套 conformance。

```
sim_uav/
  dronesim/            # 参考实现（= drone_core + SimAdapter）
  tools/
    conformance.py     # 对任意 UDP agent 跑：注册 → 授权 → 6 类命令 → 状态/事件校验
    scenarios/*.yaml   # 场景：起飞到 2 m、goto 往返、被抢占、租约超时、看门狗
```

对齐步骤（新同事/新机型接入，一天内）：

1. 实现 `VehicleAdapter` 的 8 个方法（约 200 行 ROS/MAVSDK 胶水）。
2. `import drone_core`，把协议逻辑全部交出去。
3. `python sim_uav/tools/conformance.py --agent 192.168.1.20:8090 --drone-id px4-01`
4. 全绿 → 在 `docs/COMPATIBILITY.md` 的能力矩阵里加一行。

矩阵长这样：

| agent | arm | takeoff | land | velocity | goto | 事件 | conformance |
|---|---|---|---|---|---|---|---|
| sim_uav | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | 24/24 |
| drone_ws (PX4) | ✓ | ✓ | ✓ | ✓ | 计划中 | 计划中 | — |

## 8. 迁移路线（每步可独立合入）

| 阶段 | 内容 | 动 wire？ | 工作量 | 价值 |
|---|---|---|---|---|
| **P0** | 抽出 `drone_core`（contract/state/actions 搬进去），三端改为 import；Hub 的 validator 也用它 | 否 | 1–2 天 | 消除三份校验器；为后面所有步骤铺路 |
| **P1** | hello 改成能力描述符；`capabilities`+`limits` 合并 | **是（v2）** | 1–2 天 | 加能力不再改两处；顺带解掉 maxItems=8 的硬限制 |
| **P2** | `command` 统一 + `progress` + `abort`；`event` 通道 | **是（v2）** | 2–3 天 | goto/航线有地方放；UI 不再猜 |
| **P3** | `state` 合并三组 + home/gps 质量/link | **是（v2）** | 1 天 | 客户端代码减半；地图能画 Home |
| **P4** | conformance 场景化 + 兼容矩阵 + 文档重写 | 否 | 1 天 | "对齐 sim" 有可执行的判据 |

P0 可以立刻做且不动协议；P1–P3 是 v2 的断代改动，之后再补 P4。合计约一周（单人），每阶段结束都能跑闭环。

**版本策略**：v2 是断代。三端都在我们手里，不需要双栈；v1 文档标为历史，`drone_server` 不再解析 v1 报文（合同禁止"按字段猜格式"）。若将来有第三方 v1 设备，再单独做兼容网关，而不是污染 v2。

## 9. 明确不做

- 地理围栏、返航策略、航线规划算法（属于上层应用，用 goto 序列组合即可）。
- 云台/相机/RTK 载荷协议（另一条通道，等有真实需求）。
- 多机协同编排（Hub 侧逻辑，协议同一套 session/lease 已够用）。
- 认证与加密（仍留给公网 Edge 通道）。
- 具体路径规划/避障（YOPO 之类是上层消费者，不是协议的一部分）。

## 10. 需要你拍板的四件事

1. **直接切 v2，还是 v1/v2 双栈一段时间？** 我建议直接切（三端都我们控制，双栈成本 > 收益）。
2. **`state` 合并成一条消息 vs 保留三条？** 合并能砍掉客户端一半代码，但改动面大；也可以先合并 facts+pose，battery 单独。
3. **任务失败后的行为由谁定？** 协议只表达"失败原因"，我建议 agent 统一为：悬停并保持到租约到期/被接管（不做自动返航）。
4. **事件要不要在 Hub 侧持久化？** 建议只做环形缓冲（最近 200 条）供网页展示，不做数据库。
