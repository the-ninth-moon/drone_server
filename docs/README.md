# 文档索引

一份合同，两个仓库，一个参考实现。

| 文档 | 给谁看 | 内容 |
|---|---|---|
| [**UDP Control Protocol v2.1**](./UDP%20Control%20Protocol%20v2.0.md) | 所有人 | **权威合同**：12 种报文、窗口/租约、命令与任务、状态六组、扩展规则、验收等级 |
| [**协议图解（HTML）**](<./protocol/V2 协议图解.html>) | 第一遍读的人 | 单文件可视化导读：拓扑、时序、窗口时间轴、租约状态机、命令生命周期，浏览器直接打开 |
| [**实机接入指南**](./AGENT_INTEGRATION.md) | 写机载端的人 | 照着这份实现 agent：状态机、前置条件、三个最容易写错的坑、对齐流程 |
| [protocol/v2/](./protocol/v2/README.md) | 写校验器的人 | Schema、249 条向量、离线校验器、`behavior.md`（64 条带编号的时序规则） |
| [架构](./ARCHITECTURE.md) | 维护者 | 两个仓库怎么分层、为什么共享一份 `contract.py` |
| [兼容矩阵](./COMPATIBILITY.md) | 验收负责人 | 谁对齐了、跑过几项 |
| [局域网部署](./LAN_DEPLOYMENT.md) | 部署运维 | 装、起、验证、排障 |
| [公网边界](./PUBLIC_EDGE.md) | 做云端的人 | 为什么 v2 明确不认证，以及公网接入必须做什么 |

## 两个仓库

| 仓库 | 角色 | 状态 |
|---|---|---|
| `drone_server` | Hub + 网页控制台 | v2，已实现 |
| `sim_uav` | 参考 agent（模拟无人机）+ 一致性验收工具 | v2，已实现 |

对齐判据只有一条：**L1（249 条向量）+ L2（12 个场景）全绿**。

```bash
# A. Hub 侧 —— 都在 drone_server/ 目录下执行
python3 docs/protocol/v2/validate.py      # 合同自检，不需要任何服务
./scripts/run_hub.sh                      # 网页 8080，agent UDP 8081
python3 tools/lan_smoke.py --url http://127.0.0.1:8080 --drone-id sim-drone-01

# B. 无人机侧 —— 在 sim_uav/ 目录下执行
python3 -m sim_uav --hub-host 127.0.0.1 --hub-port 8081

# C. 黑盒验收任意 agent —— 在 uav_ws/ 目录下（不启动 Hub，工具自己当假 Hub）
python3 sim_uav/tools/conformance.py --agent 127.0.0.1:8090 --listen 0.0.0.0:8081
```
