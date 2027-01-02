<p align="center">
  <img src="assets/app_icon.png" alt="OnelapStravaSync Icon" width="96" />
</p>

<h1 align="center">OnelapStravaSync</h1>

一款快速将顽鹿Onelap运动记录同步到Strava的软件。

专为使用迈金码表与顽鹿运动（Onelap）的骑行爱好者打造的 Windows 轻量桌面工具。**v1.1 版本已全面采用 Rust + Tauri v2 原生重构**，体积由 48.6 MB 骤降至 **2.67 MB**（解压仅 5.73 MB），融合包豪斯极简美学、Google Sans Flex + HarmonyOS Sans SC 排版体系与橙色半色调星云边缘加载动效，开好网络代理后一键即可核对、编辑并同步 `.fit` 骑行数据。

## 界面预览

<p align="center">
  <img src="assets/screenshots/main_list.png" alt="OnelapStravaSync 主界面" width="820" />
</p>

<table>
  <tr>
    <td align="center" width="50%">
      <img src="assets/screenshots/loading_halftone.png" alt="橙色半色调星云边缘加载动效" width="100%" />
      <br /><sub>低饱和暖橙半色调星云边缘加载与 L 形外框外溢动效</sub>
    </td>
    <td align="center" width="50%">
      <img src="assets/screenshots/upload_modal.png" alt="上传前自定义名称与室内骑行台标记" width="100%" />
      <br /><sub>上传前自定义活动名称、室内骑行台标记与配额提醒</sub>
    </td>
  </tr>
</table>

## v1.1 核心亮点

- **Rust + Tauri v2 原生重构**：告别庞大运行库，原生机器码异步管线（`tokio` + `reqwest rustls`），秒级启动，绿色便携包仅含 `OnelapStravaSync.exe`（5.59 MB）与 `WebView2Loader.dll`（0.15 MB）。
- **上传前自定义名称与室内骑行台标记**：单条与批量上传前均弹出确认编辑窗口，可自由自定义 Strava 活动名称并切换「室内骑行台 (Indoor Trainer)」标记，网页会话与官方 API 双模式全面支持。
- **实时搜索与日期范围筛选**：列表顶部集成关键词即时搜索与快捷日期筛选（`全部日期` / `近 7 天` / `近 30 天` / `近 90 天` / `今年` / `自定义日期范围`），联动侧边栏计数与表头全选。
- **更多骑行指标 · 自定义增删与排序**：完整解析顽鹿记录中的 `时间`、`记录`、`距离`、`时长`、`均速`、`均心率`、`均功`、`负荷 TSS`、`骑行类型`、`状态`，点击「指标列」即可随时勾选增删、调整列顺序并自动持久化。
- **Strava 双模式 + 智能配额检测**：完整支持免费账号可用的**网页会话模式**与订阅用户专用的**官方 OAuth 2.0 API 模式**；自动解析 Strava 账号 `uploadLimit`（如免费账号每日 1 个文件限制），提前提醒并精准区分 429 原因。
- **包豪斯极简视觉与边缘星云动效**：一体化 `#F5F5F7` L 形外框 + Win11 原生 DWM 圆角 + 独立实时日志窗口；加载刷新时呈现低饱和暖橙流动半色调点阵星云，沿内容区四边呼吸并轻柔外溢至 L 形外框，数据就绪后平滑退边消失。
- **纯内存流转 · 零垃圾残留**：`.fit` 数据与日志全程仅在内存中流转，采用无痕 WebView2 且退出自动清理临时目录；本地仅在同目录保存单份 Windows DPAPI 加密的 `config.json`（与 v1.0 配置 100% 兼容，升级免重登）。

## 快速开始

1. 前往本仓库右侧 [**Releases**](https://github.com/Oicooo/OnelapStravaSync/releases) 页面下载最新版 **`OnelapStravaSync_v1.1_Portable.zip`** 并解压。
2. 开启网络代理（系统代理或 TUN 模式），双击运行 `OnelapStravaSync.exe`。
3. 点击左下角 **Onelap**（顽鹿账号密码）与 **Strava**（复制浏览器 Cookie / cURL，或配置官方 OAuth API）完成连接。
4. 点击 **刷新** 查看同步状态，可搜索、按日期筛选或自定义指标列，点击 **上传** / **上传已选** 确认名称与骑行台标记即可同步。

## 文档导航

- 📘 [用户手册（详细使用、筛选/自定义列与常见问题）](docs/USER_MANUAL.md)
- 🛠️ [开发报告（v1.0 → v1.1 Rust 重构架构、协议分析与设计演进）](docs/DEVELOPMENT_REPORT.md)

## 从源码构建（v1.1 Rust 版）

需要 Rust 工具链（已在 Windows 11 + Rust 1.101 `x86_64-pc-windows-gnu` 验证，无需 Node.js）：

```powershell
cd rust
cargo test
cargo build --release
```

> v1.0 Python + PySide6 历史版本源码与便携包已永久归档至 [v1.0 Release / Tag](https://github.com/Oicooo/OnelapStravaSync/releases/tag/v1.0)。
