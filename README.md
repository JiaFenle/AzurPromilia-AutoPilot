<div align="center">

<img src="assets/brand/banner.svg" alt="AzurPromilia-AutoPilot Banner" width="100%" />

<img src="frontend/public/apap-icon.png" alt="APAP Logo" width="120" />

# AzurPromilia-AutoPilot (APAP)

_飞遍星原，记录每一次特别的发现。_

[![Source Version](https://img.shields.io/badge/Source-v0.3.1--91-6366F1)](https://github.com/xeKapw/AzurPromilia-AutoPilot/tree/main)
![Windows](https://img.shields.io/badge/Windows-10%20%2F%2011-0078D4?logo=windows)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![License](https://img.shields.io/badge/License-AGPL--3.0--only-blue)

[![QQ群](https://img.shields.io/badge/QQ%E7%BE%A4-1126835067-12B7F5?logo=qq&logoColor=white)](https://qm.qq.com/q/CRAQ5MlAXK)

面向《蓝色星原：旅谣》（Azur Promilia）的地图航线与探索辅助工作台。

</div>

---

## ✨ 核心功能

- **纯图像识别**：基于屏幕截图、图像识别与前台模拟实现，不读取或修改游戏内存、不注入进程、不篡改游戏文件。
- **全图巡航与特殊奇波/奇波蛋发现标记**：支持多地图、多线路自动巡航与定时调度，实时识别并自动标记全地图的特殊奇波与奇波蛋点位，配合常驻扫描与发现记录管理一目了然，内置开箱即用的默认巡航线路。
- **支持后台运作**：利用 Windows 子会话实现游戏后台挂机运行，挂机期间不抢占前台键鼠与日常使用，并支持只读预览实时查看运行状态。
- **线路编辑与在线线路库**：提供可视化地图线路编辑器，支持自定义航点绘制、文件夹分组管理与导入导出，并接入在线线路库方便浏览、一键导入与分享社区路线。
- **偷蛋大王（Beta）**：针对奇波蛋点位提供自动规划、传送赶路与交互收取的探索辅助（测试阶段）。
- **刷闪与刷闪工坊（Beta）**：支持特殊奇波自动循环刷取与战斗辅助，并配套「刷闪工坊」用于自由圈定范围、规划与调试刷闪路线（测试阶段）。
- **一键资源、更新与繁体中文支持**：支持软件内多源下载大地图底图与在线一键覆盖升级；任务配置「游戏语言」选 **繁體中文**（或启动加 `--game-locale zh_TW`）即可支持繁体中文客户端，维护与扩展见 [繁体中文适配指南](docs/ZH_TW_ADAPTATION.md)。

---

## 🚀 快速开始（推荐：解压即用）

> **运行要求**：Windows 10 / 11、游戏分辨率 **`1920×1080`**、游戏内 **小地图锁定模式** 为 **锁定方向**，并具备 [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)（Win11 自带，仍会检测）。[.NET 8 Desktop Runtime x64](https://aka.ms/dotnet/8.0/windowsdesktop-runtime-win-x64.exe) 为可选增强环境：后台子会话必须安装，独立桌面与原生截图加速在安装后启用；未安装时，常规前台功能使用备用桌面与 Python 截图。Windows 自带的 .NET Framework 4.x 用于备用桌面，不能替代 .NET 8。缺少当前功能所需环境时会提示，也可在「设置 → 运行资源」打开官方安装包自行安装后重新检测或重启；无需安装 SDK。

1. 前往 [**Releases**](https://github.com/xeKapw/AzurPromilia-AutoPilot/releases/latest) 下载最新已发布的压缩包，解压到不含特殊字符的独立目录。下方以当前版本 `AzurPromilia-AutoPilot-v0.3.1-91.zip` 为例；实际文件名以对应 Release 为准。
2. 双击目录中唯一的 **`APAP-实机.exe`**（需要管理员权限以便向游戏窗口发送控制输入）启动软件。
3. **准备大地图底图（二选一）**：
   - **方式 A（软件内一键下载）**：在软件左侧进入 **「设置 → 运行资源」**，选择下载源（默认 **BWIKI**，也可切换 **promilia.wiki** 或 **GitHub Release**），勾选新芽山谷 / 弗利斯地图一键下载。
   - **方式 B（GitHub 手动下载）**：前往 [**公测大地图资源包 (OBT)**](https://github.com/xeKapw/AzurPromilia-AutoPilot/releases/tag/obt) 下载 `sprout_valley.png` 与 `felis.png`，放入解压目录下的 **`assets\map\`** 文件夹，重启软件即可：
     ```text
     AzurPromilia-AutoPilot-v0.3.1-91\
     └── assets\
         └── map\
             ├── sprout_valley.png
             └── felis.png
     ```
     > 如需历史三测底图归档，可前往 [**三测大地图资源包 (CBT3)**](https://github.com/xeKapw/AzurPromilia-AutoPilot/releases/tag/cbt3)。

---

## 在 APAP 内使用云游戏（实验）

1. 在本机桌面模式下停止当前任务，点击标题栏的 **云游戏**。在内嵌的[官方网页](https://azurpromilia.manjuu.com/cloudgame)手动登录并开始游戏。排队、验证码和进入游戏确认都需要在网页里完成。
2. 使用 16:9、至少 1280×720 的串流，游戏内将小地图设为锁定方向。等标题栏显示 **云游戏已连接**，确认角色已进入游戏世界，再点 **返回工作台**。
3. 选择航线启动巡航，或打开 **常驻扫描**。网页收起后继续取帧，无需置顶或开启 Windows 子会话。建议先用 **固定镜头 WASD** 短程测试。转镜头依赖网页接收相对鼠标事件，尚需实机验证。
4. 登录过期或画面中断时，APAP 会停止发送新的操作。点击标题栏提示回到网页，恢复画面后检查任务状态，按需继续或重新启动。结束时先在网页内退出游戏，再点 **关闭云游戏并切回 Windows**。仅收起网页可能继续消耗云游戏时长。

登录状态保存在本机独立的 WebView2 配置目录 `%LOCALAPPDATA%\APAP\cloudgame`。每次启动默认使用 Windows 游戏窗口。手飞录制、录制跟飞、原生按键宏和偷蛋仍需 Windows 游戏窗口。

## 🛠️ 从源码运行

需提前准备 Python 3.12（推荐 [uv](https://docs.astral.sh/uv/)）、Node.js 22.13+（22.x）或 24+ 与 WebView2 Runtime：

```powershell
git clone https://github.com/xeKapw/AzurPromilia-AutoPilot.git
cd AzurPromilia-AutoPilot
uv sync --locked
.\tools\frontend.ps1 ci
.\tools\frontend.ps1 run build
.venv\Scripts\python.exe -B app_desktop.py
```

- 默认以演示模式启动（不连接游戏）。
- 实机运行请以管理员权限添加 `--real` 参数启动，并按上方说明准备好大地图底图。

开发入口与离线检查见 [开发指南](docs/DEVELOPMENT.md)；打包与发布核对见 [发布工程说明](docs/COMMERCIAL_RELEASE.md)。第三方组件和素材分别见 [第三方组件说明](docs/THIRD_PARTY.md) 与 [素材来源说明](docs/ASSET_SOURCES.md)。

### 本机 Agent 巡航接口

启动 APAP 时用 `--port` 指定固定端口，并在启动环境中设置 `KIBO_TOKEN`。Agent 连接同一台机器的 `http://127.0.0.1:<端口>`，写请求携带 `X-Kibo-Token` 请求头。工具定义见 `/openapi.json`。

1. 用 `GET /api/maps` 获取地图 ID，再用 `GET /api/maps/{mid}/routes` 查询对应的路线 ID。
2. 调用 `POST /api/maps/{mid}/patrol/selection`，传入 `{"route_ids": ["路线ID"]}`，一次设定执行地图和勾选路线。
3. 确认 `GET /api/gates` 返回的各项检查通过，再用相同地图和路线列表调用 `POST /api/maps/{mid}/patrol/start`。两个接口都要求至少传一条路线。启动成功表示引擎接受请求，实际进度可用 `GET /api/snapshot` 查询。如需停止，调用 `POST /api/engine/stop`。

---

## 💬 交流与反馈

- **官方交流 QQ 群**：**`1126835067`**（[点击直接加群](https://qm.qq.com/q/CRAQ5MlAXK)）
- **问题反馈**：请在 [Issues](https://github.com/xeKapw/AzurPromilia-AutoPilot/issues) 或群内反馈，建议附上软件「关于与诊断」页中的**脱敏摘要**与复现步骤（切勿泄露本机路径或个人账号信息）。
- **版本更新**：可在软件左侧「设置 → 关于与诊断」点击 **「检查更新」**，直接获取并下载 GitHub Releases 最新版本。
- **存储管理**：在「设置 → 存储管理」按时间、地图或批次统计。停止任务并等待下载结束后，选择分类 → 预览清理 → 确认清理。日志与调试截图删除后无法恢复，反馈问题前请先导出诊断包。走廊缓存需额外确认，下次使用时重新生成。发现证据、标注、报告、底图、模型、配置和航线不在手动清理范围内。此功能不新增自动清理任务。

---

## ⚖️ 版权声明与开源许可

- **开源协议**：本项目源代码采用 [**GNU AGPL-3.0-only**](LICENSE) 协议开源，第三方开源组件保留各自原许可（详见 [NOTICE](NOTICE) 与 [LICENSES](LICENSES/README.md)）。
- **游戏素材版权**：**所使用的游戏图片、动画、音频及原文文本，其版权均属于上海蛮啾网络科技有限公司。**
- **第三方地图与资料来源**：[BWIKI（哔哩哔哩游戏 Wiki）](https://wiki.biligame.com/ap/)、[promilia.wiki](https://promilia.wiki)。
- **免责声明**：本项目为免费、非官方开源学习与辅助工具，不提供任何形式担保，不保证账号安全；请自行了解并遵守游戏用户协议。
