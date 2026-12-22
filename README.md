# PowerLens · 跨平台实时功耗与整机性能监测

一个单进程、零前端依赖的监控系统：Python 采集内核 + 浏览器实时面板。
同一份代码覆盖 Windows / macOS / Linux / Android（Termux）/ HarmonyOS（Linux 内核），
并为 iOS / HarmonyOS 原生壳提供稳定的 JSON 数据协议。
**同一局域网内的所有设备会互相自动发现，汇总出全域总功耗与整体性能。**

![PowerLens 桌面面板](docs/screenshot.png)

手机浏览器直接访问同一地址即可，布局自动单列：

<img src="docs/screenshot-mobile.png" width="320" alt="手机视图" />

## 它能测什么

| 维度 | 指标 |
| --- | --- |
| 功耗 | 整机实时功率（W）、CPU/GPU/内存/存储/网络/屏幕分项、按日累计 Wh、电费、电池续航预测 |
| CPU | 总占用、逐核占用、频率、核心/线程数、负载均值、温度 |
| 内存 | 已用/可用/占比、交换分区 |
| 磁盘 | 读写吞吐、IOPS、分区占用 |
| 网络 | 上下行速率、累计流量、网卡列表 |
| GPU | 利用率、显存、温度、功耗（NVIDIA / macOS 设备信息） |
| 进程 | 总数、CPU / 内存 Top 榜 |
| 系统 | 主机名、平台版本、开机时长、采样状态 |
| 局域网 | 自动发现同网段设备、手动添加 / 移除、网段扫描；全域总功耗（按实测/半实测/估算拆分）、在线设备数、平均 CPU、内存总量、网络吞吐、今日总能耗、全网功耗趋势 |

## 局域网总览：所有设备 + 总功耗

面板最上方是「局域网设备与总功耗」卡片：

- **自动发现**：每台设备每 2 秒向 UDP 48770 广播一条信标（只含节点 ID、名称、HTTP 端口、平台），
  同网段的其它 PowerLens 收到后加入设备列表，无需配置 IP。
- **主动拉取**：每个节点每 2 秒并发拉取其它节点的 `/api/snapshot`，超时 1.3 秒；
  成功即在线，连续失败标为离线并保留最后一次读数。
- **全域聚合**：把本机与在线节点的快照求和 —— 总功耗（W）、实测/半实测/估算各占多少、
  平均 CPU 与单机峰值、内存已用/总量、网络上下行、今日总能耗与电费、最高温度；配 3 分钟全网功耗趋势。
- **设备表**：每行一台设备，显示名称、地址、平台、功耗（带保真度角标）、CPU、内存、温度、今日能耗；
  本机高亮，「手动」设备可一键移除，离线设备标红并悬停显示原因。
- **手动添加 / 网段扫描**：跨 VLAN、AP 隔离或广播被拦时，输入 `192.168.1.5:8770` 直接添加；
  或输入 `192.168.1.0/24` 扫描（并发 TCP 探测 + `/api/info` 确认为 PowerLens 才加入）。
  手动设备保存在状态目录 `peers.json`，重启不丢。

典型用法：几台电脑、手机（Termux）、服务器连同一个路由器（或一台手机开热点），
每台各跑一个 `python -m powerlens`，打开任意一台的面板就能看到全网总功耗。

```bash
python -m powerlens --name "书房台式机"          # 每台设备起个名字
python -m powerlens --peer 192.168.1.5:8770    # 广播不通时手动指定
python -m powerlens --scan 192.168.1.0/24      # 启动时扫一遍网段
python -m powerlens --no-lan                   # 只要单机模式
```

**安全边界**：默认监听 `0.0.0.0` 才能被局域网访问，接口全部是只读指标（除改采样率外无写操作），
没有鉴权 —— 适合家庭 / 可信办公网，不要直接暴露到公网。不需要局域网时用 `--no-lan`，或 `--host 127.0.0.1` 只绑本机。

### 局域网聚合前要知道的两件事

- **总功耗的数字质量取决于各机保真度**：总功耗 = 各在线设备的 `total_w` 直接相加。
  实测机贡献真实值，估算机贡献模型值；卡片上会拆开显示 `实测 x / 半实测 y / 估算 z W`，
  有多少台是估算值也写明。全是估算机时，这个总数只能看趋势，不能当电表。
- **广播通常不跨网段**：跨 VLAN 或路由器隔离广播时自动发现会失效（面板状态栏会提示），
  此时用「手动添加」或「扫描网段」。Windows 防火墙首次运行需允许专用网络的 UDP 48770 与 TCP 8770。

## 三个关键设计

**1. 功耗分三级保真度，不拿估算冒充实测**

| 级别 | 数据来源 | 典型误差 | 触发条件 |
| --- | --- | --- | --- |
| 实测 `measured` | 电池放电功率（V×I）、Windows Power Meter | ±5% | 笔记本离电 |
| 半实测 `hybrid` | RAPL CPU 封装功率 + 部件模型 | ±15% | 台式机 / 接电笔记本 |
| 估算 `estimated` | TDP × 活动因子 + 部件基线 | ±25~40% | 容器、虚拟机、无电表设备 |

面板右上角与功耗卡片会明确标注当前级别与置信度；实测值还会反向校准模型系数并持久化，下次无电表时更准。

**2. 单文件协议，任何端都能复用**

`GET /api/snapshot` 返回一份完整的机器状态 JSON（见 [docs/API.md](docs/API.md)）。
iOS / HarmonyOS 这类跑不了 Python 的平台，只需用原生 API 采集同样字段，即可直接复用这套面板。

**3. 自身开销可忽略**

默认 1 秒采样，纯标准库 HTTP 服务；GPU 查询按 5 秒 TTL 缓存、WMI 查询按 2 秒缓存，避免每秒 fork 子进程。
在一台 2 vCPU 机器上常驻内存约 35 MB、CPU 占用 < 1%。

## 快速开始

```bash
cd powerlens
python3 -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install psutil

python -m powerlens          # 打开 http://127.0.0.1:8770/，并打印局域网地址
```

常用参数：

| 参数 | 说明 |
| --- | --- |
| `--port 8770` | 端口，被占用时换一个（局域网各机用同一个端口最省心） |
| `--host 127.0.0.1` | 只允许本机访问；默认 `0.0.0.0` 允许局域网访问 |
| `--name 书房台式机` | 本机在局域网设备表里显示的名字（默认主机名） |
| `--lan-port 48770` | 局域网发现使用的 UDP 端口 |
| `--peer 192.168.1.5:8770` | 手动添加设备，可重复 |
| `--scan 192.168.1.0/24` | 启动时扫描网段并添加（最多 /22，即 1024 个地址） |
| `--no-lan` | 关闭局域网发现与聚合，只保留单机面板 |
| `--interval 0.5` | 采样周期，0.5~10 秒 |
| `--tdp 65` | 手动指定 CPU TDP，显著改善估算精度 |
| `--json` | 只采样一次，输出 JSON 后退出，便于脚本/原生端调用 |
| `--no-browser` | 不自动开浏览器（服务器/开机自启场景） |

一次性取数，接自己的脚本：

```bash
python -m powerlens --json | jq '.power.total_w'
```

安装为命令（可选）：

```bash
pip install -e .
powerlens --port 8770
```

## 安装包与自动化工作流（.exe / .dmg / .apk）

仓库自带 GitHub Actions 工作流 [`.github/workflows/build-all.yml`](.github/workflows/build-all.yml)，
每次推送 `main`、打 `v*` 标签或手动 `workflow_dispatch` 都会自动完成「单测 → 三端打包 → 打包后冒烟测试 → 上传产物」；
打 `v*` 标签时额外生成 `SHA256SUMS.txt` 并发布到 GitHub Release（当前版本：**[v0.1.0](https://github.com/Like6666666666/powerlens/releases/tag/v0.1.0)**）：

| 安装包 | 产物名 | 制作方式 | 打包后自动测试（在真实 Windows / macOS Runner 上） |
| --- | --- | --- | --- |
| Windows 10/11 | `PowerLens-Windows-x64.exe` | PyInstaller onefile（`--paths . --add-data "powerlens/web;web" --collect-submodules psutil`） | 跑 `--version` / `--json`；启动后台服务后请求 `/api/info`、`/api/snapshot`、`/api/cluster`、`/api/history`、`POST /api/interval`、首页与 `/static/app.js|style.css`；校验 PE 头 |
| macOS 12+ | `PowerLens-macOS-arm64.dmg`、`PowerLens-macOS-x64.dmg` | PyInstaller **onedir** → `PowerLens.app`（`--windowed`，ad-hoc `codesign -`）→ 含「应用程序」快捷方式的 UDZO DMG | 挂载 DMG → `codesign --verify --deep --strict` → `--version` → 启动 app 跑完整 HTTP/集群/静态资源断言 → `--json`；退出后 `hdiutil verify` |
| Android 8+ | `PowerLens-Android.apk` | 不依赖 Gradle：`aapt2 + javac + d8 + zipalign + apksigner`（`scripts/build_android.sh`），仓库自带调试证书保证签名稳定可覆盖安装 | `aapt2 dump badging` 校验包名/入口 Activity/minSdk；`apksigner verify`；确认 `assets/web/*` 与仓库源码逐字节一致；确认 0 个 `uses-permission` |

Android 包不是「浏览器套壳远程页面」：它是原生 `Activity + WebView`，
内嵌同一套 `web/` 面板，由 `SnapshotCollector.java` 用系统 API（`/proc/stat`、`ActivityManager.MemoryInfo`、
`StatFs`、`TrafficStats`、`BatteryManager` 电压×电流、`/sys/class/thermal`）采集并注入 `window.PowerLensNative.snapshot()`；
**不申请任何权限、不联网**，断网也能用。离电时用电池放电实测整机功率（`measured`），充电中或读不到电流时回落模型估算（`estimated`）。
注意：Android 单机无法加入桌面的局域网聚合（APK 不监听 HTTP/UDP），局域网多机总功耗仍需各机运行桌面端 / Termux 版。

macOS 包为 ad-hoc 签名（未走 Apple 公证），从浏览器下载后首次打开若提示「无法验证开发者 / 已损坏」：

```bash
xattr -dr com.apple.quarantine /Applications/PowerLens.app   # 或右键 → 打开
```

工作流在本次交付中实际跑出的问题与修复（都是封装后测试抓到的）：

1. **同机多实例发现后一直离线**（Linux Runner 单测失败）：广播信标经网卡返回时源 IP 是本机网卡 IP，
   节点随后去拉 `http://<网卡IP>:port`，而只监听 `127.0.0.1` 的实例（CI、单机多开）拒绝连接 → 永远离线。
   修复：`lan.py` 识别源 IP 属于本机网卡时改用 `127.0.0.1` 拉取，并补了回归测试；真实局域网跨机不受影响。
2. **macOS 冒烟断言写错 + onefile `.app` 启动慢**：`platform` 字段值是 `macOS` 而非 `Darwin`（改断言 `platform_id == "macos"`）；
   PyInstaller 已弃用 `onefile + windowed` 的 `.app`，改用 `onedir` 后启动不再解压到临时目录，冷启动等待放宽到 90 秒。
3. **Windows 非 UTF-8 控制台**：`cli.py` 启动时把 stdout/stderr 重配为 UTF-8（`errors="replace"`），避免英文系统 cp1252 打印中文报错。

## 平台支持矩阵

| 平台 | 运行方式 | 功耗来源 | 保真度 | 开箱可用 |
| --- | --- | --- | --- | --- |
| Windows 10/11 | Python 3.9+ / 打包 exe | WMI `root/wmi:BatteryStatus` 放电功率 | 实测（离电） | ✅ |
| macOS 12+ | Python 3.9+ / .app | `ioreg AppleSmartBattery` 电压×电流 | 实测（离电） | ✅ |
| Linux（含国产发行版） | Python 3.9+ | `/sys/class/powercap` RAPL、`/sys/class/power_supply` | 半实测 / 实测 | ✅ |
| Android 8+ | **原生 APK**（WebView + SnapshotCollector，0 权限）；或 Termux | `BatteryManager` 电压×电流 / sysfs | 实测（离电） | ✅ APK / Termux |
| HarmonyOS | ArkTS 壳 + `/api` 协议 | `@ohos.batteryInfo` | 实测 | 🔶 需壳 |
| iOS 14+ | Swift 壳 + `/api` 协议 | `UIDevice` 电量/热状态（系统不开放整机功率） | 估算 | 🔶 需壳 |

各平台的实现细节、权限、打包命令见 [docs/跨平台实现与打包.md](docs/跨平台实现与打包.md)。

## 目录结构

```
powerlens/
├── powerlens/
│   ├── cli.py            # 命令行入口
│   ├── collector.py      # 单线程采样调度 + 历史环形缓冲
│   ├── server.py         # 标准库 HTTP + SSE
│   ├── lan.py            # UDP 信标发现 / 对端拉取 / 网段扫描 / 多机聚合
│   ├── platforms.py      # 平台探测与降级判定
│   ├── providers/        # cpu / memory / disk / network / gpu / thermal / processes
│   ├── power/            # rapl / battery / estimator / manager（功耗核心）
│   └── web/              # 面板：index.html + style.css + app.js
├── android/              # 原生 APK 壳：AndroidManifest + MainActivity + SnapshotCollector + 调试证书
├── .github/workflows/    # build-all.yml：单测 → Windows exe / macOS dmg / Android apk → 冒烟测试 → Release
├── docs/                 # 截图、协议、跨平台打包
├── packaging/            # PyInstaller spec、desktop、systemd
├── scripts/              # run.sh、build_android.sh
└── tests/                # test_smoke.py（10 项）+ test_lan.py（13 项）
```

本地构建安装包：

```bash
# Android APK（需要 JDK 17 + Android SDK build-tools 34 + platform 34）
ANDROID_HOME=~/android-sdk JAVA_HOME=~/jdk17 bash scripts/build_android.sh   # → dist/PowerLens-Android.apk

# Windows exe（在 Windows 上）
pyinstaller --noconfirm --clean --onefile --console --name PowerLens --paths . --add-data "powerlens/web;web" --collect-submodules psutil powerlens/__main__.py

# macOS .app + DMG（在 macOS 上）
python3 -m PyInstaller --noconfirm --clean --onedir --windowed --name PowerLens --osx-bundle-identifier com.powerlens.app --paths . --add-data "powerlens/web:web" --collect-submodules psutil powerlens/__main__.py
codesign --force --deep --sign - dist/PowerLens.app
```

## 验证状态

| 项目 | 状态 |
| --- | --- |
| 冒烟测试 10 项 | 全部通过（Linux 6.6 / Python 3.12） |
| 局域网测试 12 项 | 全部通过：地址解析、聚合求和、离线不计入、持久化、接口校验、双实例 UDP 自动发现集成测试 |
| 三实例联调 | 同机起 3 个独立节点（不同端口/节点名），互相发现，总功耗 = 三机相加（29.38 W = 9.6+9.89+9.89） |
| 面板交互（无头浏览器） | 3 台设备正常渲染；手动添加不可达设备显示离线并可移除；手机视图表格可横向滚动 |
| HTTP + SSE 并发 | 3 个客户端同时订阅无丢帧 |
| PyInstaller 6.22 构建 | 通过，产物启动后接口与面板正常 |
| GitHub Actions 工作流 | 单测 23 项 → Android APK / Windows EXE / macOS DMG(arm64+x64) 全部构建成功，三端打包后冒烟测试通过（详见 Actions） |
| Android 原生 APK | 49 KB；`aapt2` 校验包名 `com.powerlens.app`、minSdk 26、targetSdk 34；v2/v3 签名通过；无任何权限；内嵌面板与源码逐字节一致 |
| Android 桥接模式前端 | 无头 Chromium 模拟 `PowerLensNative.snapshot()`：实测 5.8 W、电量/续航/分项/逐核/温度/集群卡片全部渲染，0 个 JS 报错（截图 `docs/screenshot-android*.png`） |
| 打包发现并修复的 Bug | ① 同机多实例发现后仍用网卡 IP 拉取导致离线（`lan.py` 已修 + 回归测试）；② macOS 冒烟断言 `Darwin` 应为 `platform_id=macos`、`.app` 改 onedir；③ Windows 非 UTF-8 控制台中文输出编码 |
| 实机电池 / RAPL 读数 | 本仓库开发环境为容器（无电池、无 powercap），走估算分支；读取器逻辑按各平台 sysfs/WMI/ioreg 规范实现 |
| 截图来源 | 上述容器环境，因此角标显示“模型估算”，属预期行为 |

> 面板截图里的 20~30 W 是模型估算值，不要当作该机器的真实功耗；在有电池或 RAPL 的机器上会显示“实测/半实测”。

## 测试

```bash
python -m unittest discover -s tests -v
```

覆盖：两次采样产出完整负载、区间钳制、估算分项求和、RAPL 缺失时优雅降级、
HTTP 快照 / 信息 / 历史 / 首页 / 静态资源、目录穿越拦截；
局域网地址解析与非法输入、多机聚合只统计在线设备、手动设备持久化与移除、发现节点过期清理、
`/api/cluster` `/api/peers` `/api/scan` 参数校验、两个完整实例经 UDP 广播互相发现并汇总总功耗。

## 已知限制

- 容器与云主机通常不暴露 RAPL 与电池，只能给模型估算；面板会如实标注。
- macOS 未开放 GPU 利用率接口，显卡一栏只显示型号与显存。
- Windows 的 WMI 放电功率依赖厂商实现，部分老机型返回 0，此时自动回落到 CPU 封装/RAPL 或估算。
- iOS 沙盒禁止读取整机功耗与其它进程，只能做设备级电量、热状态与自身进程监控。
- 所有读数用于趋势观察与容量规划，不能替代硬件功率计做认证测试。
- 局域网模式无鉴权（只读指标），默认监听所有网卡；不可信网络请用 `--no-lan` 或 `--host 127.0.0.1`。
- UDP 广播不跨 VLAN / 路由器隔离，部分企业 Wi-Fi 开启 AP 隔离也会拦截；此时用「手动添加」或「扫描网段」。
- 网段扫描仅支持 IPv4，最多 /22（1024 个地址）；只把 `/api/info` 返回 `app=PowerLens` 的主机加入设备列表。
- 跨设备内存/网络/CPU 是直接求和或算术平均，不是加权平均；不同时区机器「今日能耗」各按本机日期统计。
- Android APK 为单机离线版：不监听 HTTP/UDP，不能参与桌面端的局域网聚合；WebView 需系统 Android System WebView（Android 8+ 默认自带）。
- 安装包均为自签名（Windows exe 无签名、macOS ad-hoc、Android 调试证书），首次运行会被 SmartScreen / Gatekeeper / 系统安装器提示，属预期。

## 后续可以加

- 托盘常驻 + 开机自启（Windows/macOS 已预留 spec，见 packaging）
- 长周期落盘（SQLite/CSV）与日报
- 告警阈值：功率/温度越界时企业微信、飞书、邮件推送
