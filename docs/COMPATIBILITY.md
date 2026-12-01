# 兼容矩阵

判据：L1 = 222 条向量全过；L2 = `conformance.py` 12 个场景全过。缺一不算对齐。

| 实现 | 机型 / 固件 | arm | takeoff | land | velocity | goto | event | L1 | L2 | 备注 |
|---|---|---|---|---|---|---|---|---|---|---|
| `sim_uav` | SimUAV sim-2.0.0 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 12/12 | 参考实现 |
| `drone_server` (Hub) | — | — | — | — | — | — | — | — | — | Hub 侧，用 `test_closed_loop.py` 与 sim 闭环验证 |
| 待填 | | | | | | | | | | |

## 怎么加一行

```bash
python3 sim_uav/tools/conformance.py --agent <IP>:8090 --drone-id <id>
```

把型号、固件版本、支持的 frame（`wgs84` / `enu`）、L2 通过数填进来。不支持的列写 ✗ 并注明原因（例如没有 GPS 所以不声明 `goto`）。
