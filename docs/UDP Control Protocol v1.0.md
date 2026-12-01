# UDP Control Protocol v1.0

状态：**当前 V1 权威合同**。适用范围：可信局域网 IPv4 UDP。本文是 Android、drone_server、drone_ws 和测试工具的共同合同。

## 1. 版本与规范材料

文档名称 v1.0 是统一控制协议的首版设计；**线上字段 version 固定为整数 1**。本文是唯一的线上 v1 合同，后续手机端也必须按本文实现。原 drone_ws 的旧手机报文虽然同样携带 `version=1`，但它不属于本合同；迁移时必须成套切换实现，接收端不得按字段猜测旧格式或自动回退解析。

- [消息 JSON Schema](./protocol/message.schema.json)：字段、范围、枚举的机器可读合同。
- [报文测试样例](./protocol/fixtures.json)：完整合法报文和应拒绝报文。
- [控制命令格式速查](./V1%20控制命令格式速查.md)：动作、摇杆速度和控制权命令的最小 JSON 结构。
- [运行行为规则](./protocol/行为验收.md)：Schema 无法表达的跨消息规则。
- [校验工具](./protocol/validate_contract.py)：验证 Schema 与报文；不连接飞控。

本文的“必须”为实现要求。Schema 管结构，正文和运行行为规则管运行语义；任一不符均不算符合协议。结构、错误码及行为变更必须同步更新以上材料。

## 2. 角色、部署与边界

| 角色 | 职责 |
|---|---|
| operator client | 操作者界面，例如网页或 App；输入动作与物理速度，展示状态 |
| control hub | 设备注册、操作者授权和所有权、命令关联、重试、网页接入 |
| vehicle agent | 最终状态检查、飞控适配、命令执行、限幅、超时归零与遥测 |

角色是职责而非机器。App 可同时承担 operator 和 Hub，直接与 agent 通信；机载网页可连接部署在机载电脑上的 Hub；局域网电脑可独立运行 drone_server Hub。所有场景的 Hub → agent 报文一致。

agent 中只有 PX4 适配核心连接 MAVSDK；网络桥接使用 ROS /drone/*。ROS 内部的 Offboard 命名可保留，外部协议使用 velocity_control_start/stop。

首版支持多机注册与观察、每机一个有效控制者；不定义集群同步、视频、航线、地图目标、云台、返航、紧急停桨或飞控重启。

## 3. 传输、注册与连接

- UTF-8 JSON，一个数据报一条消息；编码后不超过 **1200 bytes**，收发两端都检查。
- Hub 默认监听 UDP 8081；agent 使用配置 controller_host/controller_port，允许本地随机 UDP 端口。
- agent 立即发送 hello，之后每秒发送，Hub 按已通过校验的 hello 的实际来源地址回复。不使用负载中声明的 IP。
- agent 将控制来源限制为配置的 Hub 地址/端口；地址更新通过配置/重连流程完成，不接受任意收包改写控制目标。
- Hub 每秒发送 heartbeat。持有控制权时携带有效 lease_id；观察状态时携带 null，不获取或维持租约。
- Hub 超过 3 s 没有来自 agent 的有效新消息，显示离线，禁止新动作；重新收到有效 hello 后恢复观察，控制权必须重新取得。
- UDP 没有“连接关闭事件”：丢失对端由超时检测；网页/WebSocket 关闭由 Hub 立即处理。
- 相同 drone_id、不同 agent session 代表可能重启；Hub 先失效旧控制权和待处理请求，不自动重放。若新旧地址同时活跃，标记身份冲突并拒绝控制，要求解决重复配置。
- 会话重启必须生成新 UUID；旧目标 session 的请求永远不得作用于新实例。

## 4. 统一信封

所有消息七个顶层字段必填；以下示例是一个完整包：

```json
{
  "version": 1,
  "type": "action",
  "drone_id": "px4-drone-01",
  "session_id": "22222222-2222-4222-8222-222222222222",
  "sequence": 11,
  "timestamp_ms": 1760000000000,
  "data": {
    "target_session_id": "11111111-1111-4111-8111-111111111111",
    "window_id": "33333333-3333-4333-8333-333333333333",
    "lease_id": "44444444-4444-4444-8444-444444444444",
    "action": "takeoff",
    "relative_altitude_m": 2.0
  }
}
```

| 字段 | 约束 |
|---|---|
| version | 整数 1，布尔值不能当整数 |
| type | 第 5 节中定义的枚举 |
| drone_id | 1–64 个 ASCII 字符；首字符字母或数字，其余允许字母、数字、下划线、连字符、点 |
| session_id | 小写标准 UUID v4 字符串；标识发送方实例 |
| sequence | 1..9007199254740991 的整数；整个发送 session 单调递增，不回绕 |
| timestamp_ms | 0..9007199254740991 的整数 Unix 毫秒；仅诊断，不作命令安全时钟 |
| data | 对象，始终存在，按 type 校验 |

发送方对一个新消息分配新序号；重传原请求保持原包不变，包括 timestamp_ms。序号耗尽时更换 session，并重新注册/取得控制权。不同消息类型可共享同一计数器，但接收端不能用“最大遥测序号”丢弃较早的动作结果，各类消息按各自语义处理。

所有数值必须有限；拒绝 NaN、Infinity、数字字符串、重复 JSON 键、非法 UTF-8、嵌套超过 16 层以及超长包。字符串长度和每类数组上限见 Schema。JSON 1.0 与 1 具有相同整数数学值，可被整数校验接受；true/false 不可。

未知额外字段可以忽略，但全包仍受大小/深度约束。未知 type/action 必须拒绝。已知但不适用于本动作的参数（例如 arm 携带 relative_altitude_m）必须拒绝。旧控制字段 altitude_m、offboard、success 等按 Schema 的相关位置明确禁止，避免静默兼容。

## 5. 消息目录与必填载荷

本节的字段均位于 data 中。除明确标为可选或 nullable 外，全部必填；具体范围见 Schema。

| type | 方向 | 必填载荷 |
|---|---|---|
| hello | agent → Hub | role=vehicle_agent、vehicle、hostname、capabilities、limits；ssh_port 可选 |
| control_window | agent → Hub | window_id、valid_for_ms=300 |
| heartbeat | Hub → agent | target_session_id、window_id、lease_id（可为 null） |
| heartbeat_response | agent → Hub | request_session_id、request_sequence、lease_active |
| control_acquire | Hub → agent | target_session_id、window_id |
| control_release | Hub → agent | target_session_id、window_id、lease_id |
| action | Hub → agent | target_session_id、window_id、lease_id、action；takeoff 另需 relative_altitude_m |
| velocity_body | Hub → agent | target_session_id、window_id、lease_id、四轴速度 |
| command_ack | agent → Hub | request_session_id、request_sequence |
| command_result | agent → Hub | request_session_id、request_sequence、status、code、message；取得控制权成功另需 lease_id |
| vehicle_state | agent → Hub | 第 10 节所有状态字段 |
| telemetry | agent → Hub | sample_timestamp_ms、sample_age_ms；位置、速度、GPS 分组可选且至少有一组 |
| battery | agent → Hub | sample_timestamp_ms、sample_age_ms、voltage_v、current_a、remaining_percent |
| error | 双向 | code、message；关联请求时 request_session_id/request_sequence 必须成对出现 |

target_session_id 指向实际接收实例。响应顶层 session_id 是响应发送者，data.request_session_id 是原请求发送者，禁止混淆。

## 6. 接收端有效窗口与速度新鲜度

单靠序号和“收到后 300 ms 超时”无法阻止网络中积压的旧速度重新激活控制。本协议使用接收端签发窗口，无需两机时钟同步：

1. agent 启动后立即、以后每 100 ms 向配置 Hub 发送 control_window，生成随机 UUID window_id；以自身 monotonic 时钟记录签发时刻。
2. 每个窗口从**签发时刻**起有效 300 ms，恰好到期即失效。valid_for_ms 不代表从 Hub 收到后再计 300 ms。
3. Hub 只能回送最新收到的窗口标识，不能自己生成 agent 窗口。首次执行控制请求、heartbeat、velocity_body 必须引用 agent 当前未过期的窗口。
4. 已缓存的离散请求重传可越过窗口过期检查重发原结果，但不得再次执行；更换窗口意味着新内容，不得保留原请求序号。
5. 速度仅接受当前 session/lease 下较大的 sequence。其有效截止为 min(接收时刻+300 ms, 所引用窗口签发时刻+300 ms)。到期清零，后到包不能延长原窗口期限。
6. Hub 与 agent 的速度队列各机最多保留一个最新值，处理时再次查有效期；拒绝/过期/乱序包不能刷新速度看门狗。
7. lease 仍有效但窗口过期时，只停止速度；客户端等待新窗口后发送新的实时输入，不补发旧输入。

控制窗口用于约束延迟，不是鉴权签名。同 LAN 的攻击者仍可窃听/伪造，见第 13 节。窗口 TTL 包含往返网络耗时；延迟过大的链路会拒绝控制，这是明确的可用性限制。

所有协议超时由本机 monotonic 时钟实现，逻辑到期立即生效，归零输出的调度容差上限 50 ms。重启不恢复 monotonic 截止值。不能把墙钟时间或 ROS 仿真时钟作为看门狗。

## 7. 控制租约

agent 维护至多一个 holder_session_id 和随机 lease_id。它们与 agent 自身 session 共同确定一轮控制授权。

- acquire：无持有者时先归零、建立新 lease，心跳期限从取得时起计；同一持有者重复取得返回 already_satisfied 和原 lease，不归零、不刷新续租期限；其他持有者返回 LEASE_BUSY。
- 只有带正确 session、lease、未过期 window 且 heartbeat sequence 比上次有效续租更大的心跳才能续租。观察心跳只回复，不续租。heartbeat_response 的 lease_active 表示请求者指定的 lease 是否仍有效。
- 连续 3000 ms 没有有效续租，agent 清零并释放 lease。300 ms 无速度只归零，**不释放 lease**。
- release：匹配当前 holder/lease 时先归零再释放；同一请求重传返回缓存结果；已释放 lease 的新请求返回 LEASE_INVALID，不影响后来持有者。
- 释放/超时后旧 lease 的 action、velocity、heartbeat 全部失效，即使同一 session 再次取得新 lease 也不例外。
- 首次执行 acquire/release/action 都按第 9 节去重。旧 acquire 在结果缓存保留期间不得重新取得控制权；窗口过期阻止未缓存迟到 acquire 成为新授权。
- Hub 不能因普通观察者退出而中断当前操作者；只有当前控制者失联/退出/被撤权才触发归零与释放。
- 通信层 lease 无法拦截其他 ROS 发布者。正式控制入口必须走统一控制路径，或与其他 ROS 速度发布者明确互斥，防止 CLI/网页绕过租约。

## 8. 动作、前置条件及并发

全部动作要求有效目标实例、窗口、holder/lease、connected=true 和满足检查所需的新鲜状态；缺失/未知状态按 STATE_UNAVAILABLE 拒绝。失效状态不能被当成“已在目标状态”。

| action | 额外参数 | 行为与前置条件 |
|---|---|---|
| arm | 无 | 地面、未解锁、armable=true；已解锁且地面则 already_satisfied |
| disarm | 无 | landed=true 且 in_air=false；已上锁则 already_satisfied；禁止空中上锁 |
| takeoff | relative_altitude_m | 已解锁、地面、armable=true；不得隐式 arm；已在空中拒绝新起飞 |
| land | 无 | 先阻止非零速度/模式重入并归零，再请求降落；已落地返回 already_satisfied |
| velocity_control_start | 无 | 已解锁、在空中、velocity_control_ready=true；已经 active 返回 already_satisfied |
| velocity_control_stop | 无 | 归零并退出速度控制；已 inactive 返回 already_satisfied |

飞控重启等维护操作**不属于本协议**：通过机载维护通道（ROS `/drone/control/reboot`、SSH 或现场操作）完成，不经过 Hub，也不产生 V1 报文。

起飞高度必须为有限正数，且在 hello.limits.takeoff_relative_altitude_m 范围内，越界拒绝，不静默截断。该高度指起飞地面参考面的竖直高度；relative_altitude_m 遥测必须使用同一参考面。适配器必须验证飞控 Home 高度与此参考一致，或完成转换；无法建立参考则拒绝起飞。

velocity_control_ready 由 agent 根据新鲜飞控状态与稳定悬停状态产生：必须已解锁、已离地、没有**已知** failsafe，且竖直速度已连续至少 500 ms 稳定（有可信速度时，绝对值不得超过 0.35 m/s）。它**不以“实际高度是否精确达到请求起飞高度”为操控硬门槛**：`takeoff` 的 accepted 只表示飞控接受请求，实际高度始终由遥测显示并由验收流程核对。这样能避免真实飞行中因高度估计、气压或飞控保持高度的少量偏差而失去操控，同时仍不会在明显爬升/下降的过程中进入速度控制。对当前无法提供 failsafe 流的适配器，`failsafe=null` 必须如实上报；它不能伪造为 false，但不因此让健康、可控的飞行永久锁死。外部遥控器起飞在满足相同条件后也可进入速度控制。

每机普通飞行动作至多一个进行中；其他普通动作返回 BUSY，不排队等待执行。land 可抢占，velocity_control_stop 可阻止速度重入。agent 必须取消未提交的冲突操作，并用执行代次使旧异步回调不能重新启动速度流。已经提交给飞控的动作不能宣称“已撤销”；land 抢占时必须检查飞控实际模式并保证最终降落请求不被旧模式请求覆盖，异常报告结果未知并禁止新非停止动作。

释放控制权不等于取消已提交的起飞/降落：清零并关闭速度授权，飞控继续其已接受动作。降落期间拒绝非零速度和 velocity_control_start；重复 land 可返回原结果/当前降落已接受，不发送相反动作。普通停止速度不等于停桨。

## 9. ACK、结果、重传及缓存

### 9.1 返回结果的含义

ACK 表示完整格式、目标校验通过并已登记离散请求，不表示租约/状态检查通过。缓存容量不足时可以直接返回 rejected/RESOURCE_EXHAUSTED 而不 ACK；不得执行。收到 result 先于 ACK，发送者必须直接处理 result。

| status | code | 意义 |
|---|---|---|
| accepted | ACCEPTED | 适配器/飞控接受请求，物理完成由状态遥测确认 |
| already_satisfied | ALREADY_SATISFIED | 新鲜事实已满足幂等目标 |
| rejected | 见错误码表 | 本次请求没有提交飞控 |
| failed | EXECUTION_FAILED | 飞控/适配器明确报告执行失败，不保证此前无任何副作用 |
| unknown | RESULT_UNKNOWN | 请求可能已执行，无法确定结果；不自动重试新请求 |

acquire 成功状态 accepted/already_satisfied 的 result 必须包含 lease_id。其他成功动作无需该字段；客户端根据原请求判断取得控制权结果。lease 的原成功结果只是历史结果，重放缓存不会恢复已失效的租约。

### 9.2 错误码表

code 只用于稳定的机器判断，message 为 0–160 字符可读说明，不用于程序分支。

| code | 用途 |
|---|---|
| ACCEPTED / ALREADY_SATISFIED | 成功结果 |
| UNSUPPORTED_VERSION / UNSUPPORTED_MESSAGE / UNSUPPORTED_ACTION | 不支持的版本、类型或动作 |
| BAD_MESSAGE / OUT_OF_RANGE | 格式/类型错误或动作参数超出有效范围 |
| TARGET_MISMATCH / SESSION_MISMATCH | 目标 drone_id/接收实例不符 |
| LEASE_BUSY / LEASE_NOT_HELD / LEASE_INVALID | 被占用、未取得控制权、租约失效 |
| WINDOW_EXPIRED | 引用的窗口未知或到期 |
| REQUEST_CONFLICT | 相同 session+sequence 对应不同原始请求内容 |
| NOT_CONNECTED / STATE_UNAVAILABLE | 飞控断开或检查所需状态过期/未知 |
| NOT_ARMABLE / NOT_ARMED / NOT_AIRBORNE / ALREADY_AIRBORNE / NOT_LANDED | 状态前置条件不满足 |
| CONTROL_NOT_READY / CONTROL_INACTIVE / LANDING_IN_PROGRESS | 速度模式尚未就绪/未开启/正在降落 |
| BUSY / RESOURCE_EXHAUSTED / SERVICE_UNAVAILABLE | 正在执行冲突动作、容量不足、适配服务不可用 |
| EXECUTION_FAILED / RESULT_UNKNOWN | 明确失败/结果不确定 |

Schema 限制 result 的 status/code 组合。error 只使用非成功码，不用 success 布尔值。无法解析且不能可信关联的包静默丢弃；对合法配置对端的可关联错误，可以发送 error。非持有者/失效速度包静默丢弃并限频计数，不对 20 Hz 每包产生错误回复。

### 9.3 可靠性参数

- action/acquire/release 等待 ACK 75 ms，最多发送 4 次（原发+3 次重传，首发后 75/150/225 ms）。该间隔允许部分丢包后仍在原 300 ms 窗口内执行；网络和窗口年龄也可能使最后一次重试过期。
- 收到 ACK 后，等待首发起 10 s 的最终 result；期间每秒可原包重传一次查询缓存，所有重传须在 10 s 窗口内。即使 ACK 不到，发送者也等待至 10 s，以处理迟到 result。
- 原请求从未到达且窗口已过期时，重试只能得到 WINDOW_EXPIRED，不能重新执行。已明确收到 rejected/WINDOW_EXPIRED 后，操作者可发起带新窗口和新序号的新请求；结果未知时禁止自动这样重试。
- 接收端对尚未完成的离散处理在 8 s 内返回最终 result；服务超时但可能已提交时返回 unknown/RESULT_UNKNOWN，并阻止新冲突动作，直至状态重新确认。
- result 丢失通过重传原请求取回，接收端不主动无限重发 result；velocity_body 不 ACK、不重传。
- 首次格式/目标校验后预留去重条目，再 ACK，再执行业务检查。键为 drone_id + 发送 session_id + sequence；必须比较整个解析后的请求对象（忽略 JSON 空白和键顺序，保留扩展字段），不允许同键改参数。
- 每机最多 256 条离散请求记录（含 pending 和拒绝），完成后至少保留 60 s；pending 不可驱逐。满时拒绝新动作，仍允许当前持有者的 land/stop/release 进入专用 16 条停止请求保留区；保留区也满时立即归零、拒绝执行并回 RESOURCE_EXHAUSTED。
- 过期仅释放缓存空间，不提供无限期 exactly-once 保证。首次执行必须有有效 window；旧请求缓存过期后也不能使用过期 window 重新执行。
- 重启会丢失内存去重记录；新 agent session、window、lease 使旧报文失效。Hub 将未完成命令标为 unknown，不自动重放；迟到 result 只更新该历史请求，不恢复控制。

## 10. 速度与遥测

### 10.1 速度

四轴全部必填，值的绝对值须小于 1000，非法值拒绝；有限且在结构允许范围内的速度按 hello 的每轴上限对称截断。斜向合速度可能大于单轴上限，首版限制是**按轴**，不是合速度限制。hello 报告桥接与核心共同生效的最小上限。

| 字段 | 单位/正向 | Mode 2 输入 |
|---|---|---|
| forward_m_s | m/s，机头前方的水平投影 | 右杆向上 |
| right_m_s | m/s，机体右侧的水平投影 | 右杆向右 |
| up_m_s | m/s，重力反方向向上 | 左杆向上 |
| yaw_clockwise_rad_s | rad/s，顶视顺时针 | 左杆向右 |

此处是按航向对齐的水平机体系，不随 roll/pitch 倾斜，不是全姿态 FRD 三轴平移。零速度是速度目标为零，不承诺定位失效时还能悬停。

agent 仅在 active=true、ready=true、armed=true、in_air=true 且不在降落时输出非零速度。20 Hz 推荐输入；截止时间规则见第 6 节。PX4 ROS FLU 映射：x=forward，y=-right，z=up，angular.z=-yaw，frame_id=base_link。

### 10.2 hello

role 固定 vehicle_agent；vehicle 是 1–32 字符的适配平台名；hostname 1–64 字符，ssh_port 可选 1..65535。

capabilities 是实际支持的 action 名和 velocity_body 的去重数组，最多 8 项；不可用能力不得宣称可用。声明 velocity_body 时必须同时声明 velocity_control_start/stop/land。此能力是适配器支持性，不代表当前已解锁或可执行。

limits 必填 takeoff_relative_altitude_m 和 velocity_body。不支持对应能力时相关 limits 为 null；支持时必须为对象。高度 min/max 为 0.5..20 m 且 min<=max；四轴上限各为大于 0、小于 1000 的有限数，timeout_ms=300。能力/有效限值变化通过新 hello 发布，客户端下一次输入按新限值执行，不等待 UI 更新。

### 10.3 新鲜度与未知值

每个状态/遥测消息必须有 sample_timestamp_ms（采样 Unix 毫秒，未知为 null）和 sample_age_ms（生成包时最旧有效数据距本机接收/采样的 monotonic 年龄）。没有任何样本时 age 为 null。重发旧数据不能重置采样时刻或年龄。

Hub 以接收时刻起的本机 elapsed 加上 sample_age_ms 判断过期，跨机 epoch 时间只用于展示；网络延迟仍需另外考虑，不能把该数当精确端到端年龄。状态阈值 1000 ms，位置/速度/GPS 1000 ms，电池 5000 ms。包内只保留未过期数据，否则按下述未知规则输出。当前无法取得真实采样时刻时 timestamp 为 null，age 从本机首次接收样本起算，必须说明这是接收年龄。

vehicle_state 建议 5 Hz，字段 connected 必须为 boolean；armed、in_air、landed、velocity_control_active、velocity_control_ready、failsafe、armable 必填且可为 boolean 或 null；flight_mode 为字符串或 null；status 为 starting/connected/disconnected/degraded；relative_altitude_m 为有限数或 null。断开/状态过期时清空依赖飞控的字段为 null，connected=false 或 status=degraded；不伪造 failsafe=false。landed 与 in_air 都已知时不得同时为 true，过渡阶段允许二者为 false。

telemetry 建议 10 Hz：position_enu_m、velocity_enu_m_s、gps 为可选完整分组；至少一组有有效数据，否则不发送。ENU 字段 east/north/up；gps 含 latitude_deg、longitude_deg、absolute_altitude_m。ENU 原点为当前 agent session 的本地定位参考，重定位需开始新 agent session 并释放控制，不默默改变坐标含义。

`heading_deg` **必填**：机头朝向，0..360，自北顺时针旋转；飞控给不出可信航向时写 `null`（不得留空字段、不得填 0 冒充正北）。它只用于显示，不参与任何安全判断——窗口、租约、速度方向、前置条件都不读它。旧实现即使忽略该字段也不影响控制安全，但会让界面退化为由位置变化推算的航迹向。

> 修订记录 v1.1（一次性修订）：本轮把 `heading_deg` 加入 telemetry 的必填项（允许 null），并同步更新 Schema、fixtures、Hub、drone_ws agent 与 sim_uav。§14 规定新增必填项需要提高 wire version；按项目决定，本次作为 1.x 内的唯一例外保留 wire `version=1`，此后任何必填字段或语义变更一律升到 2。

battery 建议 1 Hz，voltage_v（>=0）、current_a（带符号，放电为正）、remaining_percent（0..100）均必填但允许 null；至少一个有效值，否则不发送。温度、电芯等不属于首版必填数据。

## 11. Hub 与操作者

两段控制分别为 operator → Hub 所有权和 Hub → agent lease。Hub 只有取得 agent lease 后才能向 operator 返回控制成功。operator 退出后，Hub 立即清零、释放并停止替其续租；单纯网页观察不续租。

未来 operator → Hub WebSocket 复用本协议消息结构和结果语义，由 Hub 充当接收方，签发自己的 window/lease，映射 target_session_id 和请求关联；agent 的 windows/leases 不交给浏览器直接冒用。每机控制交接时更换上游控制 session，并重新取得 lease。

Hub 以 operator 原请求键去重，再分配 agent 上游序号；重试必须使用同一映射，不重复生成起飞。agent ACK 后 Hub 才可报告“机载端已收到”，本地收包日志不等于 agent ACK。只有当前持有者可操控选定 drone_id；所有回包按目标和实例校验，不能仅以 sequence 关联。

Hub 每次发送上游速度前检查 operator 原输入的窗口/截止状态；不能因 Hub 持续收到 agent 新窗口而将旧操作者输入重新包装为新鲜命令。不得预排动作队列在重连时补发。公网 WSS 接入必须保持以上不变量并额外实现认证与加密。

## 12. 缓冲与故障处理

每机普通离散执行容量 1，速度容量 1；接收事件队列上限 256，单次回调处理量上限 32，超时检查至少 50 Hz，持续收包不能饿死看门狗。停止请求优先，遥测分发慢消费者丢旧帧，不阻塞控制。

错误日志每对端每错误类别最多每秒一条，累计丢包/拒绝计数单独记录；非法来源不回包，避免反射放大。发送失败不能让缓存命令无限有效。进程退出尽力清零，agent 本地 watchdog 是上游异常退出时的保护。

## 13. 安全与实施边界

本协议是可信 LAN profile，没有消息认证，不抵抗同网段攻击。来源限制、UUID、lease 和 window 防止误路由及过期控制，不能替代身份认证。

公网阶段使用认证加密链路，由 Edge Hub 主动连接云端；保持 agent 的 wire version 1 合同。300 ms 接收窗口对长延迟网络有明确约束，不为使公网“看起来正常”而自动放宽。

协议结构校验不等于实机安全验收。实现必须分别完成单元测试、SITL、拆桨台架和受限飞行验证，并保存设备、软件版本与网络条件。

## 14. 合同维护

正文、Schema、完整报文样例、错误码和行为规则必须一致，校验工具必须通过。发现实现约束时必须回到本合同显式修订，不能只在某一端特殊处理。

改变字段类型、动作语义或必填项必须提高 wire version；可选字段扩展必须能被旧实现安全忽略。
