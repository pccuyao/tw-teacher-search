#!/usr/bin/env python3
"""
全台灣公私立教師甄選搜尋器 — Web GUI v4.0（先全面爬取，再套規則後置篩選）。

核心架構：
1. 名單預建：啟動即載入全台灣 3,901 校官方網站總清單（含使用者上傳 114 名錄補遺）。
2. 先全面爬完（POST /api/crawl/start）：
   - 按下網頁「🚀 全面開始爬取」按鈕才啟動，爬取階段「不套用任何篩選條件」：
     階段 1：全面抓取全國／縣市官方甄選入口網
     階段 2：全面並行爬取學校官網（可設校數上限或 0＝全掃 3,901 校）
     階段 3：深入爬取每則招考公告詳情頁 HTML 與 PDF 簡章內文
   - 全部原始結果存入統一池 `RAW_POOL`（並自動持久化至 `data/precrawled_announcements.json`）。
3. 先看整組名單（GET /api/pool）：
   - 獨立分頁直接瀏覽全部未篩選之已爬公告（含分頁、來源、是否已爬內文）。
4. 再套規則篩選（POST /api/filter）：
   - 針對 `RAW_POOL` 毫秒級套用級別、教職類別、學期（含上學期 ≤ 9/30、下學期 ≥ 2/28 原則）、
     科別（含藝能科：表藝／視藝／音樂，跨標題＋內文比對）、縣市、公私立與放榜規則，切換條件免重爬！
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import io
import json
import sys
import threading
import time
import uuid
import webbrowser
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from bootstrap import ensure_requirements

ensure_requirements(force="--install-deps" in sys.argv)

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel

from scraper.body_fetcher import (
    enrich_announcements_with_body,
    enrich_announcements_with_pdfs,
    enrich_missing_subject_pdfs,
    is_dirty_k12ea_body,
    is_homepage_or_root_url,
    strip_post_nav_tail,
)
from scraper.change_tracker import (
    ChangeTracker,
    announcement_key,
    send_webhook_notification,
)
from scraper.classifier import (
    SUBJECT_SYNONYMS,
    _is_shared_list_url,
    classify_and_score,
    is_teacher_recruitment_text,
    normalize_level,
    normalize_recruit_type,
)
from scraper.cms_adapters import crawl_school
from scraper.console_logger import clog, init_console, mask_url_secret
from scraper.http_engine import PoliteHttpEngine
from scraper.models import Announcement, SearchQuery
from scraper.portal_adapters import SchoolIndex, fetch_all_portals, reattribute_cross_school
from cloud_publisher import (
    load_cloud_config,
    public_cloud_config,
    publish_announcements_to_github,
    save_cloud_config,
)
from scraper.data_migrator import (
    atomic_write_json,
    load_lineage_summary,
    migrate_tracker_state,
    run_local_data_migration,
    save_lineage_summary,
    upgrade_and_reconcile_announcements,
)
from scraper.preflight import run_startup_preflight
from scraper.school_loader import filter_schools, load_schools, prioritize_schools
from scraper.version import APP_VERSION, APP_VERSION_TAG, CLASSIFIER_VERSION, DATA_SCHEMA_VERSION
from teacher_search import (
    BUNDLED_DATA_DIR,
    PRECRAWLED_PATH,
    USER_DATA_DIR,
    deduplicate_announcements,
    load_precrawled_announcements,
)

init_console()

app = FastAPI(title=f"全台灣公私立教師甄選搜尋器 Web GUI {APP_VERSION_TAG}", version=APP_VERSION)


def _resolve_list_txt() -> Optional[Path]:
    for cand in (APP_DIR / "list.txt", APP_DIR.parent / "list.txt", Path("/home/antigravity/list.txt")):
        if cand.exists():
            return cand
    return None


ALL_SCHOOLS = load_schools(
    list_txt=_resolve_list_txt(),
    schools_json=APP_DIR / "data" / "schools.json",
)
SCHOOL_INDEX = SchoolIndex(ALL_SCHOOLS)


class CrawlAllRequest(BaseModel):
    scope: str = "hybrid"       # hybrid（官方平台+校網）| portal（僅官方平台）| schools（僅校網）
    crawl_city: str = ""        # 向下相容單一縣市欄位
    crawl_cities: List[str] = []  # 地區／縣市複選（留空＝全台灣 22 縣市）
    crawl_levels: List[str] = []  # 學校級別複選（國小/國中/高中/高職/特教；留空＝全部級別）
    crawl_body: bool = True     # 是否深入爬取詳情頁 HTML 內文與附加檔案清單
    max_schools: int = 0        # 0 = 全面掃描所選範圍全部學校
    max_body_fetches: int = 220 # 0 = 不限篇數
    concurrency: int = 28
    timeout_sec: float = 11.0
    clear_previous: bool = True # True = 全新爬取覆蓋；False = 與既有池子合併去重


class FilterRequest(BaseModel):
    levels: List[str] = []
    recruit_types: List[str] = []
    semester: str = "115-2"
    strict_semester: bool = False
    subjects: List[str] = []
    cities: List[str] = []
    ownership: str = "全部"
    keywords: List[str] = []
    include_results: bool = False
    exclude_kindergarten: bool = True
    exclude_filled: bool = False
    search_pdf: bool = False
    date_from: str = ""          # YYYY-MM-DD
    date_to: str = ""            # YYYY-MM-DD
    only_with_date: bool = False
    min_confidence: str = ""     # "" | "B" | "A"
    exclude_archive: bool = True # 預設排除過期歷史封存公告
    freshness_tier: str = ""     # "" / "all" | "current"(現行+近期) | "active" | "recent" | "archive"
    sort_by: str = "score"       # score | confidence | date_desc | date_asc | city
    offset: int = 0
    limit: int = 30


class PdfSearchRequest(BaseModel):
    levels: List[str] = []
    recruit_types: List[str] = []
    semester: str = "115-2"
    strict_semester: bool = False
    subjects: List[str] = []
    cities: List[str] = []
    ownership: str = "全部"
    keywords: List[str] = []
    include_results: bool = False
    exclude_kindergarten: bool = True
    exclude_filled: bool = False
    date_from: str = ""
    date_to: str = ""
    only_with_date: bool = False
    min_confidence: str = ""
    exclude_archive: bool = True
    sort_by: str = "score"
    pdf_query: str = ""          # 手動輸入之 PDF 檢索科別或關鍵字（可空白，則沿用上方 subjects/keywords）
    max_pdfs: int = 80           # 單次手動檢索最多補爬幾則公告的 PDF（0=全部）
    fetch_missing_pdfs: bool = True


@dataclass
class CrawlJob:
    job_id: str
    req: CrawlAllRequest
    status: str = "running"    # running | done | stopped | error
    phase: str = "準備啟動全面爬取..."
    started_at: float = field(default_factory=time.monotonic)
    finished_at: Optional[float] = None
    schools_total: int = 0
    schools_done: int = 0
    schools_recent_skipped: int = 0
    pool_count: int = 0
    bodies_total: int = 0
    bodies_done: int = 0
    bodies_ok: int = 0
    ssl_fallbacks: int = 0
    portals: List[Dict[str, Any]] = field(default_factory=list)
    error: str = ""
    cancel_requested: bool = False
    task: Optional[asyncio.Task] = None


@dataclass
class CrawlOpGuard:
    """
    全域爬取作業互斥鎖：確保「全面爬取」與「增量掃描」絕不同時運作，
    避免重複抓取相同校網、重複寫入 precrawled_announcements.json 與重複比對。
    """

    active_kind: Optional[str] = None  # None | "full_crawl" | "incremental_scan"
    active_id: str = ""
    active_label: str = ""
    started_at: float = 0.0
    last_full_crawl_finished_epoch: float = 0.0
    last_inc_scan_finished_epoch: float = 0.0

    def try_acquire(self, kind: str, op_id: str, label: str) -> Tuple[bool, str]:
        if self.active_kind is not None:
            busy_name = "全面爬取" if self.active_kind == "full_crawl" else "增量掃描"
            return (
                False,
                f"目前正在執行「{busy_name}」（{self.active_label}），已啟用作業互斥鎖定，請等待完成或先停止後再啟動，避免重複爬取與資料衝突。",
            )
        self.active_kind = kind
        self.active_id = op_id
        self.active_label = label
        self.started_at = time.monotonic()
        return True, ""

    def release(self, kind: str, op_id: str = "") -> None:
        if self.active_kind == kind and (not op_id or self.active_id == op_id):
            now_ep = time.time()
            if kind == "full_crawl":
                self.last_full_crawl_finished_epoch = now_ep
            elif kind == "incremental_scan":
                self.last_inc_scan_finished_epoch = now_ep
            self.active_kind = None
            self.active_id = ""
            self.active_label = ""
            self.started_at = 0.0

    def public_state(self) -> Dict[str, Any]:
        return {
            "active_kind": self.active_kind,
            "active_id": self.active_id,
            "active_label": self.active_label,
            "elapsed_sec": round(time.monotonic() - self.started_at, 1) if self.active_kind else 0.0,
        }


CRAWL_GUARD = CrawlOpGuard()


@dataclass
class PdfSearchJob:
    job_id: str
    req: PdfSearchRequest
    status: str = "running"    # running | done | stopped | error
    phase: str = "準備針對目前篩選結果啟動 PDF 內文檢索..."
    started_at: float = field(default_factory=time.monotonic)
    finished_at: Optional[float] = None
    candidates_total: int = 0
    to_fetch_total: int = 0
    fetched_done: int = 0
    pdfs_parsed_ok: int = 0
    cached_pdfs: int = 0
    matched: List[Announcement] = field(default_factory=list)
    error: str = ""
    cancel_requested: bool = False
    task: Optional[asyncio.Task] = None


JOBS: Dict[str, CrawlJob] = {}
PDF_JOBS: Dict[str, PdfSearchJob] = {}
POOL_VERSION: int = 0
FILTER_CACHE: "OrderedDict[Tuple, List[Announcement]]" = OrderedDict()
MAX_FILTER_CACHE = 16


def _to_slim_dict(a: Announcement) -> Dict[str, Any]:
    """列表回應精簡序列化：同時提供公告內文頁網址與附加檔案清單，避免傳輸數千字全文造成卡頓。"""
    body_clean = (a.body_text or "").split("【簡章PDF內文】", 1)[0].strip()
    body_preview = (body_clean[:180] + ("…" if len(body_clean) > 180 else "")) if body_clean else ""
    pdf_preview = (a.pdf_text[:200] + ("…" if len(a.pdf_text) > 200 else "")) if a.pdf_text else ""
    u_low = (a.url or "").lower().split("?")[0]
    is_file_only = any(u_low.endswith(ext) for ext in (".pdf", ".doc", ".docx", ".odt", ".zip"))
    atts = [
        {"name": str(x.get("name") or "附加檔案")[:100], "url": str(x.get("url") or "")}
        for x in (a.attachment_urls or [])[:6]
        if isinstance(x, dict) and x.get("url")
    ]
    return {
        "title": a.title,
        "url": a.url,
        "is_file_only_url": is_file_only,
        "attachment_urls": atts,
        "school_name": a.school_name,
        "school_url": a.school_url,
        "city": a.city,
        "levels": a.levels,
        "ownership": a.ownership,
        "published_date": a.published_date,
        "source_type": a.source_type,
        "cms_detected": a.cms_detected,
        "snippet": (a.snippet or "")[:200],
        "body_preview": body_preview,
        "body_fetched": a.body_fetched,
        "pdf_fetched": a.pdf_fetched,
        "pdf_preview": pdf_preview,
        "matched_excerpt": (a.matched_excerpt or "")[:240],
        "recruit_types": a.recruit_types,
        "semesters": a.semesters,
        "semester_match_mode": a.semester_match_mode,
        "subjects_matched": a.subjects_matched,
        "is_result_notice": a.is_result_notice,
        "is_kindergarten": a.is_kindergarten,
        "filled_status": a.filled_status or "",
        "filled_subjects": list(a.filled_subjects or [])[:8],
        "filled_by_title": (a.filled_by_title or "")[:100],
        "filled_by_url": a.filled_by_url or "",
        "filled_by_date": a.filled_by_date or "",
        "relevance_score": a.relevance_score,
        "confidence_grade": a.confidence_grade,
        "confidence_score": a.confidence_score,
        "verified_sources": (a.verified_sources or [])[:4],
        "freshness_status": a.freshness_status,
        "uid": a.uid,
        "schema_version": a.schema_version,
        "origin_version": a.origin_version,
        "upgraded_by_version": a.upgraded_by_version,
        "first_seen_at": (a.first_seen_at or "")[:10],
    }


def _persist_pool_atomic() -> None:
    """原子寫入本機永久公告池，防中途關機造成 JSON 損毀。"""
    atomic_write_json(PRECRAWLED_PATH, [a.to_dict() for a in RAW_POOL])


def _base_tag_pool(anns: List[Announcement]) -> List[Announcement]:
    """對全部原始爬取結果做高精度雜訊濾除、跨校轉載歸屬修正、基礎標註（級別/類別/日期學期/幼教/分層）與雙階段 0 重複融合。"""
    q_none = SearchQuery(include_results=True, exclude_kindergarten=False)
    tagged: List[Announcement] = []
    for a in anns:
        copy = Announcement.from_dict(a.to_dict())
        # 自動修復舊快取中誤抓入口網／校網首頁／側邊欄／搜尋表單的汙染內文
        if is_homepage_or_root_url(copy.url, copy.school_url):
            copy.body_text = ""
            copy.body_fetched = False
            if copy.snippet and is_dirty_k12ea_body(copy.snippet):
                copy.snippet = ""
        else:
            if copy.body_text:
                copy.body_text = strip_post_nav_tail(copy.body_text)
                if is_dirty_k12ea_body(copy.body_text):
                    copy.body_text = ""
                    copy.body_fetched = False
            if copy.snippet:
                copy.snippet = strip_post_nav_tail(copy.snippet)
                if is_dirty_k12ea_body(copy.snippet):
                    copy.snippet = ""
        # 僅有共用列表頁（如 hr.k12ea.gov.tw/ptst/JobVacancy/Index）且內文僅為列表摘要時，不標記已爬內文
        if _is_shared_list_url(copy.url) and (copy.body_text or "").strip() == (copy.snippet or "").strip():
            copy.body_text = ""
            copy.body_fetched = False
        strict = copy.source_type != "portal"
        check_text = copy.title if len(copy.title or "") >= 6 else f"{copy.title} {copy.snippet}"
        if not is_teacher_recruitment_text(check_text, strict_action=strict):
            continue
        reattribute_cross_school(copy, SCHOOL_INDEX)
        _, sc = classify_and_score(copy, q_none)
        if not sc.origin_version:
            sc.origin_version = APP_VERSION_TAG
        sc.schema_version = max(int(sc.schema_version or 1), DATA_SCHEMA_VERSION)
        sc.classifier_version = max(str(sc.classifier_version or ""), CLASSIFIER_VERSION)
        tagged.append(sc)
    dedup, _ = upgrade_and_reconcile_announcements(tagged, source_version_hint=APP_VERSION_TAG, force_reclassify=False)
    return dedup


# 啟動前先完成版本與資料完整性核對（若剛由啟動腳本跑過則直接重用 60 秒內新鮮報告，不重複耗時）
PREFLIGHT_REPORT: Dict[str, Any] = run_startup_preflight(
    bundled_data_dir=BUNDLED_DATA_DIR,
    user_data_dir=USER_DATA_DIR,
    reuse_recent_sec=60.0,
    verbose=True,
)
RAW_POOL: List[Announcement] = _base_tag_pool(load_precrawled_announcements())
LAST_FILTERED: List[Announcement] = list(RAW_POOL)
TRACKER = ChangeTracker(USER_DATA_DIR)
TRACKER.seed_from_pool(RAW_POOL)
clog(
    "系統",
    f"💾 本機永久資料夾：{USER_DATA_DIR}｜載入 {len(RAW_POOL)} 筆公告｜{len(TRACKER.sites)} 校端點｜{len(ALL_SCHOOLS)} 校名單｜Schema v{DATA_SCHEMA_VERSION}",
    "ok",
)


async def _execute_full_crawl(job: CrawlJob) -> None:
    global RAW_POOL, LAST_FILTERED, POOL_VERSION
    req = job.req
    collected: List[Announcement] = [] if req.clear_previous else [Announcement.from_dict(a.to_dict()) for a in RAW_POOL]

    target_cities = list(dict.fromkeys([c.strip() for c in (req.crawl_cities or []) if c.strip()] + ([req.crawl_city.strip()] if req.crawl_city.strip() else [])))
    target_levels = list(dict.fromkeys([normalize_level(l) for l in (req.crawl_levels or []) if l.strip()]))
    scope_city_lbl = ("全台灣" if not target_cities else ("・".join(target_cities[:4]) + (f"等{len(target_cities)}縣市" if len(target_cities) > 4 else "")))
    scope_lvl_lbl = ("全級別" if not target_levels else "/".join(target_levels))
    scope_desc = f"{scope_city_lbl}｜{scope_lvl_lbl}"

    base_schools = prioritize_schools(
        filter_schools(
            ALL_SCHOOLS,
            levels=target_levels or None,
            cities=target_cities or None,
        ),
        TRACKER.sites,
    )
    crawl_list = (
        []
        if req.scope == "portal"
        else (base_schools if req.max_schools <= 0 else base_schools[: req.max_schools])
    )
    job.schools_total = len(crawl_list)

    clog(
        "全面爬取",
        f"🚀 任務 {job.job_id} 啟動｜範圍：{scope_desc}｜模式：{req.scope}｜目標校數：{len(crawl_list)} 校｜並行：{req.concurrency}｜覆蓋舊池：{'是' if req.clear_previous else '否'}",
    )

    def _sync_pool() -> None:
        global RAW_POOL, POOL_VERSION
        RAW_POOL = _base_tag_pool(collected)
        POOL_VERSION += 1
        FILTER_CACHE.clear()
        job.pool_count = len(RAW_POOL)

    try:
        async with PoliteHttpEngine(
            max_concurrency=max(1, min(req.concurrency, 48)),
            timeout_sec=max(3.0, min(req.timeout_sec, 25.0)),
            respect_robots=True,
        ) as engine:
            # 階段 1：抓取相關中央與縣市官方甄選平台（依所選地區智慧過濾不相關縣市平台）
            if req.scope in ("hybrid", "portal") and not job.cancel_requested:
                t_p = time.monotonic()
                job.phase = f"階段 1/3：抓取官方甄選平台（範圍：{scope_desc}）..."
                clog("官方平台", f"🌐 階段 1/3 啟動：抓取全國與縣市官方甄選平台（範圍：{scope_desc}）...")
                p_anns, portal_statuses = await fetch_all_portals(
                    engine, ALL_SCHOOLS, target_cities=target_cities or None
                )
                for p in portal_statuses:
                    if p.count > 0:
                        clog("官方平台", f"  ✅ {p.name} ({p.city})：取得 {p.count} 筆（{p.status.value}）", "ok")
                    elif p.status.value not in ("OK", "SKIPPED"):
                        clog("官方平台", f"  ⚠️ {p.name} ({p.city})：{p.status.value} {p.note[:60]}", "warn")
                if target_levels:
                    p_anns = [a for a in p_anns if (not a.levels) or any(l in target_levels for l in a.levels)]
                collected.extend(p_anns)
                job.portals = [
                    {"name": p.name, "city": p.city, "url": p.url, "status": p.status.value, "count": p.count, "note": p.note}
                    for p in portal_statuses
                ]
                _sync_pool()
                clog(
                    "官方平台",
                    f"✅ 階段 1/3 完成：取得 {len(p_anns)} 筆原始公告｜目前去重池 {len(RAW_POOL)} 筆（耗時 {time.monotonic() - t_p:.1f}s）",
                    "ok",
                )

            # 階段 2：依所選「地區＋學校級別」全面爬取學校官網（同步寫入校網指紋基準供後續增量掃描）
            if req.scope in ("hybrid", "schools") and crawl_list and not job.cancel_requested:
                t_s = time.monotonic()
                job.phase = f"階段 2/3：爬取【{scope_desc}】學校官網（0 / {len(crawl_list)} 校）..."
                clog("全面爬取", f"🏫 階段 2/3 啟動：並行爬取【{scope_desc}】共 {len(crawl_list)} 所學校官網...")
                outer_sem = asyncio.Semaphore(max(1, min(req.concurrency, 42)))

                async def _one(sch):
                    if job.cancel_requested:
                        return
                    # 合併補抓模式下，略過 10 分鐘內剛由增量掃描檢查過的學校，避免重複發請求
                    if not req.clear_previous and TRACKER.was_recently_checked(sch.code, within_minutes=10.0):
                        job.schools_recent_skipped += 1
                        job.schools_done += 1
                        return
                    async with outer_sem:
                        if job.cancel_requested:
                            return
                        try:
                            anns, rep = await asyncio.wait_for(
                                crawl_school(engine, sch, enable_js_fallback=False, max_subpages=3),
                                timeout=28.0,
                            )
                            TRACKER.record_site_report(sch.code, sch.city, rep, anns)
                            if rep.ssl_fallback:
                                job.ssl_fallbacks += 1
                            if anns:
                                collected.extend(anns)
                                clog(
                                    "校網",
                                    f"  ✅ {sch.city} {sch.name} ({rep.cms or 'HTML'}) +{len(anns)} 筆（{rep.elapsed_ms}ms）",
                                    "ok",
                                )
                        except Exception:
                            pass
                        finally:
                            job.schools_done += 1
                            job.phase = f"階段 2/3：爬取【{scope_desc}】學校官網（{job.schools_done} / {job.schools_total} 校）..."
                            if job.schools_done % 10 == 0 or job.schools_done == job.schools_total:
                                _sync_pool()
                                pct = round(job.schools_done * 100 / max(1, job.schools_total))
                                skip_txt = f"｜近期已查略過 {job.schools_recent_skipped} 校" if job.schools_recent_skipped else ""
                                clog(
                                    "全面爬取",
                                    f"📊 校網進度 {job.schools_done}/{job.schools_total} ({pct}%)｜目前唯一公告池 {len(RAW_POOL)} 筆｜SSL 降級 {job.ssl_fallbacks} 校{skip_txt}",
                                )

                await asyncio.gather(*(_one(s) for s in crawl_list))
                _sync_pool()
                clog(
                    "全面爬取",
                    f"✅ 階段 2/3 完成：已掃描 {job.schools_done}/{job.schools_total} 校（近期已查略過 {job.schools_recent_skipped} 校）｜累積唯一公告 {len(RAW_POOL)} 筆（耗時 {time.monotonic() - t_s:.1f}s）",
                    "ok",
                )

            # 階段 3：深入爬取公告詳情頁 HTML 內文與附加檔案清單（優先所選地區／級別與非榜單校網公告）
            if req.crawl_body and RAW_POOL and not job.cancel_requested:
                t_b = time.monotonic()
                targets = [a for a in RAW_POOL if not a.body_fetched]
                target_city_set = {c.replace("台", "臺") for c in target_cities}
                target_lvl_set = set(target_levels)
                targets.sort(
                    key=lambda a: (
                        0 if (target_city_set and a.city.replace("台", "臺") in target_city_set) else 1,
                        0 if (target_lvl_set and any(l in target_lvl_set for l in a.levels)) else 1,
                        1 if a.is_result_notice else 0,
                        1 if a.is_kindergarten else 0,
                        0 if a.source_type == "school_cms" else 1,
                    )
                )
                cap = len(targets) if req.max_body_fetches <= 0 else min(len(targets), req.max_body_fetches)
                job.bodies_total = cap
                job.phase = f"階段 3/3：深入爬取公告詳情頁內文與附加檔案（0 / {cap} 篇）..."
                clog("詳情內文", f"📄 階段 3/3 啟動：準備補爬 {cap} 篇公告詳情頁內文與附檔清單...")

                def _on_body(done: int, total: int) -> None:
                    job.bodies_done = done
                    job.bodies_total = total
                    job.phase = f"階段 3/3：深入爬取公告詳情頁內文與附加檔案（{done} / {total} 篇）..."
                    if done % 15 == 0 or done == total:
                        pct = round(done * 100 / max(1, total))
                        clog("詳情內文", f"📄 詳情頁補爬進度：{done}/{total} 篇 ({pct}%)")

                if cap > 0:
                    job.bodies_ok = await enrich_announcements_with_body(
                        engine, targets, max_body_fetches=cap, follow_attached_pdfs=False, on_progress=_on_body
                    )
                    RAW_POOL = _base_tag_pool(RAW_POOL)
                    POOL_VERSION += 1
                    FILTER_CACHE.clear()
                    job.pool_count = len(RAW_POOL)
                    clog(
                        "詳情內文",
                        f"✅ 階段 3/3 完成：成功補齊 {job.bodies_ok}/{cap} 篇詳情內文（耗時 {time.monotonic() - t_b:.1f}s）",
                        "ok",
                    )

                # 階段 3b（v5.26 智慧條件式 PDF 自動補齊）：僅針對「標題與網頁未寫科別或未明標代理類別」之現行簡章解析前 2 頁 PDF
                if not job.cancel_requested:
                    t_sp = time.monotonic()
                    job.phase = "階段 3b：智慧補齊缺科別現行簡章之 PDF 內文..."
                    sp_rep = await enrich_missing_subject_pdfs(
                        engine,
                        RAW_POOL,
                        max_pdfs=60,
                        max_pages=2,
                        should_cancel=lambda: job.cancel_requested,
                    )
                    if sp_rep.get("candidates", 0) > 0:
                        RAW_POOL = _base_tag_pool(RAW_POOL)
                        POOL_VERSION += 1
                        FILTER_CACHE.clear()
                        job.pool_count = len(RAW_POOL)
                        clog(
                            "智慧PDF",
                            f"📑 [智慧條件式 PDF 補齊] 掃描 {sp_rep['candidates']} 份缺科別現行簡章 PDF｜成功解析 {sp_rep['parsed_ok']} 份｜補齊科別／類別 {sp_rep['enriched']} 則（耗時 {time.monotonic() - t_sp:.1f}s）",
                            "ok" if sp_rep.get("enriched") else "info",
                        )

        # 自動存回本機 JSON 並同步更新增量基準庫，下次可直接增量追蹤（嚴格雙鍵去重 0 重複）
        try:
            _persist_pool_atomic()
            new_l, upd_p, _ = TRACKER.diff_announcements(RAW_POOL)
            TRACKER.commit_diff(job.job_id, new_l, upd_p, record_events=(len(new_l) + len(upd_p) <= 150))
            clog("系統", f"💾 已原子寫入本機永久資料庫：{PRECRAWLED_PATH}（{len(RAW_POOL)} 筆｜新增基準 {len(new_l)}、更新 {len(upd_p)}）", "ok")
        except Exception as save_exc:
            clog("系統", f"⚠️ 存檔至本機永久資料庫失敗：{save_exc}", "warn")

        # 若定時增量排程啟用中，全面爬取剛更新完最新基準庫 → 自動順延下次增量掃描，避免剛爬完立刻重複掃
        if not job.cancel_requested and TRACKER_RT.scheduler_enabled:
            interval_min = max(5, int(TRACKER.tracker_config.get("interval_minutes") or 30))
            TRACKER_RT.next_run_epoch = time.time() + interval_min * 60
            next_at = time.strftime("%H:%M:%S", time.localtime(TRACKER_RT.next_run_epoch))
            clog("排程", f"🔄 全面爬取剛更新基準庫，自動將下次定時增量掃描順延至 {next_at}（避免重複爬取）")

        # 若已開啟「全面爬取完成自動推送至 GitHub 公開站」，獨立執行推播
        cloud_note = ""
        if not job.cancel_requested:
            ccfg = load_cloud_config(USER_DATA_DIR / "cloud_sync.json")
            if ccfg.get("auto_publish_on_full_crawl") and ccfg.get("repo") and ccfg.get("token"):
                job.phase = f"爬取完成，正在自動推送最新 {len(RAW_POOL)} 筆資料至 GitHub 公開檢視網站..."
                clog("GitHub", f"🚀 全面爬取完成，觸發自動推送至 {ccfg['repo']}（{len(RAW_POOL)} 筆）...")
                ok_cp, msg_cp, _ = await _run_serialized_cloud_publish(
                    update_note=f"本機全面爬取同步【{scope_desc}】（共 {len(RAW_POOL)} 筆公告）",
                    updated_by="local-full-crawl",
                )
                cloud_note = f"｜☁️ {'成功' if ok_cp else '失敗'}：{msg_cp}"
            else:
                reason = "未開啟全爬自動推播" if not ccfg.get("auto_publish_on_full_crawl") else "未設定 GitHub 倉庫或金鑰"
                clog("GitHub", f"⏭️ 全面爬取後略過自動推送（{reason}）")

        LAST_FILTERED = list(RAW_POOL)
        job.status = "stopped" if job.cancel_requested else "done"
        elapsed_total = round(time.monotonic() - job.started_at, 1)
        job.phase = (
            f"已停止爬取【{scope_desc}】，共保留 {len(RAW_POOL)} 筆公告（可立即切至「條件篩選」分頁查詢）"
            if job.cancel_requested
            else f"爬取完成【{scope_desc}】！共收集 {len(RAW_POOL)} 筆公告（含 {job.bodies_ok} 篇詳情內文），已建立基準指紋供後續增量追蹤。{cloud_note}"
        )
        if job.cancel_requested:
            clog("全面爬取", f"⏹️ 任務 {job.job_id} 已手動停止｜保留 {len(RAW_POOL)} 筆（耗時 {elapsed_total}s）", "warn")
        else:
            clog(
                "全面爬取",
                f"🏁 任務 {job.job_id} 全部完成！共 {len(RAW_POOL)} 筆公告（新補內文 {job.bodies_ok} 篇｜總耗時 {elapsed_total}s）",
                "ok",
            )
    except Exception as exc:
        job.status = "error"
        job.error = f"{type(exc).__name__}: {exc}"
        job.phase = f"發生錯誤：{job.error}"
        clog("全面爬取", f"❌ 任務 {job.job_id} 發生異常：{job.error}", "error")
    finally:
        job.finished_at = time.monotonic()
        CRAWL_GUARD.release("full_crawl", job.job_id)


@app.get("/", response_class=HTMLResponse)
async def serve_index() -> HTMLResponse:
    return HTMLResponse((APP_DIR / "web" / "index.html").read_text(encoding="utf-8"))


@app.get("/api/stats")
async def api_stats() -> Dict[str, Any]:
    by_city: Dict[str, Dict[str, int]] = {}
    own_cnt = Counter()
    for s in ALL_SCHOOLS:
        own_cnt[s.ownership] += 1
        c = by_city.setdefault(
            s.city, {"total": 0, "公立": 0, "私立": 0, "高中": 0, "高職": 0, "國中": 0, "國小": 0, "特教": 0}
        )
        c["total"] += 1
        if s.ownership in c:
            c[s.ownership] += 1
        for l in s.levels:
            if l in c:
                c[l] += 1

    pool_city = Counter(a.city or "未標縣市" for a in RAW_POOL)
    pool_bodies = sum(1 for a in RAW_POOL if a.body_fetched)
    pool_pdfs = sum(1 for a in RAW_POOL if a.pdf_fetched)
    pool_dated = sum(1 for a in RAW_POOL if a.published_date)
    pool_atts = sum(1 for a in RAW_POOL if a.attachment_urls)
    covered_schools = len({(a.city, a.school_name) for a in RAW_POOL if a.school_name})
    covered_cities = len({a.city for a in RAW_POOL if a.city and a.city in by_city})
    grade_counts = Counter(a.confidence_grade or "C" for a in RAW_POOL)
    fresh_counts = Counter(a.freshness_status or "recent" for a in RAW_POOL)
    multi_source = sum(1 for a in RAW_POOL if len(a.verified_sources or []) >= 2)
    return {
        "total_schools": len(ALL_SCHOOLS),
        "ownership": dict(own_cnt),
        "cities": sorted(by_city.keys()),
        "by_city": by_city,
        "pool_total": len(RAW_POOL),
        "pool_active": sum(1 for a in RAW_POOL if not a.is_result_notice),
        "pool_bodies": pool_bodies,
        "pool_pdfs": pool_pdfs,
        "pool_dated": pool_dated,
        "pool_attachments": pool_atts,
        "covered_schools": covered_schools,
        "covered_cities": covered_cities,
        "grade_counts": dict(grade_counts),
        "freshness_counts": dict(fresh_counts),
        "tier_counts": {
            "active": fresh_counts.get("active", 0),
            "recent": fresh_counts.get("recent", 0),
            "archive": fresh_counts.get("archive", 0),
        },
        "multi_source_count": multi_source,
        "portals_supported": 20,
        "pool_by_city": dict(pool_city.most_common(22)),
        "tracker_summary": TRACKER.summary_stats(),
        "active_crawl_op": CRAWL_GUARD.public_state(),
        "version": APP_VERSION_TAG,
        "schema_version": DATA_SCHEMA_VERSION,
        "classifier_version": CLASSIFIER_VERSION,
        "lineage": load_lineage_summary(USER_DATA_DIR),
        "preflight": PREFLIGHT_REPORT,
        "user_data_dir": str(USER_DATA_DIR),
    }


@app.get("/api/crawl/count")
async def api_crawl_count(
    cities: str = "",
    levels: str = "",
) -> Dict[str, int]:
    """回傳目前所選地區＋學校級別對應之精確學校數（自動去重完全中學多級別）。"""
    c_list = [x.strip() for x in cities.split(",") if x.strip()]
    l_list = [normalize_level(x) for x in levels.split(",") if x.strip()]
    matched = filter_schools(ALL_SCHOOLS, levels=l_list or None, cities=c_list or None)
    return {"count": len(matched), "total": len(ALL_SCHOOLS)}


@app.post("/api/crawl/start")
async def api_crawl_start(req: CrawlAllRequest) -> Dict[str, Any]:
    job_id = uuid.uuid4().hex[:12]
    ok_lock, busy_msg = CRAWL_GUARD.try_acquire("full_crawl", job_id, f"全面爬取({req.scope})")
    if not ok_lock:
        clog("系統", f"🚫 互斥阻擋啟動全面爬取：{busy_msg}", "warn")
        raise HTTPException(status_code=409, detail=busy_msg)
    job = CrawlJob(job_id=job_id, req=req)
    JOBS[job_id] = job
    job.task = asyncio.create_task(_execute_full_crawl(job))
    return {"job_id": job_id, "status": job.status}


@app.get("/api/crawl/status/{job_id}")
async def api_crawl_status(job_id: str) -> Dict[str, Any]:
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="找不到此爬取任務")
    elapsed = round((job.finished_at or time.monotonic()) - job.started_at, 1)
    return {
        "job_id": job.job_id,
        "status": job.status,
        "phase": job.phase,
        "elapsed_sec": elapsed,
        "schools_total": job.schools_total,
        "schools_done": job.schools_done,
        "schools_recent_skipped": job.schools_recent_skipped,
        "pool_count": job.pool_count,
        "bodies_total": job.bodies_total,
        "bodies_done": job.bodies_done,
        "bodies_ok": job.bodies_ok,
        "ssl_fallbacks": job.ssl_fallbacks,
        "portals": job.portals,
        "active_crawl_op": CRAWL_GUARD.public_state(),
        "error": job.error,
    }


@app.post("/api/crawl/stop/{job_id}")
async def api_crawl_stop(job_id: str) -> Dict[str, Any]:
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="找不到此爬取任務")
    job.cancel_requested = True
    clog("全面爬取", f"🛑 收到停止指令：正在安全中止任務 {job_id}...", "warn")
    return {"job_id": job_id, "status": "stopping"}


def _sort_announcements(items: List[Announcement], sort_by: str) -> List[Announcement]:
    """依指定方式排列公告（無日期者固定置後，不污染最新／最舊排序結果）。"""
    out = list(items)
    mode = (sort_by or "score").strip().lower()
    if mode == "date_desc":
        # 有日期優先，日期新→舊，再依關聯度
        out.sort(key=lambda a: (0 if a.published_date else 1, a.city, a.school_name))
        dated = [a for a in out if a.published_date]
        undated = [a for a in out if not a.published_date]
        dated.sort(key=lambda a: (a.published_date, a.relevance_score), reverse=True)
        return dated + undated
    if mode == "date_asc":
        # 有日期優先，日期舊→新，無日期置後
        dated = [a for a in out if a.published_date]
        undated = [a for a in out if not a.published_date]
        dated.sort(key=lambda a: (a.published_date, -a.relevance_score, a.city, a.school_name))
        return dated + undated
    if mode == "confidence":
        out.sort(
            key=lambda a: (
                a.confidence_score,
                len(a.verified_sources or []),
                1 if a.published_date else 0,
                a.published_date or "",
                a.relevance_score,
            ),
            reverse=True,
        )
        return out
    if mode == "city":
        out.sort(key=lambda a: (a.city, a.school_name, "" if not a.published_date else "0", a.title))
        return out
    # 預設 score：優先現行 → 近期 → 歷史封存，再依關聯度、信效度與公告日期新→舊
    _tier_rank = {"active": 2, "recent": 1, "archive": 0}
    out.sort(
        key=lambda a: (
            _tier_rank.get(a.freshness_status, 1),
            a.relevance_score,
            a.confidence_score,
            1 if a.published_date else 0,
            a.published_date or "",
        ),
        reverse=True,
    )
    return out


@app.get("/api/pool")
async def api_pool(
    q: str = "",
    date_from: str = "",
    date_to: str = "",
    only_with_date: bool = False,
    min_confidence: str = "",
    exclude_archive: bool = False,
    freshness_tier: str = "",
    sort_by: str = "default",
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=30, ge=1, le=200),
) -> Dict[str, Any]:
    """回傳整組已爬公告名單（支援快速搜尋、公告日期區間、信效度、分層現行／近期／歷史封存篩選與多種排序）。"""
    items = RAW_POOL
    kw = q.strip().lower()
    if kw:
        items = [
            a for a in items
            if kw in a.title.lower() or kw in a.school_name.lower() or kw in a.city.lower() or kw in a.body_text.lower()
        ]
    df = date_from.strip()
    dt = date_to.strip()
    if only_with_date or df or dt:
        items = [
            a for a in items
            if a.published_date
            and (not df or a.published_date >= df)
            and (not dt or a.published_date <= dt)
        ]
    mc = min_confidence.strip().upper()
    if mc == "A":
        items = [a for a in items if a.confidence_grade == "A"]
    elif mc == "B":
        items = [a for a in items if a.confidence_grade in ("A", "B")]
    ft = freshness_tier.strip().lower()
    if ft == "current":
        items = [a for a in items if a.freshness_status != "archive"]
    elif ft in ("active", "recent", "archive"):
        items = [a for a in items if a.freshness_status == ft]
    elif exclude_archive:
        items = [a for a in items if a.freshness_status != "archive"]
    if sort_by in ("date_desc", "date_asc", "city", "confidence"):
        items = _sort_announcements(items, sort_by)
    page = items[offset : offset + limit]
    return {
        "total": len(items),
        "pool_total": len(RAW_POOL),
        "bodies_total": sum(1 for a in RAW_POOL if a.body_fetched),
        "dated_total": sum(1 for a in RAW_POOL if a.published_date),
        "offset": offset,
        "limit": limit,
        "has_more": (offset + len(page)) < len(items),
        "items": [_to_slim_dict(a) for a in page],
    }


@app.post("/api/filter")
async def api_filter(req: FilterRequest) -> Dict[str, Any]:
    """後置規則篩選（內建 LRU 結果快取＋公告日期區間篩選＋信效度篩選＋分層現行／近期／封存切換＋精簡分批緩衝）。"""
    global LAST_FILTERED
    t0 = time.monotonic()
    norm_levels = tuple(sorted({normalize_level(x) for x in req.levels if x}))
    norm_types = tuple(sorted({normalize_recruit_type(x) for x in req.recruit_types if x}))
    norm_sem = req.semester.strip()
    norm_subjs = tuple(x.strip() for x in req.subjects if x.strip())
    norm_cities = tuple(sorted({x.strip() for x in req.cities if x.strip()}))
    norm_kws = tuple(x.strip() for x in req.keywords if x.strip())
    norm_df = req.date_from.strip()
    norm_dt = req.date_to.strip()
    norm_mc = (req.min_confidence or "").strip().upper()
    norm_ft = (req.freshness_tier or "").strip().lower()
    norm_sort = (req.sort_by or "score").strip().lower()
    limit = max(1, min(req.limit, 200))
    offset = max(0, req.offset)

    cache_key = (
        POOL_VERSION,
        norm_levels,
        norm_types,
        norm_sem,
        req.strict_semester,
        norm_subjs,
        norm_cities,
        req.ownership,
        norm_kws,
        req.include_results,
        req.exclude_kindergarten,
        req.exclude_filled,
        req.search_pdf,
        norm_df,
        norm_dt,
        req.only_with_date,
        norm_mc,
        req.exclude_archive,
        norm_ft,
        norm_sort,
    )

    cache_hit = cache_key in FILTER_CACHE
    if cache_hit:
        matched = FILTER_CACHE[cache_key]
        FILTER_CACHE.move_to_end(cache_key)
    else:
        query = SearchQuery(
            levels=list(norm_levels),
            recruit_types=list(norm_types),
            semester=norm_sem,
            subjects=list(norm_subjs),
            cities=list(norm_cities),
            ownership=req.ownership,
            keywords=list(norm_kws),
            include_results=req.include_results,
            exclude_kindergarten=req.exclude_kindergarten,
            exclude_filled=req.exclude_filled,
            strict_semester=req.strict_semester,
            search_pdf=req.search_pdf,
            date_from=norm_df,
            date_to=norm_dt,
            only_with_date=req.only_with_date,
            min_confidence=norm_mc,
            exclude_archive=req.exclude_archive,
            freshness_tier=norm_ft,
        )
        matched = []
        for a in RAW_POOL:
            ok, scored = classify_and_score(Announcement.from_dict(a.to_dict()), query)
            if ok:
                matched.append(scored)
        matched = deduplicate_announcements(matched)
        matched = _sort_announcements(matched, norm_sort)
        FILTER_CACHE[cache_key] = matched
        if len(FILTER_CACHE) > MAX_FILTER_CACHE:
            FILTER_CACHE.popitem(last=False)

    LAST_FILTERED = matched
    page = matched[offset : offset + limit]
    return {
        "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
        "cache_hit": cache_hit,
        "pool_total": len(RAW_POOL),
        "total_matched": len(matched),
        "search_pdf": req.search_pdf,
        "sort_by": norm_sort,
        "offset": offset,
        "limit": limit,
        "has_more": (offset + len(page)) < len(matched),
        "items": [_to_slim_dict(a) for a in page],
    }


def _split_pdf_terms(raw: str) -> Tuple[List[str], List[str]]:
    """將使用者手動輸入的 PDF 檢索字串拆成 (已收錄科別同義詞表之科別, 一般關鍵字)。"""
    import re as _re

    tokens = [t.strip() for t in _re.split(r"[\s,，、;；]+", raw or "") if t.strip()]
    subjs: List[str] = []
    kws: List[str] = []
    for t in tokens:
        if t in SUBJECT_SYNONYMS:
            if t not in subjs:
                subjs.append(t)
        else:
            if t not in kws:
                kws.append(t)
    return subjs, kws


async def _execute_pdf_search(job: PdfSearchJob) -> None:
    """針對使用者「篩選後手動啟動」的候選公告集合，即時下載解析 PDF 簡章並執行全文檢索。"""
    global POOL_VERSION, LAST_FILTERED
    req = job.req
    try:
        norm_levels = [normalize_level(x) for x in req.levels if x]
        norm_types = [normalize_recruit_type(x) for x in req.recruit_types if x]
        norm_sem = req.semester.strip()
        norm_cities = [x.strip() for x in req.cities if x.strip()]
        norm_df = req.date_from.strip()
        norm_dt = req.date_to.strip()

        # 1. 先依結構條件（縣市／級別／教職類別／學期／公告日期區間／公私立／排除放榜與幼教）選出候選池
        struct_query = SearchQuery(
            levels=norm_levels,
            recruit_types=norm_types,
            semester=norm_sem,
            subjects=[],
            cities=norm_cities,
            ownership=req.ownership,
            keywords=[],
            include_results=req.include_results,
            exclude_kindergarten=req.exclude_kindergarten,
            exclude_filled=req.exclude_filled,
            strict_semester=req.strict_semester,
            search_pdf=True,
            date_from=norm_df,
            date_to=norm_dt,
            only_with_date=req.only_with_date,
            min_confidence=req.min_confidence,
            exclude_archive=req.exclude_archive,
        )
        candidates: List[Announcement] = []
        for a in RAW_POOL:
            ok, _ = classify_and_score(Announcement.from_dict(a.to_dict()), struct_query)
            if ok:
                candidates.append(a)

        job.candidates_total = len(candidates)
        job.cached_pdfs = sum(1 for a in candidates if a.pdf_fetched and a.pdf_text)

        q_preview = req.pdf_query.strip() or ("、".join(req.subjects + req.keywords) or "全部條件")
        need = [a for a in candidates if not a.pdf_fetched] if req.fetch_missing_pdfs else []
        cap = (len(need) if req.max_pdfs <= 0 else min(len(need), req.max_pdfs)) if req.fetch_missing_pdfs else 0
        clog(
            "PDF檢索",
            f"📑 任務 {job.job_id} 啟動｜候選 {len(candidates)} 筆｜快取 {job.cached_pdfs} 份｜待補抓 {cap} 則｜關鍵字：{q_preview[:60]}",
        )

        # 2. 若有未解析過 PDF 的候選公告，即時補抓詳情頁附件並下載解析 PDF
        if req.fetch_missing_pdfs and candidates and not job.cancel_requested:
            job.to_fetch_total = cap
            if cap > 0:
                job.phase = f"正在解析篩選結果之 PDF 簡章內文（0 / {cap} 則公告，已有 {job.cached_pdfs} 篇快取）..."

                def _on_pdf_prog(done: int, total: int, parsed_ok: int) -> None:
                    job.fetched_done = done
                    job.to_fetch_total = total
                    job.pdfs_parsed_ok = parsed_ok
                    job.phase = f"正在解析篩選結果之 PDF 簡章內文（{done} / {total} 則公告｜新解析 {parsed_ok} 份 PDF｜原快取 {job.cached_pdfs} 份）..."
                    if done % 5 == 0 or done == total:
                        pct = round(done * 100 / max(1, total))
                        clog("PDF檢索", f"📑 PDF 解析進度：{done}/{total} ({pct}%)｜新解析成功 {parsed_ok} 份")

                async with PoliteHttpEngine(max_concurrency=12, timeout_sec=12.0, respect_robots=False, max_retries=0) as engine:
                    await enrich_announcements_with_pdfs(
                        engine,
                        candidates,
                        max_pdfs=cap,
                        on_progress=_on_pdf_prog,
                        should_cancel=lambda: job.cancel_requested,
                    )

                POOL_VERSION += 1
                FILTER_CACHE.clear()
                try:
                    _persist_pool_atomic()
                except Exception:
                    pass

        # 3. 組合 PDF 檢索條件（手動輸入之 pdf_query 優先，並合併上方已設之科別／關鍵字）
        pdf_subjs, pdf_kws = _split_pdf_terms(req.pdf_query)
        combined_subjs = list(dict.fromkeys([x.strip() for x in req.subjects if x.strip()] + pdf_subjs))
        combined_kws = list(dict.fromkeys([x.strip() for x in req.keywords if x.strip()] + pdf_kws))

        final_query = SearchQuery(
            levels=norm_levels,
            recruit_types=norm_types,
            semester=norm_sem,
            subjects=combined_subjs,
            cities=norm_cities,
            ownership=req.ownership,
            keywords=combined_kws,
            include_results=req.include_results,
            exclude_kindergarten=req.exclude_kindergarten,
            exclude_filled=req.exclude_filled,
            strict_semester=req.strict_semester,
            search_pdf=True,
            date_from=norm_df,
            date_to=norm_dt,
            only_with_date=req.only_with_date,
            min_confidence=req.min_confidence,
            exclude_archive=req.exclude_archive,
        )
        hits: List[Announcement] = []
        for a in candidates:
            ok, scored = classify_and_score(Announcement.from_dict(a.to_dict()), final_query)
            if ok:
                hits.append(scored)
        hits = deduplicate_announcements(hits)
        hits = _sort_announcements(hits, req.sort_by)
        job.matched = hits
        LAST_FILTERED = hits

        total_pdfs_ready = sum(1 for a in candidates if a.pdf_fetched and a.pdf_text)
        elapsed_pdf = round(time.monotonic() - job.started_at, 1)
        job.status = "stopped" if job.cancel_requested else "done"
        job.phase = (
            f"PDF 內文檢索已停止：目前於 {job.candidates_total} 筆篩選候選中命中 {len(hits)} 筆（共 {total_pdfs_ready} 份 PDF 可檢索）。"
            if job.cancel_requested
            else f"PDF 內文檢索完成！於 {job.candidates_total} 筆篩選候選（含 {total_pdfs_ready} 份已解析 PDF 簡章）中命中 {len(hits)} 筆。"
        )
        clog(
            "PDF檢索",
            f"{'⏹️ 已停止' if job.cancel_requested else '✅ 檢索完成'}：命中 {len(hits)} 筆（可用 PDF {total_pdfs_ready} 份｜耗時 {elapsed_pdf}s）",
            "warn" if job.cancel_requested else "ok",
        )
    except Exception as exc:
        job.status = "error"
        job.error = f"{type(exc).__name__}: {exc}"
        job.phase = f"PDF 內文檢索發生錯誤：{job.error}"
        clog("PDF檢索", f"❌ PDF 內文檢索發生錯誤：{job.error}", "error")
    finally:
        job.finished_at = time.monotonic()


@app.post("/api/pdf_search/start")
async def api_pdf_search_start(req: PdfSearchRequest) -> Dict[str, Any]:
    """手動針對目前篩選條件啟動 PDF 簡章內文檢索（含即時下載解析與快取）。"""
    job_id = uuid.uuid4().hex[:12]
    job = PdfSearchJob(job_id=job_id, req=req)
    PDF_JOBS[job_id] = job
    job.task = asyncio.create_task(_execute_pdf_search(job))
    return {"job_id": job_id, "status": job.status}


@app.get("/api/pdf_search/status/{job_id}")
async def api_pdf_search_status(
    job_id: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=30, ge=1, le=200),
) -> Dict[str, Any]:
    job = PDF_JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="PDF search job not found")
    elapsed = (job.finished_at or time.monotonic()) - job.started_at
    page = job.matched[offset : offset + limit]
    return {
        "job_id": job.job_id,
        "status": job.status,
        "phase": job.phase,
        "elapsed_sec": round(elapsed, 1),
        "candidates_total": job.candidates_total,
        "to_fetch_total": job.to_fetch_total,
        "fetched_done": job.fetched_done,
        "pdfs_parsed_ok": job.pdfs_parsed_ok,
        "cached_pdfs": job.cached_pdfs,
        "total_matched": len(job.matched),
        "offset": offset,
        "limit": limit,
        "has_more": (offset + len(page)) < len(job.matched),
        "items": [_to_slim_dict(a) for a in page],
        "error": job.error,
    }


@app.post("/api/pdf_search/stop/{job_id}")
async def api_pdf_search_stop(job_id: str) -> Dict[str, Any]:
    job = PDF_JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="PDF search job not found")
    job.cancel_requested = True
    clog("PDF檢索", f"🛑 收到停止指令：中止 PDF 檢索任務 {job_id}", "warn")
    return {"job_id": job_id, "cancel_requested": True}


@app.get("/api/schools")
async def api_schools(
    city: str = "",
    level: str = "",
    ownership: str = "全部",
    q: str = "",
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> Dict[str, Any]:
    filtered = filter_schools(
        ALL_SCHOOLS,
        levels=[normalize_level(level)] if level else None,
        cities=[city] if city else None,
        ownership=ownership,
        name_query=q,
    )
    page = filtered[offset : offset + limit]
    return {
        "total": len(filtered),
        "items": [
            {
                "code": s.code,
                "name": s.name,
                "ownership": s.ownership,
                "levels": s.levels,
                "city": s.city,
                "url": s.url,
            }
            for s in page
        ],
    }


@app.get("/api/download/list.txt")
async def api_download_list_txt() -> PlainTextResponse:
    lp = _resolve_list_txt()
    content = (
        lp.read_text(encoding="utf-8")
        if lp and lp.exists()
        else "\n".join(f"{s.code}\t{s.name}\t{s.ownership}\t{'/'.join(s.levels)}\t{s.city}\t{s.url}" for s in ALL_SCHOOLS)
    )
    return PlainTextResponse(content=content, headers={"Content-Disposition": "attachment; filename=list.txt"})


@app.get("/api/export/{scope}/{fmt}")
async def api_export(scope: str, fmt: str):
    source = RAW_POOL if scope == "all" else LAST_FILTERED
    fname = f"teacher_{scope}_results.{fmt.lower()}"
    if fmt.lower() == "csv":
        buf = io.StringIO()
        buf.write("\ufeff")
        w = csv.writer(buf)
        w.writerow([
            "縣市", "級別", "公私立", "學校名稱", "學校官網", "教職類別", "學期",
            "學期匹配", "命中科別", "已爬網頁內文", "已解析PDF", "內文／PDF命中摘錄",
            "公告日期", "公告標題", "公告內文網址", "附加檔案連結", "來源", "評分",
        ])
        for a in source:
            att_str = " | ".join(
                f"{x.get('name', '附件')}: {x.get('url', '')}"
                for x in (a.attachment_urls or [])
                if isinstance(x, dict) and x.get("url")
            )
            w.writerow([
                a.city, "/".join(a.levels), a.ownership, a.school_name, a.school_url,
                "/".join(a.recruit_types), ",".join(a.semesters), a.semester_match_mode,
                ",".join(a.subjects_matched), "是" if a.body_fetched else "否",
                "是" if a.pdf_fetched else "否", a.matched_excerpt, a.published_date,
                a.title, a.url, att_str, a.cms_detected, a.relevance_score,
            ])
        return StreamingResponse(
            iter([buf.getvalue().encode("utf-8")]),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename={fname}"},
        )
    return JSONResponse(
        content=[a.to_dict() for a in source],
        headers={"Content-Disposition": f"attachment; filename={fname}"},
    )


# ===========================================================================
# 增量變動掃描與定時自動追蹤排程器（v5.2）
# ===========================================================================


class WatchFilterConfig(BaseModel):
    levels: List[str] = []
    recruit_types: List[str] = []
    semester: str = ""
    subjects: List[str] = []
    cities: List[str] = []
    keywords: List[str] = []
    include_results: bool = False
    exclude_kindergarten: bool = True


class TrackerConfigRequest(BaseModel):
    interval_minutes: int = 30
    scope: str = "hybrid"         # portal | hybrid | schools
    cities: List[str] = []
    levels: List[str] = []
    max_schools: int = 120
    crawl_body_for_new: bool = True
    webhook_url: str = ""
    run_immediately: bool = True
    watch_filter: WatchFilterConfig = WatchFilterConfig()


@dataclass
class TrackerRuntime:
    scheduler_enabled: bool = False
    is_scanning: bool = False
    phase: str = "待命中（按下「立即增量掃描」或「啟動定時追蹤」開始檢查新變動）"
    sites_total: int = 0
    sites_done: int = 0
    sites_304: int = 0
    sites_hash_skipped: int = 0
    sites_recent_skipped: int = 0
    sites_error_skipped: int = 0
    sites_changed: int = 0
    last_new_count: int = 0
    last_updated_count: int = 0
    last_matched_count: int = 0
    next_run_epoch: Optional[float] = None
    cancel_requested: bool = False
    scan_task: Optional[asyncio.Task] = None
    scheduler_task: Optional[asyncio.Task] = None


TRACKER_RT = TrackerRuntime()


def _apply_tracker_config(req: TrackerConfigRequest) -> None:
    TRACKER.tracker_config.update({
        "interval_minutes": max(5, min(int(req.interval_minutes or 30), 1440)),
        "scope": req.scope if req.scope in ("portal", "hybrid", "schools") else "hybrid",
        "cities": [c.strip() for c in (req.cities or []) if c.strip()],
        "levels": [normalize_level(l) for l in (req.levels or []) if l.strip()],
        "max_schools": max(0, int(req.max_schools or 0)),
        "crawl_body_for_new": bool(req.crawl_body_for_new),
        "webhook_url": (req.webhook_url or "").strip(),
        "watch_filter": req.watch_filter.model_dump(),
    })
    TRACKER.save()
    wh = TRACKER.tracker_config.get("webhook_url") or ""
    wh_lbl = f"已設定 ({mask_url_secret(wh)})" if wh else "未設定"
    clog(
        "排程",
        f"⚙️ 已套用本機追蹤設定（每 {TRACKER.tracker_config['interval_minutes']} 分｜模式={TRACKER.tracker_config['scope']}｜"
        f"校數上限={TRACKER.tracker_config['max_schools'] or '全掃'}｜Webhook={wh_lbl}）",
    )


def _match_watch_filter(ann: Announcement, wf: Dict[str, Any]) -> Tuple[bool, Announcement]:
    q = SearchQuery(
        levels=[normalize_level(x) for x in (wf.get("levels") or []) if x],
        recruit_types=[normalize_recruit_type(x) for x in (wf.get("recruit_types") or []) if x],
        semester=str(wf.get("semester") or "").strip(),
        subjects=[x for x in (wf.get("subjects") or []) if x],
        cities=[x for x in (wf.get("cities") or []) if x],
        keywords=[x for x in (wf.get("keywords") or []) if x],
        include_results=bool(wf.get("include_results", False)),
        exclude_kindergarten=bool(wf.get("exclude_kindergarten", True)),
        exclude_archive=True,
    )
    copy = Announcement.from_dict(ann.to_dict())
    return classify_and_score(copy, q)


async def _execute_incremental_scan(
    trigger: str = "manual",
    pre_acquired_run_id: str = "",
) -> Dict[str, Any]:
    """
    核心增量掃描引擎（與「全面爬取」全域互斥、絕不同時運作）：
    1. 僅檢查指定範圍內之官方平台與校網（自動略過近期剛查過的校網＋HTTP 304＋頁面／公告板指紋＋6小時失效冷卻）。
    2. 比對基準庫 `known_announcements`，精準切分出「🆕 新公告」與「✏️ 更新公告」。
    3. 僅對新變動公告爬取詳情頁內文，經嚴格雙鍵去重合併回 RAW_POOL 並寫入變動動態與選用 Webhook 通知。
    """
    global RAW_POOL, LAST_FILTERED, POOL_VERSION
    cfg = TRACKER.tracker_config
    run_id = pre_acquired_run_id or f"inc-{uuid.uuid4().hex[:8]}"

    if not pre_acquired_run_id:
        ok_lock, busy_msg = CRAWL_GUARD.try_acquire("incremental_scan", run_id, f"增量掃描({trigger})")
        if not ok_lock:
            clog("增量掃描", f"🚫 互斥略過：{busy_msg}", "warn")
            return {"status": "busy", "message": busy_msg}

    t0 = time.monotonic()
    started_iso = time.strftime("%Y-%m-%d %H:%M:%S")

    TRACKER_RT.is_scanning = True
    TRACKER_RT.cancel_requested = False
    TRACKER_RT.sites_total = 0
    TRACKER_RT.sites_done = 0
    TRACKER_RT.sites_304 = 0
    TRACKER_RT.sites_hash_skipped = 0
    TRACKER_RT.sites_recent_skipped = 0
    TRACKER_RT.sites_error_skipped = 0
    TRACKER_RT.sites_changed = 0
    TRACKER_RT.phase = "增量掃描啟動：檢查官方平台與已建檔校網指紋..."

    target_cities: List[str] = list(cfg.get("cities") or [])
    target_levels: List[str] = list(cfg.get("levels") or [])
    scope: str = str(cfg.get("scope") or "hybrid")
    max_schools: int = int(cfg.get("max_schools") or 0)
    crawl_body_new: bool = bool(cfg.get("crawl_body_for_new", True))
    interval_min_cfg = max(5, int(cfg.get("interval_minutes") or 30))
    # 近期已由「全面爬取」或前次掃描檢查過的學校直接略過，避免兩套作業重複抓取同一校網
    recent_skip_min = min(max(10, interval_min_cfg // 2), 30) if trigger == "scheduled" else 10
    fresh_candidates: List[Announcement] = []
    bodies_fetched = 0

    city_lbl = "全台灣" if not target_cities else "・".join(target_cities[:4]) + (f"等{len(target_cities)}縣市" if len(target_cities) > 4 else "")
    lvl_lbl = "全級別" if not target_levels else "/".join(target_levels)
    clog(
        "增量掃描",
        f"⚡ 任務 {run_id} 開始（觸發：{trigger}｜模式：{scope}｜範圍：{city_lbl}・{lvl_lbl}｜校網上限：{max_schools or '全掃'}｜近期略過門檻：{recent_skip_min}分）",
    )

    try:
        async with PoliteHttpEngine(max_concurrency=32, timeout_sec=10.0, respect_robots=True) as engine:
            # 1. 官方平台增量檢查
            if scope in ("hybrid", "portal") and not TRACKER_RT.cancel_requested:
                t_p = time.monotonic()
                TRACKER_RT.phase = "增量掃描 1/3：檢查全國與縣市官方甄選平台..."
                clog("官方平台", f"🌐 [增量 1/3] 檢查官方甄選平台（{city_lbl}）...")
                p_anns, p_stats = await fetch_all_portals(
                    engine, ALL_SCHOOLS, target_cities=target_cities or None
                )
                hit_portals = [f"{p.name}:{p.count}" for p in p_stats if p.count > 0]
                if target_levels:
                    p_anns = [a for a in p_anns if (not a.levels) or any(l in target_levels for l in a.levels)]
                fresh_candidates.extend(p_anns)
                clog(
                    "官方平台",
                    f"✅ [增量 1/3] 官方平台取得 {len(p_anns)} 筆（耗時 {time.monotonic() - t_p:.1f}s）"
                    + (f"｜{'、'.join(hit_portals[:6])}{'…' if len(hit_portals) > 6 else ''}" if hit_portals else ""),
                    "ok",
                )

            # 2. 學校官網四層增量檢查（近期已查略過 -> HTTP 304 -> 頁面指紋 -> 公告板指紋）
            if scope in ("hybrid", "schools") and not TRACKER_RT.cancel_requested:
                t_s = time.monotonic()
                base_schools = prioritize_schools(
                    filter_schools(
                        ALL_SCHOOLS,
                        levels=target_levels or None,
                        cities=target_cities or None,
                    ),
                    TRACKER.sites,
                )
                scan_list = base_schools if max_schools <= 0 else base_schools[:max_schools]
                TRACKER_RT.sites_total = len(scan_list)
                TRACKER_RT.phase = f"增量掃描 2/3：比對校網指紋（0 / {len(scan_list)} 校）..."
                clog("增量掃描", f"🏫 [增量 2/3] 開始四層增量比對（共 {len(scan_list)} 校：近期已查略過 → HTTP 304 → 頁面指紋 → 公告板指紋）...")
                outer_sem = asyncio.Semaphore(28)

                async def _check_school(sch) -> None:
                    if TRACKER_RT.cancel_requested:
                        return
                    # 剛由全面爬取或前次掃描檢查過的學校直接 0 請求略過
                    if TRACKER.was_recently_checked(sch.code, within_minutes=recent_skip_min):
                        TRACKER_RT.sites_recent_skipped += 1
                        TRACKER_RT.sites_done += 1
                        return
                    # 連續失效站台 6 小時自動冷卻，不拖慢定時掃描
                    if TRACKER.should_skip_site(sch.code):
                        TRACKER_RT.sites_error_skipped += 1
                        TRACKER_RT.sites_done += 1
                        return
                    async with outer_sem:
                        if TRACKER_RT.cancel_requested:
                            return
                        try:
                            prior = TRACKER.get_site_state(sch.code)
                            anns, rep = await asyncio.wait_for(
                                crawl_school(engine, sch, enable_js_fallback=False, max_subpages=2, prior_state=prior),
                                timeout=20.0,
                            )
                            outcome = TRACKER.record_site_report(sch.code, sch.city, rep, anns)
                            if outcome == "304_skipped":
                                TRACKER_RT.sites_304 += 1
                            elif outcome == "hash_skipped":
                                TRACKER_RT.sites_hash_skipped += 1
                            elif outcome == "changed":
                                TRACKER_RT.sites_changed += 1
                                if anns:
                                    fresh_candidates.extend(anns)
                                    clog(
                                        "校網",
                                        f"  🔔 偵測變動：{sch.city} {sch.name} ({rep.cms or 'HTML'}) -> {len(anns)} 筆（{rep.elapsed_ms}ms）",
                                        "ok",
                                    )
                        except Exception:
                            pass
                        finally:
                            TRACKER_RT.sites_done += 1
                            if TRACKER_RT.sites_done % 5 == 0 or TRACKER_RT.sites_done == TRACKER_RT.sites_total:
                                TRACKER_RT.phase = (
                                    f"增量掃描 2/3：已查 {TRACKER_RT.sites_done}/{TRACKER_RT.sites_total} 校"
                                    f"（近期已查 {TRACKER_RT.sites_recent_skipped}｜304 {TRACKER_RT.sites_304}｜指紋未變 {TRACKER_RT.sites_hash_skipped}｜有變動 {TRACKER_RT.sites_changed}）"
                                )
                            if TRACKER_RT.sites_done % 10 == 0 or TRACKER_RT.sites_done == TRACKER_RT.sites_total:
                                pct = round(TRACKER_RT.sites_done * 100 / max(1, TRACKER_RT.sites_total))
                                clog(
                                    "增量掃描",
                                    f"📊 校網比對 {TRACKER_RT.sites_done}/{TRACKER_RT.sites_total} ({pct}%)｜"
                                    f"近期已查 {TRACKER_RT.sites_recent_skipped}｜304 {TRACKER_RT.sites_304}｜"
                                    f"指紋未變 {TRACKER_RT.sites_hash_skipped}｜冷卻 {TRACKER_RT.sites_error_skipped}｜有變動 {TRACKER_RT.sites_changed}",
                                )

                await asyncio.gather(*(_check_school(s) for s in scan_list))
                clog(
                    "增量掃描",
                    f"✅ [增量 2/3] 校網比對完成（{TRACKER_RT.sites_done} 校・耗時 {time.monotonic() - t_s:.1f}s｜有變動 {TRACKER_RT.sites_changed} 校）",
                    "ok",
                )

            # 3. 雜訊濾除、校名歸屬修正與公告級別增量 Diff
            q_none = SearchQuery(include_results=True, exclude_kindergarten=False)
            cleaned_fresh: List[Announcement] = []
            for a in fresh_candidates:
                strict = a.source_type != "portal"
                chk = a.title if len(a.title or "") >= 6 else f"{a.title} {a.snippet}"
                if not is_teacher_recruitment_text(chk, strict_action=strict):
                    continue
                reattribute_cross_school(a, SCHOOL_INDEX)
                _, sc = classify_and_score(a, q_none)
                cleaned_fresh.append(sc)
            cleaned_fresh = deduplicate_announcements(cleaned_fresh)

            new_list, updated_pairs, unchanged_cnt = TRACKER.diff_announcements(cleaned_fresh)
            delta_items = list(new_list) + [a for a, _prev in updated_pairs]
            clog(
                "增量掃描",
                f"🔎 公告比對結果：🆕 新增 {len(new_list)} 筆｜✏️ 更新 {len(updated_pairs)} 筆｜未變動 {unchanged_cnt} 筆（本輪候選 {len(cleaned_fresh)} 筆）",
                "ok" if delta_items else "info",
            )
            for a in new_list[:6]:
                clog("增量掃描", f"  🆕 {a.city} {a.school_name or '(平台)'}｜{a.title[:58]}", "ok")
            for a, _prev in updated_pairs[:3]:
                clog("增量掃描", f"  ✏️ {a.city} {a.school_name or '(平台)'}｜{a.title[:58]}")
            if len(delta_items) > 9:
                clog("增量掃描", f"  …其餘另有 {len(delta_items) - 9} 筆變動公告")

            # 4. 僅針對「真正新增或更新」的變動公告爬取詳情頁內文與附檔！
            if crawl_body_new and delta_items and not TRACKER_RT.cancel_requested:
                cap = min(len(delta_items), 80)
                TRACKER_RT.phase = f"增量掃描 3/3：僅對 {cap} 則新變動公告爬取詳情頁內文..."
                clog("詳情內文", f"📄 [增量 3/3] 僅對 {cap} 則新變動公告補爬詳情頁內文...")
                bodies_fetched = await enrich_announcements_with_body(
                    engine, delta_items, max_body_fetches=cap, follow_attached_pdfs=False
                )
                clog("詳情內文", f"✅ [增量 3/3] 已補齊 {bodies_fetched}/{cap} 則新公告詳情內文", "ok")
                # 4b. 智慧條件式 PDF 自動補齊（v5.26）：僅針對缺科別／未明標代理之現行新簡章快速解析前 2 頁 PDF
                if not TRACKER_RT.cancel_requested:
                    sp_inc = await enrich_missing_subject_pdfs(
                        engine,
                        delta_items,
                        max_pdfs=25,
                        max_pages=2,
                        should_cancel=lambda: TRACKER_RT.cancel_requested,
                    )
                    if sp_inc.get("candidates", 0) > 0:
                        clog(
                            "智慧PDF",
                            f"📑 [增量智慧 PDF] 補解析 {sp_inc['parsed_ok']}/{sp_inc['candidates']} 份缺科別新簡章 PDF｜成功補齊科別／類別 {sp_inc['enriched']} 則",
                            "ok" if sp_inc.get("enriched") else "info",
                        )
                # 內文與智慧 PDF 補齊後重新分類與評分（讓 Webhook 能直接命中只寫在 PDF 內的科別與代理類別）
                for i, a in enumerate(new_list):
                    _, new_list[i] = classify_and_score(a, q_none)
                for i, (a, pt) in enumerate(updated_pairs):
                    _, sc_a = classify_and_score(a, q_none)
                    updated_pairs[i] = (sc_a, pt)
                delta_items = list(new_list) + [a for a, _prev in updated_pairs]

        # 5. 比對使用者追蹤條件（watch_filter）
        wf = cfg.get("watch_filter") or {}
        watch_subjects = [str(s).strip() for s in (wf.get("subjects") or []) if str(s).strip()]
        matched_keys: set[str] = set()
        for a in delta_items:
            ok_m, scored_m = _match_watch_filter(a, wf)
            if ok_m:
                a.subjects_matched = list(scored_m.subjects_matched or [])
                if scored_m.matched_excerpt:
                    a.matched_excerpt = scored_m.matched_excerpt
                matched_keys.add(announcement_key(a))

        # 6. 將新變動合併回主公告池 RAW_POOL 並持久化
        if delta_items:
            RAW_POOL = _base_tag_pool(RAW_POOL + delta_items)
            POOL_VERSION += 1
            FILTER_CACHE.clear()
            LAST_FILTERED = list(RAW_POOL)
            try:
                _persist_pool_atomic()
                clog("系統", f"💾 已原子合併 {len(delta_items)} 筆新變動並存回本機永久庫（目前總計 {len(RAW_POOL)} 筆）", "ok")
            except Exception as save_exc:
                clog("系統", f"⚠️ 本機永久庫存檔失敗：{save_exc}", "warn")

        created_events = TRACKER.commit_diff(
            run_id=run_id,
            new_list=new_list,
            updated_pairs=updated_pairs,
            matched_keys=matched_keys,
            record_events=True,
        )

        # 7. 若設定了 Webhook 且有符合追蹤條件的新公告，發送即時推播（與雲端推送完全分開獨立運作）
        alert_events = [ev for ev in created_events if ev.get("matched_watch_filter")]
        webhook_status = ""
        if cfg.get("webhook_url"):
            if alert_events:
                try:
                    ok_wh, wh_msg = await send_webhook_notification(
                        str(cfg["webhook_url"]),
                        alert_events,
                        watch_subjects=watch_subjects,
                    )
                    webhook_status = f"Webhook {'成功' if ok_wh else '失敗'}({wh_msg})"
                except Exception as wh_exc:
                    webhook_status = f"Webhook 失敗({type(wh_exc).__name__})"
                    clog("Webhook", f"❌ 發送異常：{wh_exc}", "error")
            else:
                clog("Webhook", f"⏭️ 本輪無符合追蹤條件之新公告（新增/更新共 {len(created_events)} 則），略過發送")
        else:
            if alert_events:
                clog("Webhook", f"ℹ️ 偵測到 {len(alert_events)} 則符合條件新公告（尚未設定 Webhook 網址，未發送外部通知）")

        # 8. 獨立執行「本機即時監視 → GitHub 公開檢視網站自動推播」（與 Webhook 完全互不干擾）
        cloud_push_status = ""
        ccfg = load_cloud_config(USER_DATA_DIR / "cloud_sync.json")
        if ccfg.get("auto_publish_on_watch") and ccfg.get("repo") and ccfg.get("token"):
            should_push = bool(delta_items) or bool(ccfg.get("push_even_if_unchanged"))
            if should_push:
                TRACKER_RT.phase = f"增量掃描完成，正在同步最新 {len(RAW_POOL)} 筆資料至 GitHub 公開檢視站..."
                note_cp = (
                    f"本機即時監視推播（新增 {len(new_list)} 筆、更新 {len(updated_pairs)} 筆｜總計 {len(RAW_POOL)} 筆）"
                    if delta_items
                    else f"本機即時監視心跳同步（無新增變動｜總計 {len(RAW_POOL)} 筆）"
                )
                ok_cp, cp_msg, _ = await _run_serialized_cloud_publish(
                    update_note=note_cp,
                    updated_by=f"local-watch({trigger})",
                    force_push=bool(ccfg.get("push_even_if_unchanged")),
                )
                cloud_push_status = f"☁️ {'成功' if ok_cp else '失敗'}({cp_msg})"
            else:
                cloud_push_status = "☁️ 無新變動略過推送"
                clog("GitHub", "⏭️ 本輪增量無新變動（且未勾選強制心跳同步），略過 GitHub 推送")
        else:
            if delta_items:
                reason = "未開啟增量自動推播" if not ccfg.get("auto_publish_on_watch") else "未設定 GitHub 倉庫或金鑰"
                clog("GitHub", f"⏭️ 略過自動推送至 GitHub（{reason}）")

        duration = round(time.monotonic() - t0, 1)
        run_summary = {
            "run_id": run_id,
            "started_at": started_iso,
            "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "duration_sec": duration,
            "trigger": trigger,
            "scope": scope,
            "sites_checked": TRACKER_RT.sites_done,
            "sites_304": TRACKER_RT.sites_304,
            "sites_hash_skipped": TRACKER_RT.sites_hash_skipped,
            "sites_recent_skipped": TRACKER_RT.sites_recent_skipped,
            "sites_error_skipped": TRACKER_RT.sites_error_skipped,
            "sites_changed": TRACKER_RT.sites_changed,
            "total_scanned": len(cleaned_fresh),
            "new_count": len(new_list),
            "updated_count": len(updated_pairs),
            "unchanged_count": unchanged_cnt,
            "bodies_fetched": bodies_fetched,
            "alert_matched_count": len(alert_events),
            "webhook_status": webhook_status,
            "cloud_push_status": cloud_push_status,
        }
        TRACKER.record_run(run_summary)

        TRACKER_RT.last_new_count = len(new_list)
        TRACKER_RT.last_updated_count = len(updated_pairs)
        TRACKER_RT.last_matched_count = len(alert_events)
        skipped_total = (
            TRACKER_RT.sites_recent_skipped
            + TRACKER_RT.sites_304
            + TRACKER_RT.sites_hash_skipped
            + TRACKER_RT.sites_error_skipped
        )
        TRACKER_RT.phase = (
            f"增量掃描完成（{duration}秒）：新增 {len(new_list)} 則、更新 {len(updated_pairs)} 則"
            f"（符合追蹤條件 {len(alert_events)} 則｜略過未變動／近期已查校網 {skipped_total} 校）"
            + (f"｜{webhook_status}" if webhook_status else "")
            + (f"｜{cloud_push_status}" if cloud_push_status else "")
        )
        clog(
            "增量掃描",
            f"🏁 任務 {run_id} 完成（耗時 {duration}s）｜新增 {len(new_list)}、更新 {len(updated_pairs)}、命中追蹤 {len(alert_events)}｜"
            f"略過 {skipped_total} 校（近期已查 {TRACKER_RT.sites_recent_skipped}）"
            + (f"｜{webhook_status}" if webhook_status else "")
            + (f"｜{cloud_push_status}" if cloud_push_status else ""),
            "ok",
        )
        return run_summary
    except Exception as exc:
        TRACKER_RT.phase = f"增量掃描發生錯誤：{type(exc).__name__}: {exc}"
        clog("增量掃描", f"❌ 任務 {run_id} 發生異常：{type(exc).__name__}: {exc}", "error")
        return {"error": str(exc)}
    finally:
        TRACKER_RT.is_scanning = False
        CRAWL_GUARD.release("incremental_scan", run_id)


async def _scheduler_loop(run_immediately: bool = True) -> None:
    first = True
    try:
        while TRACKER_RT.scheduler_enabled:
            interval_min = max(5, int(TRACKER.tracker_config.get("interval_minutes") or 30))
            interval_sec = max(60, interval_min * 60)
            if not first or run_immediately:
                TRACKER_RT.next_run_epoch = None
                if CRAWL_GUARD.active_kind == "full_crawl":
                    TRACKER_RT.phase = "🔒 全面爬取進行中，本輪定時增量掃描已自動順延（絕不重疊執行）"
                    clog("排程", "⏸️ 目前正執行全面爬取，本輪定時增量掃描自動順延（絕不同時運作）", "warn")
                elif (
                    CRAWL_GUARD.last_full_crawl_finished_epoch > 0
                    and (time.time() - CRAWL_GUARD.last_full_crawl_finished_epoch) < min(interval_sec, 900)
                ):
                    mins_ago = round((time.time() - CRAWL_GUARD.last_full_crawl_finished_epoch) / 60.0, 1)
                    TRACKER_RT.phase = f"⏭️ 全面爬取剛於 {mins_ago} 分前完成（基準已最新），略過本輪重複增量掃描"
                    clog("排程", f"⏭️ 全面爬取剛於 {mins_ago} 分前完成，基準庫已是最新，略過重複增量掃描")
                else:
                    await _execute_incremental_scan(trigger="scheduled")
            first = False
            if not TRACKER_RT.scheduler_enabled:
                break
            interval_min = max(5, int(TRACKER.tracker_config.get("interval_minutes") or 30))
            interval_sec = max(60, interval_min * 60)
            if not TRACKER_RT.next_run_epoch or TRACKER_RT.next_run_epoch <= time.time():
                TRACKER_RT.next_run_epoch = time.time() + interval_sec
            next_at = time.strftime("%H:%M:%S", time.localtime(TRACKER_RT.next_run_epoch))
            clog("排程", f"⏳ 下次自動增量掃描時間：{next_at}（{interval_min} 分鐘後）")
            # 動態讀取 next_run_epoch，讓全面爬取完成後的自動順延能即時生效
            while TRACKER_RT.scheduler_enabled and TRACKER_RT.next_run_epoch and time.time() < TRACKER_RT.next_run_epoch:
                await asyncio.sleep(min(1.0, max(0.2, TRACKER_RT.next_run_epoch - time.time())))
    except asyncio.CancelledError:
        pass
    finally:
        TRACKER_RT.next_run_epoch = None


@app.get("/api/tracker/status")
async def api_tracker_status() -> Dict[str, Any]:
    next_in_sec = None
    next_at_str = ""
    if TRACKER_RT.scheduler_enabled and TRACKER_RT.next_run_epoch:
        diff = max(0, int(TRACKER_RT.next_run_epoch - time.time()))
        next_in_sec = diff
        next_at_str = time.strftime("%H:%M:%S", time.localtime(TRACKER_RT.next_run_epoch))
    return {
        "scheduler_enabled": TRACKER_RT.scheduler_enabled,
        "is_scanning": TRACKER_RT.is_scanning,
        "phase": TRACKER_RT.phase,
        "sites_total": TRACKER_RT.sites_total,
        "sites_done": TRACKER_RT.sites_done,
        "sites_304": TRACKER_RT.sites_304,
        "sites_hash_skipped": TRACKER_RT.sites_hash_skipped,
        "sites_recent_skipped": TRACKER_RT.sites_recent_skipped,
        "sites_error_skipped": TRACKER_RT.sites_error_skipped,
        "sites_changed": TRACKER_RT.sites_changed,
        "next_run_in_sec": next_in_sec,
        "next_run_at": next_at_str,
        "config": TRACKER.tracker_config,
        "stats": TRACKER.summary_stats(),
        "pool_total": len(RAW_POOL),
        "active_crawl_op": CRAWL_GUARD.public_state(),
    }


@app.get("/api/tracker/history")
async def api_tracker_history(
    only_matched: bool = False,
    only_unread: bool = False,
    limit: int = Query(default=120, ge=1, le=500),
) -> Dict[str, Any]:
    evs = TRACKER.events
    if only_matched:
        evs = [e for e in evs if e.get("matched_watch_filter", True)]
    if only_unread:
        evs = [e for e in evs if not e.get("seen")]
    sites_sorted = sorted(
        TRACKER.sites.values(),
        key=lambda s: (str(s.get("last_changed_at") or ""), str(s.get("last_checked_at") or "")),
        reverse=True,
    )[:200]
    return {
        "events": evs[:limit],
        "events_total": len(evs),
        "runs": TRACKER.runs[:30],
        "sites": sites_sorted,
        "sites_total": len(TRACKER.sites),
        "stats": TRACKER.summary_stats(),
    }


@app.post("/api/tracker/run_once")
async def api_tracker_run_once(req: TrackerConfigRequest) -> Dict[str, Any]:
    _apply_tracker_config(req)
    run_id = f"inc-{uuid.uuid4().hex[:8]}"
    ok_lock, busy_msg = CRAWL_GUARD.try_acquire("incremental_scan", run_id, "增量掃描(manual)")
    if not ok_lock:
        clog("系統", f"🚫 互斥阻擋啟動增量掃描：{busy_msg}", "warn")
        raise HTTPException(status_code=409, detail=busy_msg)
    TRACKER_RT.scan_task = asyncio.create_task(
        _execute_incremental_scan(trigger="manual", pre_acquired_run_id=run_id)
    )
    return {"status": "started", "run_id": run_id}


@app.post("/api/tracker/start")
async def api_tracker_start(req: TrackerConfigRequest) -> Dict[str, Any]:
    _apply_tracker_config(req)
    TRACKER.tracker_config["enabled"] = True
    TRACKER.save()
    if TRACKER_RT.scheduler_task and not TRACKER_RT.scheduler_task.done():
        TRACKER_RT.scheduler_enabled = False
        TRACKER_RT.scheduler_task.cancel()
        try:
            await TRACKER_RT.scheduler_task
        except Exception:
            pass
    TRACKER_RT.scheduler_enabled = True
    effective_run_now = bool(req.run_immediately)
    deferred_by_full = False
    if effective_run_now and CRAWL_GUARD.active_kind == "full_crawl":
        effective_run_now = False
        deferred_by_full = True
        TRACKER_RT.phase = "🔒 目前正執行全面爬取，已先啟用定時排程並順延首次增量掃描（絕不重疊）"
        clog("排程", "⏸️ 啟動定時追蹤時偵測到全面爬取進行中，已自動順延首次增量掃描（絕不同時運作）", "warn")
    if not effective_run_now:
        TRACKER_RT.next_run_epoch = time.time() + max(60, int(TRACKER.tracker_config["interval_minutes"]) * 60)
    clog(
        "排程",
        f"▶️ 已啟動定時自動追蹤（每 {TRACKER.tracker_config['interval_minutes']} 分鐘｜立即執行：{'是' if effective_run_now else '否'}）",
        "ok",
    )
    TRACKER_RT.scheduler_task = asyncio.create_task(_scheduler_loop(run_immediately=effective_run_now))
    return {
        "status": "scheduled",
        "interval_minutes": TRACKER.tracker_config["interval_minutes"],
        "deferred_by_full_crawl": deferred_by_full,
    }


@app.post("/api/tracker/stop")
async def api_tracker_stop() -> Dict[str, Any]:
    TRACKER_RT.scheduler_enabled = False
    TRACKER_RT.cancel_requested = True
    TRACKER_RT.next_run_epoch = None
    TRACKER.tracker_config["enabled"] = False
    TRACKER.save()
    if TRACKER_RT.scheduler_task and not TRACKER_RT.scheduler_task.done():
        TRACKER_RT.scheduler_task.cancel()
    TRACKER_RT.phase = "定時追蹤已停止（基準指紋與歷史紀錄已保留，隨時可重新啟動）"
    clog("排程", "⏹️ 已停止定時自動追蹤（基準指紋與歷史紀錄已永久保留）", "warn")
    return {"status": "stopped"}


@app.post("/api/tracker/mark_seen")
async def api_tracker_mark_seen() -> Dict[str, Any]:
    cnt = TRACKER.mark_all_seen()
    return {"marked": cnt, "stats": TRACKER.summary_stats()}


@app.post("/api/tracker/clear_history")
async def api_tracker_clear_history() -> Dict[str, Any]:
    TRACKER.clear_history()
    return {"cleared": True, "stats": TRACKER.summary_stats()}


# ===========================================================================
# 本機（AppData 永久儲存）→ GitHub 純靜態網站 獨立定時／手動推播 API（v5.9）
# ===========================================================================


@dataclass
class CloudSchedulerRuntime:
    enabled: bool = False
    is_pushing: bool = False
    interval_minutes: int = 60
    next_push_epoch: Optional[float] = None
    last_status: str = ""
    task: Optional[asyncio.Task] = None


CLOUD_SCHED_RT = CloudSchedulerRuntime()
_CLOUD_PUSH_LOCKS: Dict[int, asyncio.Lock] = {}


def _get_cloud_push_lock() -> asyncio.Lock:
    loop_id = id(asyncio.get_running_loop())
    lock = _CLOUD_PUSH_LOCKS.get(loop_id)
    if lock is None:
        lock = asyncio.Lock()
        _CLOUD_PUSH_LOCKS[loop_id] = lock
    return lock


def _cloud_scheduler_public_state() -> Dict[str, Any]:
    next_in_sec = None
    next_at_str = ""
    if CLOUD_SCHED_RT.enabled and CLOUD_SCHED_RT.next_push_epoch:
        next_in_sec = max(0, int(CLOUD_SCHED_RT.next_push_epoch - time.time()))
        next_at_str = time.strftime("%H:%M:%S", time.localtime(CLOUD_SCHED_RT.next_push_epoch))
    return {
        "enabled": CLOUD_SCHED_RT.enabled,
        "is_pushing": CLOUD_SCHED_RT.is_pushing,
        "interval_minutes": CLOUD_SCHED_RT.interval_minutes,
        "next_push_in_sec": next_in_sec,
        "next_push_at": next_at_str,
        "last_status": CLOUD_SCHED_RT.last_status,
    }


async def _run_serialized_cloud_publish(
    *,
    update_note: str,
    updated_by: str,
    cfg_override: Optional[Dict[str, Any]] = None,
    force_push: bool = False,
) -> Tuple[bool, str, Dict[str, Any]]:
    global RAW_POOL, LAST_FILTERED, POOL_VERSION
    async with _get_cloud_push_lock():
        CLOUD_SCHED_RT.is_pushing = True
        try:
            ok, msg, details = await publish_announcements_to_github(
                [a.to_dict() for a in RAW_POOL],
                update_note=update_note,
                updated_by=updated_by,
                cfg_override=cfg_override,
                config_path=USER_DATA_DIR / "cloud_sync.json",
                data_dir=APP_DIR / "data",
                out_dir=APP_DIR / "cloud_site" / "data",
                force_push=force_push,
            )
            # 雙向收斂：將跨版升級＋融合線上獨有資料後的最終結果回寫本機永久庫與指紋庫（確保本機與線上永遠一致）
            reconciled_objs = details.pop("reconciled_objs", None) if isinstance(details, dict) else None
            if ok and isinstance(reconciled_objs, list) and reconciled_objs:
                prev_cnt = len(RAW_POOL)
                RAW_POOL = reconciled_objs
                POOL_VERSION += 1
                FILTER_CACHE.clear()
                LAST_FILTERED = list(RAW_POOL)
                try:
                    _persist_pool_atomic()
                    migrate_tracker_state(USER_DATA_DIR, RAW_POOL)
                    TRACKER.load()
                    lrep = details.get("lineage_report") if isinstance(details, dict) else None
                    if isinstance(lrep, dict):
                        save_lineage_summary(
                            USER_DATA_DIR,
                            lrep,
                            note=f"雙向收斂回寫（原 {prev_cnt} → {len(RAW_POOL)} 筆・來源 {updated_by}）",
                        )
                    clog(
                        "GitHub",
                        f"🔁 雙向收斂完成：已將融合升級後之 {len(RAW_POOL)} 筆資料回寫本機永久庫並對齊指紋（0 重複）",
                        "ok",
                    )
                except Exception as conv_exc:
                    clog("GitHub", f"⚠️ 雙向收斂回寫本機時發生異常：{conv_exc}", "warn")
            CLOUD_SCHED_RT.last_status = f"{'✅' if ok else '❌'} {msg}"
            return ok, msg, details
        finally:
            CLOUD_SCHED_RT.is_pushing = False


@app.post("/api/data/reconcile")
async def api_data_reconcile() -> Dict[str, Any]:
    """手動一鍵執行版本與資料核對（本機滾動備份＋重分類淨化＋線上最新資料融合＋0 重複對齊，與爬蟲全域互斥）。"""
    global RAW_POOL, LAST_FILTERED, POOL_VERSION, PREFLIGHT_REPORT
    op_id = uuid.uuid4().hex[:8]
    ok_lock, busy_msg = CRAWL_GUARD.try_acquire("reconcile", op_id, "跨版本校驗升級")
    if not ok_lock:
        raise HTTPException(status_code=409, detail=busy_msg)
    try:
        summary = run_local_data_migration(
            BUNDLED_DATA_DIR,
            USER_DATA_DIR,
            force=True,
            reason="manual_reconcile",
        )
        PREFLIGHT_REPORT = run_startup_preflight(
            bundled_data_dir=BUNDLED_DATA_DIR,
            user_data_dir=USER_DATA_DIR,
            reuse_recent_sec=0.0,
            verbose=True,
        )
        RAW_POOL = _base_tag_pool(load_precrawled_announcements())
        POOL_VERSION += 1
        FILTER_CACHE.clear()
        LAST_FILTERED = list(RAW_POOL)
        TRACKER.load()
        TRACKER.seed_from_pool(RAW_POOL)
        return {
            "ok": True,
            "summary": summary,
            "preflight": PREFLIGHT_REPORT,
            "pool_total": len(RAW_POOL),
            "schema_version": DATA_SCHEMA_VERSION,
            "classifier_version": CLASSIFIER_VERSION,
        }
    finally:
        CRAWL_GUARD.release("reconcile", op_id)


async def _cloud_publish_scheduler_loop(run_immediately: bool = False) -> None:
    """獨立於本機增量掃描與 Webhook 的 GitHub 公開站定時推播迴圈。"""
    first = True
    try:
        while CLOUD_SCHED_RT.enabled:
            cfg = load_cloud_config(USER_DATA_DIR / "cloud_sync.json")
            interval_min = max(5, min(int(cfg.get("publish_interval_minutes") or 60), 1440))
            CLOUD_SCHED_RT.interval_minutes = interval_min
            if not first or run_immediately:
                CLOUD_SCHED_RT.next_push_epoch = None
                if cfg.get("repo") and cfg.get("token"):
                    clog(
                        "GitHub",
                        f"⏰ 獨立定時推播觸發（每 {interval_min} 分鐘｜目前本機庫 {len(RAW_POOL)} 筆）...",
                    )
                    await _run_serialized_cloud_publish(
                        update_note=f"本機獨立定時推播（每 {interval_min} 分鐘｜共 {len(RAW_POOL)} 筆公告）",
                        updated_by=f"local-scheduled({interval_min}m)",
                        force_push=bool(cfg.get("push_even_if_unchanged")),
                    )
                else:
                    CLOUD_SCHED_RT.last_status = "⚠️ 尚未設定 GitHub 倉庫或金鑰，等待設定後下次推播"
                    clog("GitHub", "⚠️ 定時推播觸發但尚未設定 GitHub 倉庫或金鑰，略過本輪", "warn")
            first = False
            if not CLOUD_SCHED_RT.enabled:
                break
            interval_sec = max(60, interval_min * 60)
            CLOUD_SCHED_RT.next_push_epoch = time.time() + interval_sec
            next_at = time.strftime("%H:%M:%S", time.localtime(CLOUD_SCHED_RT.next_push_epoch))
            clog("GitHub", f"⏳ 下次獨立定時推播時間：{next_at}（{interval_min} 分鐘後）")
            remaining = interval_sec
            while remaining > 0 and CLOUD_SCHED_RT.enabled:
                await asyncio.sleep(min(1.0, remaining))
                remaining -= 1
    except asyncio.CancelledError:
        pass
    finally:
        CLOUD_SCHED_RT.next_push_epoch = None


async def _start_cloud_scheduler(interval_minutes: int, run_immediately: bool = False) -> None:
    interval_min = max(5, min(int(interval_minutes or 60), 1440))
    if CLOUD_SCHED_RT.task and not CLOUD_SCHED_RT.task.done():
        CLOUD_SCHED_RT.enabled = False
        CLOUD_SCHED_RT.task.cancel()
        try:
            await CLOUD_SCHED_RT.task
        except Exception:
            pass
    CLOUD_SCHED_RT.enabled = True
    CLOUD_SCHED_RT.interval_minutes = interval_min
    if not run_immediately:
        CLOUD_SCHED_RT.next_push_epoch = time.time() + max(60, interval_min * 60)
    clog(
        "GitHub",
        f"▶️ 已啟動 GitHub 公開站獨立定時推播（每 {interval_min} 分鐘｜立即執行：{'是' if run_immediately else '否'}｜與 Webhook 完全獨立）",
        "ok",
    )
    CLOUD_SCHED_RT.task = asyncio.create_task(_cloud_publish_scheduler_loop(run_immediately=run_immediately))


async def _stop_cloud_scheduler(persist_disable: bool = False) -> None:
    was_running = CLOUD_SCHED_RT.enabled or (CLOUD_SCHED_RT.task is not None and not CLOUD_SCHED_RT.task.done())
    CLOUD_SCHED_RT.enabled = False
    CLOUD_SCHED_RT.next_push_epoch = None
    if CLOUD_SCHED_RT.task and not CLOUD_SCHED_RT.task.done():
        CLOUD_SCHED_RT.task.cancel()
        try:
            await CLOUD_SCHED_RT.task
        except Exception:
            pass
    CLOUD_SCHED_RT.task = None
    if persist_disable:
        save_cloud_config({"auto_publish_schedule_enabled": False}, USER_DATA_DIR / "cloud_sync.json")
    if was_running:
        CLOUD_SCHED_RT.last_status = "⏹️ 已停止獨立定時推播"
        clog("GitHub", "⏹️ 已停止 GitHub 公開站獨立定時推播（不影響本機增量掃描與 Webhook）", "warn")


class CloudConfigRequest(BaseModel):
    repo: str = "pccuyao/tw-teacher-search"
    branch: str = "main"
    prefix: str = "cloud_site/data"
    token: str = ""
    clear_token: bool = False
    auto_publish_on_watch: bool = False
    auto_publish_on_full_crawl: bool = False
    auto_publish_schedule_enabled: bool = False
    publish_interval_minutes: int = 60
    push_even_if_unchanged: bool = False
    merge_with_remote: bool = True


class CloudScheduleRequest(BaseModel):
    publish_interval_minutes: int = 60
    run_immediately: bool = False


class CloudPublishRequest(BaseModel):
    repo: str = ""
    branch: str = ""
    token: str = ""
    prefix: str = ""
    update_note: str = ""
    force_push: bool = False


@app.get("/api/cloud/config")
async def api_cloud_get_config() -> Dict[str, Any]:
    """讀取本機永久資料夾 (AppData / Application Support) 內的 GitHub 同步推播設定與獨立定時排程狀態。"""
    cfg = load_cloud_config(USER_DATA_DIR / "cloud_sync.json")
    return {
        "ok": True,
        "config": public_cloud_config(cfg, USER_DATA_DIR),
        "scheduler": _cloud_scheduler_public_state(),
    }


@app.post("/api/cloud/config")
async def api_cloud_save_config(req: CloudConfigRequest) -> Dict[str, Any]:
    """儲存本機 GitHub 同步推播設定至系統使用者資料夾，並自動同步啟停獨立定時推播排程。"""
    cfg = save_cloud_config(req.model_dump(), USER_DATA_DIR / "cloud_sync.json")
    if cfg.get("auto_publish_schedule_enabled") and cfg.get("repo") and cfg.get("token"):
        await _start_cloud_scheduler(int(cfg.get("publish_interval_minutes") or 60), run_immediately=False)
    else:
        await _stop_cloud_scheduler(persist_disable=False)
    return {
        "ok": True,
        "config": public_cloud_config(cfg, USER_DATA_DIR),
        "scheduler": _cloud_scheduler_public_state(),
    }


@app.post("/api/cloud/schedule/start")
async def api_cloud_schedule_start(req: CloudScheduleRequest) -> Dict[str, Any]:
    """立即啟動（或更新間隔）GitHub 公開站獨立定時推播排程（與本機 Webhook 完全獨立）。"""
    interval_min = max(5, min(int(req.publish_interval_minutes or 60), 1440))
    cfg = save_cloud_config(
        {"auto_publish_schedule_enabled": True, "publish_interval_minutes": interval_min},
        USER_DATA_DIR / "cloud_sync.json",
    )
    if not cfg.get("repo") or not cfg.get("token"):
        save_cloud_config({"auto_publish_schedule_enabled": False}, USER_DATA_DIR / "cloud_sync.json")
        raise HTTPException(status_code=400, detail="請先填入並儲存 GitHub 倉庫與 Token 金鑰，再啟動定時推播。")
    await _start_cloud_scheduler(interval_min, run_immediately=req.run_immediately)
    return {
        "ok": True,
        "config": public_cloud_config(cfg, USER_DATA_DIR),
        "scheduler": _cloud_scheduler_public_state(),
    }


@app.post("/api/cloud/schedule/stop")
async def api_cloud_schedule_stop() -> Dict[str, Any]:
    """停止 GitHub 公開站獨立定時推播排程（不影響本機增量監視與 Webhook）。"""
    await _stop_cloud_scheduler(persist_disable=True)
    cfg = load_cloud_config(USER_DATA_DIR / "cloud_sync.json")
    return {
        "ok": True,
        "config": public_cloud_config(cfg, USER_DATA_DIR),
        "scheduler": _cloud_scheduler_public_state(),
    }


@app.post("/api/cloud/export")
async def api_cloud_export(note: str = "本機 Web GUI 匯出最新資料") -> Dict[str, Any]:
    """將目前 RAW_POOL 匯出至 cloud_site/data/（meta.json + announcements.json.gz + schools.json.gz）。"""
    from cloud_export import export_cloud_dataset

    clog("GitHub", f"📦 開始本機匯出靜態資料檔（{len(RAW_POOL)} 筆公告）...")
    meta = export_cloud_dataset(
        data_dir=APP_DIR / "data",
        out_dir=APP_DIR / "cloud_site" / "data",
        update_note=note,
        updated_by="local-gui",
        anns_override=[a.to_dict() for a in RAW_POOL],
    )
    clog("GitHub", f"✅ 靜態資料檔匯出完成：{meta.get('total_announcements', 0)} 筆（{meta.get('announcements_gz_kb', '?')} KB｜hash={meta.get('data_hash', '')}）", "ok")
    return {"ok": True, "meta": meta}


@app.post("/api/cloud/publish")
async def api_cloud_publish(req: CloudPublishRequest) -> Dict[str, Any]:
    """
    將本機（台灣原生 IP 爬取）的 RAW_POOL 經「線上／線下嚴格雙鍵去重與雜湊驗證」後
    原子推送至 GitHub 純靜態網站；若未帶入 token，自動使用系統 AppData 已存金鑰。
    """
    override = {k: v for k, v in req.model_dump().items() if k in ("repo", "branch", "prefix", "token") and str(v or "").strip()}
    if override:
        save_cloud_config(override, USER_DATA_DIR / "cloud_sync.json")
    ok, msg, details = await _run_serialized_cloud_publish(
        update_note=req.update_note.strip() or f"本機手動即時推播（共 {len(RAW_POOL)} 筆公告）",
        updated_by="local-manual",
        cfg_override=override or None,
        force_push=req.force_push,
    )
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {
        "ok": True,
        "commit_sha": details.get("commit_sha", ""),
        "skipped_identical": bool(details.get("skipped_identical")),
        "message": msg,
        "meta": details.get("meta", {}),
        "dedup_stats": details.get("dedup_stats", {}),
        "config": public_cloud_config(load_cloud_config(USER_DATA_DIR / "cloud_sync.json"), USER_DATA_DIR),
        "scheduler": _cloud_scheduler_public_state(),
    }


# 本機預覽純檢視公開網站（http://127.0.0.1:8765/cloud/）
_CLOUD_SITE_DIR = APP_DIR / "cloud_site"
if _CLOUD_SITE_DIR.exists():
    from fastapi.staticfiles import StaticFiles

    app.mount("/cloud", StaticFiles(directory=str(_CLOUD_SITE_DIR), html=True), name="cloud_site")


@app.on_event("startup")
async def _on_startup_quiet_windows_loop() -> None:
    from scraper.http_engine import install_quiet_loop_handler, silence_windows_proactor_errors

    silence_windows_proactor_errors()
    install_quiet_loop_handler()
    # 若本機 AppData 已啟用 GitHub 獨立定時推播且已存金鑰，啟動時自動恢復排程
    ccfg = load_cloud_config(USER_DATA_DIR / "cloud_sync.json")
    if ccfg.get("auto_publish_schedule_enabled") and ccfg.get("repo") and ccfg.get("token"):
        await _start_cloud_scheduler(int(ccfg.get("publish_interval_minutes") or 60), run_immediately=False)


def main() -> None:
    import uvicorn
    from scraper.http_engine import silence_windows_proactor_errors

    init_console()
    silence_windows_proactor_errors()

    parser = argparse.ArgumentParser(description=f"全台灣教師甄選搜尋器 Web GUI {APP_VERSION_TAG}")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--install-deps", action="store_true")
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"
    ccfg = load_cloud_config(USER_DATA_DIR / "cloud_sync.json")
    wh_url = str(TRACKER.tracker_config.get("webhook_url") or "").strip()
    gh_sched_lbl = (
        f"開(每 {ccfg.get('publish_interval_minutes', 60)} 分)"
        if ccfg.get("auto_publish_schedule_enabled")
        else "關"
    )
    print(f"\n=======================================================", flush=True)
    print(f"  全台灣公私立教師甄選搜尋器 Web GUI {APP_VERSION_TAG} 已啟動", flush=True)
    print(f"  本機主介面：{url}", flush=True)
    print(f"  公開檢視預覽：{url}/cloud/", flush=True)
    print(f"  💾 本機永久資料夾：{USER_DATA_DIR}", flush=True)
    print(f"     （金鑰、Webhook、已爬公告與指紋永久存於此，升級新版免重填免重爬）", flush=True)
    print(f"  已載入全台名單：{len(ALL_SCHOOLS)} 校 ｜ 現有公告池：{len(RAW_POOL)} 筆", flush=True)
    print(f"  增量基準庫：{len(TRACKER.known_announcements)} 筆指紋 ｜ {len(TRACKER.sites)} 校端點", flush=True)
    print(f"  🔔 Webhook：{mask_url_secret(wh_url) if wh_url else '未設定'}", flush=True)
    print(
        f"  ☁️ GitHub 推播：{ccfg.get('repo') or '未設定'}（金鑰：{'已儲存' if ccfg.get('token') else '未設定'}｜"
        f"獨立定時推：{gh_sched_lbl}｜增量自動推：{'開' if ccfg.get('auto_publish_on_watch') else '關'}｜"
        f"全爬自動推：{'開' if ccfg.get('auto_publish_on_full_crawl') else '關'}）",
        flush=True,
    )
    print(f"  🖥️ 即時工作記錄已啟用：全面爬取／增量掃描／PDF檢索／Webhook／GitHub 皆會即時顯示於此視窗", flush=True)
    print(f"  按 Ctrl+C 可關閉程式", flush=True)
    print(f"=======================================================\n", flush=True)
    clog("系統", f"🟢 後台服務待命中（{url}），所有背景任務進度將即時列印於此黑窗...", "ok")

    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
