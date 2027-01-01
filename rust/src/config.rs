//! Minimal single-file configuration store with Windows DPAPI encryption.
//! 100% schema- and encryption-compatible with Python v1.0 `config.json`.

use base64::{engine::general_purpose::STANDARD as B64, Engine as _};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct OnelapConfig {
    #[serde(default)]
    pub account: String,
    #[serde(default)]
    pub password: String,
    #[serde(default)]
    pub token: String,
    #[serde(default)]
    pub uid: String,
    #[serde(default)]
    pub nickname: String,
}

impl OnelapConfig {
    pub fn is_logged_in(&self) -> bool {
        !self.token.is_empty() && !self.uid.is_empty()
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StravaConfig {
    #[serde(default = "default_auth_mode")]
    pub auth_mode: String,
    #[serde(default)]
    pub web_cookie: String,
    #[serde(default)]
    pub client_id: String,
    #[serde(default)]
    pub client_secret: String,
    #[serde(default)]
    pub access_token: String,
    #[serde(default)]
    pub refresh_token: String,
    #[serde(default)]
    pub expires_at: i64,
    #[serde(default)]
    pub athlete_name: String,
    #[serde(default)]
    pub athlete_id: String,
    #[serde(default)]
    pub web_upload_limit: u32,
}

fn default_auth_mode() -> String {
    "web".to_string()
}

impl Default for StravaConfig {
    fn default() -> Self {
        Self {
            auth_mode: default_auth_mode(),
            web_cookie: String::new(),
            client_id: String::new(),
            client_secret: String::new(),
            access_token: String::new(),
            refresh_token: String::new(),
            expires_at: 0,
            athlete_name: String::new(),
            athlete_id: String::new(),
            web_upload_limit: 0,
        }
    }
}

impl StravaConfig {
    pub fn is_logged_in(&self) -> bool {
        if self.auth_mode == "web" {
            !self.web_cookie.trim().is_empty()
        } else {
            !self.client_id.is_empty()
                && !self.client_secret.is_empty()
                && !self.refresh_token.is_empty()
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AppSettings {
    #[serde(default = "default_proxy_mode")]
    pub proxy_mode: String,
    #[serde(default)]
    pub proxy_url: String,
    #[serde(default)]
    pub convert_gcj02: bool,
    #[serde(default = "default_load_pages")]
    pub default_load_pages: u32,
    #[serde(default = "default_visible_columns")]
    pub visible_columns: Vec<String>,
}

fn default_proxy_mode() -> String {
    "system".to_string()
}

fn default_load_pages() -> u32 {
    2 // 2 pages = 40 rides
}

pub fn default_visible_columns() -> Vec<String> {
    vec![
        "time".into(),
        "title".into(),
        "distance".into(),
        "duration".into(),
        "avg_speed".into(),
        "status".into(),
    ]
}

impl Default for AppSettings {
    fn default() -> Self {
        Self {
            proxy_mode: default_proxy_mode(),
            proxy_url: String::new(),
            convert_gcj02: false,
            default_load_pages: default_load_pages(),
            visible_columns: default_visible_columns(),
        }
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct AppConfig {
    #[serde(default)]
    pub onelap: OnelapConfig,
    #[serde(default)]
    pub strava: StravaConfig,
    #[serde(default)]
    pub settings: AppSettings,
    #[serde(default)]
    pub synced_map: HashMap<String, String>,
}

/// Proxy resolution for reqwest client builders.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ProxyPolicy {
    System,
    Direct,
    Custom(String),
}

impl AppConfig {
    pub fn proxy_policy(&self, target: &str) -> ProxyPolicy {
        let mode = self.settings.proxy_mode.as_str();
        let url = self.settings.proxy_url.trim();
        match (mode, target) {
            ("custom_all", _) if !url.is_empty() => ProxyPolicy::Custom(url.to_string()),
            ("custom_strava", "strava") if !url.is_empty() => ProxyPolicy::Custom(url.to_string()),
            ("custom_strava", "onelap") => ProxyPolicy::Direct,
            _ => ProxyPolicy::System,
        }
    }
}

// --- Windows DPAPI secret protection (identical "dpapi:<base64>" format to v1.0) ---

#[cfg(windows)]
fn dpapi_protect(plaintext: &str) -> String {
    use windows_sys::Win32::Foundation::LocalFree;
    use windows_sys::Win32::Security::Cryptography::{
        CryptProtectData, CRYPTPROTECT_UI_FORBIDDEN, CRYPT_INTEGER_BLOB,
    };

    if plaintext.is_empty() {
        return String::new();
    }
    let bytes = plaintext.as_bytes();
    let in_blob = CRYPT_INTEGER_BLOB {
        cbData: bytes.len() as u32,
        pbData: bytes.as_ptr() as *mut u8,
    };
    let mut out_blob = CRYPT_INTEGER_BLOB {
        cbData: 0,
        pbData: std::ptr::null_mut(),
    };
    let ok = unsafe {
        CryptProtectData(
            &in_blob,
            std::ptr::null(),
            std::ptr::null(),
            std::ptr::null_mut(),
            std::ptr::null(),
            CRYPTPROTECT_UI_FORBIDDEN,
            &mut out_blob,
        )
    };
    if ok != 0 && !out_blob.pbData.is_null() {
        let enc = unsafe { std::slice::from_raw_parts(out_blob.pbData, out_blob.cbData as usize) };
        let encoded = format!("dpapi:{}", B64.encode(enc));
        unsafe {
            LocalFree(out_blob.pbData as *mut _);
        }
        encoded
    } else {
        format!("plain:{plaintext}")
    }
}

#[cfg(not(windows))]
fn dpapi_protect(plaintext: &str) -> String {
    if plaintext.is_empty() {
        String::new()
    } else {
        format!("plain:{plaintext}")
    }
}

#[cfg(windows)]
fn dpapi_unprotect(stored: &str) -> String {
    use windows_sys::Win32::Foundation::LocalFree;
    use windows_sys::Win32::Security::Cryptography::{
        CryptUnprotectData, CRYPTPROTECT_UI_FORBIDDEN, CRYPT_INTEGER_BLOB,
    };

    if stored.is_empty() {
        return String::new();
    }
    if let Some(rest) = stored.strip_prefix("plain:") {
        return rest.to_string();
    }
    let Some(b64) = stored.strip_prefix("dpapi:") else {
        return stored.to_string();
    };
    let Ok(raw) = B64.decode(b64) else {
        return String::new();
    };
    let in_blob = CRYPT_INTEGER_BLOB {
        cbData: raw.len() as u32,
        pbData: raw.as_ptr() as *mut u8,
    };
    let mut out_blob = CRYPT_INTEGER_BLOB {
        cbData: 0,
        pbData: std::ptr::null_mut(),
    };
    let ok = unsafe {
        CryptUnprotectData(
            &in_blob,
            std::ptr::null_mut(),
            std::ptr::null(),
            std::ptr::null_mut(),
            std::ptr::null(),
            CRYPTPROTECT_UI_FORBIDDEN,
            &mut out_blob,
        )
    };
    if ok != 0 && !out_blob.pbData.is_null() {
        let dec = unsafe { std::slice::from_raw_parts(out_blob.pbData, out_blob.cbData as usize) };
        let res = String::from_utf8_lossy(dec).into_owned();
        unsafe {
            LocalFree(out_blob.pbData as *mut _);
        }
        res
    } else {
        String::new()
    }
}

#[cfg(not(windows))]
fn dpapi_unprotect(stored: &str) -> String {
    stored.strip_prefix("plain:").unwrap_or(stored).to_string()
}

pub fn get_app_dir() -> PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
        .unwrap_or_else(|| PathBuf::from("."))
}

pub struct ConfigStore {
    pub path: PathBuf,
}

impl ConfigStore {
    pub fn new(path: Option<PathBuf>) -> Self {
        Self {
            path: path.unwrap_or_else(|| get_app_dir().join("config.json")),
        }
    }

    pub fn load(&self) -> AppConfig {
        let Ok(raw) = fs::read_to_string(&self.path) else {
            return AppConfig::default();
        };
        let Ok(mut cfg) = serde_json::from_str::<AppConfig>(&raw) else {
            return AppConfig::default();
        };
        cfg.onelap.password = dpapi_unprotect(&cfg.onelap.password);
        cfg.onelap.token = dpapi_unprotect(&cfg.onelap.token);
        cfg.strava.web_cookie = dpapi_unprotect(&cfg.strava.web_cookie);
        cfg.strava.client_secret = dpapi_unprotect(&cfg.strava.client_secret);
        cfg.strava.access_token = dpapi_unprotect(&cfg.strava.access_token);
        cfg.strava.refresh_token = dpapi_unprotect(&cfg.strava.refresh_token);
        if cfg.settings.default_load_pages == 0 {
            cfg.settings.default_load_pages = 2;
        }
        if cfg.settings.visible_columns.is_empty() {
            cfg.settings.visible_columns = default_visible_columns();
        }
        cfg
    }

    pub fn save(&self, cfg: &AppConfig) -> Result<(), String> {
        let mut disk = cfg.clone();
        disk.onelap.password = dpapi_protect(&cfg.onelap.password);
        disk.onelap.token = dpapi_protect(&cfg.onelap.token);
        disk.strava.web_cookie = dpapi_protect(&cfg.strava.web_cookie);
        disk.strava.client_secret = dpapi_protect(&cfg.strava.client_secret);
        disk.strava.access_token = dpapi_protect(&cfg.strava.access_token);
        disk.strava.refresh_token = dpapi_protect(&cfg.strava.refresh_token);

        if let Some(parent) = self.path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let text = serde_json::to_string_pretty(&disk).map_err(|e| e.to_string())?;
        fs::write(&self.path, text).map_err(|e| format!("保存配置失败：{e}"))
    }

    pub fn delete(&self) {
        if Path::new(&self.path).exists() {
            let _ = fs::remove_file(&self.path);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dpapi_config_roundtrip() {
        let tmp = std::env::temp_dir().join(format!("oss_cfg_test_{}.json", rand::random::<u32>()));
        let store = ConfigStore::new(Some(tmp.clone()));
        let mut cfg = AppConfig::default();
        cfg.onelap.account = "13800001111".into();
        cfg.onelap.password = "SecretPwd!123".into();
        cfg.onelap.token = "jwt.tok.val".into();
        cfg.strava.web_cookie = "_strava4_session=abc123".into();
        cfg.settings.proxy_mode = "custom_strava".into();
        cfg.settings.proxy_url = "http://127.0.0.1:7890".into();
        cfg.synced_map.insert("101".into(), "9001".into());
        store.save(&cfg).unwrap();

        let disk_raw = fs::read_to_string(&tmp).unwrap();
        #[cfg(windows)]
        {
            assert!(!disk_raw.contains("SecretPwd!123"));
            assert!(!disk_raw.contains("_strava4_session=abc123"));
        }

        let loaded = store.load();
        assert_eq!(loaded.onelap.password, "SecretPwd!123");
        assert_eq!(loaded.strava.web_cookie, "_strava4_session=abc123");
        assert_eq!(loaded.synced_map.get("101").map(String::as_str), Some("9001"));
        assert_eq!(
            loaded.proxy_policy("strava"),
            ProxyPolicy::Custom("http://127.0.0.1:7890".into())
        );
        assert_eq!(loaded.proxy_policy("onelap"), ProxyPolicy::Direct);
        store.delete();
    }
}
