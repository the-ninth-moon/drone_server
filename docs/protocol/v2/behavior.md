# UDP Control Protocol v2.1 — 行为规则

本文是 v2.1 合同的**第二半**。`message.schema.json` 只管"报文长什么样"，本文管"报文之间按什么顺序、在什么时限内、出故障时怎么办"。schema 无法表达的一切规则都在这里，每条都有稳定 ID（`B` 编号），一致性验收脚本按 ID 引用。

规范性语言：**必须 / 禁止**是强制要求；**建议**是实现自由。凡是没能写成可自动判定的规则，都不许进本文。

角色简写：**A** = vehicle agent，**H** = control hub。

---

## 0. 术语

| 词 | 含义 |
|---|---|
| 会话（session） | 一次 agent 进程生命周期，由 `session_id`（uuid4）标识；重启必然换新 |
| 窗口（window） | A 发出的、有时限的"我愿意在这个时间窗内接受命令"声明 |
| 租约（lease） | H 授予某个操作者的独占控制权，由 `lease_id` 标识，靠心跳续期 |
| 请求（request） | 带 `id` 且需要 `ack`/`result` 的报文：`command`、`authority` |
| 采样（sample） | 无 `id`、不确认、可丢的报文：`velocity`、`state`、`event`、`window` |
| 占用型命令 | `takeoff`、`land`、`velocity(op=start)`、`goto` —— 同一时刻只能有一个 |
| 到期（expire） | 计时器归零；所有时限都用**接收端本地单调时钟**，禁止用 `timestamp_ms` 判断 |

---

## 1. 会话（B1xx）

- **B101** A 启动后必须立即发 `hello`，序列号从 1 开始；在收到第一个 `target_session_id` 指向本会话的 `heartbeat` 之前，必须每 1 s 重发一次（序列号递增，内容不变）。
- **B102** H 收到通过校验的 `hello` 后必须 1 s 内发出首个 `heartbeat`，之后每 1 s 一次，直到会话失效。
- **B103** H 首次见到某 `drone_id` 的新 `session_id` 时，必须：失效旧会话的租约、丢弃旧会话所有未完成请求、把旧会话的缓存结果永久作废。禁止把旧会话的请求转发给新会话。
- **B104** 同一 `drone_id` 的两个会话同时活跃（3 s 内都发过合法报文）时，H 必须标记**身份冲突**：拒绝对两者授权，直到其中之一静默 3 s。禁止自动挑选"较新的那个"。
- **B105** H 连续 3 s 未收到该会话任何通过校验的报文，必须判**离线**：禁止新命令，租约失效。
- **B106** A 正常退出必须发 `bye`；H 收到 `bye` 立即判离线，不等 3 s 超时。
- **B107** A 重启（含崩溃重启）必须生成新的 `session_id`。禁止复用旧 `session_id`。
- **B108** 报文 `sequence` 只用于诊断与去重辅助：H 禁止因为序列号跳变而丢弃合法报文。

---

## 2. 窗口（B2xx）

- **B201** A 必须每 `timing.window_period_ms` 发一个新的 `window`，其 `window_id` 不得与上一个相同；`valid_for_ms` 后该窗口作废。
- **B202** `window_id` 是**时间窗标识，不是一次性令牌**。在 `valid_for_ms` 有效期内，允许任意多条报文（连续的 `velocity`、并发的 `command`、`authority`）复用同一个 `window_id`。请求级幂等完全由 `session_id + id` 保证，与窗口无关。
- **B203** H 发出的**请求**（`command`、`authority`）若引用的窗口已过期或未知，A 必须拒绝（`WINDOW_EXPIRED`），且**不得产生任何状态变化**——不执行、不改标志、不动电机。对**采样**（`velocity`）则静默丢弃、不执行、不发 `error`（它没有 `result` 可回）。
- **B204** 窗口有效性必须用接收端本地单调时钟计算；禁止用 `timestamp_ms` 差值。
- **B205** H 必须在 `heartbeat` 里回带它**最近收到的** `window_id`；这是 A 判断"回程链路通"的唯一依据。
- **B206** 在收到第一个 `window` 之前，H 禁止发送任何需要 `window_id` 的报文（`heartbeat` 允许 `window_id: null`）。
- **B207** `heartbeat` 里的 `window_id` 可能已经过期（H 发出时窗口还有效，到达时已轮换）。A **禁止**因此判定租约失效、拒绝心跳或中断任务——这个字段只用来证明回程链路通。

---

## 3. 租约（B3xx）

- **B301** `authority{op:"grant"}` **立即取代**现有租约：新的 `lease_id` 生效，旧持有者之后的任何请求一律 `LEASE_INVALID`。H 是唯一裁判，A 不做仲裁、不排队。
- **B302** 租约靠 `heartbeat` 续期：`lease_ttl_ms` 内没有任何带当前 `lease_id` 的 `heartbeat`，租约必须到期。
- **B303** 租约到期或被撤销时，A 必须按顺序：
  1. **100 ms 内**把速度指令归零（若速度通道开着）；
  2. 保持悬停——**禁止**自动降落、禁止自动返航；
  3. 发 `event{AUTHORITY_LOST}`；
  4. `state.facts.control.active = false`。
- **B304** 未持有租约时的请求：无租约 → `LEASE_NOT_HELD`；持有但不是当前 `lease_id` → `LEASE_INVALID`。
- **B305** `authority{op:"revoke"}` 立即清租约并执行 B303（无须等到期）。
- **B306** H 重启必须重新 `grant`；旧 `lease_id` 一律失效。
- **B307** 同一时刻至多一个有效租约。A 禁止并行接受两个 `lease_id`。

---

## 4. 命令与任务（B4xx）

- **B401** 去重键 = 发送方 `session_id` + `data.id`。同键**同内容**重发 → 必须返回缓存过的 `ack`（若已发过）与 `result`（若已产生），**禁止重复执行**。
- **B402** 同键**不同内容** → `REQUEST_CONFLICT`，禁止执行。
- **B403** 去重缓存必须保留 ≥256 条且 ≥60 s；其中至少 16 条额度预留给 `abort` / `land` / `velocity(stop)`，不得被普通命令挤占。
- **B404** H 在未收到 `ack` 或 `result` 前，必须每 75 ms 重发同一报文，最多 4 次；仍未收到则停止重发，改为等待 `result`（discrete 至该动作声明的 `timeout_ms`，默认 8 s，见 B418）。
- **B405** `kind=discrete` 的 `result` 必须在 `ack` 后 **该动作声明的 `timeout_ms`** 内到达（未声明 `capabilities.<action>.timeout_ms` 时默认 `8000 ms`，见 B418）；超时后 H 必须把它记为 `RESULT_UNKNOWN`（本地判断），并**禁止**用新序列号自动重试。
- **B406** A 自己在**该动作声明的 `timeout_ms`** 内（默认 `8000 ms`）无法判定结果时，也必须回 `result{status:"unknown", code:"RESULT_UNKNOWN"}`。禁止沉默——沉默比"未知"更危险。
- **B407** `ack` 只表示"已受理，别重传"。**拒绝不发 ack**，直接发 `result{status:"rejected"}`；H 收到 `result` 即视为已确认，停止重传。
- **B408** 同一时刻只允许一个占用型命令。占用型 = `takeoff`、`land`、`velocity(op=start)`、`goto`。`arm`/`disarm` 不算占用型。
- **B409** **抢占**：运动类命令（`takeoff`、`land`、`velocity(op=start)`、`goto`、`abort`）到达时，若存在运行中的任务，A 必须先让旧任务以 `result{status:"cancelled", code:"TASK_PREEMPTED"}` 收尾，再执行新命令。新命令不得因"忙"被拒。
- **B410** 例外：`arm` / `disarm` 到达时若有任务运行 → `BUSY`，**不抢占**。
- **B411** `abort` 无参数且幂等：有任务则取消（`cancelled`）；速度通道开着则关闭；两者都没有 → `already_satisfied`。
- **B412** `takeoff`、`land`、`goto` 开始执行时，A 必须自动关闭速度通道（`control.active = false`）。
- **B413** `velocity(op=start)` 必须抢占并取消当前运行中的任务（按 B409 收尾），然后打开速度通道（`control.active = true`）。
- **B414** 任务运行期间，A 必须每 ≤2 s 更新 `state.task`。H 超过 2 s 未见有效 `state.task` → 标"进度未知"，**不得**因此中止任务。
- **B415** 任务无论以成功、失败还是取消结束，都必须发 `result`。
- **B416** `goto` 的到达判据：水平距离 ≤ `capabilities.goto.acceptance_radius_m`，且高度误差 ≤ 同一半径。
- **B417** 参数超限（超过 `capabilities` 声明的限值）必须整条拒绝，**禁止**静默裁剪后执行。报错通道按报文种类区分：
  - `command` / `authority`（有 `id`）→ `result{status:"rejected", code:"OUT_OF_RANGE"}`；
  - `velocity`（采样，无 `id`）→ 丢弃整条 + 发限频 `error{OUT_OF_RANGE}`（同一 `code` ≤1 条/秒），**不得**因为"没有 result 可回"就改成裁剪执行。
- **B418**（v2.1）A 可以在 `hello.capabilities.<discrete_action>` 中声明可选字段 `timeout_ms`（整数，`1000–120000`，未声明时默认 `8000 ms`）。声明后该动作的 B405（H 等待 `result` 的上限）与 B406（A 最晚返回 `RESULT_UNKNOWN` 的时限）都以该值为准；**H 必须按 A 声明的值执行，禁止用硬编码 8 s 覆盖**。`goto` 是任务，不走离散超时，仍由 B414 监控 `state.task`。典型值：`takeoff` / `land` 在真机上声明 `30000`。
- **B419**（v2.1）`state.task` 只表示当前**独占运动任务**，同一时刻至多一个。云台、相机、抛投等可并行的载荷**不得**复用 `state.task`；应通过 `hello.reports` 声明自定义扩展组（如 `x-gimbal`）并以 `state.x-gimbal` 独立上报。

---

## 5. 状态与新鲜度（B5xx）

- **B501** `state` 上限 10 Hz；`facts` 与 `pose` 必发。
- **B502** 各组的 `age_ms` 上限如下。超限时 A 必须**省略该组**，禁止上报陈旧数据冒充新鲜：

| 组 | 上限 | 超限后 H 的行为 |
|---|---|---|
| `facts` / `pose` / `gps` | 1000 ms | 该组不可用；`facts`/`pose` 不可用则禁止新命令 |
| `battery` | 5000 ms | 该组不可用 |
| `task` | 2000 ms | 标"进度未知"，任务不算失败 |
| `link` | 5000 ms | 该组不可用 |
| `home` | 不过期 | `age_ms` 必须为 `null`（静态参考点） |

- **B503** 任何无法确定的字段必须写 `null`。**禁止编造**、禁止沿用上一次的值、禁止用 `0` 顶替未知。
- **B504** `facts.connected = false` 时，`armed`/`in_air`/`landed`/`armable`/`failsafe`/`mode`/`relative_altitude_m` 必须全为 `null`，`control` 必须是 `{active:false, ready:false}`。
- **B505** H 收到某组缺失 → 该组立即视为不可用；客户端**禁止**沿用旧值渲染。整组写成 `null`（如 `"task": null`）不是"缺失"，是非法报文，按 B704 处理——`null` 只在字段级别表示"这个值未知"。
- **B506** H 连续 3 s 未收到 `state` → 按 B105 判离线。
- **B507** 定位不可用（室内、无星）时，`pose.position_enu_m` 与 `pose.velocity_enu_m_s` 允许为 `null`，但 `heading_deg` 字段必须存在（值可为 `null`）。接收方**禁止**因此判报文非法。
- **B508** A 必须声明它实际会发的组（`hello.reports`）；发了未声明的组是协议错误，H 应记日志并忽略该组。
- **B509** `state` 中的 `facts.control.active` 表示速度通道状态，必须与 `velocity` 是否被接受一致。通道关闭时收到 `velocity` → **静默丢弃并记日志**，不发 `error`、不发 `result`。理由：`velocity(stop)` 与在途采样必然在网络上交叉，回 error 只会制造噪声。租约缺失时的 `velocity` 同样静默丢弃（B304 的 `result` 只适用于请求）。

---

## 6. 事件（B6xx）

- **B601** 事件是**边**：只发一次，不重传、不确认、可丢。
- **B602** 硬规则：**任何事件都不得是唯一的信息来源**。事件传达的结论必须同时能从 `state` 推出，否则就是设计错误。
- **B603** H 建议保留最近 200 条事件用于展示；不要求持久化。
- **B604** 同一 `code` 在 1 s 内的重复事件应被 A 合并（例如持续 `GPS_DEGRADED` 只报一次）。每种劣化必须有配对的恢复事件：`LINK_LOST`↔`LINK_RESTORED`、`GPS_DEGRADED`↔`GPS_RESTORED`、`FAILSAFE_ENGAGED`↔`FAILSAFE_CLEARED`。恢复事件只在状态**真的**回到正常时发，禁止"超时即认为恢复"。

---

## 7. 错误与防乒乓（B7xx）

- **B701** 收到 `type == "error"` 的报文时，**任何情况下禁止回复 `error`**。禁止回任何报文。
- **B702** `version` 不符时，允许回**一次** `error{UNSUPPORTED_VERSION}` 然后丢弃该报文；对同一来源 5 s 内禁止重复回。
- **B703** 未知 `type` → 静默丢弃并记日志，禁止回 `error`、禁止回 `BAD_MESSAGE`。
- **B704** 已知字段出现未知枚举值 → 拒绝该报文，回 `error{BAD_MESSAGE}`（仅当被拒报文本身不是 `error`）。符合命名规范的 `x-` 动作 / 事件码 / 上报组**不是**未知枚举，而是合法扩展：A 收到自己未实现的 `x-*` 动作时，按常规回 `result{rejected, UNSUPPORTED_ACTION}`，**不得**回 `BAD_MESSAGE`、也不得静默丢弃。
- **B705** 命令类错误一律走 `result`，**禁止**再用 `error` 说一遍。
- **B706** `error.message` 仅供人读，≤160 字符；接收方禁止解析其内容做判断。

> B701/B703 与 B704 的差别是刻意的：**不认识的类型可以忽略，不认识的枚举不行**——前者是"新东西"，后者意味着"老东西变了意思"。

---

## 8. 弱网与并发（B8xx）

- **B801** 报文可能乱序、重复、丢失。任何实现必须满足：乱序不导致状态错乱（窗口用本地时钟、请求按 `id` 去重），重复不导致动作执行两次（B401）。
- **B802** `velocity` 样本只在其 `window_id` 有效期内有效；过期后必须归零（`forward/right/up/yaw_rate` 全 0），禁止沿用最后一条。
- **B803** `velocity` 允许中途丢包：丢一帧的后果只是那一帧不生效，禁止累积或插值。
- **B804** 单条报文丢失不得影响后续报文的合法性（协议无跨报文累积状态，除 `window`/`lease`/去重缓存）。

---

## 9. 参数与默认值

| 参数 | 默认 | 允许范围 | 由谁声明 | 规则 |
|---|---|---|---|---|
| `window_ms` | 300 | 100–1000 | A（`hello.timing`） | B201–B204 |
| `window_period_ms` | 100 | 20–500，且 < `window_ms` | A | B201 |
| `lease_ttl_ms` | 3000 | 500–10000 | H（`authority`）/A（`hello.timing`） | B302 |
| 重传间隔 | 75 ms | 固定 | — | B404 |
| 重传次数 | 4 | 固定 | — | B404 |
| discrete 结果时限 | 8000 ms | 固定（可被能力声明覆盖） | — | B405, **B418** |
| 任务进度更新间隔 | ≤2000 ms | 固定 | — | B414 |
| 离线判定 | 3000 ms | 固定 | — | B105 |
| 归零时限 | 100 ms | 固定 | — | B303 |
| 状态频率上限 | 10 Hz | 固定 | — | B501 |
| 去重缓存 | 256 条 / 60 s | 下限 | — | B403 |

**协商边界**：A 在 `hello.timing` 里声明的值可以比默认**宽松**（窗口更长、租约更长），但不得超过表中范围。H 必须按 A 声明的值执行，禁止按自己的默认值执行——否则弱网链路的实现会被误判为违规。

---

## 10. 一致性验收：12 个场景

每个场景都是可自动判定的，`conformance.py` 按顺序跑。规则 ID 列指出它在验什么。

| # | 场景 | 期望 | 规则 |
|---|---|---|---|
| 1 | 发 `hello`，5 s 内等 `heartbeat` | 收到；`window_id` 与最近发出的 `window` 一致 | B101, B102, B205 |
| 2 | 未持有租约发 `command` | `result{rejected, LEASE_NOT_HELD}` | B304 |
| 3 | 用过期 `window_id` 发 `command` | `result{rejected, WINDOW_EXPIRED}`，且状态无变化 | B203 |
| 4 | 同 `id` 同内容重发 `takeoff` | 只执行一次；返回同一 `result` | B401 |
| 5 | 同 `id` 不同内容重发 | `result{rejected, REQUEST_CONFLICT}` | B402 |
| 6 | 7 个动作逐个跑成功路径 | `ack` 后在该动作 `timeout_ms`（默认 8 s）内 `result{success}`；前置条件不满足时给出对应码 | B405–B407, B418 |
| 7 | `goto` 任务全程 | `state.task` 每 ≤2 s 更新，`percent` 单调不减，终态 `success` | B414, B416 |
| 8 | 任务中发 `abort` | 旧任务 `result{cancelled}`，速度归零，保持悬停 | B409, B411 |
| 9 | 停发 `heartbeat` 3 s | 100 ms 内速度归零、`state.facts.control.active=false`、`event{AUTHORITY_LOST}`、新命令 `LEASE_NOT_HELD` | B302, B303 |
| 10 | 发超限 `velocity`（或超限 `command`） | 超限采样被丢弃且**没有任何运动**，并收到限频 `error{OUT_OF_RANGE}`；超限命令收到 `result{rejected, OUT_OF_RANGE}` | B417 |
| 11 | 静默 3 s 后恢复 | H 判离线；恢复需重新 `hello` + 重新 `grant`；旧 `lease_id` 无效 | B105, B306 |
| 12 | `x-` 扩展：未知字段被忽略；未声明的 `x-*` 动作回 `UNSUPPORTED_ACTION` | 不返回 `BAD_MESSAGE`、不静默丢弃 | B704, 合同 §11 |

L3 行为级（只出报告、不判死）额外观察：状态频率是否 ≤10 Hz、`window` 是否按周期发送、重传是否 ≤4 次。

---

## 11. 不在本文范围

- 飞控内部模式与安全策略（自动返航、地理围栏、失效保护的具体动作）。
- 载荷（云台、相机、RTK）。
- 认证与加密（v2 明确不做，见合同 §2）。
- 多机协同编排（Hub 侧应用逻辑）。
