# 局域网部署

## 部署前提

- Hub 电脑和机载电脑/手机在同一可信 LAN 或热点；不要暴露端口到公网。
- Hub：Web TCP `8080`，agent V1 UDP `8081`；防火墙只允许可信网段。
- 机载 agent 的 `hub_host`/`hub_port` 指向 Hub LAN IP/8081；wire `version` 必须仍为 1。
- 使用与本文 V1 合同兼容的 drone_ws；不要并行运行其他独立 ROS `/drone/cmd_vel` 发布者。

## 启动与服务化

```bash
cd ~/drone_server
python3.9 -m venv .venv          # 需要 Python 3.9+（3.8 装不上 uvicorn>=0.35）
.venv/bin/pip install -r requirements.txt
./scripts/run_v1_hub.sh
```

可将 `deploy/drone-v1-hub.service` 安装到 `/etc/systemd/system/` 后执行
`sudo systemctl daemon-reload`、`sudo systemctl enable --now drone-v1-hub`。
查看日志：`journalctl -u drone-v1-hub -f`。停止服务：
`sudo systemctl disable --now drone-v1-hub`。

如需高德 GPS 地图，可在启动环境增加 `V1_AMAP_KEY`；未配置时控制台显示 ENU 本地轨迹
底图，控制与遥测不受影响。地图仅展示位置和本次浏览会话轨迹，不会生成地图目标命令。

## 上线检查

1. **无飞控：** 启动 `hub_v1.fake_agent`；`GET /api/v1/drones` 出现在线设备，网页能获取/释放控制权。
2. **SITL：** 启动 `drone_ws/run_sim.sh` 和 V1 SITL agent；确认 Hub 收到 `vehicle_state`、ENU/GPS 与 battery，再执行受控飞行闭环。
3. **真实 LAN：** 更换 Wi-Fi/热点 IP、重启 Hub、重启 agent，确认旧 session/lease 均不恢复且操作者必须重新取得控制权。
4. **真机：** 先拆桨台架，再受限飞行；记录 PX4 参数、软件 commit、网络条件和结果。真机步骤不由本仓库自动执行。
