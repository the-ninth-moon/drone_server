# 协议机器可读资料

**当前权威合同是 v2.0**：[UDP Control Protocol v2.0](../UDP%20Control%20Protocol%20v2.0.md)，机器可读部分在 [`v2/`](./v2/README.md)。下面 v1 的条目全部为**历史材料**，不再具有合同效力，归档到 `docs/legacy/v1/` 后仅供查阅。

## v2（当前）

| 文件 | 用途 |
|---|---|
| [v2/README.md](./v2/README.md) | 三层校验怎么跑、怎么加规则、与实现的关系 |
| [v2/message.schema.json](./v2/message.schema.json) | Draft 2020-12，12 种 type |
| [v2/fixtures.json](./v2/fixtures.json) | 222 条向量（97 合法 / 125 非法），标明必须死在哪一层 |
| [v2/validate.py](./v2/validate.py) | 离线校验 wire / schema / semantics + 覆盖率检查 |
| [v2/make_fixtures.py](./v2/make_fixtures.py) | 向量生成器 |
| [v2/behavior.md](./v2/behavior.md) | 时序与故障规则，每条带 `B` 编号 |

```bash
python3 docs/protocol/v2/validate.py     # PASS: 222 vectors
```

## v1（历史，勿用于新实现）

规范正文：[UDP Control Protocol v1.0](../UDP%20Control%20Protocol%20v1.0.md)。文档名和线上字段均为 **version=1**；不兼容旧手机报文。

| 文件 | 用途 |
|---|---|
| [V1 协议图解.html](<./V1 协议图解.html>) | 图文导览：拓扑、一次完整会话、窗口/租约/去重三个机制、sim_uav 实例（浏览器直接打开，无外部依赖） |
| [message.schema.json](./message.schema.json) | Draft 2020-12 消息结构，14 种 type；实现不得把 unknown 字段解释为新动作 |
| [fixtures.json](./fixtures.json) | 93 条完整报文用例，含期望是否通过静态校验 |
| [validate_contract.py](./validate_contract.py) | 离线验证格式、字节上限、深度、Schema 和无状态语义 |
| [行为验收.md](./行为验收.md) | 跨消息、时间、飞控和 Hub 的运行行为要求 |

在 drone_server 根目录执行：

```bash
python3 docs/protocol/validate_contract.py
```

环境需要 Python 3 和 jsonschema（4.18 <= 版本 < 5）。若缺少依赖，在开发虚拟环境安装：

```bash
python3 -m pip install 'jsonschema>=4.18,<5'
```

测试工具只读取文档文件，不启动服务器、不收发网络报文、不调用 ROS 或飞控。fixtures 的 message 表示对象（以紧凑 UTF-8 编码），raw_utf8 表示原始文本，raw_hex 用于非法 UTF-8 等字节用例；每个 case 只能有一种输入表示。valid 仅表示静态合同符合性，合法报文仍可能因现场状态、窗口或租约被拒绝。

Schema 外的字段间条件（限值 min<=max、能力依赖、状态/遥测过期）由工具 semantic_check 检查，各语言实现也必须实现。去重缓存、模式冲突、窗口与租约时间等必须按运行行为规则另行测试。

所有完整合法示例使用规范 UUID；其中 session/lease/window 均为测试值，运行时必须由参与者实际建立。文档中的飞行请求示例不应直接发送到真实设备。
