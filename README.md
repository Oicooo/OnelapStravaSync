<p align="center">
  <img src="assets/app_icon.png" alt="OnelapStravaSync Icon" width="96" />
</p>

<h1 align="center">OnelapStravaSync</h1>

一款快速将顽鹿Onelap运动记录同步到Strava的软件。

专为使用迈金码表与顽鹿运动（Onelap）的骑行爱好者打造的 Windows 轻量桌面工具。它采用包豪斯极简美学与 macOS 质感界面设计，打破繁琐的手动导出与官方同步不稳定痛点，让你在开好网络代理后一键即可核对并批量搬运 `.fit` 骑行数据。

## 核心亮点

- **免费 Strava 账号开箱即用**：完整支持 **Strava 网页会话模式**，无需购买 Strava 付费订阅、无需申请开发者 API Key；同时也保留了订阅会员专用的官方 OAuth 2.0 API 模式。
- **自动补全顽鹿最新记录**：每次刷新自动触发顽鹿 App → 云端（`u.onelap.cn`）同步与历史窗口回填，刚骑完车即可立刻拉取，不漏一条记录。
- **智能核对上传状态**：自动比对 Strava 线上活动列表（基于 `external_id`、UTC/本地开始时间、距离与时长），精准标识 `● 已上传` / `○ 未上传`，支持单条直传与勾选批量上传。
- **高效防限流上传管线**：内置 3 并发滑动窗口预拉取、CSRF 令牌内存复用、每批最多 15 个 `.fit` 合并提交（大幅降低触发 HTTP 429 概率）以及统一进度轮询与 429 自动熔断提示。
- **纯内存流转 · 零垃圾残留**：`.fit` 二进制文件与运行日志全程仅在内存中流转，绝不写入临时文件或缓存目录；本地仅在程序同目录生成单份 Windows DPAPI 加密的 `config.json`。
- **户外轨迹纠偏（可选）**：内置纯内存 FIT 二进制解析器，按需一键完成 GCJ-02 → WGS-84 坐标无损转换并自动重算 FIT CRC-16 校验和。
- **绿色便携 · 安全分享**：采用 `--onedir` 便携形态，秒开且不向 C 盘 `%TEMP%` 解压运行库；程序本体不含任何个人账号或密钥，解压即用。

## 快速开始

1. 前往本仓库右侧 [**Releases**](https://github.com/Oicooo/OnelapStravaSync/releases) 页面下载 `OnelapStravaSync_v1.0_Portable.zip` 并解压。
2. 开启网络代理（系统代理或 TUN 模式），双击运行 `OnelapStravaSync.exe`。
3. 在左下角分别点击 **Onelap**（顽鹿账号密码）与 **Strava**（复制浏览器 Cookie / cURL，约 20 秒完成）登录。
4. 点击 **刷新** 查看记录状态，勾选未上传记录点击 **上传已选** 或单条右侧 **上传** 即可。

## 文档导航

- 📘 [用户手册（详细使用与常见问题）](docs/USER_MANUAL.md)
- 🛠️ [开发报告（技术架构、协议分析与优化复盘）](docs/DEVELOPMENT_REPORT.md)

## 从源码运行

需要 Python 3.11+（已在 Windows 11 + Python 3.13 验证）：

```powershell
pip install -r requirements.txt
python -B main.py
```

运行自动化单元测试：

```powershell
python -B -m unittest discover -s tests -v
```
