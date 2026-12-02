# 协议的机器可读部分

正文：[UDP Control Protocol v2.1](../UDP%20Control%20Protocol%20v2.0.md)。这里只有 v2 的材料；v1 已删除，需要时从两个仓库的 `v1.1` tag 取。

| 文件 | 用途 |
|---|---|
| [V2 协议图解.html](<./V2 协议图解.html>) | 单文件交互式手册：拓扑、会话时序、`flight_phase` 演示、`sim_uav` 与 ROS 1 PX4 实战对照（无外部依赖，浏览器直接打开） |
| [v2/README.md](./v2/README.md) | 三层校验怎么跑、怎么加规则、与实现的关系 |
| [v2/message.schema.json](./v2/message.schema.json) | Draft 2020-12，12 种报文 |
| [v2/fixtures.json](./v2/fixtures.json) | 249 条向量（110 合法 / 139 非法），每条标明必须死在哪一层 |
| [v2/validate.py](./v2/validate.py) | 离线校验 wire / schema / semantics + 覆盖率闸门 |
| [v2/make_fixtures.py](./v2/make_fixtures.py) | 向量生成器（改 schema 后重跑） |
| [v2/behavior.md](./v2/behavior.md) | 时序与故障规则，64 条，带稳定编号 `B101`–`B804` |

```bash
python3 docs/protocol/v2/validate.py     # PASS: 249 vectors
```

两个仓库都**不**在运行时用 `jsonschema`：Hub 与 agent 共享 `contract.py`（stdlib-only），向量是唯一的对齐判据。
