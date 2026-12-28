#!/usr/bin/env python3
"""
將本機／排程爬取的資料庫匯出成「雲端靜態網站專用輕量資料集」(cloud_site/data/)：
  - cloud_site/data/meta.json              (~1 KB，供前端每 60 秒輕量輪詢偵測即時更新)
  - cloud_site/data/announcements.json.gz  (~550 KB，精簡陣列結構＋gzip 壓縮，開頁秒載)
  - cloud_site/data/schools.json.gz        (~140 KB，全台 3,901 校官網名錄)

同時支援供 gui_app.py 與 cloud_update.py 呼叫，回傳 meta dict。
"""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "data"
CLOUD_SITE_DIR = APP_DIR / "cloud_site"
CLOUD_DATA_DIR = CLOUD_SITE_DIR / "data"
TZ_TW = timezone(timedelta(hours=8))


def _pack_html_preview(a: dict) -> str:
    body = (a.get("body_text") or "").split("【簡章PDF內文】", 1)[0].strip()
    snip = (a.get("snippet") or "").split("【簡章PDF內文】", 1)[0].strip()
    return (body[:320] if body else snip[:220]).strip()


def _pack_pdf_preview(a: dict) -> str:
    pdf = (a.get("pdf_text") or "").strip()
    if not pdf:
        body = a.get("body_text") or ""
        idx_pdf = body.find("【簡章PDF內文】")
        if idx_pdf != -1:
            pdf = body[idx_pdf + len("【簡章PDF內文】") :].strip()
    return pdf[:1200]


def _pack_atts(a: dict) -> list:
    out = []
    for x in (a.get("attachment_urls") or [])[:5]:
        if isinstance(x, dict) and x.get("url"):
            out.append([str(x.get("name") or "附加檔案")[:70], str(x.get("url"))])
    return out


def pack_announcement_row(a: dict) -> list:
    """
    將單筆 Announcement dict 轉為前端共用精簡陣列格式：
    - [0..19] 維持與 v5.6+ 完全向下相容之 20 欄結構
    - [20]    精簡血統陣列 [uid, schema_ver, origin_ver, upgraded_by_ver, first_seen_date]（舊版自動忽略）
    - [21]    放榜核對已招滿資訊 [status, subjects, date, title, url] 或 null（v5.23，舊版自動忽略）
    """
    lineage_meta = [
        str(a.get("uid") or ""),
        int(a.get("schema_version") or 1),
        str(a.get("origin_version") or ""),
        str(a.get("upgraded_by_version") or ""),
        str(a.get("first_seen_at") or "")[:10],
    ]
    f_status = str(a.get("filled_status") or "").strip()
    filled_meta = (
        [
            f_status,
            list(a.get("filled_subjects") or [])[:6],
            str(a.get("filled_by_date") or "")[:10],
            str(a.get("filled_by_title") or "")[:80],
            str(a.get("filled_by_url") or ""),
        ]
        if f_status
        else None
    )
    row = [
        a.get("city", ""),
        "/".join(a.get("levels") or []),
        a.get("ownership", ""),
        a.get("school_name", "") or "(詳公告)",
        a.get("school_url", ""),
        "/".join(a.get("recruit_types") or []),
        ",".join(a.get("semesters") or []),
        a.get("published_date", ""),
        a.get("title", ""),
        a.get("url", ""),
        a.get("cms_detected", ""),
        1 if a.get("is_result_notice") else 0,
        1 if a.get("is_kindergarten") else 0,
        _pack_html_preview(a),
        _pack_pdf_preview(a),
        _pack_atts(a),
        a.get("confidence_grade", ""),
        int(a.get("confidence_score") or 0),
        len(a.get("verified_sources") or []) or 1,
        a.get("freshness_status", "recent"),
        lineage_meta,
    ]
    if filled_meta is not None:
        row.append(filled_meta)
    return row


def export_cloud_dataset(
    data_dir: Path = DATA_DIR,
    out_dir: Path = CLOUD_DATA_DIR,
    update_note: str = "資料庫已更新",
    updated_by: str = "admin",
    anns_override: Optional[List[dict]] = None,
    lineage_report: Optional[Dict[str, Any]] = None,
    prev_lineage_log: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """輸出 cloud_site/data/{meta.json, announcements.json.gz, schools.json.gz} 並回傳 meta。"""
    from collections import Counter
    from scraper.version import (
        APP_VERSION_TAG,
        CLASSIFIER_VERSION,
        DATA_SCHEMA_VERSION,
        MIN_READER_VERSION,
    )

    out_dir.mkdir(parents=True, exist_ok=True)

    schools_raw = json.loads((data_dir / "schools.json").read_text(encoding="utf-8"))
    if anns_override is not None:
        anns_raw = anns_override
    else:
        anns_path = data_dir / "precrawled_announcements.json"
        anns_raw = json.loads(anns_path.read_text(encoding="utf-8")) if anns_path.exists() else []

    scan_state_path = data_dir / "scan_state.json"
    tracked_sites = 0
    if scan_state_path.exists():
        try:
            st = json.loads(scan_state_path.read_text(encoding="utf-8"))
            tracked_sites = len(st.get("sites") or {})
        except Exception:
            tracked_sites = 0

    schools_compact = [
        [s["code"], s["name"], s["ownership"], "/".join(s["levels"]), s["city"], s["url"]]
        for s in schools_raw
    ]
    anns_compact = [pack_announcement_row(a) for a in anns_raw]

    schools_bytes = gzip.compress(
        json.dumps(schools_compact, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        compresslevel=9,
    )
    anns_bytes = gzip.compress(
        json.dumps(anns_compact, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        compresslevel=9,
    )

    (out_dir / "schools.json.gz").write_bytes(schools_bytes)
    (out_dir / "announcements.json.gz").write_bytes(anns_bytes)

    tot_anns = len(anns_raw)
    valid_cities = {s["city"] for s in schools_raw}
    cov_cities = len({a.get("city") for a in anns_raw if a.get("city") in valid_cities})
    cov_schools = len({(a.get("city"), a.get("school_name")) for a in anns_raw if a.get("school_name")})
    active_cnt = sum(1 for a in anns_raw if not a.get("is_result_notice"))
    filled_cnt = sum(1 for a in anns_raw if a.get("filled_status") in ("filled", "partial"))
    grade_a_cnt = sum(1 for a in anns_raw if a.get("confidence_grade") == "A")
    grade_b_cnt = sum(1 for a in anns_raw if a.get("confidence_grade") == "B")
    dated_cnt = sum(1 for a in anns_raw if a.get("published_date"))
    body_cnt = sum(1 for a in anns_raw if (a.get("body_text") or "").strip())
    sem_115_2 = sum(1 for a in anns_raw if "115-2" in (a.get("semesters") or []))

    tier_counts = {"active": 0, "recent": 0, "archive": 0}
    upgraded_from_counter: Counter[str] = Counter()
    for a in anns_raw:
        fs = str(a.get("freshness_status") or "recent")
        if fs not in tier_counts:
            fs = "recent"
        tier_counts[fs] += 1
        ov = str(a.get("origin_version") or "").strip()
        uv = str(a.get("upgraded_by_version") or "").strip()
        if ov and uv and ov != uv:
            upgraded_from_counter[ov] += 1

    now_tw = datetime.now(TZ_TW)
    data_hash = hashlib.sha256(anns_bytes).hexdigest()[:16]

    lineage_log = list(prev_lineage_log or [])[:9]
    lineage_log.insert(
        0,
        {
            "at": now_tw.strftime("%Y-%m-%d %H:%M"),
            "app": APP_VERSION_TAG,
            "schema": DATA_SCHEMA_VERSION,
            "cls": CLASSIFIER_VERSION,
            "total": tot_anns,
            "upgraded": int((lineage_report or {}).get("upgraded_count") or 0),
            "dedup": int((lineage_report or {}).get("dedup_removed") or 0),
            "by": updated_by,
        },
    )

    meta: Dict[str, Any] = {
        "version": APP_VERSION_TAG.lstrip("v"),
        "release_tag": APP_VERSION_TAG,
        "schema_version": DATA_SCHEMA_VERSION,
        "classifier_version": CLASSIFIER_VERSION,
        "min_reader_version": MIN_READER_VERSION,
        "crawled_at": now_tw.strftime("%Y-%m-%d %H:%M (UTC+8)"),
        "updated_iso": now_tw.isoformat(timespec="seconds"),
        "updated_epoch": int(now_tw.timestamp()),
        "data_hash": data_hash,
        "update_note": update_note,
        "updated_by": updated_by,
        "total_schools": len(schools_raw),
        "total_announcements": tot_anns,
        "active_announcements": active_cnt,
        "filled_announcements": filled_cnt,
        "tier_counts": tier_counts,
        "upgraded_from_versions": dict(upgraded_from_counter.most_common(8)),
        "sem_115_2_count": sem_115_2,
        "schools_with_announcements": cov_schools,
        "covered_cities": cov_cities,
        "grade_a_count": grade_a_cnt,
        "grade_b_count": grade_b_cnt,
        "grade_a_pct": round(grade_a_cnt * 100 / tot_anns, 1) if tot_anns else 0,
        "dated_pct": round(dated_cnt * 100 / tot_anns, 1) if tot_anns else 0,
        "body_pct": round(body_cnt * 100 / tot_anns, 1) if tot_anns else 0,
        "tracked_sites": tracked_sites,
        "announcements_gz_kb": round(len(anns_bytes) / 1024, 1),
        "schools_gz_kb": round(len(schools_bytes) / 1024, 1),
        "lineage_log": lineage_log[:10],
    }

    (out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="匯出雲端靜態網站資料集 (cloud_site/data/)")
    ap.add_argument("--note", default="初始雲端資料匯出", help="本次更新說明")
    ap.add_argument("--by", default="cli", help="更新來源標記")
    args = ap.parse_args()
    m = export_cloud_dataset(update_note=args.note, updated_by=args.by)
    print(
        f"Exported cloud dataset -> {CLOUD_DATA_DIR}\n"
        f"  announcements.json.gz: {m['announcements_gz_kb']} KB ({m['total_announcements']} notices, A={m['grade_a_count']})\n"
        f"  schools.json.gz:       {m['schools_gz_kb']} KB ({m['total_schools']} schools)\n"
        f"  meta.json:             hash={m['data_hash']} @ {m['crawled_at']}"
    )
