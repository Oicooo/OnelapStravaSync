//! 4-layer activity matcher: accurately determines which Onelap rides are already on Strava.

use chrono::NaiveDateTime;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;

use crate::onelap::OnelapActivity;
use crate::strava::StravaActivity;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ActivityRow {
    pub onelap: OnelapActivity,
    pub status: String, // "uploaded" | "not_uploaded" | "uploading" | "failed" | "unknown"
    pub strava_id: String,
    pub match_source: String, // "strava" | "local" | ""
    pub error_message: String,
}

fn parse_local_naive(text: &str) -> Option<NaiveDateTime> {
    if text.len() < 19 {
        return None;
    }
    let norm = text[..19].replace('T', " ").replace('/', "-");
    NaiveDateTime::parse_from_str(&norm, "%Y-%m-%d %H:%M:%S").ok()
}

fn is_physically_similar(ol: &OnelapActivity, st: &StravaActivity, strict: bool) -> bool {
    let ol_dist_m = ol.distance_km * 1000.0;
    let st_dist_m = st.distance_m;
    if ol_dist_m > 200.0 && st_dist_m > 200.0 {
        let tol_ratio: f64 = if strict { 0.05 } else { 0.12 };
        let tol_abs: f64 = if strict { 300.0 } else { 800.0 };
        let diff = (ol_dist_m - st_dist_m).abs();
        if diff <= tol_abs.max(ol_dist_m.max(st_dist_m) * tol_ratio) {
            return true;
        }
    }

    if ol.duration_sec > 60.0 && (st.elapsed_time > 60.0 || st.moving_time > 60.0) {
        let tol_ratio: f64 = if strict { 0.08 } else { 0.18 };
        let tol_abs: f64 = if strict { 60.0 } else { 150.0 };
        for st_dur in [st.elapsed_time, st.moving_time] {
            if st_dur <= 0.0 {
                continue;
            }
            if (ol.duration_sec - st_dur).abs() <= tol_abs.max(ol.duration_sec.max(st_dur) * tol_ratio) {
                return true;
            }
        }
    }
    false
}

pub fn match_activities(
    onelap_activities: &[OnelapActivity],
    strava_activities: Option<&[StravaActivity]>,
    synced_map: &HashMap<String, String>,
) -> Vec<ActivityRow> {
    let strava_live = strava_activities.is_some();
    let strava_list = strava_activities.unwrap_or(&[]);

    let mut ext_index: HashMap<String, &StravaActivity> = HashMap::new();
    for st in strava_list {
        if !st.external_id.is_empty() {
            ext_index.insert(st.external_id.to_lowercase(), st);
        }
    }

    let mut rows = Vec::with_capacity(onelap_activities.len());
    for ol in onelap_activities {
        let mut matched: Option<&StravaActivity> = None;

        // 1. Exact external_id match
        let candidates = [
            format!("onelap_{}.fit", ol.activity_id),
            format!("onelap_{}", ol.activity_id),
            format!("{}.fit", ol.activity_id),
            ol.activity_id.clone(),
        ];
        for key in &candidates {
            if let Some(&st) = ext_index.get(&key.to_lowercase()) {
                matched = Some(st);
                break;
            }
        }

        // 2. UTC start timestamp (+-180s) + physical similarity
        if matched.is_none() && !strava_list.is_empty() {
            if let Some(ol_utc) = ol.start_dt_utc() {
                let mut best_delta = 181.0f64;
                for st in strava_list {
                    let Some(st_utc) = st.start_dt_utc else { continue };
                    let delta = (ol_utc - st_utc).num_seconds().abs() as f64;
                    if delta <= 180.0 && delta < best_delta && is_physically_similar(ol, st, false) {
                        best_delta = delta;
                        matched = Some(st);
                    }
                }
            }
        }

        // 3. Local time fallback with strict physical tolerance
        if matched.is_none() && !strava_list.is_empty() {
            if let Some(ol_local) = parse_local_naive(&ol.start_time_str) {
                let mut best_delta = 181.0f64;
                for st in strava_list {
                    let Some(st_local) = parse_local_naive(&st.start_date_local) else { continue };
                    let delta = (ol_local - st_local).num_seconds().abs() as f64;
                    if delta <= 180.0 && delta < best_delta && is_physically_similar(ol, st, true) {
                        best_delta = delta;
                        matched = Some(st);
                    }
                }
            }
        }

        if let Some(st) = matched {
            rows.push(ActivityRow {
                onelap: ol.clone(),
                status: "uploaded".into(),
                strava_id: st.activity_id.clone(),
                match_source: "strava".into(),
                error_message: String::new(),
            });
            continue;
        }

        // 4. Local synced_map fallback
        if let Some(sid) = synced_map.get(&ol.activity_id) {
            rows.push(ActivityRow {
                onelap: ol.clone(),
                status: "uploaded".into(),
                strava_id: sid.clone(),
                match_source: "local".into(),
                error_message: String::new(),
            });
            continue;
        }

        rows.push(ActivityRow {
            onelap: ol.clone(),
            status: if strava_live { "not_uploaded" } else { "unknown" }.into(),
            strava_id: String::new(),
            match_source: String::new(),
            error_message: String::new(),
        });
    }

    rows
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::TimeZone;

    #[test]
    fn four_layer_matching() {
        let ol = vec![
            OnelapActivity {
                activity_id: "101".into(),
                start_time_str: "2026-05-01 08:00:00".into(),
                distance_km: 30.0,
                duration_sec: 3600.0,
                title: "Ride 1".into(),
                display_title: "Ride 1".into(),
                avg_speed_kmh: Some(30.0),
                avg_heart_bpm: None,
                avg_power_w: None,
                load_tss: None,
                sport_type: "outdoor".into(),
                sport_type_label: "室外骑行".into(),
                is_indoor: false,
                ride_type: Some(27),
            },
            OnelapActivity {
                activity_id: "102".into(),
                start_time_str: "2026-05-02 09:00:00".into(),
                distance_km: 50.0,
                duration_sec: 6000.0,
                title: "Ride 2".into(),
                display_title: "Ride 2".into(),
                avg_speed_kmh: Some(30.0),
                avg_heart_bpm: None,
                avg_power_w: None,
                load_tss: None,
                sport_type: "outdoor".into(),
                sport_type_label: "室外骑行".into(),
                is_indoor: false,
                ride_type: Some(27),
            },
            OnelapActivity {
                activity_id: "103".into(),
                start_time_str: "2026-05-03 10:00:00".into(),
                distance_km: 20.0,
                duration_sec: 2400.0,
                title: "Ride 3".into(),
                display_title: "Ride 3".into(),
                avg_speed_kmh: Some(30.0),
                avg_heart_bpm: None,
                avg_power_w: None,
                load_tss: None,
                sport_type: "outdoor".into(),
                sport_type_label: "室外骑行".into(),
                is_indoor: false,
                ride_type: Some(27),
            },
            OnelapActivity {
                activity_id: "104".into(),
                start_time_str: "2026-05-04 11:00:00".into(),
                distance_km: 15.0,
                duration_sec: 1800.0,
                title: "Ride 4".into(),
                display_title: "Ride 4".into(),
                avg_speed_kmh: Some(30.0),
                avg_heart_bpm: None,
                avg_power_w: None,
                load_tss: None,
                sport_type: "outdoor".into(),
                sport_type_label: "室外骑行".into(),
                is_indoor: false,
                ride_type: Some(27),
            },
        ];

        let st = vec![
            StravaActivity {
                activity_id: "9001".into(),
                name: "R1".into(),
                start_dt_utc: Some(chrono::Utc.with_ymd_and_hms(2026, 5, 1, 0, 0, 0).unwrap()),
                start_date_local: "2026-05-01T08:00:00Z".into(),
                distance_m: 30000.0,
                elapsed_time: 3600.0,
                moving_time: 3500.0,
                external_id: "onelap_101.fit".into(),
            },
            StravaActivity {
                activity_id: "9002".into(),
                name: "R2".into(),
                start_dt_utc: Some(chrono::Utc.with_ymd_and_hms(2026, 5, 2, 1, 0, 45).unwrap()),
                start_date_local: "2026-05-02T09:00:45Z".into(),
                distance_m: 49800.0,
                elapsed_time: 6050.0,
                moving_time: 5900.0,
                external_id: String::new(),
            },
        ];

        let mut synced = HashMap::new();
        synced.insert("103".into(), "9003".into());

        let rows = match_activities(&ol, Some(&st), &synced);
        assert_eq!(rows[0].status, "uploaded");
        assert_eq!(rows[0].strava_id, "9001");
        assert_eq!(rows[1].status, "uploaded");
        assert_eq!(rows[1].strava_id, "9002");
        assert_eq!(rows[2].status, "uploaded");
        assert_eq!(rows[2].match_source, "local");
        assert_eq!(rows[3].status, "not_uploaded");
    }
}
