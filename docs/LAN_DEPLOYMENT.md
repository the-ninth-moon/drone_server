# 局域网部署

目标：一台机器跑 Hub（网页 + UDP），局域网内的飞行器连上来。

## 1. 准备

Hub 需要 **Python 3.9+**（`uvicorn>=0.35` 与 `websockets>=15` 的要求）。Ubuntu 20.04 自带的 3.8 不够，用 3.9+ 建虚拟环境：

```bash
sudo apt install -y python3.11 python3.11-venv
cd drone_server
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

`jsonschema` 只给离线工具用（`docs/protocol/v2/validate.py`），Hub 运行时不依赖它。

## 2. 起服务

```bash
./scripts/run_hub.sh
```

| 端口 | 用途 |
|---|---|
| 8080/tcp | 网页控制台与 WebSocket（`/ws/v1`） |
| 8081/udp | 飞行器 agent 接入 |

环境变量（都有默认值）：

```bash
HUB_WEB_HOST=0.0.0.0 HUB_WEB_PORT=8080 \
HUB_UDP_HOST=0.0.0.0 HUB_UDP_PORT=8081 \
./scripts/run_hub.sh
```

只想跑 UDP、不开网页（协议测试、无头部署）：

```bash
.venv/bin/python -m hub --host 0.0.0.0 --port 8081
```

## 3. 验证

```bash
# 合同自检（不需要服务）
.venv/bin/python docs/protocol/v2/validate.py

# 网页与接口
curl -s localhost:8080/api/v1/drones
open http://<hub-ip>:8080/
```

网页上应该看到飞行器出现在下拉框里；选不中就说明 8081/udp 没通。

## 4. 接一台飞行器

在机载电脑上（或先用参考实现验证链路）：

```bash
# 参考实现（在 drone_server/ 目录下）
PYTHONPATH=sim_uav python3 -m sim_uav --hub-host <hub-ip> --hub-port 8081
```

第三方 agent 只需把自己的 Hub 地址配成 `<hub-ip>:8081`。接管步骤：

1. 网页点 **取得控制权** → 等 `lease 就绪`；
2. **解锁** → **起飞**；
3. 稳定 0.5 s 后 **进入速度控制**，摇杆或 GOTO；
4. 结束时 **降落** → **释放控制权**（关网页也会自动释放并归零）。

## 5. 服务化

```bash
sudo cp deploy/hub.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hub
journalctl -u hub -f
```

按实际用户和路径改 `User=`、`WorkingDirectory=`。

## 6. 排障

| 现象 | 原因 | 处理 |
|---|---|---|
| `Missing Hub environment` | 没建 `.venv` | 按第 1 节建 |
| `依赖需要 Python 3.9+` | venv 用了 3.8 | `python3.11 -m venv --clear .venv` 重装 |
| 网页显示"离线" | agent 没发 `hello`，或 8081/udp 被挡 | 先 `tcpdump -ni any udp port 8081` 看有没有包 |
| 点"取得控制权"一直不就绪 | agent 没回 `result`，或窗口没到 | 看 Hub 日志与 agent 日志；agent 必须每 100 ms 发 `window` |
| 命令回 `WINDOW_EXPIRED` | 链路延迟超过 300 ms | 让 agent 把 `hello.timing.window_ms` 调到 500–1000 |
| 命令回 `NOT_CONTROLLER` | 被别人接管了，或页面刷新后重连 | 重新点 **取得控制权** |
| 同一 `drone_id` 两台机 | 身份冲突（B104） | 改 `--drone-id` 或关掉其中一台 |
| 状态显示"过期" | agent 的状态组超时 | 检查 agent 主循环是否被阻塞（>1 s 没发 `state`） |

## 7. 上线检查

- [ ] `validate.py` 全绿
- [ ] 目标 agent 跑过 `conformance.py` 12/12
- [ ] 8081/udp 只在可信网段可达（见 [PUBLIC_EDGE.md](./PUBLIC_EDGE.md)）
- [ ] 拔掉 agent 网线：网页 3 s 内显示离线，控制权自动失效
- [ ] 杀掉 Hub：agent 3 s 内归零并悬停
