# `protocol/v2/` — 合同的可执行部分（v2.1）

正式合同文本在 [`../../UDP Control Protocol v2.0.md`](../../UDP%20Control%20Protocol%20v2.0.md)。本目录是它的机器可读形态，也是**唯一真相源**。

| 文件 | 作用 | 谁改 |
|---|---|---|
| `message.schema.json` | 报文结构、枚举、取值范围（JSON Schema 2020-12） | 手工维护 |
| `fixtures.json` | 249 条向量（110 合法 / 139 非法），每条标明必须死在哪一层 | **由 `make_fixtures.py` 生成，不要手改** |
| `make_fixtures.py` | 向量生成器 | 改 schema 后同步改这里 |
| `validate.py` | 离线校验器：wire / schema / semantics 三层 | 新增语义规则时改 |

```bash
python3 docs/protocol/v2/validate.py            # 期望：PASS: 249 vectors ...
python3 docs/protocol/v2/make_fixtures.py       # 改了 schema 之后才需要
python3 docs/protocol/v2/validate.py --case state_facts_stale   # 单条调试
```

## 三层校验

| 层 | 管什么 | 例子 |
|---|---|---|
| `wire` | 数据报层面 | 空包、>1200 B、非法 UTF-8、重复键、`NaN`、嵌套 >16、顶层不是对象 |
| `schema` | 结构与封闭枚举 | 缺字段、类型错、`heading_deg = 360`、`version = 1`、未知 `action` |
| `semantics` | schema 表达不了的跨字段规则 | `age_ms` 超上限、`connected=false` 却断言飞行事实、`rejected` 带成功码 |

每条非法向量都声明 `"layer": "wire|schema|semantics"`。**校验器必须死在指定层**——因为别的原因拒绝，说明它理解错了合同。

`validate.py` 还做覆盖率检查：schema 里每个 `type`、每个错误码、每个事件码、每个动作、每个 frame、每个 status 都必须至少有一条合法向量。**schema 加了码而向量没跟上，CI 直接红。**

## 与实现的关系

- Hub 和 `sim_uav` 都必须通过同一份 `fixtures.json`。它们各自的校验器可以手写（`sim_uav` 是 stdlib-only，不依赖 `jsonschema`），但判定结果必须逐条一致。
- `sim_uav` 会以**副本 + sha256 断言**的方式携带这份 schema（两个仓库独立，不引入子模块）：副本与 `drone_server` 侧不一致时测试直接失败。

## 加一条规则的流程

1. 改 `message.schema.json`；
2. 改 `make_fixtures.py`（新增合法向量 + 至少 3 条非法向量，标好 `layer`）；
3. 跑 `make_fixtures.py` + `validate.py`，必须全绿；
4. 时序类规则写到 `behavior.md`，分配新的 `B` 编号；
5. 同步合同正文对应小节。
