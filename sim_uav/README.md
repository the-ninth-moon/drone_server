# sim_uav — 无人机侧参考实现（UDP Control Protocol v2.1）

**不依赖 ROS、不依赖 PX4、无第三方库**（只用标准库）。它把自己当成一台真实的机载
电脑：上报状态、接受控制、自己跑一个简单但自洽的物理模型，所以地图上能看到它在动、
经纬度会变、航向会转、电池会掉。

它的定位不是"测试工具"，而是**参考实现**：合同有歧义时以它为准，然后修合同
（`../docs/UDP Control Protocol v2.0.md` §14，文件名保留 v2.0 指代线路代际，内容为 v2.1）。

> 第一次接触这份协议，先看 [协议图解](../docs/protocol/V2%20协议图解.html)：拓扑、时序、窗口与租约、`flight_phase` 交互演示以及和 ROS 1 PX4 的实战对照都在里面。

```
浏览器 ──WS──> drone_server (Hub v2.1) ──UDP v2.1──> sim_uav (内置参考 agent)
                                                       ├── 窗口 / 租约 / 去重
                                                       ├── goto 任务机 + 高度包络
                                                       └── 点质量物理 -> ENU/经纬度/flight_phase
```

运行环境：**Python 3.8+**。

## 快速开始

**A. 连真 Hub 看飞行**（两个终端）

```bash
# 终端 1：Hub（在 drone_server/ 根目录）—— 网页 8080，agent UDP 8081
./scripts/run_hub.sh

# 终端 2：模拟无人机（在 drone_server/sim_uav/ 目录）
cd sim_uav && python3 -m sim_uav --hub-host 127.0.0.1 --hub-port 8081
```

打开 `http://<Hub-IP>:8080/`：下拉框里会出现 `sim-drone-01`。取得控制权 → 解锁 → 起飞 →
稳定 0.5 s 后进入速度控制（摇杆）或直接填 GOTO 目标点。网页右侧能看到航向、轨迹、任务进度。

**B. 只做契约验收**（不启动 Hub，`conformance.py` 自己当假 Hub）

```bash
# 终端 1
python3 tools/conformance.py --agent 127.0.0.1:8090 --listen 127.0.0.1:8081
# 终端 2
python3 -m sim_uav --hub-host 127.0.0.1 --hub-port 8081 --local-port 8090
```

`conformance.py` 只依赖标准库和共享的 `sim_uav/contract.py`，**不 import agent 内部
实现**，所以第三方把自己的 agent 配成指向它就能自证对齐：

```bash
python3 tools/conformance.py --agent 192.168.1.20:8090 --drone-id px4-01 --listen 0.0.0.0:8081
```

## 命令行

```bash
python -m sim_uav [选项]

--config PATH         JSON 配置（见 config.example.json）
--drone-id ID         车辆标识，默认 sim-drone-01（小写、`[a-z0-9._-]`）
--hub-host HOST       Hub 地址，默认 127.0.0.1
--hub-port PORT       Hub UDP 端口，默认 8081
--local-port PORT     本机 UDP 端口，默认 8090（0 = 随机端口）
--lat/--lon/--alt     Home 经纬度与绝对高度（决定地图位置）
--loss FRACTION       双向随机丢包（0..1），默认 0
--latency-ms MS       双向延迟 ±25%，默认 0
--seed N              弱网随机种子，让丢包序列可复现
--no-events           关闭事件流（仍遵守"状态可推导"）
--log-level LEVEL     DEBUG/INFO/WARNING/ERROR
--quiet               关闭 1 Hz 状态行
```

示例：把飞机放在北京、连另一台电脑的 Hub，并模拟 5% 丢包 80 ms 延迟：

```bash
python3 -m sim_uav --lat 39.9042 --lon 116.4074 --hub-host 192.168.1.10 \
                   --loss 0.05 --latency-ms 80 --seed 7
```

**v2.1 可选配置**（不写就是 v2.0 行为，`config.example.json` 里有例子）：

```json
"action_timeout_ms": { "takeoff": 30000, "land": 30000 },
"goto_min_altitude_m": 0.5,
"goto_max_altitude_m": 120.0
```

`action_timeout_ms` 会写进 `hello.capabilities.<action>.timeout_ms`，Hub 必须按它等待（B418）；两个高度值写进 `capabilities.goto.relative_altitude_m`，越界的 `goto` 由 Hub 与 agent 双重拒绝。

**固定 8090 的原因**：Hub 用"源地址 + session"识别一台机。固定端口让"Ctrl-C 再
启动"看起来是同一台机换了新 session（Hub 失效旧租约，控制权要重新取得）；随机端口
会让重启瞬间像第二台同 `drone_id` 的机，Hub 按 B104 判身份冲突并拒绝授权。

## 物理模型

点质量 + 一阶速度响应（τ = 0.25 s）。目的是让**可观测状态与它接受的命令自洽**，不是
替代飞行动力学。

| 项 | 行为 |
|---|---|
| 位置 | ENU；Home 由配置给出，`north/111320`、`east/(111320·cos φ)` 换成经纬度 |
| 航向 | 自北顺时针；前向单位向量 `(sin φ, cos φ)`；上报 `[0,360)` |
| 速度 | 机体系 FRD，每轴按 `capabilities.velocity` 截断，τ 秒一阶跟随 |
| 起飞 | `AUTO_TAKEOFF` 以 `climb_rate` 爬到请求高度转 `HOLD`，此时才回 `result` |
| 降落 | `AUTO_LAND` 以 `descent_rate` 下降；触地后 `landed/in_air/armed` 一致更新 |
| goto | 比例制导：速度 = `min(max_speed, 1.2·距离)`，高度单轴 P；半径内判到达 |
| 电池 | 电流 = 3 A + 10 A·速度（未解锁 0.6 A），按 mAh 积分，电压 13.2–16.8 V（4S） |
| 状态机 | `STANDBY → HOLD → AUTO_TAKEOFF → HOLD → GOTO/OFFBOARD → HOLD → AUTO_LAND` |

`facts.control.ready` 是**开通道的闸门**：已解锁、已离地、无 failsafe、竖直速度
|v| ≤ 0.35 m/s 持续 500 ms。通道开着时它恒为 `true`，否则 `state` 会违反自己的
"active 必须有 ready" 规则。

## 合同覆盖

协议正文：[`UDP Control Protocol v2.0.md`](../docs/UDP%20Control%20Protocol%20v2.0.md)；
机器可读部分：[`protocol/v2/`](../docs/protocol/v2/README.md)。

| 合同条款 | 实现位置 |
|---|---|
| §4 信封、1200 B、嵌套 16、重复键/NaN/非法 UTF-8 | `contract.decode` |
| §5 12 种报文、全部枚举与范围、`kind`↔`action` 强绑 | `contract.check_schema` |
| §5 跨字段规则（age 上限、disconnected 全 null、status↔code） | `contract.check_semantics` |
| B101–B108 会话：hello 1 Hz 到第一次心跳、3 s 静默后重新 hello | `agent._emit_due` |
| B201–B207 窗口：10 Hz 签发、300 ms 时窗、**期内可复用**、心跳窗口过期不丢租约 | `authority.WindowBook` |
| B301–B307 租约：grant 立即取代、心跳续期、到期归零悬停 | `authority.LeaseBook` + `agent._watch_lease` |
| B401–B403 去重：`session+id`、同键同内容重放、16 条保留额度 | `authority.DedupCache` |
| B404–B407 ack 只表示受理、拒绝不发 ack、8 s 必须给结果 | `agent._accept/_reject/_finish` |
| B408–B417 抢占、通道互斥、参数超限不裁剪 | `agent._do_command/_precheck` |
| **B418**（v2.1）离散动作按 `capabilities.<action>.timeout_ms` 计时 | `config.action_timeout_s` + `agent._update_pending` |
| **B419**（v2.1）`state.task` 只放独占运动任务 | `agent.task`（单一槽位） |
| v2.1 `facts.flight_phase` 四态 | `state.StateBuilder._flight_phase` |
| v2.1 `goto.relative_altitude_m` 高度包络 | `agent._precheck`（`OUT_OF_RANGE`，不裁剪） |
| v2.1 `x-` 动作/事件/上报组 | `contract`（正则）+ `agent._do_command` |
| B501–B509 状态六组、每组 age、超限省略、未知即 null、室内无定位 | `state.StateBuilder` |
| B601–B604 事件只发一次、不得是唯一信息源 | `agent._emit_event` |
| B701–B706 防乒乓：收到 error 永不回 error、未知类型静默丢弃 | `agent.handle_datagram/_on_invalid` |
| B801–B804 乱序/重复容忍、样本过期归零 | `authority.WindowBook` + `agent._watch_velocity` |

## 测试

```bash
cd sim_uav
python -m unittest discover -s tests -t .
```

| 文件 | 覆盖 |
|---|---|
| `test_contract_fixtures.py` | 拿 Hub 的 **249 条权威向量**逐条比对（判定 + 失败层），外加 schema 枚举同源检查 |
| `test_conformance_e2e.py` | 真实 UDP 跑 **12 个 L2 场景**（黑盒假 Hub） |
| `test_v21_features.py` | v2.1：`timeout_ms` 声明与生效、goto 高度包络、`flight_phase`、未声明 `x-` 动作 |
| `test_weak_network.py` | B207 陈旧窗口心跳、B404 四次重传只执行一次、B802 静默归零、20% 丢包存活 |
| `test_agent.py` | 假时钟驱动：ack/result、去重、冲突、租约、窗口、防乒乓、速率限制 |
| `test_authority.py` | 窗口时窗复用、租约不可复活、去重缓存淘汰与保留额度 |
| `test_tasks.py` | wgs84/enu 解析、到达收敛、进度单调、取消、超时 |
| `test_physics.py` | 起飞/降落剖面、航向回绕、限幅、悬停归零、ENU↔GPS 往返 |
| `test_state.py` | 组必发/可省、age 上限、静态 home、室内无定位、断连全 null |

## 目录

```
sim_uav/
├── sim_uav/
│   ├── contract.py     # v2 唯一可执行真相（三层校验，无依赖，Hub 将复用同一份）
│   ├── authority.py    # 窗口 / 租约 / 去重缓存（纯逻辑，注入时钟）
│   ├── tasks.py        # goto 任务机 + 比例制导 + 进度
│   ├── physics.py      # 点质量运动学、起飞降落、电池、ENU↔GPS
│   ├── state.py        # 六组状态与 age
│   ├── agent.py        # 报文 → 状态机（唯一有协议语义的地方）
│   ├── runtime.py      # asyncio UDP + 确定性弱网
│   ├── config.py       # JSON 配置与合同级校验
│   └── __main__.py     # CLI
├── tools/
│   └── conformance.py      # 黑盒假 Hub，12 个 L2 场景（第三方与 ROS 1 PX4 可直接拿去用）
└── tests/
```

## 与 v1 的关系

`v1.1` 的 tag 保留在仓库历史里（`git checkout v1.1`）。v2 是断代：报文、能力表达、状态分组都变了，**不兼容 v1**；旧的 v1 遗留工具已从主线工作树移除。`hub/` 与 `sim_uav/` 同处一个仓库并共享同一份 `contract.py`。

## 安全边界

和协议一致：可信局域网 profile，**没有认证与加密**，同网段的人可以伪造报文。三个防线
是源地址过滤、300 ms 窗口、独占租约。不要把它暴露到公网。模拟器不会让任何真实飞机
起飞——它只在自己的内存里积分位置。
