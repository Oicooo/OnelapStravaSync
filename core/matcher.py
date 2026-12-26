"""Activity matcher: accurately determines which Onelap rides are already on Strava."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional

from core.onelap import OnelapActivity
from core.strava import StravaActivity

STATUS_UPLOADED = "uploaded"
STATUS_NOT_UPLOADED = "not_uploaded"
STATUS_UPLOADING = "uploading"
STATUS_FAILED = "failed"
STATUS_UNKNOWN = "unknown"


@dataclass
class ActivityRow:
    onelap: OnelapActivity
    status: str = STATUS_UNKNOWN
    strava_id: str = ""
    match_source: str = ""  # "strava", "local", ""
    error_message: str = ""


def _parse_local_naive(text: str) -> Optional[datetime]:
    if not text or len(text) < 19:
        return None
    normalized = text[:19].replace("T", " ").replace("/", "-")
    try:
        return datetime.strptime(normalized, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _is_physically_similar(
    ol: OnelapActivity,
    st: StravaActivity,
    strict: bool = False,
) -> bool:
    """Check whether distance or duration align closely enough to be the same ride."""
    ol_dist_m = ol.distance_km * 1000.0
    st_dist_m = st.distance_m
    if ol_dist_m > 200.0 and st_dist_m > 200.0:
        tol_ratio = 0.05 if strict else 0.12
        tol_abs = 300.0 if strict else 800.0
        dist_diff = abs(ol_dist_m - st_dist_m)
        if dist_diff <= max(tol_abs, max(ol_dist_m, st_dist_m) * tol_ratio):
            return True

    if ol.duration_sec > 60.0 and (st.elapsed_time > 60.0 or st.moving_time > 60.0):
        tol_ratio = 0.08 if strict else 0.18
        tol_abs = 60.0 if strict else 150.0
        for st_dur in (st.elapsed_time, st.moving_time):
            if st_dur <= 0:
                continue
            if abs(ol.duration_sec - st_dur) <= max(tol_abs, max(ol.duration_sec, st_dur) * tol_ratio):
                return True

    return False


def match_activities(
    onelap_activities: List[OnelapActivity],
    strava_activities: Optional[List[StravaActivity]],
    synced_map: Dict[str, str],
) -> List[ActivityRow]:
    """Match each Onelap activity against live Strava activities + local synced map.

    When `strava_activities` is None (e.g., Strava not logged in), activities not in
    `synced_map` are marked `unknown` so the user knows live check wasn't run yet.
    """
    rows: List[ActivityRow] = []
    strava_list = strava_activities if strava_activities is not None else []
    strava_live = strava_activities is not None

    # Build fast external_id lookup
    ext_id_index: Dict[str, StravaActivity] = {}
    for st in strava_list:
        if st.external_id:
            ext_id_index[st.external_id.lower()] = st

    for ol in onelap_activities:
        matched_strava: Optional[StravaActivity] = None

        # 1. Exact external_id match
        candidates = (
            f"onelap_{ol.activity_id}.fit",
            f"onelap_{ol.activity_id}",
            f"{ol.activity_id}.fit",
            ol.activity_id,
        )
        for key in candidates:
            if key.lower() in ext_id_index:
                matched_strava = ext_id_index[key.lower()]
                break

        # 2. UTC start timestamp + physical similarity match
        if matched_strava is None and strava_list:
            ol_utc = ol.start_dt_utc
            if ol_utc is not None:
                best_delta = 181.0
                for st in strava_list:
                    if st.start_dt_utc is None:
                        continue
                    delta = abs((ol_utc - st.start_dt_utc).total_seconds())
                    if delta <= 180.0 and delta < best_delta and _is_physically_similar(ol, st, strict=False):
                        best_delta = delta
                        matched_strava = st

        # 3. Fallback: local start time match (covers device timezone-offset edge cases)
        if matched_strava is None and strava_list:
            ol_local = _parse_local_naive(ol.start_time_str)
            if ol_local is not None:
                best_delta = 181.0
                for st in strava_list:
                    st_local = _parse_local_naive(st.start_date_local)
                    if st_local is None:
                        continue
                    delta = abs((ol_local - st_local).total_seconds())
                    if delta <= 180.0 and delta < best_delta and _is_physically_similar(ol, st, strict=True):
                        best_delta = delta
                        matched_strava = st

        if matched_strava is not None:
            rows.append(
                ActivityRow(
                    onelap=ol,
                    status=STATUS_UPLOADED,
                    strava_id=matched_strava.activity_id,
                    match_source="strava",
                )
            )
            continue

        # 4. Local synced map fallback
        if ol.activity_id in synced_map:
            rows.append(
                ActivityRow(
                    onelap=ol,
                    status=STATUS_UPLOADED,
                    strava_id=synced_map[ol.activity_id],
                    match_source="local",
                )
            )
            continue

        rows.append(
            ActivityRow(
                onelap=ol,
                status=STATUS_NOT_UPLOADED if strava_live else STATUS_UNKNOWN,
                strava_id="",
                match_source="",
            )
        )

    return rows
