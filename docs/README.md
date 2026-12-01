# 文档索引

一份合同，两个仓库，一个参考实现。

| 文档 | 给谁看 | 内容 |
|---|---|---|
| [**UDP Control Protocol v2.0**](./UDP%20Control%20Protocol%20v2.0.md) | 所有人 | **权威合同**：12 种报文、窗口/租约、命令与任务、状态六组、扩展规则、验收等级 |
| [**实机接入指南**](./AGENT_INTEGRATION.md) | 写机载端的人 | 照着这份实现 agent：状态机、前置条件、三个最容易写错的坑、对齐流程 |
| [protocol/v2/](./protocol/v2/README.md) | 写校验器的人 | Schema、222 条向量、离线校验器、`behavior.md`（62 条带编号的时序规则） |
| [架构](./ARCHITECTURE.md) | 维护者 | 两个仓库怎么分层、为什么共享一份 `contract.py` |
| [局域网部署](./LAN_DEPLOYMENT.md) | 部署运维 | 装、起、验证、排障 |
| [公网边界](./PUBLIC_EDGE.md) | 做云端的人 | 为什么 v2 明确不认证，以及公网接入必须做什么 |

## 两个仓库

| 仓库 | 角色 | 状态 |
|---|---|---|
| `drone_server` | Hub + 网页控制台 | v2，已实现 |
| `sim_uav` | 参考 agent（模拟无人机）+ 一致性验收工具 | v2，已实现 |

对齐判据只有一条：**L1（222 条向量）+ L2（12 个场景）全绿**。

```bash
# 合同自检（不需要任何服务）
python3 docs/protocol/v2/validate.py

# 起 Hub（网页 8080，agent UDP 8081）
./scripts/run_hub.sh

# 起参考 agent（另开终端，在 sim_uav 仓库）
python3 -m sim_uav

# 黑盒验收任意 agent（不启动 Hub，工具自己当假 Hub）
python3 sim_uav/tools/conformance.py --agent 127.0.0.1:8090 --listen 0.0.0.0:8081
```
