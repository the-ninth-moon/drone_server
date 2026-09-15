# 公网接入边界

公网控制必须经由部署在 LAN 的 **Edge Hub**（本仓库 `hub_v1`）主动建立到云端的认证加密连接；Edge Hub 与 agent 之间仍是同一套 UDP V1 hello/window/lease/action/velocity 包。

```text
browser/App -- HTTPS/WSS + identity --> cloud control service
                                        ^
                                        | authenticated outbound WSS/mTLS
                                        v
                                  LAN Edge Hub -- UDP V1 --> drone_ws agent
```

## 必需的外部信息

部署前必须提供：云端域名/IP 和端口、TLS 证书策略（推荐 mTLS）、Edge Hub 身份签发/
轮换方式、用户登录与每机授权来源、审计日志保留策略，以及公网防火墙规则。没有这些
材料时不得把 8080/8081 映射或暴露到公网。

## 不变式

- 云端重连不得补发断线期间积压的动作或摇杆；重新授权、重新取得 Hub lease 和新的 agent window 后才可发送新输入。
- 300 ms agent 窗口、3 秒 agent lease 和本地 watchdog 不因公网延迟放宽。
- 云端只路由经认证的操作者；每机仍只有一个有效操作者。Edge 失去云端控制者后立即零速度并 release。
- 云端命令 result 的 `unknown` 仍代表可能执行，不能自动改用新 sequence 重试起飞。
- 公网服务不连接 ROS/MAVSDK，也不直接对机载 agent 开放入站端口。
