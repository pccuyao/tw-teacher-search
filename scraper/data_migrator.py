"""
跨版本資料自洽自融、自動升級、原子寫入與滾動備份引擎（v5.13）。

核心保證：
1. 前後相容（Forward & Backward Compatible）：
   - 載入舊版（v5.0–v5.12）缺欄 JSON 自動補齊預設值並標記 `origin_version`。
   - 載入未來版（v5.14+ / v6.x）新增未知欄位自動透傳保存於 `extra_fields`，存檔原樣寫回不遺失。
2. 冪等無損升級（Idempotent Upgrade + Rolling Backup）：
   - 偵測到 `DATA_SCHEMA_VERSION` 或 `CLASSIFIER_VERSION` 演進時，先壓縮備份至 `backups/`（輪替保留 3 份），
     再以最新分類器、十二年國教群科與動態台灣學年度時效分層（現行／近期／歷史封存）重算所有舊公告，
     並標記 `origin_version → upgraded_by_version`。
3. 雙階段嚴格去重與 CRDT 單調合併（只升不降、0 重複）：
   - 先做三鍵（uid / 正規化 URL / 縣市標準校名語意標題）合併，再做跨來源（縣市平台 vs 校網）精準融合，
     保留最完整內文、PDF、最早見證日與所有跨來源驗證證據。
4. 追蹤指紋庫同步對齊（零誤報 Webhook）：
   - 升級時同步遷移 `scan_state.json` 的 `known_announcements` 鍵值並補齊既有基準，
     絕不會因規則升級把舊公告誤報為「🆕 新增」而洗版 Webhook。
5. 原子安全寫入（Crash-Proof Atomic Write）：
   - 寫入暫存檔後以 `os.replace()` 原子替換，避免中途關機或關視窗導致資料庫損毀。
"""

from __future__ import annotations

import datetime as _dt
import gzip
import hashlib
import json
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .change_tracker import announcement_fingerprint, announcement_key
from .classifier import (
    canonical_title_key,
    classify_and_score,
    clean_announcement_title,
    compute_confidence,
    compute_freshness_status,
    normalize_published_date,
)
from .console_logger import clog
from .dedup import (
    compute_announcement_uid,
    merge_announcement_pair,
    strict_deduplicate_announcements,
)
from .models import Announcement, SearchQuery
from .version import APP_VERSION_TAG, CLASSIFIER_VERSION, DATA_SCHEMA_VERSION

LINEAGE_FILENAME = ".data_lineage.json"
MAX_LINEAGE_HISTORY = 15


def _now_iso() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _file_sha256_short(path: Path) -> str:
    if not path.exists():
        return ""
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _chmod_owner_only(path: Path) -> None:
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass


def atomic_write_json(
    path: Path,
    data: Any,
    *,
    indent: Optional[int] = None,
    chmod_0600: bool = False,
) -> None:
    """以暫存檔＋os.replace() 原子寫入 JSON，防止寫入中途斷電或強關造成檔案損毀。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    payload = json.dumps(data, ensure_ascii=False, indent=indent)
    with tmp_path.open("w", encoding="utf-8") as fp:
        fp.write(payload)
        fp.flush()
        try:
            os.fsync(fp.fileno())
        except Exception:
            pass
    if chmod_0600:
        _chmod_owner_only(tmp_path)
    os.replace(tmp_path, path)
    if chmod_0600:
        _chmod_owner_only(path)


def create_rolling_backup(
    user_data_dir: Path,
    reason: str = "upgrade",
    keep: int = 3,
) -> Optional[Path]:
    """在執行重大跨版本遷移前，將現有本機核心 JSON 壓縮備份至 backups/（自動輪替保留最近 keep 份）。"""
    targets = ("precrawled_announcements.json", "scan_state.json", "change_history.json")
    bundle: Dict[str, Any] = {
        "backup_at": _now_iso(),
        "reason": reason,
        "app_version": APP_VERSION_TAG,
        "schema_version": DATA_SCHEMA_VERSION,
        "files": {},
    }
    found_any = False
    for name in targets:
        p = user_data_dir / name
        if p.exists():
            try:
                bundle["files"][name] = json.loads(p.read_text(encoding="utf-8"))
                found_any = True
            except Exception:
                pass
    if not found_any:
        return None

    bdir = user_data_dir / "backups"
    bdir.mkdir(parents=True, exist_ok=True)
    ts = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_reason = re.sub(r"[^a-zA-Z0-9_\-]+", "_", reason)[:24] or "auto"
    bpath = bdir / f"backup_{ts}_{safe_reason}.json.gz"
    raw = json.dumps(bundle, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    tmp = bpath.with_name(f".{bpath.name}.tmp.{os.getpid()}")
    tmp.write_bytes(gzip.compress(raw, compresslevel=6))
    os.replace(tmp, bpath)

    # 輪替清理舊備份
    existing = sorted(bdir.glob("backup_*.json.gz"), key=lambda x: x.stat().st_mtime, reverse=True)
    for old in existing[keep:]:
        try:
            old.unlink()
        except Exception:
            pass
    return bpath


def safe_read_json(
    path: Path,
    *,
    backups_dir: Optional[Path] = None,
    backup_file_key: str = "",
    default: Any = None,
) -> Any:
    """安全讀取 JSON；若主檔意外損毀且有 backups/ 備份，自動從最新有效備份還原。"""
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            clog("遷移", f"⚠️ {path.name} 解析損毀 ({type(e).__name__})，嘗試從自動備份還原...", "warn")

    bdir = backups_dir or (path.parent / "backups")
    fkey = backup_file_key or path.name
    if bdir.exists():
        for bfile in sorted(bdir.glob("backup_*.json.gz"), key=lambda x: x.stat().st_mtime, reverse=True):
            try:
                obj = json.loads(gzip.decompress(bfile.read_bytes()).decode("utf-8"))
                if isinstance(obj, dict) and fkey in (obj.get("files") or {}):
                    clog("遷移", f"🛟 已自備份 {bfile.name} 成功救回 {fkey}", "ok")
                    return obj["files"][fkey]
            except Exception:
                continue
    return default


def _cross_source_dedup_key(a: Announcement) -> str:
    """跨來源（縣市平台 vs 學校官網）精準去重鍵，保留招次與放榜／招考區隔。"""
    tkey = canonical_title_key(a.title)
    sname = (a.school_name or "").replace("台", "臺").strip()
    city = (a.city or "").replace("台", "臺").strip()
    if sname and tkey:
        s_short = sname
        for pref in ("國立", "市立", "縣立", "私立", "財團法人"):
            if s_short.startswith(pref):
                s_short = s_short[len(pref):]
        s_variants = [s_short]
        for short_suf, long_suf in (
            ("國小", "國民小學"),
            ("國中", "國民中學"),
            ("高中", "高級中學"),
            ("高職", "高級職業學校"),
        ):
            if s_short.endswith(short_suf):
                s_variants.append(s_short[: -len(short_suf)] + long_suf)
        t_strip = tkey
        if city and t_strip.startswith(city.lower()):
            t_strip = t_strip[len(city):]
        t_strip = re.sub(r"^(?:[\u4e00-\u9fff]{1,4}[區鄉鎮市])?(?:國立|市立|縣立|私立)?", "", t_strip)
        for sv in sorted(s_variants, key=len, reverse=True):
            if sv and t_strip.startswith(sv.lower()):
                t_strip = t_strip[len(sv):]
                break
        for lead in ("公告本校", "本校", "公告", "辦理"):
            if t_strip.startswith(lead):
                t_strip = t_strip[len(lead):]
        t_core = (t_strip or tkey)[:34]
        res_flag = "R" if a.is_result_notice else "A"
        return f"{sname}|{res_flag}|{t_core}"
    if tkey:
        return f"{city}|{tkey[:42]}"
    return f"{(a.url or '').rstrip('/')}|{(a.title or '')[:45]}"


def two_stage_reconcile_dedup(anns: List[Announcement]) -> Tuple[List[Announcement], Dict[str, int]]:
    """
    完整雙階段零重複融合（統一於本機、遷移與雲端推播共用，確保完全一致）：
      Stage 1: strict_deduplicate_announcements（uid + 正規化網址 + 縣市標準校名語意標題）
      Stage 2: 跨來源校名與標題核心指紋融合（校網直爬 ∪ 縣市平台 ∪ 歷史版），以 CRDT 只升不降原則合併
    """
    stage1, st1 = strict_deduplicate_announcements(anns)
    best: Dict[str, Announcement] = {}
    stage2_merged = 0
    for a in stage1:
        a.title = clean_announcement_title(a.title)
        if not a.verified_sources:
            lbl = a.cms_detected or ("官方平台" if a.source_type == "portal" else "學校官網")
            a.verified_sources = [lbl]
        key = _cross_source_dedup_key(a)
        if key not in best:
            best[key] = a
            continue
        best[key] = merge_announcement_pair(best[key], a)
        stage2_merged += 1

    out = list(best.values())
    for a in out:
        a.uid = compute_announcement_uid(a)
        a.confidence_score, a.confidence_grade = compute_confidence(a)

    stats = {
        "input_count": len(anns),
        "output_count": len(out),
        "dropped_invalid": int(st1.get("dropped_invalid") or 0),
        "stage1_merged": int(st1.get("total_duplicates_removed") or 0),
        "stage2_merged": stage2_merged,
        "total_duplicates_removed": max(0, len(anns) - len(out) - int(st1.get("dropped_invalid") or 0)),
    }
    return out, stats


def _reclassify_single(
    ann: Announcement,
    *,
    now_iso: str,
    source_version_hint: str = "",
    force: bool = False,
    ref_date: Optional[_dt.date] = None,
) -> bool:
    """檢查並無損升級單筆公告之分類、課綱科別、動態時效分層、信效度與血統標記。回傳是否執行了升級。"""
    needs_upgrade = (
        force
        or int(ann.schema_version or 1) < DATA_SCHEMA_VERSION
        or str(ann.classifier_version or "") != CLASSIFIER_VERSION
        or not (ann.uid or "").strip()
        or ann.freshness_status not in ("active", "recent", "archive")
    )

    if not ann.origin_version:
        if source_version_hint:
            ann.origin_version = source_version_hint
        elif int(ann.schema_version or 1) < DATA_SCHEMA_VERSION:
            ann.origin_version = "legacy(≤v5.12)"
        else:
            ann.origin_version = APP_VERSION_TAG

    if not ann.first_seen_at:
        ann.first_seen_at = (f"{ann.published_date} 00:00:00" if re.match(r"^\d{4}-\d{2}-\d{2}$", ann.published_date or "") else now_iso)
    if not ann.last_seen_at:
        ann.last_seen_at = now_iso

    if needs_upgrade:
        ann.title = clean_announcement_title(ann.title or "")
        if ann.published_date:
            ann.published_date = normalize_published_date(ann.published_date) or ann.published_date
        # 使用開放查詢重跑最新分類器（含十二年國教 24 群科、新學期規則與動態時效分層），不剔除任何有效歷史公告
        open_q = SearchQuery(include_results=True, exclude_kindergarten=False, exclude_archive=False)
        classify_and_score(ann, open_q)
        ann.freshness_status = compute_freshness_status(
            ann.published_date,
            ann.semesters,
            ann.title,
            ref_date=ref_date,
        )
        ann.confidence_score, ann.confidence_grade = compute_confidence(ann)
        # 只升不降：若此筆來自更未來版本（schema_version > DATA_SCHEMA_VERSION），保留其高 schema_version
        ann.schema_version = max(int(ann.schema_version or 1), DATA_SCHEMA_VERSION)
        ann.classifier_version = max(str(ann.classifier_version or ""), CLASSIFIER_VERSION)
        ann.upgraded_by_version = APP_VERSION_TAG
        ann.last_seen_at = now_iso

    ann.uid = compute_announcement_uid(ann)
    return needs_upgrade


def upgrade_and_reconcile_announcements(
    anns: List[Announcement],
    *,
    source_version_hint: str = "",
    force_reclassify: bool = False,
    ref_date: Optional[_dt.date] = None,
) -> Tuple[List[Announcement], Dict[str, Any]]:
    """
    對整批公告執行「非教甄雜訊清除 ＋ 跨版本無損升級 ＋ 雙階段嚴格去重 ＋ 動態分層統計」。
    適用於：啟動本機遷移、手動校驗按鈕、以及推播 GitHub 前的線上／線下融合。
    """
    from .body_fetcher import apply_pdf_vacancy_summary, is_dirty_k12ea_body, is_homepage_or_root_url, strip_post_nav_tail
    from .classifier import HARD_EXCLUDE_RE, is_teacher_recruitment_text, reconcile_filled_vacancies

    now_iso = _now_iso()
    upgraded_count = 0
    dropped_non_teacher = 0
    valid_anns: List[Announcement] = []
    for a in anns:
        t_clean = clean_announcement_title(a.title or "")
        t_nospace = re.sub(r"\s+", "", t_clean)
        # 清除舊快取中誤抓校網首頁／側邊欄／搜尋表單／上一篇下一篇導覽的汙染內文與摘錄
        if is_homepage_or_root_url(a.url, a.school_url):
            a.body_text = ""
            a.body_fetched = False
            if a.snippet and is_dirty_k12ea_body(a.snippet):
                a.snippet = ""
        else:
            if a.body_text:
                a.body_text = strip_post_nav_tail(a.body_text)
                if is_dirty_k12ea_body(a.body_text):
                    a.body_text = ""
                    a.body_fetched = False
            if a.snippet:
                a.snippet = strip_post_nav_tail(a.snippet)
                if is_dirty_k12ea_body(a.snippet):
                    a.snippet = ""
        if a.pdf_text and not a.is_result_notice:
            apply_pdf_vacancy_summary(a)
        check_txt = t_clean if len(t_clean) >= 6 else f"{t_clean} {a.snippet or ''}"
        strict = a.source_type != "portal"
        if (
            HARD_EXCLUDE_RE.search(t_clean)
            or HARD_EXCLUDE_RE.search(t_nospace)
            or not is_teacher_recruitment_text(check_txt, strict_action=strict)
        ):
            dropped_non_teacher += 1
            continue
        if _reclassify_single(
            a,
            now_iso=now_iso,
            source_version_hint=source_version_hint,
            force=force_reclassify,
            ref_date=ref_date,
        ):
            upgraded_count += 1
        valid_anns.append(a)

    reconciled, dedup_stats = two_stage_reconcile_dedup(valid_anns)

    # 放榜核對：以抓到的錄取／甄選結果公告交叉比對先前招考公告，標記「已招滿／部分已招滿」
    filled_stats = reconcile_filled_vacancies(reconciled)

    # 合併後再次確定動態分層（確保跨來源補齊日期或學期後分層精準）
    tier_counts = {"active": 0, "recent": 0, "archive": 0}
    origin_counter: Counter[str] = Counter()
    upgraded_from_counter: Counter[str] = Counter()
    for a in reconciled:
        a.freshness_status = compute_freshness_status(
            a.published_date,
            a.semesters,
            a.title,
            ref_date=ref_date,
        )
        tier_counts[a.freshness_status] = tier_counts.get(a.freshness_status, 0) + 1
        ov = a.origin_version or APP_VERSION_TAG
        origin_counter[ov] += 1
        if a.upgraded_by_version and ov != a.upgraded_by_version:
            upgraded_from_counter[ov] += 1

    # 預設排序：現行 → 近期 → 歷史封存，再依日期新→舊與信度高→低
    tier_order = {"active": 0, "recent": 1, "archive": 2}
    reconciled.sort(
        key=lambda x: (
            tier_order.get(x.freshness_status, 1),
            1 if x.is_result_notice else 0,
            1 if x.is_kindergarten else 0,
            -(int(x.confidence_score or 0)),
            x.city or "",
            x.school_name or "",
            x.title or "",
        )
    )

    report: Dict[str, Any] = {
        "app_version": APP_VERSION_TAG,
        "schema_version": DATA_SCHEMA_VERSION,
        "classifier_version": CLASSIFIER_VERSION,
        "reconciled_at": now_iso,
        "input_count": len(anns),
        "total": len(reconciled),
        "upgraded_count": upgraded_count,
        "dedup_removed": int(dedup_stats.get("total_duplicates_removed") or 0),
        "dropped_non_teacher": dropped_non_teacher,
        "dropped_invalid": int(dedup_stats.get("dropped_invalid") or 0),
        "filled_count": int(filled_stats.get("filled_count") or 0),
        "partial_filled_count": int(filled_stats.get("partial_count") or 0),
        "tier_counts": tier_counts,
        "origin_versions": dict(origin_counter.most_common(10)),
        "upgraded_from_versions": dict(upgraded_from_counter.most_common(10)),
    }
    return reconciled, report


def migrate_tracker_state(
    user_data_dir: Path,
    reconciled_anns: List[Announcement],
) -> Dict[str, Any]:
    """
    將 scan_state.json 的 known_announcements 與最新去重鍵／uid 同步對齊：
    - 保留使用者全部 tracker_config（Webhook、通知條件、排程）與各校 sites 端點狀態
    - 補齊既有已融合公告為已知基準，避免跨版本升級後下次增量掃描誤噴重複 Webhook
    """
    scan_path = user_data_dir / "scan_state.json"
    if not scan_path.exists():
        return {"migrated": False, "known_total": 0}

    st = safe_read_json(scan_path, backups_dir=user_data_dir / "backups", default=None)
    if not isinstance(st, dict):
        return {"migrated": False, "known_total": 0}

    old_known = st.get("known_announcements") or {}
    if not isinstance(old_known, dict):
        old_known = {}

    now = _now_iso()
    new_known: Dict[str, Dict[str, Any]] = dict(old_known)
    backfilled = 0
    for a in reconciled_anns:
        k = announcement_key(a)
        fp = announcement_fingerprint(a)
        uid = a.uid or compute_announcement_uid(a)
        if k not in new_known:
            new_known[k] = {
                "title": a.title,
                "url": a.url,
                "school_name": a.school_name,
                "city": a.city,
                "published_date": a.published_date,
                "fingerprint": fp,
                "uid": uid,
                "first_seen_at": a.first_seen_at or now,
                "last_seen_at": a.last_seen_at or now,
            }
            backfilled += 1
        else:
            rec = new_known[k]
            if isinstance(rec, dict):
                rec.setdefault("uid", uid)
                rec["fingerprint"] = fp
                rec["last_seen_at"] = a.last_seen_at or rec.get("last_seen_at") or now

    st["known_announcements"] = new_known
    st["schema_version"] = max(int(st.get("schema_version") or 1), DATA_SCHEMA_VERSION)
    st["classifier_version"] = CLASSIFIER_VERSION
    st["app_version"] = APP_VERSION_TAG
    st["updated_at"] = now
    atomic_write_json(scan_path, st, indent=2, chmod_0600=True)
    return {"migrated": True, "known_total": len(new_known), "backfilled": backfilled}


def load_lineage_summary(user_data_dir: Path) -> Dict[str, Any]:
    """讀取本機資料血統與版本自洽摘要（.data_lineage.json）。"""
    p = user_data_dir / LINEAGE_FILENAME
    if p.exists():
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return {
        "app_version": APP_VERSION_TAG,
        "schema_version": DATA_SCHEMA_VERSION,
        "classifier_version": CLASSIFIER_VERSION,
        "tier_counts": {"active": 0, "recent": 0, "archive": 0},
        "origin_versions": {},
        "upgraded_from_versions": {},
        "history": [],
    }


def save_lineage_summary(
    user_data_dir: Path,
    report: Dict[str, Any],
    *,
    seed_hash: str = "",
    backup_name: str = "",
    note: str = "",
) -> Dict[str, Any]:
    prev = load_lineage_summary(user_data_dir)
    history = list(prev.get("history") or [])
    history.insert(
        0,
        {
            "at": report.get("reconciled_at") or _now_iso(),
            "app_version": APP_VERSION_TAG,
            "schema_version": DATA_SCHEMA_VERSION,
            "classifier_version": CLASSIFIER_VERSION,
            "total": report.get("total", 0),
            "upgraded_count": report.get("upgraded_count", 0),
            "dedup_removed": report.get("dedup_removed", 0),
            "backup": backup_name,
            "note": note,
        },
    )
    summary = {
        "app_version": APP_VERSION_TAG,
        "schema_version": DATA_SCHEMA_VERSION,
        "classifier_version": CLASSIFIER_VERSION,
        "last_reconciled_at": report.get("reconciled_at") or _now_iso(),
        "merged_seed_hash": seed_hash or prev.get("merged_seed_hash", ""),
        "total": report.get("total", 0),
        "upgraded_count": report.get("upgraded_count", 0),
        "dedup_removed": report.get("dedup_removed", 0),
        "tier_counts": report.get("tier_counts") or {"active": 0, "recent": 0, "archive": 0},
        "origin_versions": report.get("origin_versions") or {},
        "upgraded_from_versions": report.get("upgraded_from_versions") or {},
        "last_backup": backup_name or prev.get("last_backup", ""),
        "history": history[:MAX_LINEAGE_HISTORY],
    }
    atomic_write_json(user_data_dir / LINEAGE_FILENAME, summary, indent=2)
    return summary


def run_local_data_migration(
    bundled_data_dir: Path,
    user_data_dir: Path,
    *,
    force: bool = False,
    reason: str = "startup",
) -> Dict[str, Any]:
    """
    啟動時或手動觸發的統一跨版本自洽遷移入口：
    1. 快速檢查 `.data_lineage.json`：若 schema/classifier/seed 均已最新且非 force，毫秒級直接通過。
    2. 若偵測到舊版資料或新版種子：先建滾動壓縮備份 → 安全載入（透傳未來欄位）→
       無損重分類升級 ＋ 雙階段零重複融合 → 原子寫回公告庫與指紋庫 → 記錄血統日誌。
    """
    user_data_dir.mkdir(parents=True, exist_ok=True)
    user_anns_path = user_data_dir / "precrawled_announcements.json"
    bundled_anns_path = bundled_data_dir / "precrawled_announcements.json"
    seed_hash = _file_sha256_short(bundled_anns_path) if bundled_anns_path.exists() else ""

    lineage_path = user_data_dir / LINEAGE_FILENAME
    lineage_exists = lineage_path.exists()
    prev_lineage = load_lineage_summary(user_data_dir)
    already_current = (
        not force
        and lineage_exists
        and user_anns_path.exists()
        and int(prev_lineage.get("schema_version") or 0) >= DATA_SCHEMA_VERSION
        and str(prev_lineage.get("classifier_version") or "") == CLASSIFIER_VERSION
        and (not seed_hash or prev_lineage.get("merged_seed_hash") == seed_hash)
    )
    if already_current:
        return {**prev_lineage, "migrated_now": False}

    # 需要遷移／升級／合併種子：先建立滾動備份（保障零遺失）
    backup_path = create_rolling_backup(user_data_dir, reason=reason, keep=3)
    backup_name = backup_path.name if backup_path else ""

    prev_ver_hint = str(prev_lineage.get("app_version") or "").strip() if lineage_exists else "legacy(≤v5.12)"

    loaded_objs: List[Announcement] = []
    if user_anns_path.exists():
        raw_u = safe_read_json(user_anns_path, backups_dir=user_data_dir / "backups", default=[])
        if isinstance(raw_u, list):
            for x in raw_u:
                if isinstance(x, dict):
                    ann = Announcement.from_dict(x)
                    if not ann.origin_version and prev_ver_hint:
                        ann.origin_version = prev_ver_hint
                    loaded_objs.append(ann)

    # 若新版種子尚未合併過（或本機尚無資料），安全合併進來
    should_merge_seed = bundled_anns_path.exists() and (
        not user_anns_path.exists()
        or (seed_hash and prev_lineage.get("merged_seed_hash") != seed_hash)
    )
    if should_merge_seed:
        try:
            raw_b = json.loads(bundled_anns_path.read_text(encoding="utf-8"))
            if isinstance(raw_b, list):
                for x in raw_b:
                    if isinstance(x, dict):
                        ann = Announcement.from_dict(x)
                        if not ann.origin_version:
                            ann.origin_version = APP_VERSION_TAG
                        loaded_objs.append(ann)
        except Exception:
            pass

    reconciled, report = upgrade_and_reconcile_announcements(
        loaded_objs,
        source_version_hint=prev_ver_hint or APP_VERSION_TAG,
        force_reclassify=force,
    )
    atomic_write_json(user_anns_path, [a.to_dict() for a in reconciled])
    tk_info = migrate_tracker_state(user_data_dir, reconciled)

    note = (
        f"{reason}｜升級 {report['upgraded_count']} 筆、消重 {report['dedup_removed']} 筆"
        f"（現行 {report['tier_counts']['active']}／近期 {report['tier_counts']['recent']}／封存 {report['tier_counts']['archive']}）"
    )
    summary = save_lineage_summary(
        user_data_dir,
        report,
        seed_hash=seed_hash,
        backup_name=backup_name,
        note=note,
    )
    summary["migrated_now"] = True
    summary["tracker_migrated"] = tk_info
    clog(
        "遷移",
        f"✨ 跨版本自洽升級完成（Schema v{DATA_SCHEMA_VERSION}｜規則 {CLASSIFIER_VERSION}）："
        f"共 {report['total']} 筆｜升級 {report['upgraded_count']} 筆｜消重 {report['dedup_removed']} 筆｜"
        f"現行 {report['tier_counts']['active']} / 近期 {report['tier_counts']['recent']} / 歷史封存 {report['tier_counts']['archive']}"
        + (f"｜備份：{backup_name}" if backup_name else ""),
        "ok",
    )
    return summary
