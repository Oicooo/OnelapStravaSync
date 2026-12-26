# OnelapStravaSync 开发报告

> 版本：`v1.0`  
> 平台：Windows 10 / Windows 11（64 位）  
> 技术栈：Python 3.13 · PySide6 (Qt 6) · Requests · PySocks · PyInstaller (`--onedir`)

---

## 1. 项目背景与核心目标

骑行用户使用迈金码表配合 **顽鹿运动（OnelapFit）** 时，官方自带的 Strava 第三方同步偶尔存在延迟、断连或无法灵活补传历史记录的问题；同时用户希望拥有一款**无后台常驻、无本地缓存垃圾、可直观查看已上传/未上传状态、支持单条或批量提交**的桌面软件，并能安全地将便携版分享给其他骑友。

项目确立了以下核心工程原则：

1. **纯内存流水线（Zero Disk Footprint）**：`.fit` 文件下载、可选坐标纠偏、提交 Strava 均在 RAM 中流转，绝不落盘产生临时文件；运行日志仅保留在内存窗口中。
2. **便携与安全隔离**：程序本体完全无状态、不硬编码任何账号或 API 密钥；所有敏感凭证通过 Windows DPAPI (`CryptProtectData`) 绑定本机当前用户加密存储在同目录单文件 `config.json` 中。
3. **免费账号友好**：不强制要求 Strava 付费订阅或开发者 API Key，保证普通用户与被分享者均可直接使用。
4. **现代极简交互**：摒弃传统工具软件的繁杂表单与厚重边框，采用包豪斯极简与 macOS 风格 L 型一体化窗口设计。

---

## 2. 系统架构设计

项目采用清晰的分层结构，将网络协议、数据处理、持久化与 Qt 界面完全解耦：

```text
StravaAutoSubmit/
├── main.py                  # 应用入口（禁止字节码写入、浅色调色板、AppUserModelID、图标加载）
├── assets/
│   ├── app_icon.png         # 512×512 透明底橙蓝渐变 O+S 图标
│   └── app_icon.ico         # 多分辨率 Windows 图标 (16~256px)
├── core/
│   ├── config.py            # 单文件配置管理与 Windows DPAPI 加解密
│   ├── onelap.py            # 顽鹿云端认证、云端懒同步回填、列表与纯内存 FIT 拉取
│   ├── strava.py            # Strava 网页会话与 OAuth 2.0 双模式客户端、批量提交与合并轮询
│   ├── matcher.py           # 四层活动匹配引擎（精准识别已上传/未上传）
│   └── fitconv.py           # 纯 Python 内存 FIT 二进制解析、GCJ-02→WGS-84 纠偏与 CRC-16 重算
├── ui/
│   ├── main_window.py       # 无边框 Win11 圆角主窗口、L 型一体框架、矢量窗口三键、现代范围选择器
│   ├── dialogs.py           # Onelap 登录、Strava 双模式连接、设置弹窗、独立非模态日志窗口
│   ├── workers.py           # QThread 异步工作线程（含 3 并发滑动预拉取与批量合并提交）
│   └── styles.py            # 包豪斯/macOS 浅色极简 QSS 样式表
└── tests/
    └── test_core.py         # 核心协议、FIT 二进制、DPAPI、匹配引擎、批量上传与 GUI 冒烟测试
```

---

## 3. 关键技术攻关与实测踩坑复盘

### 3.1 顽鹿运动（Onelap）鉴权升级与 403 排查
- **问题**：早期开源实现调用 `https://www.onelap.cn/api/login` 登录，但在实际请求新版 OTM 记录列表接口 `/api/otm/ride_record/list` 时返回 `HTTP 403: {"code":403,"error":"Authorization fail!"}`。
- **根因定位**：分析 `u.onelap.cn` 前端构建包后发现，`www.onelap.cn/api/login` 签发的是旧版两段式 Token，而 OTM 骑行记录接口仅认可 `https://u.onelap.cn/api/login` 签发的标准三段式 JWT Token。
- **方案**：全链路统一迁移至 `https://u.onelap.cn`，并保留 MD5 密码与 `nonce + timestamp + sign` 动态签名机制；对 HTTP 401/403 触发自动静默重登一次，实现旧凭证无感升级。

### 3.2 顽鹿 App → OTM 云端“懒同步”与 30 天回填机制
- **问题**：首次拉取时发现列表停留在历史某一天（如 10 月 7 日），之后手机 App 中的十余条新骑行记录未出现。
- **根因定位**：通过 `GET /api/otm/ride_record/sync_state` 发现顽鹿 `u.onelap.cn` 服务端采用**按需懒同步**架构，仅在收到 `POST /api/otm/ride_record/capability_list`（`refresh=1`）时才会以 **30 天时间窗口** 从 App 端向 OTM 端回填数据。
- **方案**：在 [core/onelap.py](../core/onelap.py) 中实现 `sync_cloud_records()`，每次刷新自动触发云端同步并根据 `backfill_done` 与 `local_count` 增量动态步进回填（日常无缺口时 1 次请求即结束，存在历史断层时自动补齐）。

### 3.3 Strava API 订阅付费墙与双模式架构
- **问题**：实测发现 Strava 官网 `/settings/api` 页面已对免费用户关闭开发者 API 应用创建（提示“Strava API 仅向订阅者开放”）。
- **方案**：设计统一工厂 `create_strava_client()`，同时支持两种模式：
  1. **网页会话模式（默认，免费账号可用）**：利用浏览器登录态 Cookie（支持直接粘贴 `Copy as cURL`、原始 `Cookie` 头或裸 `_strava4_session` 值，自动正则提取），通过 `GET /upload/select` 获取 CSRF Token、通过 `GET /athlete/training_activities` 拉取已有活动列表、通过 `POST /upload/files` 纯内存直传 `.fit`。
  2. **官方 OAuth 2.0 API 模式（订阅会员可选）**：内置临时本地回调服务器 `OAuthCallbackServer` 实现一键浏览器授权与 Token 自动刷新。

### 3.4 四层活动匹配引擎（精准识别已上传状态）
为确保用户此前通过官方同步或手动导入的历史骑行也能被准确识别，[core/matcher.py](../core/matcher.py) 实现四级优先级比对：
1. `external_id` 精确匹配（如 `onelap_{id}.fit`）；
2. UTC 开始时间（±180 秒容差）+ 距离/时长物理相似度校验；
3. 本地时间字符串回退匹配（兼容部分码表固件时区写入偏差，采用更严格的距离容差）；
4. 本地 `synced_map` 记录兜底。

### 3.5 上传管线提速与防 HTTP 429 限流优化
初版串行上传单条记录需经历“查详情 → 下载 FIT → 拉整页 HTML 取 CSRF → POST → 串行轮询解析”，耗时约 6~15 秒/条且容易连续请求触发 Strava `HTTP 429`。优化后升级为：
1. **CSRF 内存复用**：批量上传及连续单条上传在 10 分钟窗口内复用 `csrf-token`（遇到 403/422 自动重拉重试一次），省去每条 1.5~4 秒的整页 HTML 下载；
2. **3 并发滑动窗口预拉取**：`ThreadPoolExecutor(max_workers=3)` 提前从顽鹿下载最多 3 个 `.fit` 到内存，与 Strava 上传并行流水化，上传完毕立即释放内存；
3. **15 条/批合并打包上传 + 统一进度轮询**：网页模式下利用 `/upload/files` 原生多文件字段 `files[]` 将最多 15 个 `.fit` 合并为 **1 次 POST**（请求配额消耗降低 93%），随后通过单条 `GET /upload/progress.json?ids[]=...` 合并轮询所有任务状态；
4. **HTTP 429 自动熔断**：一旦命中 `StravaRateLimitError` 立即中止本批后续请求并给出清晰冷却提示，避免延长限流时间。

### 3.6 纯内存 FIT 二进制坐标纠偏（GCJ-02 → WGS-84）
[core/fitconv.py](../core/fitconv.py) 依据 Garmin FIT 协议规范实现了零外部依赖的纯 Python 二进制扫描器：完整支持标准消息、压缩时间戳消息与开发者字段定义，仅原地修改 `Record (20)`、`Lap (19)`、`Session (18)` 中的经纬度 `sint32`（semicircles）并按官方半字节查表法重算文件尾部的 16 位 FIT CRC，保留全部功率、心率、踏频、温度等原始字段。

### 3.7 UI / UX 演进与 Windows 11 原生质感打磨
- **暗色模式兼容修复**：解决 Qt 6 在 Windows 11 系统深色模式下默认文字变白导致浅色背景不可读的问题（显式 `Fusion` + Light `QPalette` + 全量 QSS 文本色约束）。
- **异步线程按钮锁死修复**：将原本依赖 `QThread.isRunning()` 的判断改为显式状态标志 `_is_fetching` / `_is_uploading` 并监听 `finished` 信号回收线程，彻底消除失败回调瞬间按钮被锁死的竞态问题。
- **包豪斯 / macOS 视觉重构**：
  - 顶栏与左侧边栏无缝融合为 `#F5F5F7` 一体化 L 型框架，右侧纯白列表面板以 10px 内圆角嵌入；
  - 调用 Windows 11 DWM API（`DWMWA_WINDOW_CORNER_PREFERENCE=33`、`DWMWA_BORDER_COLOR=34`）实现硬件加速原生圆角；
  - 采用 `QPainter` 矢量重绘右上角最小化/最大化/关闭三键与现代范围选择胶囊；
  - 将全选交互收敛到列表表头第 1 列复选框，日志拆分为独立非模态弹出窗口；
  - 图标采用逆向 Alpha 去白边算法生成纯透明底多分辨率 `.ico`，深浅任务栏均无白边锯齿。

---

## 4. 质量验证与打包策略

- **自动化测试**：[tests/test_core.py](../tests/test_core.py) 覆盖 7 大测试场景（顽鹿签名与解析、FIT 内存 GCJ-02 转换与 CRC 校验、四层活动匹配、DPAPI 加密往返、OAuth 本地回调与 Cookie/cURL/CSRF 提取、多文件合并上传与 429 异常、PySide6 离屏 GUI 冒烟），全部 7/7 通过。
- **端到端实测**：在 Windows 11 真实网络环境下完成顽鹿登录、云端回填（86 → 103 条）、Strava 网页会话连接、240 条历史活动核对及真实 `.fit` 内存直传验证。
- **便携打包（`--onedir`）**：相较 `--onefile` 单文件模式，采用 `--onedir` 绿色便携目录打包为 `OnelapStravaSync_v1.0_Portable.zip`（48.63 MB），实现秒级启动、运行期零 `%TEMP%` 解压残留与更低杀软误报率，并自动校验压缩包内不含 `config.json`。
