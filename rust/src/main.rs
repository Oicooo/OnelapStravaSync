#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod config;
mod fitconv;
mod matcher;
mod onelap;
mod strava;

use chrono::Local;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tauri::{AppHandle, Emitter, Manager, State, WebviewUrl, WebviewWindow, WebviewWindowBuilder};

use config::{AppConfig, AppSettings, ConfigStore};
use fitconv::convert_fit_gcj02_to_wgs84;
use matcher::{match_activities, ActivityRow};
use onelap::{OnelapActivity, OnelapClient};
use strava::{
    build_authorize_url, extract_code_from_input, run_local_oauth_flow, StravaApiClient,
    StravaError, StravaWebClient,
};

const APP_VERSION: &str = "1.1.0";
const WEB_BATCH_SIZE: usize = 15;
const PREFETCH_CONCURRENCY: usize = 3;
const MAX_LOG_LINES: usize = 2000;

struct AppState {
    store: ConfigStore,
    config: Mutex<AppConfig>,
    csrf_cache: Mutex<(String, Option<Instant>)>,
    logs: Mutex<VecDeque<String>>,
    upload_cancel: Arc<AtomicBool>,
    upload_running: Arc<AtomicBool>,
}

impl AppState {
    fn new() -> Self {
        let store = ConfigStore::new(None);
        let cfg = store.load();
        Self {
            store,
            config: Mutex::new(cfg),
            csrf_cache: Mutex::new((String::new(), None)),
            logs: Mutex::new(VecDeque::with_capacity(256)),
            upload_cancel: Arc::new(AtomicBool::new(false)),
            upload_running: Arc::new(AtomicBool::new(false)),
        }
    }

    fn snapshot_ui(&self) -> InitialStatePayload {
        let cfg = self.config.lock().unwrap();
        InitialStatePayload {
            onelap_logged_in: cfg.onelap.is_logged_in(),
            onelap_nickname: if cfg.onelap.nickname.is_empty() {
                cfg.onelap.account.clone()
            } else {
                cfg.onelap.nickname.clone()
            },
            onelap_account: cfg.onelap.account.clone(),
            strava_logged_in: cfg.strava.is_logged_in(),
            strava_auth_mode: cfg.strava.auth_mode.clone(),
            strava_athlete_name: cfg.strava.athlete_name.clone(),
            strava_client_id: cfg.strava.client_id.clone(),
            strava_web_upload_limit: cfg.strava.web_upload_limit,
            settings: cfg.settings.clone(),
            config_path: self.store.path.to_string_lossy().into_owned(),
            version: APP_VERSION.to_string(),
        }
    }
}

fn push_log(app: &AppHandle, state: &AppState, msg: impl AsRef<str>) {
    let ts = Local::now().format("%H:%M:%S");
    let line = format!("[{ts}] {}", msg.as_ref());
    {
        let mut logs = state.logs.lock().unwrap();
        if logs.len() >= MAX_LOG_LINES {
            logs.pop_front();
        }
        logs.push_back(line.clone());
    }
    let _ = app.emit("log-line", line);
}

#[cfg(windows)]
fn apply_win11_round_corners(win: &WebviewWindow) {
    use windows_sys::Win32::Graphics::Dwm::DwmSetWindowAttribute;
    if let Ok(hwnd) = win.hwnd() {
        let corner_pref: u32 = 2; // DWMWCP_ROUND
        let border_color: u32 = 0x00D6_D1D1; // COLORREF BGR for #D1D1D6
        unsafe {
            DwmSetWindowAttribute(
                hwnd.0 as _,
                33, // DWMWA_WINDOW_CORNER_PREFERENCE
                &corner_pref as *const u32 as *const _,
                std::mem::size_of::<u32>() as u32,
            );
            DwmSetWindowAttribute(
                hwnd.0 as _,
                34, // DWMWA_BORDER_COLOR
                &border_color as *const u32 as *const _,
                std::mem::size_of::<u32>() as u32,
            );
        }
    }
}

#[cfg(not(windows))]
fn apply_win11_round_corners(_win: &WebviewWindow) {}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct InitialStatePayload {
    onelap_logged_in: bool,
    onelap_nickname: String,
    onelap_account: String,
    strava_logged_in: bool,
    strava_auth_mode: String,
    strava_athlete_name: String,
    strava_client_id: String,
    strava_web_upload_limit: u32,
    settings: AppSettings,
    config_path: String,
    version: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct FetchResult {
    rows: Vec<ActivityRow>,
    total_count: u32,
    strava_warning: Option<String>,
    strava_web_upload_limit: u32,
}

#[derive(Debug, Clone, Serialize)]
struct UploadItemStarted {
    activity_id: String,
}

#[derive(Debug, Clone, Serialize)]
struct UploadItemFinished {
    activity_id: String,
    status: String,
    strava_id: String,
    message: String,
}

#[derive(Debug, Clone, Serialize)]
struct UploadProgress {
    done: usize,
    total: usize,
}

#[derive(Debug, Clone, Serialize)]
struct UploadAllFinished {
    success: usize,
    failed: usize,
    stopped: bool,
}

#[tauri::command]
fn get_initial_state(state: State<'_, AppState>) -> InitialStatePayload {
    state.snapshot_ui()
}

#[tauri::command]
fn get_logs(state: State<'_, AppState>) -> Vec<String> {
    state.logs.lock().unwrap().iter().cloned().collect()
}

#[tauri::command]
fn clear_logs(app: AppHandle, state: State<'_, AppState>) {
    state.logs.lock().unwrap().clear();
    let _ = app.emit("log-cleared", ());
}

#[tauri::command]
async fn onelap_login(
    app: AppHandle,
    state: State<'_, AppState>,
    account: String,
    password: String,
) -> Result<InitialStatePayload, String> {
    let policy = state.config.lock().unwrap().proxy_policy("onelap");
    let mut client = OnelapClient::new(String::new(), String::new(), &policy)?;
    let (token, uid, nickname) = client.login(&account, &password).await?;

    {
        let mut cfg = state.config.lock().unwrap();
        cfg.onelap.account = account.trim().to_string();
        cfg.onelap.password = password;
        cfg.onelap.token = token;
        cfg.onelap.uid = uid;
        cfg.onelap.nickname = nickname.clone();
        state.store.save(&cfg)?;
    }

    push_log(&app, &state, format!("顽鹿账号登录成功：{nickname}"));
    Ok(state.snapshot_ui())
}

#[tauri::command]
fn onelap_logout(app: AppHandle, state: State<'_, AppState>) -> Result<InitialStatePayload, String> {
    {
        let mut cfg = state.config.lock().unwrap();
        cfg.onelap = Default::default();
        state.store.save(&cfg)?;
    }
    push_log(&app, &state, "已退出顽鹿账号。");
    Ok(state.snapshot_ui())
}

#[tauri::command]
async fn strava_verify_cookie(
    app: AppHandle,
    state: State<'_, AppState>,
    raw_cookie: String,
) -> Result<InitialStatePayload, String> {
    let (strava_cfg, policy) = {
        let cfg = state.config.lock().unwrap();
        (cfg.strava.clone(), cfg.proxy_policy("strava"))
    };
    let mut client = StravaWebClient::new(strava_cfg, &policy, String::new(), None)
        .map_err(|e| e.to_string())?;
    let verified = client.verify_cookie(&raw_cookie).await.map_err(|e| e.to_string())?;
    let csrf_pair = client.csrf_state();

    {
        *state.csrf_cache.lock().unwrap() = csrf_pair;
        let mut cfg = state.config.lock().unwrap();
        cfg.strava = verified.clone();
        state.store.save(&cfg)?;
    }

    let limit_hint = if verified.web_upload_limit == 1 {
        "（检测到网页端限额：1 个文件/天）"
    } else {
        ""
    };
    push_log(
        &app,
        &state,
        format!("Strava 网页会话连接成功：{}{limit_hint}", verified.athlete_name),
    );
    Ok(state.snapshot_ui())
}

#[tauri::command]
fn strava_build_auth_url(client_id: String) -> String {
    build_authorize_url(&client_id, "http://localhost/exchange_token")
}

#[tauri::command]
async fn strava_start_oauth(
    app: AppHandle,
    state: State<'_, AppState>,
    client_id: String,
    client_secret: String,
) -> Result<InitialStatePayload, String> {
    let cid = client_id.trim().to_string();
    let csec = client_secret.trim().to_string();
    if cid.is_empty() || csec.is_empty() {
        return Err("请先填写 Client ID 和 Client Secret".into());
    }

    let cid_clone = cid.clone();
    let code = tokio::task::spawn_blocking(move || run_local_oauth_flow(&cid_clone))
        .await
        .map_err(|e| format!("授权任务异常：{e}"))?
        .map_err(|e| e.to_string())?;

    let (strava_cfg, policy) = {
        let cfg = state.config.lock().unwrap();
        (cfg.strava.clone(), cfg.proxy_policy("strava"))
    };
    let mut client = StravaApiClient::new(strava_cfg, &policy).map_err(|e| e.to_string())?;
    let updated = client
        .exchange_code(&cid, &csec, &code)
        .await
        .map_err(|e| e.to_string())?;

    {
        let mut cfg = state.config.lock().unwrap();
        cfg.strava = updated.clone();
        state.store.save(&cfg)?;
    }

    push_log(
        &app,
        &state,
        format!("Strava API 授权成功：{}", updated.athlete_name),
    );
    Ok(state.snapshot_ui())
}

#[tauri::command]
async fn strava_exchange_code(
    app: AppHandle,
    state: State<'_, AppState>,
    client_id: String,
    client_secret: String,
    raw_code: String,
) -> Result<InitialStatePayload, String> {
    let cid = client_id.trim().to_string();
    let csec = client_secret.trim().to_string();
    let code = extract_code_from_input(&raw_code);
    if cid.is_empty() || csec.is_empty() || code.is_empty() {
        return Err("请填写完整的 Client ID、Client Secret 和授权码/回调链接".into());
    }

    let (strava_cfg, policy) = {
        let cfg = state.config.lock().unwrap();
        (cfg.strava.clone(), cfg.proxy_policy("strava"))
    };
    let mut client = StravaApiClient::new(strava_cfg, &policy).map_err(|e| e.to_string())?;
    let updated = client
        .exchange_code(&cid, &csec, &code)
        .await
        .map_err(|e| e.to_string())?;

    {
        let mut cfg = state.config.lock().unwrap();
        cfg.strava = updated.clone();
        state.store.save(&cfg)?;
    }

    push_log(
        &app,
        &state,
        format!("Strava API 授权成功：{}", updated.athlete_name),
    );
    Ok(state.snapshot_ui())
}

#[tauri::command]
fn strava_logout(app: AppHandle, state: State<'_, AppState>) -> Result<InitialStatePayload, String> {
    {
        *state.csrf_cache.lock().unwrap() = (String::new(), None);
        let mut cfg = state.config.lock().unwrap();
        cfg.strava.web_cookie.clear();
        cfg.strava.access_token.clear();
        cfg.strava.refresh_token.clear();
        cfg.strava.expires_at = 0;
        cfg.strava.athlete_name.clear();
        cfg.strava.athlete_id.clear();
        cfg.strava.web_upload_limit = 0;
        state.store.save(&cfg)?;
    }
    push_log(&app, &state, "已断开 Strava 连接。");
    Ok(state.snapshot_ui())
}

#[tauri::command]
fn save_settings(
    app: AppHandle,
    state: State<'_, AppState>,
    proxy_mode: String,
    proxy_url: String,
    convert_gcj02: bool,
    default_load_pages: u32,
) -> Result<InitialStatePayload, String> {
    {
        let mut cfg = state.config.lock().unwrap();
        cfg.settings.proxy_mode = proxy_mode;
        cfg.settings.proxy_url = proxy_url.trim().to_string();
        cfg.settings.convert_gcj02 = convert_gcj02;
        cfg.settings.default_load_pages = default_load_pages.clamp(1, 20);
        state.store.save(&cfg)?;
    }
    push_log(&app, &state, "设置已保存。");
    Ok(state.snapshot_ui())
}

#[tauri::command]
fn save_visible_columns(
    state: State<'_, AppState>,
    columns: Vec<String>,
) -> Result<InitialStatePayload, String> {
    let cleaned: Vec<String> = columns
        .into_iter()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    if cleaned.is_empty() {
        return Err("至少需要保留一个显示列".into());
    }
    {
        let mut cfg = state.config.lock().unwrap();
        cfg.settings.visible_columns = cleaned;
        state.store.save(&cfg)?;
    }
    Ok(state.snapshot_ui())
}

#[tauri::command]
fn reset_config(app: AppHandle, state: State<'_, AppState>) -> InitialStatePayload {
    state.store.delete();
    *state.csrf_cache.lock().unwrap() = (String::new(), None);
    *state.config.lock().unwrap() = AppConfig::default();
    push_log(&app, &state, "已清除本地 config.json 并重置所有账号与设置。");
    state.snapshot_ui()
}

async fn fetch_onelap_once(
    cli: &OnelapClient,
    app: &AppHandle,
    state: &AppState,
    max_pages: u32,
) -> Result<(Vec<OnelapActivity>, u32, bool), String> {
    let _ = cli
        .sync_cloud_records(12, |msg| push_log(app, state, msg))
        .await?;
    cli.list_activities(max_pages, 20).await
}

async fn ensure_onelap_client_with_sync(
    app: &AppHandle,
    state: &AppState,
    max_pages: u32,
) -> Result<(Vec<OnelapActivity>, u32), String> {
    let (ol_cfg, policy) = {
        let cfg = state.config.lock().unwrap();
        (cfg.onelap.clone(), cfg.proxy_policy("onelap"))
    };
    if !ol_cfg.is_logged_in() {
        return Err("请先登录顽鹿账号".into());
    }

    let mut client = OnelapClient::new(ol_cfg.token.clone(), ol_cfg.uid.clone(), &policy)?;

    match fetch_onelap_once(&client, app, state, max_pages).await {
        Ok((acts, total, _)) => Ok((acts, total)),
        Err(err)
            if (err.contains("过期") || err.contains("失效"))
                && !ol_cfg.account.is_empty()
                && !ol_cfg.password.is_empty() =>
        {
            push_log(app, state, "顽鹿登录状态已过期，正在自动重新登录...");
            let (token, uid, nick) = client.login(&ol_cfg.account, &ol_cfg.password).await?;
            {
                let mut cfg = state.config.lock().unwrap();
                cfg.onelap.token = token;
                cfg.onelap.uid = uid;
                cfg.onelap.nickname = nick;
                let _ = state.store.save(&cfg);
            }
            let (acts, total, _) = fetch_onelap_once(&client, app, state, max_pages).await?;
            Ok((acts, total))
        }
        Err(err) => Err(err),
    }
}

#[tauri::command]
async fn fetch_activities(
    app: AppHandle,
    state: State<'_, AppState>,
    max_pages: u32,
) -> Result<FetchResult, String> {
    let pages = max_pages.clamp(1, 20);
    {
        let mut cfg = state.config.lock().unwrap();
        if cfg.settings.default_load_pages != pages {
            cfg.settings.default_load_pages = pages;
            let _ = state.store.save(&cfg);
        }
    }

    push_log(&app, &state, format!("正在拉取顽鹿骑行记录（最多 {pages} 页）..."));
    push_log(&app, &state, "正在触发顽鹿 App 云端最新数据同步...");

    let (onelap_acts, total_count) = ensure_onelap_client_with_sync(&app, &state, pages).await?;
    push_log(
        &app,
        &state,
        format!("已拉取 {} 条顽鹿记录（账号共 {total_count} 条）。", onelap_acts.len()),
    );

    let (strava_cfg, strava_policy, synced_map_snap) = {
        let cfg = state.config.lock().unwrap();
        (
            cfg.strava.clone(),
            cfg.proxy_policy("strava"),
            cfg.synced_map.clone(),
        )
    };

    let mut strava_activities = None;
    let mut strava_warning = None;

    if strava_cfg.is_logged_in() {
        let earliest_epoch = onelap_acts
            .iter()
            .filter_map(|a| a.start_dt_utc().map(|d| d.timestamp()))
            .min()
            .map(|ts| ts - 86_400);

        push_log(&app, &state, "正在拉取 Strava 活动列表以核对上传状态...");

        if strava_cfg.auth_mode == "web" {
            let (cached_csrf, csrf_ts) = state.csrf_cache.lock().unwrap().clone();
            match StravaWebClient::new(strava_cfg.clone(), &strava_policy, cached_csrf, csrf_ts) {
                Ok(mut cli) => {
                    // Warm up CSRF & detect Strava account web uploadLimit once if unknown
                    if cli.config.web_upload_limit == 0 {
                        if cli.get_csrf_token(false).await.is_ok() {
                            *state.csrf_cache.lock().unwrap() = cli.csrf_state();
                            if cli.config.web_upload_limit > 0 {
                                let mut cfg = state.config.lock().unwrap();
                                cfg.strava.web_upload_limit = cli.config.web_upload_limit;
                                let _ = state.store.save(&cfg);
                            }
                        }
                    }
                    match cli.list_activities(earliest_epoch, 20).await {
                        Ok(list) => {
                            push_log(
                                &app,
                                &state,
                                format!("已获取 Strava 对应时间段内的 {} 条活动，正在自动比对...", list.len()),
                            );
                            strava_activities = Some(list);
                        }
                        Err(e) => {
                            let w = format!("未能拉取 Strava 活动列表：{e}");
                            push_log(&app, &state, format!("警告：{w}"));
                            strava_warning = Some(w);
                        }
                    }
                }
                Err(e) => {
                    strava_warning = Some(e.to_string());
                }
            }
        } else {
            match StravaApiClient::new(strava_cfg, &strava_policy) {
                Ok(mut cli) => match cli.list_activities(earliest_epoch, 10).await {
                    Ok((list, refreshed)) => {
                        if refreshed {
                            let mut cfg = state.config.lock().unwrap();
                            cfg.strava = cli.config.clone();
                            let _ = state.store.save(&cfg);
                        }
                        push_log(
                            &app,
                            &state,
                            format!("已获取 Strava 对应时间段内的 {} 条活动，正在自动比对...", list.len()),
                        );
                        strava_activities = Some(list);
                    }
                    Err(e) => {
                        let w = format!("未能拉取 Strava 活动列表：{e}");
                        push_log(&app, &state, format!("警告：{w}"));
                        strava_warning = Some(w);
                    }
                },
                Err(e) => {
                    strava_warning = Some(e.to_string());
                }
            }
        }
    } else {
        push_log(&app, &state, "尚未连接 Strava，暂仅显示顽鹿记录列表。");
    }

    let rows = match_activities(&onelap_acts, strava_activities.as_deref(), &synced_map_snap);

    // Backfill newly discovered Strava IDs into synced_map
    {
        let mut cfg = state.config.lock().unwrap();
        let mut dirty = false;
        for row in &rows {
            if row.status == "uploaded"
                && !row.strava_id.is_empty()
                && cfg.synced_map.get(&row.onelap.activity_id) != Some(&row.strava_id)
            {
                cfg.synced_map
                    .insert(row.onelap.activity_id.clone(), row.strava_id.clone());
                dirty = true;
            }
        }
        if dirty {
            let _ = state.store.save(&cfg);
        }
    }

    push_log(
        &app,
        &state,
        format!("已同步 {} / {total_count} 条记录", rows.len()),
    );

    let web_upload_limit = state.config.lock().unwrap().strava.web_upload_limit;

    Ok(FetchResult {
        rows,
        total_count,
        strava_warning,
        strava_web_upload_limit: web_upload_limit,
    })
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct UploadTaskInput {
    activity: OnelapActivity,
    #[serde(default)]
    custom_name: String,
    #[serde(default)]
    trainer: bool,
}

struct PreparedFit {
    task: UploadTaskInput,
    fit_bytes: Vec<u8>,
    filename: String,
    #[allow(dead_code)]
    ride_type: Option<i32>,
}

#[tauri::command]
async fn start_upload(
    app: AppHandle,
    state: State<'_, AppState>,
    items: Vec<UploadTaskInput>,
) -> Result<(), String> {
    if items.is_empty() {
        return Err("没有待上传的记录".into());
    }
    if state
        .upload_running
        .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
        .is_err()
    {
        return Err("已有上传任务正在进行中".into());
    }

    let cfg_snap = state.config.lock().unwrap().clone();
    if !cfg_snap.onelap.is_logged_in() {
        state.upload_running.store(false, Ordering::SeqCst);
        return Err("请先登录顽鹿账号".into());
    }
    if !cfg_snap.strava.is_logged_in() {
        state.upload_running.store(false, Ordering::SeqCst);
        return Err("请先连接 Strava 账号".into());
    }

    state.upload_cancel.store(false, Ordering::SeqCst);
    let cancel_flag = state.upload_cancel.clone();
    let running_flag = state.upload_running.clone();

    tauri::async_runtime::spawn(async move {
        run_upload_pipeline(app.clone(), cfg_snap, items, cancel_flag).await;
        running_flag.store(false, Ordering::SeqCst);
    });

    Ok(())
}

#[tauri::command]
fn stop_upload(app: AppHandle, state: State<'_, AppState>) {
    state.upload_cancel.store(true, Ordering::SeqCst);
    push_log(&app, &state, "正在停止剩余上传任务...");
}

async fn apply_web_metadata_if_needed(
    app: &AppHandle,
    state: &AppState,
    wc: &mut StravaWebClient,
    strava_id: &str,
    task: &UploadTaskInput,
) {
    let custom_name = task.custom_name.trim();
    let need_name = !custom_name.is_empty();
    let need_trainer = task.trainer;
    if strava_id.is_empty() || (!need_name && !need_trainer) {
        return;
    }

    let name_opt = if need_name { Some(custom_name) } else { None };
    let trainer_opt = if need_trainer { Some(true) } else { None };
    match wc.update_activity_metadata(strava_id, name_opt, trainer_opt).await {
        Ok(()) => {
            *state.csrf_cache.lock().unwrap() = wc.csrf_state();
            let mut tags = Vec::new();
            if let Some(n) = name_opt {
                tags.push(format!("名称「{n}」"));
            }
            if need_trainer {
                tags.push("室内骑行台".to_string());
            }
            push_log(
                app,
                state,
                format!("  ↳ 已应用自定义属性：{}", tags.join("、")),
            );
        }
        Err(e) => {
            push_log(
                app,
                state,
                format!("  ↳ 提示：记录已上传，但更新名称/骑行台标记失败（{e}）"),
            );
        }
    }
}

async fn run_upload_pipeline(
    app: AppHandle,
    cfg_snap: AppConfig,
    items: Vec<UploadTaskInput>,
    cancel_flag: Arc<AtomicBool>,
) {
    let state = app.state::<AppState>();
    let total = items.len();
    let mut done_count = 0usize;
    let mut success_count = 0usize;
    let mut failed_count = 0usize;
    let mut stopped = false;

    let ol_policy = cfg_snap.proxy_policy("onelap");
    let st_policy = cfg_snap.proxy_policy("strava");
    let convert_gcj02 = cfg_snap.settings.convert_gcj02;
    let is_web_mode = cfg_snap.strava.auth_mode == "web";

    let mut onelap_token = cfg_snap.onelap.token.clone();
    let mut onelap_uid = cfg_snap.onelap.uid.clone();

    let emit_finish = |app: &AppHandle, act_id: &str, status: &str, strava_id: &str, message: &str| {
        let _ = app.emit(
            "upload-item-finished",
            UploadItemFinished {
                activity_id: act_id.to_string(),
                status: status.to_string(),
                strava_id: strava_id.to_string(),
                message: message.to_string(),
            },
        );
    };

    // Prepare Strava client
    let mut web_client = if is_web_mode {
        let (csrf, csrf_ts) = state.csrf_cache.lock().unwrap().clone();
        match StravaWebClient::new(cfg_snap.strava.clone(), &st_policy, csrf, csrf_ts) {
            Ok(mut c) => {
                if let Err(e) = c.get_csrf_token(false).await {
                    push_log(&app, &state, format!("Strava 会话初始化失败：{e}"));
                    for item in &items {
                        emit_finish(&app, &item.activity.activity_id, "failed", "", &e.to_string());
                        failed_count += 1;
                    }
                    let _ = app.emit(
                        "upload-all-finished",
                        UploadAllFinished {
                            success: 0,
                            failed: failed_count,
                            stopped: false,
                        },
                    );
                    return;
                }
                *state.csrf_cache.lock().unwrap() = c.csrf_state();
                if c.config.web_upload_limit > 0 {
                    let mut cfg = state.config.lock().unwrap();
                    if cfg.strava.web_upload_limit != c.config.web_upload_limit {
                        cfg.strava.web_upload_limit = c.config.web_upload_limit;
                        let _ = state.store.save(&cfg);
                    }
                }
                Some(c)
            }
            Err(e) => {
                push_log(&app, &state, format!("初始化 Strava 失败：{e}"));
                let _ = app.emit(
                    "upload-all-finished",
                    UploadAllFinished {
                        success: 0,
                        failed: total,
                        stopped: false,
                    },
                );
                return;
            }
        }
    } else {
        None
    };

    let mut api_client = if !is_web_mode {
        match StravaApiClient::new(cfg_snap.strava.clone(), &st_policy) {
            Ok(c) => Some(c),
            Err(e) => {
                push_log(&app, &state, format!("初始化 Strava API 失败：{e}"));
                let _ = app.emit(
                    "upload-all-finished",
                    UploadAllFinished {
                        success: 0,
                        failed: total,
                        stopped: false,
                    },
                );
                return;
            }
        }
    } else {
        None
    };

    let chunk_size = if is_web_mode {
        let lim = web_client
            .as_ref()
            .map(|c| c.config.web_upload_limit)
            .unwrap_or(0);
        if lim > 0 {
            (lim as usize).clamp(1, WEB_BATCH_SIZE)
        } else {
            WEB_BATCH_SIZE
        }
    } else {
        6
    };

    for chunk in items.chunks(chunk_size) {
        if cancel_flag.load(Ordering::SeqCst) {
            stopped = true;
            break;
        }

        // 3-way parallel FIT prefetch for this batch
        let sem = Arc::new(tokio::sync::Semaphore::new(PREFETCH_CONCURRENCY));
        let mut handles = Vec::with_capacity(chunk.len());

        for task in chunk {
            let _ = app.emit(
                "upload-item-started",
                UploadItemStarted {
                    activity_id: task.activity.activity_id.clone(),
                },
            );
            let permit_sem = sem.clone();
            let task_c = task.clone();
            let tok = onelap_token.clone();
            let uid = onelap_uid.clone();
            let pol = ol_policy.clone();
            let acc = cfg_snap.onelap.account.clone();
            let pwd = cfg_snap.onelap.password.clone();

            handles.push(tokio::spawn(async move {
                let _permit = permit_sem.acquire().await.unwrap();
                let mut cli = OnelapClient::new(tok, uid, &pol)?;
                let res = match cli.download_fit_bytes(&task_c.activity.activity_id).await {
                    Ok(v) => Ok(v),
                    Err(e) if (e.contains("过期") || e.contains("失效")) && !acc.is_empty() && !pwd.is_empty() => {
                        let _ = cli.login(&acc, &pwd).await?;
                        cli.download_fit_bytes(&task_c.activity.activity_id).await
                    }
                    Err(e) => Err(e),
                };
                let (mut raw_fit, ride_type, filename) = res?;
                let mut converted = false;
                if convert_gcj02 {
                    if let Ok((conv, ch)) = convert_fit_gcj02_to_wgs84(&raw_fit) {
                        raw_fit = conv;
                        converted = ch;
                    }
                }
                Ok::<(PreparedFit, bool, String, String), String>((
                    PreparedFit {
                        task: task_c,
                        fit_bytes: raw_fit,
                        filename,
                        ride_type,
                    },
                    converted,
                    cli.token,
                    cli.uid,
                ))
            }));
        }

        let mut prepared: Vec<PreparedFit> = Vec::new();
        for (idx, h) in handles.into_iter().enumerate() {
            let act = &chunk[idx].activity;
            match h.await {
                Ok(Ok((item, converted, new_tok, new_uid))) => {
                    if new_tok != onelap_token {
                        onelap_token = new_tok.clone();
                        onelap_uid = new_uid.clone();
                        let mut cfg = state.config.lock().unwrap();
                        cfg.onelap.token = new_tok;
                        cfg.onelap.uid = new_uid;
                        let _ = state.store.save(&cfg);
                    }
                    if converted {
                        push_log(
                            &app,
                            &state,
                            format!("{} 已在内存中完成 GCJ-02 → WGS-84 纠偏", act.display_title),
                        );
                    }
                    prepared.push(item);
                }
                Ok(Err(err)) => {
                    failed_count += 1;
                    done_count += 1;
                    push_log(&app, &state, format!("✖ {} 下载 FIT 失败：{err}", act.display_title));
                    emit_finish(&app, &act.activity_id, "failed", "", &err);
                    let _ = app.emit("upload-progress", UploadProgress { done: done_count, total });
                }
                Err(e) => {
                    failed_count += 1;
                    done_count += 1;
                    let msg = format!("下载任务异常：{e}");
                    emit_finish(&app, &act.activity_id, "failed", "", &msg);
                    let _ = app.emit("upload-progress", UploadProgress { done: done_count, total });
                }
            }
        }

        if prepared.is_empty() {
            continue;
        }
        if cancel_flag.load(Ordering::SeqCst) {
            stopped = true;
            for item in &prepared {
                emit_finish(&app, &item.task.activity.activity_id, "not_uploaded", "", "已取消");
            }
            break;
        }

        // Submit to Strava
        let mut pending: HashMap<String, UploadTaskInput> = HashMap::new();
        let mut rate_limited = false;

        if let Some(ref mut wc) = web_client {
            let total_kb: f64 = prepared.iter().map(|p| p.fit_bytes.len() as f64 / 1024.0).sum();
            push_log(
                &app,
                &state,
                format!(
                    "正在打包直传 {} 条 FIT 到 Strava（共 {:.1} KB，纯内存）...",
                    prepared.len(),
                    total_kb
                ),
            );
            let payload: Vec<(String, Vec<u8>)> = prepared
                .iter()
                .map(|p| (p.filename.clone(), p.fit_bytes.clone()))
                .collect();

            match wc.submit_fit_batch(&payload).await {
                Ok(subs) => {
                    *state.csrf_cache.lock().unwrap() = wc.csrf_state();
                    for (item, sub) in prepared.into_iter().zip(subs.into_iter()) {
                        let act = &item.task.activity;
                        match sub.status.as_str() {
                            "pending" if !sub.upload_id.is_empty() => {
                                pending.insert(sub.upload_id, item.task);
                            }
                            "uploaded" | "duplicate" => {
                                success_count += 1;
                                done_count += 1;
                                record_synced(&state, &act.activity_id, &sub.strava_activity_id);
                                push_log(
                                    &app,
                                    &state,
                                    format!("✓ {} ({:.2} km) {}", act.start_time_str, act.distance_km, sub.message),
                                );
                                if sub.status == "uploaded" && !sub.strava_activity_id.is_empty() {
                                    apply_web_metadata_if_needed(&app, &state, wc, &sub.strava_activity_id, &item.task).await;
                                }
                                emit_finish(&app, &act.activity_id, "uploaded", &sub.strava_activity_id, &sub.message);
                                let _ = app.emit("upload-progress", UploadProgress { done: done_count, total });
                            }
                            _ => {
                                failed_count += 1;
                                done_count += 1;
                                push_log(&app, &state, format!("✖ {} {}", act.start_time_str, sub.message));
                                emit_finish(&app, &act.activity_id, "failed", "", &sub.message);
                                let _ = app.emit("upload-progress", UploadProgress { done: done_count, total });
                            }
                        }
                    }
                }
                Err(StravaError::RateLimited(msg)) => {
                    rate_limited = true;
                    push_log(&app, &state, format!("✖ {msg}"));
                    for item in prepared {
                        failed_count += 1;
                        done_count += 1;
                        emit_finish(&app, &item.task.activity.activity_id, "failed", "", &msg);
                        let _ = app.emit("upload-progress", UploadProgress { done: done_count, total });
                    }
                }
                Err(e) => {
                    let msg = e.to_string();
                    push_log(&app, &state, format!("✖ 批量上传失败：{msg}"));
                    for item in prepared {
                        failed_count += 1;
                        done_count += 1;
                        emit_finish(&app, &item.task.activity.activity_id, "failed", "", &msg);
                        let _ = app.emit("upload-progress", UploadProgress { done: done_count, total });
                    }
                }
            }
        } else if let Some(ref mut ac) = api_client {
            for item in prepared {
                let act = &item.task.activity;
                if cancel_flag.load(Ordering::SeqCst) {
                    stopped = true;
                    emit_finish(&app, &act.activity_id, "not_uploaded", "", "已取消");
                    continue;
                }
                let kb = item.fit_bytes.len() as f64 / 1024.0;
                let final_name = if !item.task.custom_name.trim().is_empty() {
                    item.task.custom_name.trim().to_string()
                } else {
                    act.title.clone()
                };
                push_log(
                    &app,
                    &state,
                    format!(
                        "正在通过 API 提交 {} ({:.2} km, {:.1} KB{})...",
                        act.start_time_str,
                        act.distance_km,
                        kb,
                        if item.task.trainer { ", 室内台" } else { "" }
                    ),
                );
                match ac
                    .submit_fit_bytes(
                        item.fit_bytes,
                        item.filename.clone(),
                        item.filename,
                        final_name,
                        item.task.trainer,
                    )
                    .await
                {
                    Ok((sub, refreshed)) => {
                        if refreshed {
                            let mut cfg = state.config.lock().unwrap();
                            cfg.strava = ac.config.clone();
                            let _ = state.store.save(&cfg);
                        }
                        match sub.status.as_str() {
                            "pending" if !sub.upload_id.is_empty() => {
                                pending.insert(sub.upload_id, item.task);
                            }
                            "uploaded" | "duplicate" => {
                                success_count += 1;
                                done_count += 1;
                                record_synced(&state, &act.activity_id, &sub.strava_activity_id);
                                push_log(&app, &state, format!("✓ {} {}", act.start_time_str, sub.message));
                                emit_finish(&app, &act.activity_id, "uploaded", &sub.strava_activity_id, &sub.message);
                                let _ = app.emit("upload-progress", UploadProgress { done: done_count, total });
                            }
                            _ => {
                                failed_count += 1;
                                done_count += 1;
                                push_log(&app, &state, format!("✖ {} {}", act.start_time_str, sub.message));
                                emit_finish(&app, &act.activity_id, "failed", "", &sub.message);
                                let _ = app.emit("upload-progress", UploadProgress { done: done_count, total });
                            }
                        }
                    }
                    Err(StravaError::RateLimited(msg)) => {
                        rate_limited = true;
                        push_log(&app, &state, format!("✖ {msg}"));
                        failed_count += 1;
                        done_count += 1;
                        emit_finish(&app, &act.activity_id, "failed", "", &msg);
                        let _ = app.emit("upload-progress", UploadProgress { done: done_count, total });
                        break;
                    }
                    Err(e) => {
                        let msg = e.to_string();
                        push_log(&app, &state, format!("✖ {} {msg}", act.start_time_str));
                        failed_count += 1;
                        done_count += 1;
                        emit_finish(&app, &act.activity_id, "failed", "", &msg);
                        let _ = app.emit("upload-progress", UploadProgress { done: done_count, total });
                    }
                }
            }
        }

        // Unified polling for pending Strava uploads
        if !pending.is_empty() {
            let poll_deadline = Instant::now() + Duration::from_secs(60);
            let mut poll_step = 0u32;
            while !pending.is_empty() && Instant::now() < poll_deadline {
                let wait_ms = match poll_step {
                    0 => 1500,
                    1 => 2000,
                    _ => 3000,
                };
                poll_step += 1;
                tokio::time::sleep(Duration::from_millis(wait_ms)).await;

                let ids: Vec<String> = pending.keys().cloned().collect();
                let poll_res = if let Some(ref wc) = web_client {
                    wc.poll_uploads_once(&ids).await
                } else if let Some(ref mut ac) = api_client {
                    ac.poll_uploads_once(&ids).await
                } else {
                    Ok(HashMap::new())
                };

                if let Ok(resolved) = poll_res {
                    for (uid, res) in resolved {
                        if let Some(task) = pending.remove(&uid) {
                            let act = &task.activity;
                            done_count += 1;
                            if res.status == "uploaded" || res.status == "duplicate" {
                                success_count += 1;
                                record_synced(&state, &act.activity_id, &res.strava_activity_id);
                                push_log(
                                    &app,
                                    &state,
                                    format!("✓ {} ({:.2} km) {}", act.start_time_str, act.distance_km, res.message),
                                );
                                if res.status == "uploaded" && !res.strava_activity_id.is_empty() {
                                    if let Some(ref mut wc) = web_client {
                                        apply_web_metadata_if_needed(&app, &state, wc, &res.strava_activity_id, &task).await;
                                    }
                                }
                                emit_finish(&app, &act.activity_id, "uploaded", &res.strava_activity_id, &res.message);
                            } else {
                                failed_count += 1;
                                push_log(&app, &state, format!("✖ {} {}", act.start_time_str, res.message));
                                emit_finish(&app, &act.activity_id, "failed", "", &res.message);
                            }
                            let _ = app.emit("upload-progress", UploadProgress { done: done_count, total });
                        }
                    }
                }
            }

            // Remaining still processing on Strava side -> treat as submitted
            for (_, task) in pending {
                let act = &task.activity;
                success_count += 1;
                done_count += 1;
                record_synced(&state, &act.activity_id, "");
                push_log(&app, &state, format!("✓ {} 已提交，Strava 后台解析中", act.start_time_str));
                emit_finish(&app, &act.activity_id, "uploaded", "", "已提交，Strava 后台解析中");
                let _ = app.emit("upload-progress", UploadProgress { done: done_count, total });
            }
        }

        if rate_limited {
            stopped = true;
            break;
        }
    }

    push_log(
        &app,
        &state,
        format!("上传任务结束：成功 {success_count} 条，失败 {failed_count} 条"),
    );
    let _ = app.emit(
        "upload-all-finished",
        UploadAllFinished {
            success: success_count,
            failed: failed_count,
            stopped,
        },
    );
}

fn record_synced(state: &AppState, onelap_id: &str, strava_id: &str) {
    let mut cfg = state.config.lock().unwrap();
    cfg.synced_map
        .insert(onelap_id.to_string(), strava_id.to_string());
    let _ = state.store.save(&cfg);
}

#[tauri::command]
fn open_url(url: String) -> Result<(), String> {
    let trimmed = url.trim();
    if !trimmed.starts_with("https://") && !trimmed.starts_with("http://") {
        return Err("仅允许打开 HTTP/HTTPS 链接".into());
    }
    open::that(trimmed).map_err(|e| format!("打开链接失败：{e}"))
}

#[tauri::command]
async fn open_log_window(app: AppHandle) -> Result<(), String> {
    if let Some(win) = app.get_webview_window("log") {
        let _ = win.unminimize();
        let _ = win.show();
        let _ = win.set_focus();
        return Ok(());
    }

    let mut builder = WebviewWindowBuilder::new(&app, "log", WebviewUrl::App("log.html".into()))
        .title("日志 — OnelapStravaSync")
        .inner_size(680.0, 440.0)
        .min_inner_size(460.0, 280.0)
        .decorations(false)
        .resizable(true)
        .center()
        .incognito(true);

    if let Some(icon) = app.default_window_icon().cloned() {
        builder = builder.icon(icon).map_err(|e| e.to_string())?;
    }

    let win = builder.build().map_err(|e| format!("打开日志窗口失败：{e}"))?;
    apply_win11_round_corners(&win);
    Ok(())
}

fn main() {
    let app_state = AppState::new();

    let app = tauri::Builder::default()
        .manage(app_state)
        .setup(|app| {
            if let Some(main_win) = app.get_webview_window("main") {
                apply_win11_round_corners(&main_win);
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            get_initial_state,
            get_logs,
            clear_logs,
            onelap_login,
            onelap_logout,
            strava_verify_cookie,
            strava_build_auth_url,
            strava_start_oauth,
            strava_exchange_code,
            strava_logout,
            save_settings,
            save_visible_columns,
            reset_config,
            fetch_activities,
            start_upload,
            stop_upload,
            open_url,
            open_log_window,
        ])
        .build(tauri::generate_context!())
        .expect("构建 OnelapStravaSync 失败");

    app.run(|app_handle, event| {
        if let tauri::RunEvent::Exit = event {
            if let Ok(dir) = app_handle.path().app_local_data_dir() {
                for _ in 0..5 {
                    if !dir.exists() || std::fs::remove_dir_all(&dir).is_ok() {
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(80));
                }
            }
        }
    });
}
