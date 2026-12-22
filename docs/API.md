# PowerLens 数据协议

面板只是 `/api/snapshot` 的一个消费者。任何语言的原生壳（Android Kotlin、HarmonyOS ArkTS、iOS Swift、嵌入式 Go）
只要产出同结构 JSON，就能直接复用 `powerlens/web` 面板，或接入自有采集端。

服务默认监听 `127.0.0.1:8770`，全部接口为 GET，除 `/api/interval` 外无副作用，无鉴权（默认只绑本机）。

## 接口一览

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/` | 面板首页 |
| GET | `/static/*` | 前端静态资源 |
| GET | `/api/snapshot` | 当前一次完整采样（推荐给脚本/原生端） |
| GET | `/api/stream` | SSE 实时推送，内容同 snapshot |
| GET | `/api/history?limit=180` | 环形历史，最多 1800 点 |
| GET | `/api/info` | 平台能力矩阵、版本、采样周期、节点 ID |
| POST | `/api/interval` | 调整采样周期，body：`{"interval": 2}` |
| GET | `/api/cluster` | 局域网设备列表 + 全域总功耗/性能聚合 + 全网趋势 |
| POST | `/api/peers` | 手动添加设备，body：`{"address": "192.168.1.5:8770"}` 或 `{"host":"...","port":8770}` |
| DELETE | `/api/peers` | 移除手动设备，body：`{"key": "192.168.1.5:8770"}` |
| POST | `/api/scan` | 扫描 IPv4 网段并添加，body：`{"cidr": "192.168.1.0/24", "port": 8770}` |

## snapshot 结构

```jsonc
{
  "ts": 1797851430031,                 // 毫秒时间戳
  "iso": "2026-12-21T19:10:30+08:00",  // 本地时区 ISO8601
  "uptime_s": 711.0,                   // 系统开机时长
  "agent_uptime_s": 33.0,              // 采集器运行时长

  "cpu": {
    "percent": 11.6,                   // 总占用 %
    "per_core": [15.2, 8.0],           // 逐核 %
    "cores": 2, "threads": 2,          // 物理核 / 逻辑线程
    "freq_mhz": 2600.0,
    "freq_max_mhz": null,              // 部分平台不可得
    "load": [0.43, 0.33, 0.16],        // 1/5/15 分钟负载，Windows 为 null
    "temp_c": null,                    // 无传感器时为 null
    "model": "Intel(R) Xeon(R) Platinum 8457C"
  },

  "memory": {
    "total_gb": 3.94, "used_gb": 0.67, "available_gb": 3.27, "percent": 17.0,
    "swap_percent": 0.0, "swap_used_gb": 0.0, "swap_total_gb": 0.0
  },

  "disk": {
    "read_mbps": 0.0, "write_mbps": 0.0, "read_iops": 0.0, "write_iops": 0.0,
    "partitions": [
      { "device": "/dev/nvme0n1p2", "mount": "/", "total_gb": 465.0, "used_gb": 210.0, "percent": 45.2 }
    ]
  },

  "network": {
    "up_mbps": 0.04, "down_mbps": 0.05,
    "sent_gb": 0.01, "recv_gb": 0.01,
    "interfaces": [ { "name": "eth0", "sent_gb": 0.01, "recv_gb": 0.0 } ]
  },

  "gpu": {
    "available": true,
    "source": "nvidia-smi",            // 或 system_profiler / null
    "gpus": [
      { "name": "NVIDIA GeForce RTX 4060 Laptop GPU",
        "util_percent": 12.0, "mem_used_mb": 1024.0, "mem_total_mb": 8188.0,
        "temp_c": 48.0, "power_w": 18.4 }
    ],
    "processes": [],                   // 计算进程（NVIDIA）
    "note": null
  },

  "thermal": {
    "max_temp_c": 54.0,
    "temps": [ { "group": "coretemp", "label": "Package id 0", "current": 54.0, "high": 100.0, "critical": 100.0 } ],
    "fans": [ { "group": "thinkpad", "label": "fan1", "rpm": 2100 } ]
  },

  "processes": {
    "count": 39,
    "top_cpu": [ { "pid": 417, "name": "chrome", "cpu": 12.0, "mem": 3.1, "rss_mb": 420.5, "user": "me" } ],
    "top_mem": [ /* 同结构，按 rss_mb 排序 */ ]
  },

  "power": {
    "total_w": 12.3,
    "breakdown": { "cpu": 7.9, "gpu": 0.0, "dram": 0.21, "storage": 0.4,
                   "network": 0.19, "display": 0.0, "base": 3.6 },
    "cpu_w": 7.9, "gpu_w": 0.0, "other_w": 4.4,

    "source": "model",                 // battery | rapl | wmi | sysfs | ioreg | model
    "mode": "estimated",               // measured | hybrid | estimated | unavailable
    "confidence": 0.5,                 // 0~1，前端显示为百分比
    "measured": false,
    "cpu_measured": false,
    "tdp_model": 45.0,                 // 本次估算采用的 TDP
    "calibration": 1.0,                // 模型校准系数（实测反向学习）
    "note": "本机未暴露 RAPL/电池功率接口，显示的是模型估算值",

    "rapl": { "available": false, "package_w": null },
    "battery": null,                   // 有电池时见下
    "battery_present": false,
    "runtime_min": null,               // 放电时的续航预测（分钟）

    "session_wh": 0.094, "today_wh": 0.924, "lifetime_wh": 0.92,
    "session_cost": 0.0001, "today_cost": 0.0006,
    "energy_available": true,
    "session_min": 0.6
  },

  "host": {
    "name": "workstation", "platform": "Linux", "platform_id": "linux",
    "release": "6.6.0", "machine": "x86_64", "version": "0.1.0"
  }
}
```

### battery 子对象

```jsonc
{
  "available": true,
  "source": "sysfs",                 // sysfs | ioreg | wmi
  "percent": 87.0,
  "state": "Discharging",            // Charging | Discharging | Full | Not charging
  "plugged": false,
  "watts": 12.4,                     // 功率绝对值；充电时也有读数
  "energy_now_wh": 45.2,
  "energy_full_wh": 52.0
}
```

### 功耗口径约定

- `mode=measured` 时 `total_w` 来自硬件（电池 V×I 或系统计数器），误差量级 ±5%。
- `mode=hybrid` 时 `breakdown.cpu` 为 RAPL 实测，其余为模型，`total_w` 为两者相加。
- `mode=estimated` 时全部为模型：`TDP × (0.10 + 0.90 × u^1.15) × 频率修正` + 内存/存储/网络/屏幕/主板基线。
- 只有 `mode=measured` 会触发校准；校准系数随 `~/.local/state/PowerLens/energy.json` 持久化。
- `total_w` 为 0 且 `mode=unavailable` 表示功耗子系统异常，其余指标仍然可用。

## SSE

`GET /api/stream` 返回 `text/event-stream`，每个采样周期一条 `data:`，首帧立即下发：

```
data: {"ts":1797851430031,"cpu":{...},...}

: ping
```

断线由浏览器 `EventSource` 自动重连；服务端每 15 秒补一个 `: ping` 心跳。

## history

```json
{ "count": 3, "interval": 1.0,
  "points": [ { "ts": 1797851383721, "cpu": 3.0, "mem": 16.6, "power": 9.59,
                "gpu": null, "temp": null, "net_down": 0.01, "net_up": 0.01 } ] }
```

`points` 为环形缓冲，默认上限 1800 点（`--history` 可调），进程退出即释放，不落盘。

## info

```json
{
  "platform": "linux", "platform_label": "Linux", "python": "3.12.11",
  "fidelity": "estimated",
  "sensors": { "rapl": false, "battery": false, "gpu": false, "thermal": true },
  "app": "PowerLens", "version": "0.1.0",
  "interval": 1.0, "samples": 4, "price": 0.6, "tdp_override": null,
  "node_id": "c47e177eae36",      // 节点稳定 ID，保存在状态目录 node.json
  "lan_enabled": true,            // 是否启用局域网发现与聚合
  "lan_port": 48770               // 局域网发现 UDP 端口
}
```

## 局域网发现与聚合

### 发现协议（UDP 48770 广播）

每台设备每 2 秒向 `255.255.255.255`、各网卡广播地址（以及同机联调用的 `127.255.255.255`）发送一条信标，
同时监听同一端口（`SO_REUSEADDR` + `SO_REUSEPORT`）。信标只用于发现，不携带监控数据：

```json
{"app":"PowerLens","node_id":"c47e177eae36","name":"书房台式机","http_port":8770,
 "platform":"linux","platform_label":"Linux","version":"0.1.0"}
```

收到信标后，节点把 `信标源 IP + http_port` 记为对端，每 2 秒并发拉取对端的 `/api/snapshot`（超时 1.3 秒，
直连不走系统代理）。10 秒内无成功拉取判为离线；非手动节点 30 秒无信标自动移除。

### cluster 结构

```jsonc
{
  "enabled": true,
  "node_id": "c47e177eae36", "name": "书房台式机",
  "ip": "192.168.1.20", "port": 8770,
  "udp_port": 48770, "udp_error": null,      // 端口被占用等发现异常时给出原因
  "updated_at": 1797851430031,

  "summary": {
    "devices_total": 3, "devices_online": 3,
    "power_total_w": 74.3,                   // 仅在线设备求和
    "power_by_mode": { "measured": 18.3, "hybrid": 30.0, "estimated": 26.0 },
    "power_estimated_devices": 1,
    "avg_cpu_percent": 44.0, "max_cpu_percent": 46.2,
    "mem_used_gb": 3.1, "mem_total_gb": 12.0, "mem_percent": 26.0,
    "net_down_mbps": 0.04, "net_up_mbps": 0.06,
    "today_wh": 1.08, "today_cost": 0.0006,
    "max_temp_c": null,
    "platforms": { "Linux": 2, "Windows": 1 }
  },

  "devices": [                               // 本机排第一，其后在线优先、功耗降序
    {
      "key": "self", "node_id": "c47e177eae36", "name": "书房台式机",
      "ip": "192.168.1.20", "port": 8770,
      "platform": "linux", "platform_label": "Linux", "version": "0.1.0",
      "is_self": true, "manual": false, "online": true, "error": null,
      "power_w": 25.6, "power_mode": "estimated", "power_source": "model",
      "cpu_percent": 46.0, "mem_percent": 26.0, "mem_used_gb": 1.0, "mem_total_gb": 4.0,
      "temp_c": null, "today_wh": 0.37, "net_down_mbps": 0.01, "net_up_mbps": 0.02,
      "ts": 1797851430031
    },
    {
      "key": "10.0.0.8:8770",                // 手动添加的设备以 host:port 为 key
      "node_id": null, "name": "10.0.0.8", "ip": "10.0.0.8", "port": 8770,
      "platform": "unknown", "platform_label": "未知",
      "is_self": false, "manual": true, "online": false,
      "error": "连接超时或无响应",             // 离线原因，鼠标悬停可见
      "power_w": null, "power_mode": null /* 其余指标同样为 null */
    }
  ],

  "peers": [ { "key": "...", "ip": "10.0.0.8", "port": 8770, "manual": true } ],
  "history": [ { "ts": 1797851430031, "power": 74.3, "cpu": 44.0, "online": 3 } ]
}
```

聚合口径：

- `power_total_w` = 在线设备 `power.total_w` 之和；离线设备不计入。`power_by_mode` 同时给出实测/半实测/估算各贡献多少。
- `avg_cpu_percent` 为在线设备 `cpu.percent` 的算术平均，`max_cpu_percent` 为单机峰值。
- 内存、网络、今日能耗为在线设备求和；`platforms` 只统计在线设备。
- `history` 为全网总功耗的 180 点环形历史（约 6 分钟，每 2 秒一点）。

### peers / scan 返回

```jsonc
// POST /api/peers → 200
{ "ok": true, "peer": { "key": "10.0.0.8:8770", "node_id": null, "name": "10.0.0.8",
                         "ip": "10.0.0.8", "port": 8770, "manual": true } }
// 失败 → 400 {"ok": false, "error": "不能添加本机自身"}

// DELETE /api/peers → 200 {"ok": true}；不存在 → 404 {"ok": false}

// POST /api/scan → 200
{ "ok": true, "cidr": "192.168.1.0/24", "port": 8770,
  "scanned": 254, "found": ["192.168.1.20", "192.168.1.31"], "self_skipped": true }
// 失败 → 400 {"ok": false, "error": "网段过大（16777214 个地址），最多 1024 个"}
```

- 手动设备与「手动添加后被信标升级为已发现」的节点写入状态目录 `peers.json`，重启后自动恢复。
- 扫描：TCP 连接超时 0.25 秒 × 64 并发，端口开放后再请求 `/api/info` 校验 `app == "PowerLens"`，
  校验通过才加入；本机自身会被跳过（`self_skipped: true`）。单个网段最多 1024 个地址（/22）。

## 稳定性承诺

- 字段只增不减；新增字段不影响旧客户端。
- 所有数值单位固定：功率 W、能量 Wh、速率 MB/s（网络与磁盘统一按 1 MB = 1024×1024 B）、容量 GB、时间戳 ms。
- 任何平台读不到的指标返回 `null` 或空数组，不省略字段，客户端可安全按 schema 取值。
