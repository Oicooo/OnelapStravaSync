//! Onelap (顽鹿运动 / u.onelap.cn) async HTTP client.
//! Supports MD5-signed login, OTM cloud backfill sync, activity listing, and in-memory FIT download.

use base64::{engine::general_purpose::STANDARD as B64, Engine as _};
use chrono::{DateTime, FixedOffset, NaiveDateTime, TimeZone, Utc};
use flate2::read::GzDecoder;
use md5::{Digest, Md5};
use rand::Rng;
use reqwest::{Client, Proxy};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::io::Read;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use crate::config::ProxyPolicy;
use crate::fitconv::is_valid_fit_bytes;

const ONELAP_SECRET: &str = "fe9f8382418fcdeb136461cac6acae7b";
const LOGIN_URL: &str = "https://u.onelap.cn/api/login";
const RIDE_RECORD_BASE: &str = "https://u.onelap.cn/api/otm/ride_record";
const USER_AGENT: &str =
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OnelapActivity {
    pub activity_id: String,
    pub start_time_str: String,
    pub distance_km: f64,
    pub duration_sec: f64,
    pub title: String,
    pub display_title: String,
    #[serde(default)]
    pub avg_speed_kmh: Option<f64>,
    #[serde(default)]
    pub avg_heart_bpm: Option<f64>,
    #[serde(default)]
    pub avg_power_w: Option<f64>,
    #[serde(default)]
    pub load_tss: Option<f64>,
    #[serde(default)]
    pub sport_type: String,
    #[serde(default)]
    pub sport_type_label: String,
    #[serde(default)]
    pub is_indoor: bool,
    #[serde(default)]
    pub ride_type: Option<i32>,
}

impl OnelapActivity {
    pub fn start_dt_utc(&self) -> Option<DateTime<Utc>> {
        if self.start_time_str.len() < 19 {
            return None;
        }
        let s = &self.start_time_str[..19];
        let tz = FixedOffset::east_opt(8 * 3600)?;
        for fmt in ["%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"] {
            if let Ok(naive) = NaiveDateTime::parse_from_str(s, fmt) {
                return tz.from_local_datetime(&naive).single().map(|d| d.with_timezone(&Utc));
            }
        }
        None
    }
}

fn md5_hex(text: &str) -> String {
    let mut hasher = Md5::new();
    hasher.update(text.as_bytes());
    hex::encode(hasher.finalize())
}

fn random_nonce(len: usize) -> String {
    const CHARS: &[u8] = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz";
    let mut rng = rand::thread_rng();
    (0..len)
        .map(|_| CHARS[rng.gen_range(0..CHARS.len())] as char)
        .collect()
}

pub fn compute_login_signature(account: &str, password: &str, nonce: &str, timestamp: &str) -> (String, String) {
    let pwd_md5 = md5_hex(password);
    let sign_str = format!(
        "account={account}&nonce={nonce}&password={pwd_md5}&timestamp={timestamp}&key={ONELAP_SECRET}"
    );
    (pwd_md5, md5_hex(&sign_str))
}

pub fn build_http_client(policy: &ProxyPolicy, timeout_secs: u64, redirect: bool) -> Result<Client, String> {
    let mut builder = Client::builder()
        .timeout(Duration::from_secs(timeout_secs))
        .user_agent(USER_AGENT);

    if !redirect {
        builder = builder.redirect(reqwest::redirect::Policy::none());
    }

    match policy {
        ProxyPolicy::Direct => {
            builder = builder.no_proxy();
        }
        ProxyPolicy::Custom(url) => {
            let proxy = Proxy::all(url).map_err(|e| format!("代理地址格式无效：{e}"))?;
            builder = builder.proxy(proxy);
        }
        ProxyPolicy::System => {
            // Respect env proxies & Windows registry system proxy (if configured)
            if let Some(sys_proxy) = read_windows_system_proxy() {
                if let Ok(proxy) = Proxy::all(&sys_proxy) {
                    builder = builder.proxy(proxy);
                }
            }
        }
    }

    builder.build().map_err(|e| format!("初始化网络客户端失败：{e}"))
}

/// Read Windows Internet Settings system proxy when enabled (handles Clash / v2rayN system proxy mode).
#[cfg(windows)]
pub fn read_windows_system_proxy() -> Option<String> {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;

    // If standard proxy env vars exist, let reqwest use them directly
    if std::env::var("HTTPS_PROXY").is_ok()
        || std::env::var("HTTP_PROXY").is_ok()
        || std::env::var("ALL_PROXY").is_ok()
    {
        return None;
    }
    let output = std::process::Command::new("reg")
        .args([
            "query",
            r"HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            "/v",
            "ProxyEnable",
        ])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .ok()?;
    let enable_str = String::from_utf8_lossy(&output.stdout);
    if !enable_str.contains("0x1") {
        return None;
    }
    let srv_out = std::process::Command::new("reg")
        .args([
            "query",
            r"HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            "/v",
            "ProxyServer",
        ])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .ok()?;
    let srv_str = String::from_utf8_lossy(&srv_out.stdout);
    for line in srv_str.lines() {
        if line.contains("ProxyServer") {
            if let Some(val) = line.split("REG_SZ").nth(1) {
                let raw = val.trim();
                if raw.is_empty() {
                    return None;
                }
                // Handle either "127.0.0.1:7890" or "http=127.0.0.1:7890;https=127.0.0.1:7890"
                let picked = if raw.contains('=') {
                    raw.split(';')
                        .find_map(|p| {
                            let (k, v) = p.split_once('=')?;
                            if k.eq_ignore_ascii_case("https") || k.eq_ignore_ascii_case("http") {
                                Some(v.trim())
                            } else {
                                None
                            }
                        })
                        .unwrap_or(raw)
                } else {
                    raw
                };
                if picked.contains("://") {
                    return Some(picked.to_string());
                }
                return Some(format!("http://{picked}"));
            }
        }
    }
    None
}

#[cfg(not(windows))]
pub fn read_windows_system_proxy() -> Option<String> {
    None
}

pub struct OnelapClient {
    http: Client,
    pub token: String,
    pub uid: String,
}

impl OnelapClient {
    pub fn new(token: String, uid: String, policy: &ProxyPolicy) -> Result<Self, String> {
        let http = build_http_client(policy, 30, true)?;
        Ok(Self { http, token, uid })
    }

    pub async fn login(&mut self, account: &str, password: &str) -> Result<(String, String, String), String> {
        let account = account.trim();
        if account.is_empty() || password.is_empty() {
            return Err("顽鹿账号和密码不能为空".into());
        }
        let ts = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs()
            .to_string();
        let nonce = random_nonce(16);
        let (pwd_md5, sign) = compute_login_signature(account, password, &nonce, &ts);

        let resp = self
            .http
            .post(LOGIN_URL)
            .header("Accept", "application/json, text/plain, */*")
            .header("Origin", "https://u.onelap.cn")
            .header("Referer", "https://u.onelap.cn/login")
            .header("nonce", nonce)
            .header("timestamp", ts)
            .header("sign", sign)
            .json(&serde_json::json!({ "account": account, "password": pwd_md5 }))
            .send()
            .await
            .map_err(|e| format!("连接顽鹿服务器失败：{e}"))?;

        let status = resp.status();
        let text = resp.text().await.unwrap_or_default();
        if !status.is_success() {
            return Err(format!("顽鹿登录失败（HTTP {}）：{}", status.as_u16(), &text[..text.len().min(200)]));
        }

        let body: Value = serde_json::from_str(&text)
            .map_err(|_| format!("顽鹿登录返回数据无法解析：{}", &text[..text.len().min(180)]))?;

        if let Some(code) = body.get("code") {
            let cs = code.to_string();
            if cs != "200" && cs != "\"200\"" && cs != "0" && cs != "\"0\"" {
                let msg = body
                    .get("error")
                    .or_else(|| body.get("message"))
                    .or_else(|| body.get("msg"))
                    .and_then(Value::as_str)
                    .unwrap_or("账号或密码错误");
                return Err(format!("顽鹿登录失败：{msg}"));
            }
        }

        let entry = match body.get("data") {
            Some(Value::Array(arr)) if !arr.is_empty() => &arr[0],
            Some(Value::Object(_)) => body.get("data").unwrap(),
            _ => {
                let msg = body
                    .get("error")
                    .or_else(|| body.get("message"))
                    .and_then(Value::as_str)
                    .unwrap_or("账号或密码错误");
                return Err(format!("顽鹿登录失败：{msg}"));
            }
        };

        let token = entry.get("token").and_then(Value::as_str).unwrap_or("").trim().to_string();
        let userinfo = entry.get("userinfo").or_else(|| entry.get("userInfo"));
        let uid = userinfo
            .and_then(|u| u.get("uid"))
            .or_else(|| entry.get("uid"))
            .map(|v| match v {
                Value::String(s) => s.clone(),
                other => other.to_string(),
            })
            .unwrap_or_default()
            .trim()
            .to_string();
        let nickname = userinfo
            .and_then(|u| u.get("nick").or_else(|| u.get("nickname")).or_else(|| u.get("username")))
            .and_then(Value::as_str)
            .unwrap_or(account)
            .trim()
            .to_string();

        if token.is_empty() || uid.is_empty() {
            return Err("顽鹿登录响应中缺少 token 或 uid".into());
        }

        self.token = token.clone();
        self.uid = uid.clone();
        Ok((token, uid, nickname))
    }

    fn cookie_header(&self) -> String {
        format!("ouid={}", self.uid)
    }

    async fn fetch_sync_state(&self) -> Result<(usize, bool), String> {
        let resp = self
            .http
            .get(format!("{RIDE_RECORD_BASE}/sync_state"))
            .header("Authorization", &self.token)
            .header("Origin", "https://u.onelap.cn")
            .header("Referer", "https://u.onelap.cn/recordPage")
            .header("Cookie", self.cookie_header())
            .send()
            .await
            .map_err(|e| format!("连接顽鹿服务器失败：{e}"))?;

        if resp.status().as_u16() == 401 || resp.status().as_u16() == 403 {
            return Err("顽鹿登录状态已过期或失效，请重新登录".into());
        }
        if !resp.status().is_success() {
            return Ok((0usize, true));
        }
        let body: Value = resp.json().await.unwrap_or(Value::Null);
        let data = body.get("data").unwrap_or(&Value::Null);
        let count = data.get("local_count").and_then(Value::as_u64).unwrap_or(0) as usize;
        let done = data.get("backfill_done").and_then(Value::as_bool).unwrap_or(true);
        Ok((count, done))
    }

    /// Trigger Onelap OTM cloud sync & 30-day backfill so newly uploaded App rides appear in /list.
    pub async fn sync_cloud_records<F>(&self, max_rounds: usize, mut on_progress: F) -> Result<usize, String>
    where
        F: FnMut(String),
    {
        if self.token.is_empty() || self.uid.is_empty() {
            return Err("尚未登录顽鹿账号".into());
        }

        let (initial_count, _) = self.fetch_sync_state().await?;
        let mut prev_count = initial_count;
        let mut stagnant = 0usize;

        for round in 1..=max_rounds.max(1) {
            let resp = self
                .http
                .post(format!("{RIDE_RECORD_BASE}/capability_list"))
                .header("Authorization", &self.token)
                .header("Origin", "https://u.onelap.cn")
                .header("Referer", "https://u.onelap.cn/recordPage")
                .header("Cookie", self.cookie_header())
                .json(&serde_json::json!({ "uid": self.uid, "refresh": 1 }))
                .send()
                .await
                .map_err(|e| format!("连接顽鹿服务器失败：{e}"))?;

            if resp.status().as_u16() == 401 || resp.status().as_u16() == 403 {
                return Err("顽鹿登录状态已过期或失效，请重新登录".into());
            }
            if !resp.status().is_success() {
                break;
            }

            let (cur_count, backfill_done) = self.fetch_sync_state().await?;
            let added = cur_count.saturating_sub(prev_count);
            if added > 0 {
                on_progress(format!("已从顽鹿 App 云端同步 {added} 条新记录（累计 {cur_count} 条）..."));
                stagnant = 0;
            } else {
                stagnant += 1;
            }

            prev_count = cur_count;
            if backfill_done || stagnant >= 2 {
                break;
            }
            if round < max_rounds {
                tokio::time::sleep(Duration::from_millis(350)).await;
            }
        }

        Ok(prev_count.saturating_sub(initial_count))
    }

    pub async fn list_activities(&self, max_pages: u32, page_size: u32) -> Result<(Vec<OnelapActivity>, u32, bool), String> {
        if self.token.is_empty() || self.uid.is_empty() {
            return Err("尚未登录顽鹿账号".into());
        }

        let mut activities = Vec::new();
        let mut total_count = 0u32;
        let mut has_more = false;

        for page in 1..=max_pages.max(1) {
            let resp = self
                .http
                .post(format!("{RIDE_RECORD_BASE}/list"))
                .header("Authorization", &self.token)
                .header("Origin", "https://u.onelap.cn")
                .header("Referer", "https://u.onelap.cn/recordPage")
                .header("Cookie", self.cookie_header())
                .json(&serde_json::json!({ "page": page, "limit": page_size }))
                .send()
                .await
                .map_err(|e| format!("连接顽鹿服务器失败：{e}"))?;

            let status = resp.status();
            let text = resp.text().await.unwrap_or_default();
            if status.as_u16() == 401 || status.as_u16() == 403 {
                return Err("顽鹿登录状态已过期或失效，请重新登录".into());
            }
            if !status.is_success() {
                return Err(format!("获取顽鹿记录列表失败（HTTP {}）", status.as_u16()));
            }

            let body: Value = serde_json::from_str(&text)
                .map_err(|_| "顽鹿记录列表解析失败".to_string())?;
            let code = body.get("code").and_then(Value::as_i64).unwrap_or(0);
            if code != 200 {
                let msg = body.get("message").or_else(|| body.get("msg")).and_then(Value::as_str).unwrap_or("未知错误");
                if matches!(code, 401 | 403 | 1001 | 1002) {
                    return Err(format!("顽鹿登录已失效（{msg}），请重新登录"));
                }
                return Err(format!("获取顽鹿记录失败：{msg}"));
            }

            let data = body.get("data").unwrap_or(&Value::Null);
            let items = data.get("list").and_then(Value::as_array).cloned().unwrap_or_default();
            let pag = data.get("pagination").unwrap_or(&Value::Null);
            total_count = pag.get("total").and_then(Value::as_u64).unwrap_or(items.len() as u64) as u32;
            has_more = pag.get("has_more").and_then(Value::as_bool).unwrap_or(false);

            for raw in &items {
                if let Some(act) = parse_activity(raw) {
                    activities.push(act);
                }
            }

            if !has_more || items.is_empty() {
                break;
            }
        }

        Ok((activities, total_count, has_more))
    }

    pub async fn download_fit_bytes(&self, activity_id: &str) -> Result<(Vec<u8>, Option<i32>, String), String> {
        let ana_resp = self
            .http
            .get(format!("{RIDE_RECORD_BASE}/analysis/{activity_id}"))
            .header("Authorization", &self.token)
            .header("Origin", "https://u.onelap.cn")
            .header("Referer", "https://u.onelap.cn/recordPage")
            .header("Cookie", self.cookie_header())
            .send()
            .await
            .map_err(|e| format!("获取运动详情失败：{e}"))?;

        if ana_resp.status().as_u16() == 401 || ana_resp.status().as_u16() == 403 {
            return Err("顽鹿登录状态已过期或失效，请重新登录".into());
        }
        if !ana_resp.status().is_success() {
            return Err(format!("获取运动详情失败（HTTP {}）", ana_resp.status().as_u16()));
        }

        let body: Value = ana_resp.json().await.map_err(|_| "运动详情解析失败".to_string())?;
        if body.get("code").and_then(Value::as_i64).unwrap_or(0) != 200 {
            return Err("获取运动详情失败".into());
        }

        let rec = body.get("data").and_then(|d| d.get("ridingRecord")).unwrap_or(&Value::Null);
        let file_key = rec.get("fileKey").and_then(Value::as_str).unwrap_or("").trim();
        let fit_url = rec.get("fitUrl").and_then(Value::as_str).unwrap_or("").trim();
        let ride_type = rec.get("type").and_then(Value::as_i64).map(|v| v as i32);

        let key = if !file_key.is_empty() { file_key } else { fit_url };
        if key.is_empty() {
            return Err(format!("记录 {activity_id} 没有可下载的 FIT 路径"));
        }

        let encoded = B64.encode(key.as_bytes());
        let fit_resp = self
            .http
            .get(format!("{RIDE_RECORD_BASE}/analysis/fit_content/{encoded}"))
            .header("Authorization", &self.token)
            .header("Origin", "https://u.onelap.cn")
            .header("Referer", "https://u.onelap.cn/recordPage")
            .header("Cookie", self.cookie_header())
            .timeout(Duration::from_secs(60))
            .send()
            .await
            .map_err(|e| format!("下载 FIT 文件失败：{e}"))?;

        if fit_resp.status().as_u16() == 401 || fit_resp.status().as_u16() == 403 {
            return Err("顽鹿登录状态已过期或失效，请重新登录".into());
        }
        if !fit_resp.status().is_success() {
            return Err(format!("下载 FIT 文件失败（HTTP {}）", fit_resp.status().as_u16()));
        }

        let mut raw = fit_resp.bytes().await.map_err(|e| format!("读取 FIT 数据失败：{e}"))?.to_vec();
        if raw.len() >= 2 && raw[0] == 0x1F && raw[1] == 0x8B {
            let mut dec = GzDecoder::new(&raw[..]);
            let mut out = Vec::new();
            dec.read_to_end(&mut out).map_err(|e| format!("解压 FIT 文件失败：{e}"))?;
            raw = out;
        }

        if !is_valid_fit_bytes(&raw) {
            return Err("下载的内容不是有效的 FIT 文件".into());
        }

        Ok((raw, ride_type, format!("onelap_{activity_id}.fit")))
    }
}

fn val_f64(v: Option<&Value>) -> Option<f64> {
    match v? {
        Value::Number(n) => n.as_f64(),
        Value::String(s) => s.trim().parse::<f64>().ok(),
        _ => None,
    }
}

pub fn parse_activity(raw: &Value) -> Option<OnelapActivity> {
    let activity_id = match raw.get("id")? {
        Value::String(s) => s.trim().to_string(),
        other => other.to_string(),
    };
    if activity_id.is_empty() {
        return None;
    }

    let start_time_str = raw
        .get("start_riding_time")
        .or_else(|| raw.get("startTime"))
        .or_else(|| raw.get("created_at"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string();

    let distance_km = val_f64(raw.get("distance_km")).unwrap_or_else(|| {
        let m = val_f64(raw.get("distance")).unwrap_or(0.0);
        if m > 300.0 { m / 1000.0 } else { m }
    });
    let distance_km = (distance_km * 100.0).round() / 100.0;

    let duration_sec = val_f64(
        raw.get("time_seconds")
            .or_else(|| raw.get("total_time"))
            .or_else(|| raw.get("duration")),
    )
    .unwrap_or(0.0);

    let title = raw
        .get("name")
        .or_else(|| raw.get("title"))
        .or_else(|| raw.get("ride_name"))
        .or_else(|| raw.get("course_name"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string();

    let sport_type = raw
        .get("sport_type")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string();

    let sport_type_label = raw
        .get("sport_type_label")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string();

    let ride_type = raw.get("type").and_then(Value::as_i64).map(|v| v as i32);

    let is_indoor = sport_type.eq_ignore_ascii_case("indoor")
        || sport_type_label.contains("室内")
        || matches!(ride_type, Some(1 | 2 | 3 | 15));

    let display_title = if !title.is_empty() {
        title.clone()
    } else if start_time_str.len() >= 10 {
        let prefix = if is_indoor { "室内骑行" } else { "户外骑行" };
        format!("{prefix} {}", &start_time_str[..10])
    } else if is_indoor {
        "室内骑行".to_string()
    } else {
        "户外骑行".to_string()
    };

    let avg_speed_kmh = val_f64(
        raw.get("avg_speed_kmh")
            .or_else(|| raw.get("avg_speed"))
            .or_else(|| raw.get("average_speed")),
    )
    .filter(|&v| v > 0.0)
    .or_else(|| {
        if duration_sec > 0.0 && distance_km > 0.0 {
            Some(((distance_km / (duration_sec / 3600.0)) * 10.0).round() / 10.0)
        } else {
            None
        }
    });

    let avg_heart_bpm = val_f64(
        raw.get("avg_heart_bpm")
            .or_else(|| raw.get("avg_heartrate"))
            .or_else(|| raw.get("avg_hr")),
    )
    .filter(|&v| v > 0.0);

    let avg_power_w = val_f64(
        raw.get("avg_power_w")
            .or_else(|| raw.get("avg_power"))
            .or_else(|| raw.get("avg_watts")),
    )
    .filter(|&v| v > 0.0);

    let load_tss = val_f64(raw.get("load_tss").or_else(|| raw.get("tss"))).filter(|&v| v > 0.0);

    let sport_type_label = if !sport_type_label.is_empty() {
        sport_type_label
    } else if is_indoor {
        "室内骑行".to_string()
    } else {
        "室外骑行".to_string()
    };

    Some(OnelapActivity {
        activity_id,
        start_time_str,
        distance_km,
        duration_sec,
        title,
        display_title,
        avg_speed_kmh,
        avg_heart_bpm,
        avg_power_w,
        load_tss,
        sport_type,
        sport_type_label,
        is_indoor,
        ride_type,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn login_signature_and_parse() {
        let (pwd, sign) = compute_login_signature("13800138000", "secret123", "AbCdEf1234567890", "1700000000");
        assert_eq!(pwd.len(), 32);
        assert_eq!(sign.len(), 32);

        let raw = serde_json::json!({
            "id": "998877",
            "start_riding_time": "2026-05-07 08:30:00",
            "distance_km": 42.5,
            "time_seconds": 5400,
            "name": "滨海晨骑",
            "avg_heart_bpm": 152,
            "avg_power_w": 210,
            "load_tss": 78,
            "sport_type": "indoor",
            "sport_type_label": "室内骑行"
        });
        let act = parse_activity(&raw).unwrap();
        assert_eq!(act.activity_id, "998877");
        assert_eq!(act.display_title, "滨海晨骑");
        assert_eq!(act.avg_heart_bpm, Some(152.0));
        assert_eq!(act.avg_power_w, Some(210.0));
        assert_eq!(act.load_tss, Some(78.0));
        assert!(act.is_indoor);
        assert!((act.avg_speed_kmh.unwrap() - 28.3).abs() < 0.2);
        assert_eq!(
            act.start_dt_utc().unwrap().to_rfc3339(),
            "2026-05-07T00:30:00+00:00"
        );
    }
}
