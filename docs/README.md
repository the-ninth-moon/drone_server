# 文档索引

一份合同，统一维护在 `drone_server/` 内（包含 Hub、内置参考机 `sim_uav/` 与协议规范）。

| 文档 | 给谁看 | 内容 |
|---|---|---|
| [**UDP Control Protocol v2.1**](./UDP%20Control%20Protocol%20v2.0.md) | 所有人 | **权威合同**：12 种报文、窗口/租约、命令与任务、状态六组、扩展规则、验收等级 |
| [**协议图解（HTML）**](<./protocol/V2 协议图解.html>) | 第一遍读的人 | 单文件交互式可视化手册：拓扑、时序、`flight_phase` 演示、`sim_uav` 与 ROS 1 PX4 实战对照 |
| [**实机接入指南**](./AGENT_INTEGRATION.md) | 写机载端的人 | 状态机、前置条件、三个常见坑、v2.1 真机适配清单（`timeout_ms`/`flight_phase`/`goto` 包络/`x-`） |
| [protocol/v2/](./protocol/v2/README.md) | 写校验器的人 | Schema、249 条向量、离线校验器、`behavior.md`（64 条带编号时序规则） |
| [架构](./ARCHITECTURE.md) | 维护者 | `hub/` 与 `sim_uav/` 分层设计、为什么共享同一份 `contract.py` |
| [兼容矩阵](./COMPATIBILITY.md) | 验收负责人 | `sim_uav`、`drone_ws` (ROS 1 + PX4 SITL) 与 Hub 的 L1/L2 对齐记录 |
| [局域网部署](./LAN_DEPLOYMENT.md) | 部署运维 | 安装、启动、验证与排障 |
| [公网边界](./PUBLIC_EDGE.md) | 做云端的人 | 为什么 v2 明确不做认证，以及公网接入必须加什么 |

## 核心组件与外部机载端

| 组件 / 仓库 | 角色 | 状态 |
|---|---|---|
| `hub/` | 地面控制 Hub + Web 控制台 | **v2.1**，已实现 |
| `sim_uav/` | 同仓内置参考机（模拟无人机）+ 一致性验收工具 | **v2.1**，12/12 通过 |
| `drone_ws`（外部独立仓） | Orin NX ROS 1 Noetic + PX4 v1.14.3 SITL / 实机桥接 | **v2.1**，`--profile real` 12/12 通过 |

对齐判据只有一条：**L1（249 条向量）+ L2（12 个场景）全绿**。

```bash
# 均在 drone_server/ 根目录下执行：
python3 docs/protocol/v2/validate.py                                # 1) L1 249 条向量自检
./scripts/run_hub.sh                                                # 2) 启动 Hub（网页 8080，UDP 8081）
PYTHONPATH=sim_uav python3 -m sim_uav --hub-host 127.0.0.1          # 3) 启动内置模拟无人机
python3 tools/lan_smoke.py --url http://127.0.0.1:8080 --drone-id sim-drone-01
python3 sim_uav/tools/conformance.py --agent 127.0.0.1:8090 --listen 0.0.0.0:8081
```
