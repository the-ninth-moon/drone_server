# V1 局域网 Hub

`hub_v1/` 是本仓库唯一的 UDP Control Protocol V1 Hub。旧 DJI 服务及其数据库、
地图、视频、LLM、航线、云台和集群页面已从工作树移除；需要追溯时可从 Git 历史
提交 `3a35039` 取回，但它们不是 V1 的运行入口或依赖。

## 当前功能边界

- 支持 PX4 V1 agent 与 fake agent 的 UDP 注册、遥测、单操作者控制租约、arm、
  disarm、takeoff、land、速度控制、自动归零。飞控重启属于机载维护通道（ROS
  `/drone/control/reboot`、SSH），不经过本协议。
- 提供与旧控制台视觉一致的深色双栏网页：设备状态、飞行动作、Mode 2 双摇杆、
  系统日志和遥测卡片；所有控制输入仍只经 V1 WebSocket 和 agent lease。
- 地图是**只读遥测**：默认显示高德 GPS 位置与本次浏览会话轨迹；高德不可用（无 Key 或
  加载失败）时降级为 ENU 本地轨迹底图，带网格、HOME 十字和比例尺。两种视图都用四旋翼
  图标表示无人机：优先使用 `telemetry.heading_deg`（v1.1 起为必填字段，可为 null）显示
  真实**航向**，字段为 null 时退回由位置推算的**航迹向**；下方显示相对高度。地图不发送
  目标点、航线或地理围栏命令。
- 不含视频流、航线规划/执行、云台、LLM、集群控制、用户账号或公网认证。这些均须以
  V1 为基础单独设计和验收，不能复用旧 DJI 行为脚本。

## 地图配置

高德 JavaScript Key 属于浏览器公开配置。已按项目授权迁移原控制台的可用 Key；部署可
用自己的域名受限 Key 覆盖：

```bash
V1_AMAP_KEY='你的高德 JavaScript Key' ./scripts/run_v1_hub.sh
```

将 `V1_AMAP_KEY` 设为空字符串时，地图区域自动降级为不依赖外网的 ENU 网格。若通过
systemd 部署，推荐将替代 Key 放入受控的 systemd drop-in 或环境文件。

## 启动

需要 **Python 3.9 或更新**（`uvicorn>=0.35`、`websockets>=15` 的下限；Ubuntu 20.04
自带的 `python3` 是 3.8，请用 `python3.9` 建环境）：

```bash
cd ~/drone_server
python3.9 -m venv .venv          # 3.9+；老系统把 python3.9 换成可用的版本
.venv/bin/pip install -r requirements.txt
./scripts/run_v1_hub.sh
```

网页默认监听 `http://<Hub-IP>:8080/`；agent UDP 默认监听 `8081`。二者可分别
设置，例如：`V1_WEB_PORT=8080 V1_UDP_PORT=8081 ./scripts/run_v1_hub.sh`。

无飞控联调：

```bash
.venv/bin/python -m hub_v1.fake_agent --hub-host 127.0.0.1 --hub-port 8081
```

真实 PX4 agent 使用 `drone_ws/tools/drone_client/config.v1.example.yaml`，将
`hub_host`/`hub_port` 指向此电脑和 UDP 8081；不修改 V1 wire 字段或 agent 代码。

## 安全边界

这是可信 LAN profile，未提供公网认证或 TLS。网页关闭时 Hub 释放该网页的控制权；
agent 侧 300 ms 速度看门狗和 3 秒 lease 看门狗仍是最终保护。不要将 8080/8081
直接暴露到公网；公网接入必须使用认证加密的 Edge-to-cloud 通道。
