//! Strava dual-mode client:
//! - Web Cookie mode (default, works for FREE Strava accounts, 15-file batch upload, CSRF caching)
//! - Official API v3 OAuth 2.0 mode (for Strava Paid Subscribers)

use chrono::{DateTime, Utc};
use regex::Regex;
use reqwest::multipart::{Form, Part};
use reqwest::Client;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashMap;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use url::Url;

use crate::config::{ProxyPolicy, StravaConfig};
use crate::onelap::build_http_client;

const STRAVA_WEB_BASE: &str = "https://www.strava.com";
const STRAVA_AUTH_URL: &str = "https://www.strava.com/oauth/authorize";
const STRAVA_TOKEN_URL: &str = "https://www.strava.com/oauth/token";
const STRAVA_API_BASE: &str = "https://www.strava.com/api/v3";

#[derive(Debug, thiserror::Error)]
pub enum StravaError {
    #[error("{0}")]
    General(String),
    #[error("{0}")]
    RateLimited(String),
}

pub fn rate_limit_message(is_web_mode: bool, web_upload_limit: u32) -> String {
    if !is_web_mode {
        return "触发 Strava API 频率限制（HTTP 429），已暂停后续提交。请等待约 15 分钟（整点 15 分重置）后再试。".into();
    }
    if web_upload_limit == 1 {
        "触发 Strava 网页端每日上传配额限制（当前账号限制 1 个文件/天），已暂停后续提交。该限制绑定账号而非网络节点，请等待次日配额重置后再试（或使用官方 API 模式）。".into()
    } else if web_upload_limit > 1 {
        format!(
            "触发 Strava 网页端上传频率/配额限制（HTTP 429，当前页面上限 {web_upload_limit} 个/批），已暂停后续提交。请等待配额重置后再试。"
        )
    } else {
        "触发 Strava 网页端上传频率/每日配额限制（HTTP 429），已暂停后续提交。Strava 免费账号通常限制每天仅上传 1 个文件（绑定账号，换节点无效），请等待次日配额重置后再试。".into()
    }
}

#[derive(Debug, Clone)]
pub struct StravaActivity {
    pub activity_id: String,
    #[allow(dead_code)]
    pub name: String,
    pub start_dt_utc: Option<DateTime<Utc>>,
    pub start_date_local: String,
    pub distance_m: f64,
    pub elapsed_time: f64,
    pub moving_time: f64,
    pub external_id: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UploadSubmission {
    pub status: String, // "uploaded" | "duplicate" | "pending" | "failed"
    pub upload_id: String,
    pub strava_activity_id: String,
    pub message: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UploadResult {
    pub status: String, // "uploaded" | "duplicate" | "processing" | "failed"
    pub strava_activity_id: String,
    pub message: String,
}

pub fn extract_cookie_header(raw_input: &str) -> String {
    let text = raw_input.trim();
    if text.is_empty() {
        return String::new();
    }

    if let Ok(re) = Regex::new(r#"(?i)(?:^|\s)(?:-b|--cookie)\s+['"]([^'"]+)['"]"#) {
        if let Some(cap) = re.captures(text) {
            return cap[1].trim().to_string();
        }
    }
    if let Ok(re) = Regex::new(r#"(?i)-H\s+['"]cookie\s*:\s*([^'"]+)['"]"#) {
        if let Some(cap) = re.captures(text) {
            return cap[1].trim().to_string();
        }
    }
    for line in text.lines() {
        let s = line.trim();
        if s.len() >= 7 && s[..7].eq_ignore_ascii_case("cookie:") {
            return s[7..].trim().to_string();
        }
    }
    if !text.contains('=') && !text.contains(';') && text.len() >= 16 && !text.contains(' ') {
        return format!("_strava4_session={text}");
    }
    let joined: String = text.lines().map(str::trim).filter(|l| !l.is_empty()).collect::<Vec<_>>().join(" ");
    if joined.contains('=') {
        joined
    } else {
        String::new()
    }
}

pub fn extract_csrf_token(html: &str) -> String {
    for pat in [
        r#"(?i)<meta[^>]+name=["']csrf-token["'][^>]+content=["']([^"']+)["']"#,
        r#"(?i)<meta[^>]+content=["']([^"']+)["'][^>]+name=["']csrf-token["']"#,
        r#"(?i)<input[^>]+name=["']authenticity_token["'][^>]+value=["']([^"']+)["']"#,
        r#"(?i)<input[^>]+value=["']([^"']+)["'][^>]+name=["']authenticity_token["']"#,
    ] {
        if let Ok(re) = Regex::new(pat) {
            if let Some(cap) = re.captures(html) {
                let tok = cap[1].trim();
                if !tok.is_empty() {
                    return tok.to_string();
                }
            }
        }
    }
    String::new()
}

pub fn extract_upload_limit(html: &str) -> Option<u32> {
    let re = Regex::new(r"uploadLimit\s*:\s*(\d+)").ok()?;
    let cap = re.captures(html)?;
    cap[1].parse::<u32>().ok().filter(|&n| n > 0)
}

pub fn extract_code_from_input(raw_input: &str) -> String {
    let text = raw_input.trim();
    if text.is_empty() {
        return String::new();
    }
    if text.contains("code=") {
        if let Ok(parsed) = Url::parse(text) {
            for (k, v) in parsed.query_pairs() {
                if k == "code" && !v.trim().is_empty() {
                    return v.trim().to_string();
                }
            }
        }
        if let Ok(re) = Regex::new(r"code=([^&\s]+)") {
            if let Some(cap) = re.captures(text) {
                return cap[1].trim().to_string();
            }
        }
    }
    text.to_string()
}

pub fn build_authorize_url(client_id: &str, redirect_uri: &str) -> String {
    let mut u = Url::parse(STRAVA_AUTH_URL).unwrap();
    u.query_pairs_mut()
        .append_pair("client_id", client_id.trim())
        .append_pair("response_type", "code")
        .append_pair("redirect_uri", redirect_uri)
        .append_pair("approval_prompt", "auto")
        .append_pair("scope", "read,activity:read_all,activity:write");
    u.to_string()
}

fn handle_upload_error(error_text: &str) -> Result<UploadResult, StravaError> {
    let lower = error_text.to_lowercase();
    if lower.contains("duplicate") {
        let dup_id = Regex::new(r"activity\s+(\d+)")
            .ok()
            .and_then(|re| re.captures(&lower))
            .map(|c| c[1].to_string())
            .unwrap_or_default();
        return Ok(UploadResult {
            status: "duplicate".into(),
            strava_activity_id: dup_id,
            message: "Strava 已存在相同记录（自动跳过重复）".into(),
        });
    }
    Err(StravaError::General(format!("Strava 处理失败：{error_text}")))
}

fn extract_athlete_from_html(html: &str) -> (String, String) {
    let mut aid = String::new();
    let mut name = String::new();
    if let Ok(re) = Regex::new(r#"(?i)href=["']/athletes/(\d+)["'][^>]*>\s*(?:<img[^>]+alt=["']([^"']+)["'])?"#) {
        if let Some(cap) = re.captures(html) {
            aid = cap[1].to_string();
            if let Some(m) = cap.get(2) {
                name = m.as_str().trim().to_string();
            }
        }
    }
    if aid.is_empty() {
        if let Ok(re) = Regex::new(r"/athletes/(\d+)") {
            if let Some(cap) = re.captures(html) {
                aid = cap[1].to_string();
            }
        }
    }
    if name.is_empty() {
        name = if !aid.is_empty() {
            format!("Strava #{aid}")
        } else {
            "Strava 网页用户".into()
        };
    }
    (name, aid)
}

// ============================================================================
// Web Session Client (FREE Strava accounts, 15-file batch upload, CSRF cache)
// ============================================================================

pub struct StravaWebClient {
    http: Client,
    pub config: StravaConfig,
    cached_csrf: String,
    csrf_fetched_at: Option<Instant>,
}

impl StravaWebClient {
    pub fn new(
        config: StravaConfig,
        policy: &ProxyPolicy,
        cached_csrf: String,
        csrf_fetched_at: Option<Instant>,
    ) -> Result<Self, StravaError> {
        let http = build_http_client(policy, 45, false).map_err(StravaError::General)?;
        Ok(Self {
            http,
            config,
            cached_csrf,
            csrf_fetched_at,
        })
    }

    pub fn csrf_state(&self) -> (String, Option<Instant>) {
        (self.cached_csrf.clone(), self.csrf_fetched_at)
    }

    async fn fetch_upload_page_and_csrf(&self) -> Result<(String, String), StravaError> {
        if self.config.web_cookie.trim().is_empty() {
            return Err(StravaError::General("尚未设置 Strava 网页 Cookie".into()));
        }
        let resp = self
            .http
            .get(format!("{STRAVA_WEB_BASE}/upload/select"))
            .header("Cookie", &self.config.web_cookie)
            .send()
            .await
            .map_err(|e| StravaError::General(format!("连接 Strava 失败（请确认梯子已开启或代理设置正确）：{e}")))?;

        let code = resp.status().as_u16();
        if (300..400).contains(&code) {
            let loc = resp
                .headers()
                .get("location")
                .and_then(|v| v.to_str().ok())
                .unwrap_or("");
            if loc.contains("/login") || loc.contains("/session") {
                return Err(StravaError::General("Strava 网页 Cookie 已失效或未登录，请重新复制 Cookie".into()));
            }
            return Err(StravaError::General(format!("访问 Strava 上传页面被重定向至：{loc}")));
        }
        if code == 429 {
            return Err(StravaError::RateLimited(rate_limit_message(true, self.config.web_upload_limit)));
        }
        if code != 200 {
            return Err(StravaError::General(format!("访问 Strava 失败（HTTP {code}）")));
        }

        let html = resp.text().await.unwrap_or_default();
        let csrf = extract_csrf_token(&html);
        if csrf.is_empty() {
            return Err(StravaError::General("无法解析 Strava CSRF Token，请确认 Cookie 完整且处于登录状态".into()));
        }
        Ok((csrf, html))
    }

    pub async fn get_csrf_token(&mut self, force_refresh: bool) -> Result<String, StravaError> {
        if !force_refresh && !self.cached_csrf.is_empty() {
            if let Some(ts) = self.csrf_fetched_at {
                if ts.elapsed() < Duration::from_secs(600) {
                    return Ok(self.cached_csrf.clone());
                }
            }
        }
        let (csrf, html) = self.fetch_upload_page_and_csrf().await?;
        if let Some(lim) = extract_upload_limit(&html) {
            self.config.web_upload_limit = lim;
        }
        self.cached_csrf = csrf.clone();
        self.csrf_fetched_at = Some(Instant::now());
        Ok(csrf)
    }

    pub async fn verify_cookie(&mut self, raw_cookie_input: &str) -> Result<StravaConfig, StravaError> {
        let cleaned = extract_cookie_header(raw_cookie_input);
        if cleaned.is_empty() || !cleaned.contains('=') {
            return Err(StravaError::General("未能识别有效的 Cookie，请复制 cURL 或 Cookie 请求头".into()));
        }
        self.config.auth_mode = "web".into();
        self.config.web_cookie = cleaned;
        let (csrf, html) = self.fetch_upload_page_and_csrf().await?;
        self.cached_csrf = csrf;
        self.csrf_fetched_at = Some(Instant::now());
        if let Some(lim) = extract_upload_limit(&html) {
            self.config.web_upload_limit = lim;
        }

        let (name, aid) = extract_athlete_from_html(&html);
        self.config.athlete_name = name;
        self.config.athlete_id = aid;
        Ok(self.config.clone())
    }

    pub async fn list_activities(&self, after_epoch: Option<i64>, max_pages: u32) -> Result<Vec<StravaActivity>, StravaError> {
        let per_page = 20u32;
        let mut results = Vec::new();

        for page in 1..=max_pages {
            let resp = self
                .http
                .get(format!("{STRAVA_WEB_BASE}/athlete/training_activities"))
                .header("Cookie", &self.config.web_cookie)
                .header("Accept", "application/json, text/javascript, */*; q=0.01")
                .header("X-Requested-With", "XMLHttpRequest")
                .header("Referer", format!("{STRAVA_WEB_BASE}/athlete/training"))
                .query(&[("page", page.to_string()), ("per_page", per_page.to_string())])
                .send()
                .await
                .map_err(|e| StravaError::General(format!("连接 Strava 失败（请确认梯子已开启）：{e}")))?;

            let code = resp.status().as_u16();
            if (300..400).contains(&code) || code == 401 {
                return Err(StravaError::General("Strava 网页登录状态已过期，请重新粘贴 Cookie".into()));
            }
            if code == 429 {
                return Err(StravaError::RateLimited(rate_limit_message(true, self.config.web_upload_limit)));
            }
            if code != 200 {
                return Err(StravaError::General(format!("获取 Strava 活动列表失败（HTTP {code}）")));
            }

            let data: Value = resp
                .json()
                .await
                .map_err(|_| StravaError::General("Strava 活动列表响应异常，可能登录状态已过期".into()))?;
            let models = data.get("models").and_then(Value::as_array).cloned().unwrap_or_default();
            if models.is_empty() {
                break;
            }

            let mut reached_before = false;
            for item in &models {
                let start_dt_utc = item
                    .get("start_time")
                    .and_then(Value::as_str)
                    .and_then(parse_strava_utc);

                if let (Some(after), Some(dt)) = (after_epoch, start_dt_utc) {
                    if dt.timestamp() < after {
                        reached_before = true;
                    }
                }

                let start_date_local = item
                    .get("start_date_local_raw")
                    .and_then(Value::as_i64)
                    .and_then(|ts| DateTime::from_timestamp(ts, 0))
                    .map(|dt| dt.format("%Y-%m-%dT%H:%M:%SZ").to_string())
                    .unwrap_or_default();

                let activity_id = item
                    .get("id_str")
                    .and_then(Value::as_str)
                    .map(String::from)
                    .or_else(|| item.get("id").map(|v| v.to_string()))
                    .unwrap_or_default();

                results.push(StravaActivity {
                    activity_id,
                    name: item.get("name").and_then(Value::as_str).unwrap_or("").to_string(),
                    start_dt_utc,
                    start_date_local,
                    distance_m: item.get("distance_raw").and_then(Value::as_f64).unwrap_or(0.0),
                    elapsed_time: item.get("elapsed_time_raw").and_then(Value::as_f64).unwrap_or(0.0),
                    moving_time: item.get("moving_time_raw").and_then(Value::as_f64).unwrap_or(0.0),
                    external_id: String::new(),
                });
            }

            if (models.len() as u32) < per_page || reached_before {
                break;
            }
        }

        Ok(results)
    }

    async fn post_fit_batch_once(
        &self,
        items: &[(String, Vec<u8>)],
        csrf: &str,
    ) -> Result<reqwest::Response, StravaError> {
        let mut form = Form::new()
            .text("_method", "post")
            .text("authenticity_token", csrf.to_string());
        for (fname, fbytes) in items {
            let part = Part::bytes(fbytes.clone())
                .file_name(fname.clone())
                .mime_str("application/octet-stream")
                .map_err(|e| StravaError::General(e.to_string()))?;
            form = form.part("files[]", part);
        }
        self.http
            .post(format!("{STRAVA_WEB_BASE}/upload/files"))
            .header("Cookie", &self.config.web_cookie)
            .header("Accept", "application/json, text/plain, */*; q=0.01")
            .header("Origin", STRAVA_WEB_BASE)
            .header("Referer", format!("{STRAVA_WEB_BASE}/upload/select"))
            .header("X-CSRF-Token", csrf)
            .header("X-Requested-With", "XMLHttpRequest")
            .multipart(form)
            .timeout(Duration::from_secs(180))
            .send()
            .await
            .map_err(|e| StravaError::General(format!("提交 Strava 失败：{e}")))
    }

    pub async fn submit_fit_batch(&mut self, items: &[(String, Vec<u8>)]) -> Result<Vec<UploadSubmission>, StravaError> {
        if items.is_empty() {
            return Ok(Vec::new());
        }

        let csrf = self.get_csrf_token(false).await?;
        let mut resp = self.post_fit_batch_once(items, &csrf).await?;
        if resp.status().as_u16() == 403 || resp.status().as_u16() == 422 {
            let fresh = self.get_csrf_token(true).await?;
            resp = self.post_fit_batch_once(items, &fresh).await?;
        }

        let code = resp.status().as_u16();
        let loc = resp
            .headers()
            .get("location")
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .to_string();
        let text = resp.text().await.unwrap_or_default();

        if code == 429 || text.to_lowercase().contains("rate-limit") {
            return Err(StravaError::RateLimited(rate_limit_message(true, self.config.web_upload_limit)));
        }
        if (300..400).contains(&code) {
            self.cached_csrf.clear();
            return Err(StravaError::General(format!("Strava 网页上传被重定向至 {loc}，Cookie 可能已失效")));
        }
        if !(200..300).contains(&code) {
            return Err(StravaError::General(format!(
                "Strava 网页上传失败（HTTP {code}）：{}",
                &text[..text.len().min(220)]
            )));
        }

        let entries: Vec<Value> = match serde_json::from_str::<Value>(&text) {
            Ok(Value::Array(arr)) => arr,
            Ok(v @ Value::Object(_)) => vec![v],
            _ => Vec::new(),
        };

        if entries.is_empty() {
            return Ok(items
                .iter()
                .map(|_| UploadSubmission {
                    status: "uploaded".into(),
                    upload_id: String::new(),
                    strava_activity_id: String::new(),
                    message: "已成功提交至 Strava".into(),
                })
                .collect());
        }

        let mut by_name: HashMap<String, &Value> = HashMap::new();
        for e in &entries {
            if let Some(n) = e.get("filename").or_else(|| e.get("name")).and_then(Value::as_str) {
                let low = n.trim().to_lowercase();
                if !low.is_empty() {
                    by_name.insert(low, e);
                }
            }
        }

        let mut out = Vec::with_capacity(items.len());
        for (idx, (fname, _)) in items.iter().enumerate() {
            let entry = by_name
                .get(&fname.to_lowercase())
                .copied()
                .or_else(|| entries.get(idx));
            let Some(e) = entry else {
                out.push(UploadSubmission {
                    status: "uploaded".into(),
                    upload_id: String::new(),
                    strava_activity_id: String::new(),
                    message: "已成功提交至 Strava".into(),
                });
                continue;
            };
            let uid = e.get("id").map(|v| match v {
                Value::String(s) => s.clone(),
                other => other.to_string(),
            }).unwrap_or_default();

            if let Some(err) = e.get("error").and_then(Value::as_str).filter(|s| !s.is_empty()) {
                match handle_upload_error(err) {
                    Ok(res) => out.push(UploadSubmission {
                        status: res.status,
                        upload_id: uid,
                        strava_activity_id: res.strava_activity_id,
                        message: res.message,
                    }),
                    Err(se) => out.push(UploadSubmission {
                        status: "failed".into(),
                        upload_id: uid,
                        strava_activity_id: String::new(),
                        message: se.to_string(),
                    }),
                }
            } else if let Some(aid) = e.get("activity_id").filter(|v| !v.is_null()) {
                out.push(UploadSubmission {
                    status: "uploaded".into(),
                    upload_id: uid,
                    strava_activity_id: aid.to_string().trim_matches('"').to_string(),
                    message: "上传并处理完成".into(),
                });
            } else if !uid.is_empty() {
                out.push(UploadSubmission {
                    status: "pending".into(),
                    upload_id: uid,
                    strava_activity_id: String::new(),
                    message: "已提交，等待 Strava 解析".into(),
                });
            } else {
                out.push(UploadSubmission {
                    status: "uploaded".into(),
                    upload_id: String::new(),
                    strava_activity_id: String::new(),
                    message: "已成功提交至 Strava".into(),
                });
            }
        }
        Ok(out)
    }

    pub async fn poll_uploads_once(&self, upload_ids: &[String]) -> Result<HashMap<String, UploadResult>, StravaError> {
        if upload_ids.is_empty() {
            return Ok(HashMap::new());
        }
        let params: Vec<(&str, &str)> = upload_ids.iter().map(|id| ("ids[]", id.as_str())).collect();
        let resp = self
            .http
            .get(format!("{STRAVA_WEB_BASE}/upload/progress.json"))
            .header("Cookie", &self.config.web_cookie)
            .header("Accept", "application/json")
            .header("X-Requested-With", "XMLHttpRequest")
            .header("Referer", format!("{STRAVA_WEB_BASE}/upload/select"))
            .query(&params)
            .send()
            .await
            .map_err(|e| StravaError::General(e.to_string()))?;

        if resp.status().as_u16() != 200 {
            return Ok(HashMap::new());
        }
        let body: Value = resp.json().await.unwrap_or(Value::Null);
        let entries = match body {
            Value::Array(arr) => arr,
            v @ Value::Object(_) => vec![v],
            _ => return Ok(HashMap::new()),
        };

        let mut resolved = HashMap::new();
        for e in entries {
            let uid = e
                .get("id")
                .map(|v| v.to_string().trim_matches('"').to_string())
                .filter(|s| !s.is_empty())
                .or_else(|| if upload_ids.len() == 1 { Some(upload_ids[0].clone()) } else { None })
                .unwrap_or_default();
            if uid.is_empty() {
                continue;
            }
            if let Some(err) = e.get("error").and_then(Value::as_str).filter(|s| !s.is_empty()) {
                let res = match handle_upload_error(err) {
                    Ok(r) => r,
                    Err(se) => UploadResult {
                        status: "failed".into(),
                        strava_activity_id: String::new(),
                        message: se.to_string(),
                    },
                };
                resolved.insert(uid, res);
            } else if let Some(aid) = e.get("activity_id").filter(|v| !v.is_null()) {
                resolved.insert(
                    uid,
                    UploadResult {
                        status: "uploaded".into(),
                        strava_activity_id: aid.to_string().trim_matches('"').to_string(),
                        message: "上传并处理完成".into(),
                    },
                );
            } else {
                let wf = e.get("workflow").and_then(Value::as_str).unwrap_or("").to_lowercase();
                if matches!(wf.as_str(), "uploaded" | "complete" | "finished") {
                    resolved.insert(
                        uid,
                        UploadResult {
                            status: "uploaded".into(),
                            strava_activity_id: String::new(),
                            message: "上传完成".into(),
                        },
                    );
                }
            }
        }
        Ok(resolved)
    }

    /// Update an uploaded Strava activity's title and/or indoor trainer flag via Strava's web Rails form endpoint.
    pub async fn update_activity_metadata(
        &mut self,
        activity_id: &str,
        custom_name: Option<&str>,
        trainer: Option<bool>,
    ) -> Result<(), StravaError> {
        let aid = activity_id.trim();
        if aid.is_empty() {
            return Ok(());
        }
        let name_clean = custom_name.map(str::trim).filter(|s| !s.is_empty());
        if name_clean.is_none() && trainer.is_none() {
            return Ok(());
        }

        let send_patch = |http: &Client, cookie: &str, csrf: &str| {
            let mut fields: Vec<(&str, String)> = vec![
                ("_method", "patch".to_string()),
                ("authenticity_token", csrf.to_string()),
            ];
            if let Some(n) = name_clean {
                fields.push(("activity[name]", n.to_string()));
            }
            if let Some(tr) = trainer {
                fields.push(("activity[trainer]", if tr { "1" } else { "0" }.to_string()));
            }
            http.post(format!("{STRAVA_WEB_BASE}/activities/{aid}"))
                .header("Cookie", cookie)
                .header("Origin", STRAVA_WEB_BASE)
                .header("Referer", format!("{STRAVA_WEB_BASE}/activities/{aid}/edit"))
                .header("X-CSRF-Token", csrf)
                .form(&fields)
                .timeout(Duration::from_secs(30))
                .send()
        };

        let csrf = self.get_csrf_token(false).await?;
        let mut resp = send_patch(&self.http, &self.config.web_cookie, &csrf)
            .await
            .map_err(|e| StravaError::General(format!("更新活动信息失败：{e}")))?;

        if resp.status().as_u16() == 403 || resp.status().as_u16() == 422 {
            let fresh = self.get_csrf_token(true).await?;
            resp = send_patch(&self.http, &self.config.web_cookie, &fresh)
                .await
                .map_err(|e| StravaError::General(format!("更新活动信息失败：{e}")))?;
        }

        let code = resp.status().as_u16();
        if code == 429 {
            return Err(StravaError::RateLimited(rate_limit_message(true, self.config.web_upload_limit)));
        }
        // Strava Rails PATCH redirects (302) back to /activities/{id} on success, or returns 200/204
        if (200..400).contains(&code) {
            let loc = resp
                .headers()
                .get("location")
                .and_then(|v| v.to_str().ok())
                .unwrap_or("");
            if loc.contains("/login") || loc.contains("/session") {
                return Err(StravaError::General("更新活动信息时会话已过期".into()));
            }
            return Ok(());
        }
        Err(StravaError::General(format!("更新活动信息失败（HTTP {code}）")))
    }
}

// ============================================================================
// Official API v3 Client (For Strava Paid Subscribers)
// ============================================================================

pub struct StravaApiClient {
    http: Client,
    pub config: StravaConfig,
}

impl StravaApiClient {
    pub fn new(config: StravaConfig, policy: &ProxyPolicy) -> Result<Self, StravaError> {
        let http = build_http_client(policy, 60, true).map_err(StravaError::General)?;
        Ok(Self { http, config })
    }

    pub async fn exchange_code(&mut self, client_id: &str, client_secret: &str, code: &str) -> Result<StravaConfig, StravaError> {
        let resp = self
            .http
            .post(STRAVA_TOKEN_URL)
            .form(&[
                ("client_id", client_id.trim()),
                ("client_secret", client_secret.trim()),
                ("code", code.trim()),
                ("grant_type", "authorization_code"),
            ])
            .send()
            .await
            .map_err(|e| StravaError::General(format!("连接 Strava 失败：{e}")))?;

        let status = resp.status().as_u16();
        let text = resp.text().await.unwrap_or_default();
        if status != 200 {
            return Err(StravaError::General(format!("换取 Token 失败（HTTP {status}）：{}", &text[..text.len().min(200)])));
        }
        let data: Value = serde_json::from_str(&text).map_err(|_| StravaError::General("Token 响应解析失败".into()))?;
        let athlete = data.get("athlete").unwrap_or(&Value::Null);
        let first = athlete.get("firstname").and_then(Value::as_str).unwrap_or("").trim();
        let last = athlete.get("lastname").and_then(Value::as_str).unwrap_or("").trim();
        let full = format!("{first} {last}").trim().to_string();
        let name = if !full.is_empty() {
            full
        } else {
            athlete.get("username").and_then(Value::as_str).unwrap_or("Strava 用户").to_string()
        };

        self.config.auth_mode = "api".into();
        self.config.client_id = client_id.trim().to_string();
        self.config.client_secret = client_secret.trim().to_string();
        self.config.access_token = data.get("access_token").and_then(Value::as_str).unwrap_or("").to_string();
        self.config.refresh_token = data.get("refresh_token").and_then(Value::as_str).unwrap_or("").to_string();
        self.config.expires_at = data.get("expires_at").and_then(Value::as_i64).unwrap_or(0);
        self.config.athlete_name = name;
        self.config.athlete_id = athlete.get("id").map(|v| v.to_string()).unwrap_or_default();

        if self.config.access_token.is_empty() || self.config.refresh_token.is_empty() {
            return Err(StravaError::General("Strava 授权返回中缺少有效 Token".into()));
        }
        Ok(self.config.clone())
    }

    pub async fn ensure_valid_token(&mut self) -> Result<(String, bool), StravaError> {
        if !self.config.is_logged_in() {
            return Err(StravaError::General("尚未登录 Strava".into()));
        }
        let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs() as i64;
        if !self.config.access_token.is_empty() && now < self.config.expires_at - 120 {
            return Ok((self.config.access_token.clone(), false));
        }

        let resp = self
            .http
            .post(STRAVA_TOKEN_URL)
            .form(&[
                ("client_id", self.config.client_id.as_str()),
                ("client_secret", self.config.client_secret.as_str()),
                ("grant_type", "refresh_token"),
                ("refresh_token", self.config.refresh_token.as_str()),
            ])
            .send()
            .await
            .map_err(|e| StravaError::General(format!("刷新 Strava Token 失败：{e}")))?;

        if resp.status().as_u16() != 200 {
            return Err(StravaError::General("刷新 Strava 授权失败，请重新授权登录".into()));
        }
        let data: Value = resp.json().await.map_err(|_| StravaError::General("Token 解析失败".into()))?;
        self.config.access_token = data.get("access_token").and_then(Value::as_str).unwrap_or("").to_string();
        if let Some(rt) = data.get("refresh_token").and_then(Value::as_str) {
            self.config.refresh_token = rt.to_string();
        }
        self.config.expires_at = data.get("expires_at").and_then(Value::as_i64).unwrap_or(0);
        Ok((self.config.access_token.clone(), true))
    }

    pub async fn list_activities(&mut self, after_epoch: Option<i64>, max_pages: u32) -> Result<(Vec<StravaActivity>, bool), StravaError> {
        let (token, refreshed) = self.ensure_valid_token().await?;
        let per_page = 200u32;
        let mut results = Vec::new();

        for page in 1..=max_pages {
            let mut params = vec![
                ("page", page.to_string()),
                ("per_page", per_page.to_string()),
            ];
            if let Some(after) = after_epoch.filter(|&a| a > 0) {
                params.push(("after", after.to_string()));
            }
            let resp = self
                .http
                .get(format!("{STRAVA_API_BASE}/athlete/activities"))
                .bearer_auth(&token)
                .query(&params)
                .send()
                .await
                .map_err(|e| StravaError::General(format!("获取 Strava 活动失败：{e}")))?;

            let code = resp.status().as_u16();
            if code == 401 {
                return Err(StravaError::General("Strava 授权失效或缺少权限，请重新授权".into()));
            }
            if code == 429 {
                return Err(StravaError::RateLimited(rate_limit_message(false, 0)));
            }
            if code != 200 {
                return Err(StravaError::General(format!("获取 Strava 活动失败（HTTP {code}）")));
            }
            let batch: Vec<Value> = resp.json().await.unwrap_or_default();
            if batch.is_empty() {
                break;
            }
            let count = batch.len() as u32;
            for item in batch {
                let start_dt_utc = item.get("start_date").and_then(Value::as_str).and_then(parse_strava_utc);
                results.push(StravaActivity {
                    activity_id: item.get("id").map(|v| v.to_string()).unwrap_or_default(),
                    name: item.get("name").and_then(Value::as_str).unwrap_or("").to_string(),
                    start_dt_utc,
                    start_date_local: item.get("start_date_local").and_then(Value::as_str).unwrap_or("").to_string(),
                    distance_m: item.get("distance").and_then(Value::as_f64).unwrap_or(0.0),
                    elapsed_time: item.get("elapsed_time").and_then(Value::as_f64).unwrap_or(0.0),
                    moving_time: item.get("moving_time").and_then(Value::as_f64).unwrap_or(0.0),
                    external_id: item.get("external_id").and_then(Value::as_str).unwrap_or("").to_string(),
                });
            }
            if count < per_page {
                break;
            }
        }
        Ok((results, refreshed))
    }

    pub async fn submit_fit_bytes(
        &mut self,
        fit_bytes: Vec<u8>,
        filename: String,
        external_id: String,
        name: String,
        trainer: bool,
    ) -> Result<(UploadSubmission, bool), StravaError> {
        let (token, refreshed) = self.ensure_valid_token().await?;
        let part = Part::bytes(fit_bytes)
            .file_name(filename)
            .mime_str("application/octet-stream")
            .map_err(|e| StravaError::General(e.to_string()))?;
        let mut form = Form::new()
            .text("data_type", "fit")
            .text("external_id", external_id)
            .part("file", part);
        if !name.trim().is_empty() {
            form = form.text("name", name.trim().to_string());
        }
        if trainer {
            form = form.text("trainer", "1");
        }

        let resp = self
            .http
            .post(format!("{STRAVA_API_BASE}/uploads"))
            .bearer_auth(&token)
            .multipart(form)
            .timeout(Duration::from_secs(90))
            .send()
            .await
            .map_err(|e| StravaError::General(format!("提交 Strava 失败：{e}")))?;

        let code = resp.status().as_u16();
        let text = resp.text().await.unwrap_or_default();
        if code == 401 {
            return Err(StravaError::General("Strava 授权缺少 activity:write 权限或已失效".into()));
        }
        if code == 429 {
            return Err(StravaError::RateLimited(rate_limit_message(false, 0)));
        }
        if !matches!(code, 200 | 201 | 202) {
            return Err(StravaError::General(format!("提交 Strava 失败（HTTP {code}）：{}", &text[..text.len().min(200)])));
        }

        let payload: Value = serde_json::from_str(&text).unwrap_or(Value::Null);
        let uid = payload.get("id").map(|v| v.to_string().trim_matches('"').to_string()).unwrap_or_default();
        if let Some(aid) = payload.get("activity_id").filter(|v| !v.is_null()) {
            return Ok((
                UploadSubmission {
                    status: "uploaded".into(),
                    upload_id: uid,
                    strava_activity_id: aid.to_string().trim_matches('"').to_string(),
                    message: "上传成功".into(),
                },
                refreshed,
            ));
        }
        if let Some(err) = payload.get("error").and_then(Value::as_str).filter(|s| !s.is_empty()) {
            let res = handle_upload_error(err)?;
            return Ok((
                UploadSubmission {
                    status: res.status,
                    upload_id: uid,
                    strava_activity_id: res.strava_activity_id,
                    message: res.message,
                },
                refreshed,
            ));
        }
        if uid.is_empty() {
            return Ok((
                UploadSubmission {
                    status: "uploaded".into(),
                    upload_id: String::new(),
                    strava_activity_id: String::new(),
                    message: "已提交，等待处理".into(),
                },
                refreshed,
            ));
        }
        Ok((
            UploadSubmission {
                status: "pending".into(),
                upload_id: uid,
                strava_activity_id: String::new(),
                message: "已提交，等待 Strava 解析".into(),
            },
            refreshed,
        ))
    }

    pub async fn poll_uploads_once(&mut self, upload_ids: &[String]) -> Result<HashMap<String, UploadResult>, StravaError> {
        let (token, _) = self.ensure_valid_token().await?;
        let mut resolved = HashMap::new();
        for uid in upload_ids {
            let resp = self
                .http
                .get(format!("{STRAVA_API_BASE}/uploads/{uid}"))
                .bearer_auth(&token)
                .send()
                .await
                .map_err(|e| StravaError::General(e.to_string()))?;
            if resp.status().as_u16() != 200 {
                continue;
            }
            let data: Value = resp.json().await.unwrap_or(Value::Null);
            if let Some(aid) = data.get("activity_id").filter(|v| !v.is_null()) {
                resolved.insert(
                    uid.clone(),
                    UploadResult {
                        status: "uploaded".into(),
                        strava_activity_id: aid.to_string().trim_matches('"').to_string(),
                        message: "上传并处理完成".into(),
                    },
                );
            } else if let Some(err) = data.get("error").and_then(Value::as_str).filter(|s| !s.is_empty()) {
                let res = match handle_upload_error(err) {
                    Ok(r) => r,
                    Err(se) => UploadResult {
                        status: "failed".into(),
                        strava_activity_id: String::new(),
                        message: se.to_string(),
                    },
                };
                resolved.insert(uid.clone(), res);
            }
        }
        Ok(resolved)
    }
}

fn parse_strava_utc(raw: &str) -> Option<DateTime<Utc>> {
    let s = raw.trim();
    if let Ok(dt) = DateTime::parse_from_rfc3339(s) {
        return Some(dt.with_timezone(&Utc));
    }
    // Handle "+0000" without colon (e.g. "2026-12-25T14:08:18+0000")
    if s.len() >= 5 {
        let tail = &s[s.len() - 5..];
        if (tail.starts_with('+') || tail.starts_with('-')) && tail[1..].chars().all(|c| c.is_ascii_digit()) {
            let fixed = format!("{}{}:{}", &s[..s.len() - 5], &tail[..3], &tail[3..]);
            if let Ok(dt) = DateTime::parse_from_rfc3339(&fixed) {
                return Some(dt.with_timezone(&Utc));
            }
        }
    }
    None
}

/// Start an ephemeral localhost HTTP server, open browser for Strava OAuth, and return the auth code.
pub fn run_local_oauth_flow(client_id: &str) -> Result<String, StravaError> {
    let server = tiny_http::Server::http("127.0.0.1:53682")
        .or_else(|_| tiny_http::Server::http("127.0.0.1:0"))
        .map_err(|e| StravaError::General(format!("启动本地 OAuth 回调服务失败：{e}")))?;

    let port = server
        .server_addr()
        .to_ip()
        .map(|a| a.port())
        .ok_or_else(|| StravaError::General("无法获取本地回调端口".into()))?;
    let redirect_uri = format!("http://localhost:{port}/callback");
    let auth_url = build_authorize_url(client_id, &redirect_uri);
    let _ = open::that(&auth_url);

    let deadline = Instant::now() + Duration::from_secs(180);
    while Instant::now() < deadline {
        match server.recv_timeout(Duration::from_millis(500)) {
            Ok(Some(req)) => {
                let url_str = format!("http://localhost:{port}{}", req.url());
                if !req.url().starts_with("/callback") {
                    let _ = req.respond(tiny_http::Response::from_string("Not Found").with_status_code(404));
                    continue;
                }
                let code = extract_code_from_input(&url_str);
                let (html, res) = if !code.is_empty() {
                    (
                        "<html><meta charset='utf-8'><body style='font-family:Segoe UI,sans-serif;text-align:center;padding:60px;'><h2 style='color:#248a3d;'>Strava 授权成功</h2><p>请关闭此页面并返回 OnelapStravaSync。</p></body></html>",
                        Ok(code),
                    )
                } else {
                    (
                        "<html><meta charset='utf-8'><body style='font-family:Segoe UI,sans-serif;text-align:center;padding:60px;'><h2 style='color:#ff3b30;'>Strava 授权已取消</h2></body></html>",
                        Err(StravaError::General("Strava 授权被取消或未收到授权码".into())),
                    )
                };
                let header = tiny_http::Header::from_bytes("Content-Type", "text/html; charset=utf-8").unwrap();
                let _ = req.respond(tiny_http::Response::from_string(html).with_header(header));
                return res;
            }
            Ok(None) => continue,
            Err(_) => break,
        }
    }
    Err(StravaError::General("等待浏览器授权超时（3 分钟），请重试".into()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cookie_csrf_and_code_extractors() {
        assert_eq!(
            extract_cookie_header("curl 'https://www.strava.com/upload/select' -b '_strava4_session=xyz123; a=1'"),
            "_strava4_session=xyz123; a=1"
        );
        assert_eq!(
            extract_cookie_header("Cookie: _strava4_session=abc999; foo=bar"),
            "_strava4_session=abc999; foo=bar"
        );
        assert_eq!(
            extract_cookie_header("0123456789abcdef0123456789abcdef"),
            "_strava4_session=0123456789abcdef0123456789abcdef"
        );
        assert_eq!(
            extract_csrf_token(r#"<meta name="csrf-token" content="tok_hello_123" />"#),
            "tok_hello_123"
        );
        assert_eq!(
            extract_code_from_input("http://localhost:53682/callback?state=&code=abc123&scope=read"),
            "abc123"
        );
        let dup = handle_upload_error("test.fit duplicate of activity 123456789").unwrap();
        assert_eq!(dup.status, "duplicate");
        assert_eq!(dup.strava_activity_id, "123456789");
        assert_eq!(extract_upload_limit("uploadLimit: 1"), Some(1));
        assert_eq!(extract_upload_limit("uploadLimit: 25"), Some(25));
    }
}
