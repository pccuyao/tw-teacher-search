#!/usr/bin/env python3
"""
雲端自動／手動增量更新腳本（供 GitHub Actions / 雲端 Cron / 本機排程呼叫）：
1. 讀取現有 data/precrawled_announcements.json 與 data/scan_state.json
2. 抓取全台 20 大官方平台 ＋ 依智慧優先排序增量檢查校網（HTTP 304 + 指紋略過）
3. 僅對新變動或高優先缺內文公告爬取詳情頁 HTML 內文與精準發布日期
4. 合併去重、寫回 data/ 並自動匯出 cloud_site/data/{meta.json, announcements.json.gz, schools.json.gz}
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import List

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from cloud_export import export_cloud_dataset
from scraper.body_fetcher import enrich_announcements_with_body, is_dirty_k12ea_body
from scraper.change_tracker import ChangeTracker
from scraper.classifier import (
    _is_shared_list_url,
    classify_and_score,
    is_teacher_recruitment_text,
    normalize_level,
)
from scraper.cms_adapters import crawl_school
from scraper.http_engine import PoliteHttpEngine
from scraper.models import Announcement, SearchQuery
from scraper.portal_adapters import SchoolIndex, fetch_all_portals, reattribute_cross_school
from scraper.school_loader import filter_schools, load_schools, prioritize_schools
from teacher_search import (
    PRECRAWLED_PATH,
    USER_DATA_DIR,
    deduplicate_announcements,
    load_precrawled_announcements,
)


def _clean_and_tag(anns: List[Announcement], idx: SchoolIndex) -> List[Announcement]:
    q_none = SearchQuery(include_results=True, exclude_kindergarten=False)
    out: List[Announcement] = []
    for a in anns:
        copy = Announcement.from_dict(a.to_dict())
        if copy.body_text and is_dirty_k12ea_body(copy.body_text):
            copy.body_text = ""
            copy.body_fetched = False
        if copy.snippet and is_dirty_k12ea_body(copy.snippet):
            copy.snippet = ""
        if _is_shared_list_url(copy.url) and (copy.body_text or "").strip() == (copy.snippet or "").strip():
            copy.body_text = ""
            copy.body_fetched = False
        strict = copy.source_type != "portal"
        chk = copy.title if len(copy.title or "") >= 6 else f"{copy.title} {copy.snippet}"
        if not is_teacher_recruitment_text(chk, strict_action=strict):
            continue
        reattribute_cross_school(copy, idx)
        _, sc = classify_and_score(copy, q_none)
        out.append(sc)
    dedup = deduplicate_announcements(out)
    dedup.sort(key=lambda x: (x.is_result_notice, x.is_kindergarten, x.city, x.school_name, x.title))
    return dedup


async def run_cloud_update(
    mode: str = "incremental",
    cities: List[str] | None = None,
    levels: List[str] | None = None,
    max_schools: int = 120,
    max_bodies: int = 150,
    note: str = "",
) -> dict:
    t0 = time.monotonic()
    schools = load_schools(schools_json=APP_DIR / "data" / "schools.json")
    idx = SchoolIndex(schools)
    tracker = ChangeTracker(USER_DATA_DIR)
    existing = load_precrawled_announcements()
    tracker.seed_from_pool(existing)

    target_cities = [c.strip() for c in (cities or []) if c.strip()]
    target_levels = [normalize_level(l) for l in (levels or []) if l.strip()]

    fresh: List[Announcement] = []
    skipped_304 = 0
    skipped_hash = 0
    changed_sites = 0

    async with PoliteHttpEngine(max_concurrency=32, timeout_sec=10.0, respect_robots=True) as engine:
        # 1. 官方平台更新
        p_anns, p_stats = await fetch_all_portals(engine, schools, target_cities=target_cities or None)
        if target_levels:
            p_anns = [a for a in p_anns if (not a.levels) or any(l in target_levels for l in a.levels)]
        fresh.extend(p_anns)
        ok_portals = sum(1 for s in p_stats if s.count > 0)
        print(f"[cloud_update] Portals: {len(p_anns)} raw items from {ok_portals}/{len(p_stats)} active portals", flush=True)

        # 2. 學校官網掃描（incremental 使用 prior_state 304/指紋加速；full 則強制重抓）
        if max_schools != 0:
            filtered = filter_schools(schools, levels=target_levels or None, cities=target_cities or None)
            ordered = prioritize_schools(filtered, tracker.sites)
            scan_list = ordered if max_schools < 0 else ordered[:max_schools]
            sem = asyncio.Semaphore(28)

            async def _one(sch) -> None:
                nonlocal skipped_304, skipped_hash, changed_sites
                if mode == "incremental" and tracker.should_skip_site(sch.code):
                    return
                async with sem:
                    try:
                        prior = tracker.get_site_state(sch.code) if mode == "incremental" else None
                        anns, rep = await asyncio.wait_for(
                            crawl_school(engine, sch, enable_js_fallback=False, max_subpages=2, prior_state=prior),
                            timeout=20.0,
                        )
                        outcome = tracker.record_site_report(sch.code, sch.city, rep, anns)
                        if outcome == "304_skipped":
                            skipped_304 += 1
                        elif outcome == "hash_skipped":
                            skipped_hash += 1
                        elif outcome == "changed":
                            changed_sites += 1
                            if anns:
                                fresh.extend(anns)
                    except Exception:
                        pass

            await asyncio.gather(*(_one(s) for s in scan_list))
            print(
                f"[cloud_update] Schools scanned={len(scan_list)} | 304={skipped_304} hash_skip={skipped_hash} changed={changed_sites}",
                flush=True,
            )

        cleaned_fresh = _clean_and_tag(fresh, idx)
        new_list, upd_pairs, unchanged_cnt = tracker.diff_announcements(cleaned_fresh)
        delta = list(new_list) + [a for a, _ in upd_pairs]
        print(f"[cloud_update] Diff: new={len(new_list)} updated={len(upd_pairs)} unchanged={unchanged_cnt}", flush=True)

        # 3. 優先替新變動公告補抓詳情頁內文與日期
        bodies_ok = 0
        if max_bodies > 0 and delta:
            bodies_ok = await enrich_announcements_with_body(
                engine, delta, max_body_fetches=min(len(delta), max_bodies), max_per_host=8, follow_attached_pdfs=False
            )
            print(f"[cloud_update] Enriched {bodies_ok} new/updated bodies", flush=True)

    merged = _clean_and_tag(existing + (delta if delta else cleaned_fresh), idx)
    PRECRAWLED_PATH.parent.mkdir(parents=True, exist_ok=True)
    PRECRAWLED_PATH.write_text(json.dumps([a.to_dict() for a in merged], ensure_ascii=False), encoding="utf-8")
    tracker.commit_diff(
        run_id=f"cloud-{int(time.time())}",
        new_list=new_list,
        updated_pairs=upd_pairs,
        record_events=True,
    )
    tracker.seed_from_pool(merged)

    elapsed = round(time.monotonic() - t0, 1)
    auto_note = note.strip() or (
        f"雲端{'增量' if mode == 'incremental' else '全面'}更新完成（新增 {len(new_list)} 筆、更新 {len(upd_pairs)} 筆、補內文 {bodies_ok} 篇，耗時 {elapsed}s）"
    )
    meta = export_cloud_dataset(update_note=auto_note, updated_by=f"cloud_update({mode})")
    print(f"[cloud_update] Done in {elapsed}s -> total={meta['total_announcements']} hash={meta['data_hash']}", flush=True)
    return meta


def main() -> None:
    ap = argparse.ArgumentParser(description="雲端教甄資料庫自動／手動更新引擎")
    ap.add_argument("--mode", choices=["incremental", "full", "export-only"], default="incremental")
    ap.add_argument("--cities", default="", help="逗號分隔縣市（留空＝全台）")
    ap.add_argument("--levels", default="", help="逗號分隔級別（留空＝全級別）")
    ap.add_argument("--max-schools", type=int, default=120, help="掃描校數上限（0=僅官方平台, -1=全部）")
    ap.add_argument("--max-bodies", type=int, default=150, help="新變動內文補抓上限")
    ap.add_argument("--note", default="", help="更新說明")
    args = ap.parse_args()

    if args.mode == "export-only":
        meta = export_cloud_dataset(update_note=args.note or "手動匯出最新資料集", updated_by="cli")
        print(json.dumps(meta, ensure_ascii=False, indent=2))
        return

    cities = [x.strip() for x in args.cities.split(",") if x.strip()]
    levels = [x.strip() for x in args.levels.split(",") if x.strip()]
    asyncio.run(
        run_cloud_update(
            mode=args.mode,
            cities=cities,
            levels=levels,
            max_schools=args.max_schools,
            max_bodies=args.max_bodies,
            note=args.note,
        )
    )


if __name__ == "__main__":
    main()
