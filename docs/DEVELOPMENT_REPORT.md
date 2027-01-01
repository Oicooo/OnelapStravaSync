# OnelapStravaSync 开发报告

> 当前版本：`v1.1`（Rust + Tauri v2 原生重构版）  
> 平台：Windows 10 / Windows 11（64 位）  
> 技术栈：Rust 2021 · Tauri v2 · Tokio · Reqwest (`rustls-tls`) · Windows DPAPI & DWM API · 原生 HTML5/CSS3/Canvas 2D（零 Node.js）

---

## 1. 版本演进概览（v1.0 → v1.1）

| 维度 | v1.0（Python + PySide6） | v1.1（Rust + Tauri v2） |
| :--- | :--- | :--- |
| **便携包体积** | 解压 130+ MB（Zip 48.63 MB） | 解压 **5.73 MB**（Zip **2.67 MB**，缩减 94.5%） |
| **核心引擎** | Python `requests` + `ThreadPoolExecutor` | Rust 原生异步 `tokio` + `reqwest (rustls)` |
| **配置兼容性** | Windows DPAPI 单文件 `config.json` | 100% 字节级兼容 v1.0 `config.json`（无缝升级免重登） |
| **前端构建** | Qt 6 QWidget + QSS | 零 Node.js 嵌入式原生 Web UI + WebView2 无痕模式 + 退出自动清理 |
| **新增核心能力** | 基础列表 + 单条/批量上传 | 上传前自定义名称与室内骑行台标记、实时搜索与日期筛选、9+ 项骑行指标自定义增删排序、Strava `uploadLimit` 配额检测、Google Sans Flex + HarmonyOS Sans SC 字体体系、橙色半色调星云边缘加载动效 |

---

## 2. v1.1 架构设计

Rust 工程位于 [rust/](../rust/Cargo.toml) 目录，后端核心与前端界面彻底解耦并通过 Tauri IPC 命令与事件流通信：

```text
rust/
├── Cargo.toml                  # 启用 opt-level="z" + LTO + strip 极致体积优化
├── tauri.conf.json             # 无边框主窗、incognito 无痕 WebView2、内嵌 ui-web
├── capabilities/default.json   # main / log 双窗口最小权限声明
├── icons/                      # 透明底多分辨率 icon.ico 与 icon.png
├── src/
│   ├── main.rs                 # Tauri 入口、Win11 DWM 圆角、异步命令、3 路预取上传管线、退出缓存清理
│   ├── config.rs               # AppConfig 模型（含 visible_columns、web_upload_limit）与 Win32 DPAPI 加解密
│   ├── onelap.rs               # 顽鹿 u.onelap.cn 签名登录、云端懒同步回填、全指标解析与纯内存 FIT 下载
│   ├── strava.rs               # Strava 网页会话（含 uploadLimit 提取、Rails PATCH 改名/骑行台）与 OAuth API 双客户端
│   ├── matcher.rs              # 四层活动状态匹配引擎
│   └── fitconv.rs              # 纯 Rust 内存 FIT 二进制解析、GCJ-02→WGS-84 纠偏与 CRC-16 重算
└── ui-web/
    ├── index.html              # L 形一体框架、筛选与自定义列工具栏、上传确认/登录/设置弹窗
    ├── styles.css              # Google Sans Flex + HarmonyOS Sans SC 字重体系与包豪斯浅色主题
    ├── app.js                  # 动态列渲染、搜索/日期过滤、上传编辑弹窗、橙色半色调星云边缘加载引擎
    └── log.html                # 独立非模态实时运行日志窗口
```

---

## 3. v1.1 关键技术实现与问题排查记录

### 3.1 无 Windows SDK 环境下的 Rust GNU 工具链与单文件产物
- 本机 Visual Studio 未安装 Windows 10/11 SDK，导致 MSVC 目标缺少 `kernel32.lib`。
- 采用 `stable-x86_64-pc-windows-gnu` + 便携 `w64devkit`（提供 `gcc` / `dlltool` / `windres`），并在 Cargo 配置中启用 `-C link-self-contained=yes` 复用 Rust 自带 `libgcc_eh.a`。
- 最终产物通过 `objdump -p` 校验仅依赖 Windows 系统 DLL 与 `WebView2Loader.dll`（157 KB），无任何 MinGW 运行时 DLL 依赖；`OnelapStravaSync.exe` 体积仅 **5.59 MB**。
- 读取 Windows 系统代理（`reg query`）时显式附加 `CREATE_NO_WINDOW (0x08000000)`，杜绝 GUI 启动闪黑框。

### 3.2 零垃圾缓存与退出自动清理
- 所有窗口启用 `incognito: true` 避免产生浏览历史与磁盘缓存；
- 在 Tauri `RunEvent::Exit` 生命周期钩子中自动清理 `%LOCALAPPDATA%\com.oicooo.onelapstravasync` 临时 WebView2 目录，实测正常退出后该目录完全清除，本地仅保留程序同目录单份 `config.json`。

### 3.3 Windows WebView2 多窗口创建死锁修复
- **现象**：首次重构时点击左侧「日志」弹出独立窗口出现白屏卡死。
- **根因**：同步 `#[tauri::command]` 在 Windows 主 UI 线程上执行，直接调用 `WebviewWindowBuilder::build()` 会阻塞 COM STA 消息泵导致死锁。
- **修复**：将 `open_log_window` 改为 `async fn`，交由后台异步线程池调度新窗口构建，问题彻底根除。

### 3.4 Strava 网页端 HTTP 429 深度抓包排查与配额感知
- **排查**：通过隔离测试对比无 Cookie 请求、完整 Chrome `Sec-Fetch-*` 请求头以及 `/upload/select` 源码分析，确认 429 来自 Strava 后端 Rails（`istio-envoy`），并非 IP 限流或客户端请求头问题。
- **发现**：Strava 服务端对免费账号下发了显式前端与后端配额限制：`uploadLimit: 1`（*"Works for one .tcx, .fit or .gpx file 25MB or smaller. Limited to one upload per day."*）。
- **改进**：
  - 新增 `extract_upload_limit()` 自动解析并持久化账号 `web_upload_limit`；
  - `uploadLimit == 1` 时自动将每批提交上限收敛为 `1`，并在批量勾选超过 1 条时在上传确认弹窗给出清晰提醒；
  - 精准区分网页端每日配额 429 与官方 API 15 分钟窗口 429 提示语。

### 3.5 上传前自定义名称与室内骑行台标记
- **官方 API 模式**：直接在 `POST /api/v3/uploads` 多部分表单中写入 `name` 与 `trainer=1`。
- **网页 Cookie 模式**：在 FIT 上传解析获得 `strava_activity_id` 后，调用 `StravaWebClient::update_activity_metadata()`，携带复用 CSRF 令牌向 `POST /activities/{id}` 发送 Rails `_method=patch` 表单写入 `activity[name]` 与 `activity[trainer]`，且更新失败时仅记录温和日志不影响已上传成功状态。

### 3.6 更多指标解析、搜索/日期筛选与动态列引擎
- 实测分析顽鹿 `/api/otm/ride_record/list` 响应结构，完整提取 `avg_speed_kmh`、`avg_heart_bpm`、`avg_power_w`、`load_tss`、`sport_type`、`sport_type_label` 并自动计算 `is_indoor`。
- 前端实现数据驱动列注册表，支持任意指标列的勾选增删、顺序上下移动、一键恢复默认及实时持久化到 `config.json` 的 `settings.visible_columns`。
- 顶部集成实时关键词搜索与多档位日期筛选（含自定义起止日期），与侧边栏状态统计及表头全选完全联动。

### 3.7 包豪斯字体体系与橙色半色调星云边缘加载动效
- **字体**：通过 `@font-face local(...)` 将英文/数字绑定至 `Google Sans Flex`（开启 `font-optical-sizing` 与等宽数字 `tabular-nums`），中文精准映射本地 `HarmonyOS Sans SC` 各独立字重（Light 300 / Regular 400 / Medium 500 / Bold 700），解决 Windows DirectWrite 假粗体问题，同时保留其他系统的优雅回退。
- **半色调边缘星云加载动效**：受 LeiBox 流动半色调星云启发，采用原生 Canvas 2D + 域扭曲 3 倍频分形噪声场 + 5 阶色桶批绘制实现：
  - 低饱和暖陶杏橙微方点阵仅在右侧白色内容区四边内缘流动，并沿统一连续噪声坐标场向 `#F5F5F7` L 形外框轻柔外溢约 30% 宽度（更低透明度）；
  - 加载开始时从边缘平滑涌入，数据就绪后平滑退回边缘并完全停止 `requestAnimationFrame`（静止 0% CPU/GPU 占用）。

---

## 4. 质量验证

- **Rust 单元测试**：`cargo test` 5/5 全部通过（DPAPI 加密往返、FIT GCJ-02 → WGS-84 与 CRC-16、顽鹿签名与全指标解析、Strava Cookie/CSRF/去重/`uploadLimit` 解析、四层活动匹配）。
- **编译与体积校验**：`cargo build --release` 0 警告 0 错误，生成 `OnelapStravaSync.exe`（5.59 MB），纯净便携压缩包 `OnelapStravaSync_v1.1_Portable.zip` 校验不含 `config.json`。
- **实机验证**：完成 Windows 11 真机启动、免重登读取 v1.0 加密配置、独立日志窗、自定义指标列、筛选搜索、边缘半色调星云动效与优雅退出零残留校验。
