# 架构

## 一句话

**合同只有一份，代码按"谁碰飞控"切开。** Hub 负责授权与编排，agent 负责判据与执行，中间的线上合同由同一个 `contract.py` 实现——不是两份实现互相对齐，是同一份代码跑在两边。

## 分层

```
drone_server/
├── hub/                          ├── sim_uav/
│   ├── contract.py  ←── 同一份 ──→  ├── sim_uav/contract.py
│   ├── control.py                  │   ├── agent.py      报文 → 状态机
│   ├── runtime.py                  │   ├── authority.py  窗口/租约/去重
│   ├── registry.py                 │   ├── tasks.py      goto 任务机
│   ├── models.py                   │   ├── physics.py    点质量物理
│   ├── web.py                      │   ├── state.py      六组状态 + flight_phase
│   └── static/                     │   └── runtime.py    UDP + 弱网注入
└── docs/protocol/v2/               └── sim_uav/tools/conformance.py
    └── schema · fixtures · behavior.md
```

| 层 | 只做一件事 | 不做 |
|---|---|---|
| `contract.py` | 编解码 + 三层校验（wire/schema/semantics） | 任何 I/O、任何时钟 |
| `control.py` | 授权、租约、请求生命周期、快照 | 不做 socket |
| `runtime.py` | asyncio UDP、定时 tick | 不懂协议语义 |
| `web.py` | WebSocket + 静态资源 | 不懂协议语义 |

Hub 侧 `control.py` 全程不 import `asyncio`，agent 侧 `authority.py`/`tasks.py` 不碰 socket：**能脱离网络单测的逻辑都被切出来了**。

## 为什么 `contract.py` 在 `hub/` 与 `sim_uav/` 中保持同源副本

两个模块相互解耦（不引构建系统），同时第三方机载仓库（如外部 ROS 1 `drone_ws`）只需拷走单个 `contract.py` 即可跑在 Python 3.8+ 机载电脑上。做法是**逐字节拷贝 + 哈希断言**：

```bash
pytest tests/test_contract_parity.py   # 两边 sha256 不一致就红
```

## 为什么 Hub 不再有三份校验器

v1 有三套手写校验（Hub 用 jsonschema、实机 agent 手写、模拟机手写），漂移过两次。v2 的规则是：

1. 结构写在 `message.schema.json`；
2. 向量写在 `fixtures.json`（249 条，每条标明必须死在哪一层）；
3. **唯一实现**是 `contract.py`，Hub、内置 `sim_uav` 与外部 ROS 1 `drone_ws` 都直接 import 它；
4. 改了 schema 必须重跑 `make_fixtures.py` + `validate.py`，否则覆盖率闸门直接失败。

`jsonschema` 现在只用于离线工具 `validate.py`，**不在 Hub 运行时**（有测试断言 Hub 不许 import 它）。

## 时间与状态

- 所有时限用**接收端本地单调时钟**，不比较 `timestamp_ms`（B204）。
- `sequence` 只做诊断与去重辅助，**不承载协议语义**；请求关联一律用 `id`。
- Hub 的 `state` 只有一份快照源：agent 的 `state` 报文。网页不再合并三条流。

## 安全边界

v2 不认证、不加密。防线是三条：agent 只接受配置的 Hub 地址、300 ms 窗口抗重放、独占租约防抢控。见 [PUBLIC_EDGE.md](./PUBLIC_EDGE.md)。

## 版本

`v1.1` 的 tag 在两个仓库都保留。v2 是断代，不提供双栈：Hub 与 agent 必须同时是 v2。
