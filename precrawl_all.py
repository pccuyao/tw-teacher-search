#!/usr/bin/env python3
"""
全台灣 3,891 所公私立高中、高職、國中、國小官網 + 官方彙整平台 高成功率全量預爬腳本。

採用多行程分片（預設 4 行程 × 每行程 40 並發），兼顧 90%+ 連線成功率與高速 lxml 解析。
支援獨立執行單一分片（--shard-index / --shard-total）或由主行程自動啟動多行程並行並合併結果。
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Dict, List

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from scraper.classifier import classify_and_score, is_teacher_recruitment_text
from scraper.cms_adapters import crawl_school
from scraper.http_engine import PoliteHttpEngine
from scraper.models import Announcement, CrawlStatus, SearchQuery, SiteCrawlReport
from scraper.portal_adapters import SchoolIndex, fetch_all_portals, reattribute_cross_school
from scraper.school_loader import load_schools
from teacher_search import deduplicate_announcements


async def run_shard(shard_idx: int, shard_total: int, conc: int, timeout_sec: float) -> None:
    t0 = time.monotonic()
    schools = load_schools(schools_json=APP_DIR / "data" / "schools.json")
    my_schools = [s for i, s in enumerate(schools) if i % shard_total == shard_idx]
    out_dir = APP_DIR / "data" / "shards"
    out_dir.mkdir(parents=True, exist_ok=True)

    anns_out: List[dict] = []
    reps_out: List[dict] = []
    done = 0

    async with PoliteHttpEngine(
        max_concurrency=conc,
        timeout_sec=timeout_sec,
        min_delay=0.05,
        max_delay=2.0,
        respect_robots=False,
        max_retries=0,
    ) as engine:
        outer_sem = asyncio.Semaphore(conc)

        async def _one(sch):
            nonlocal done
            async with outer_sem:
                try:
                    anns, rep = await asyncio.wait_for(
                        crawl_school(engine, sch, enable_js_fallback=False, max_subpages=3),
                        timeout=22.0,
                    )
                except asyncio.TimeoutError:
                    anns = []
                    rep = SiteCrawlReport(
                        school_code=sch.code,
                        school_name=sch.name,
                        url=sch.url,
                        final_url=sch.url,
                        status=CrawlStatus.GEO_OR_TIMEOUT,
                        error="Per-school timeout (18s)",
                    )
                except Exception as exc:
                    anns = []
                    rep = SiteCrawlReport(
                        school_code=sch.code,
                        school_name=sch.name,
                        url=sch.url,
                        final_url=sch.url,
                        status=CrawlStatus.NETWORK_ERROR,
                        error=f"{type(exc).__name__}: {str(exc)[:80]}",
                    )
                done += 1
                if done % 200 == 0 or done == len(my_schools):
                    dt = time.monotonic() - t0
                    print(
                        f"  [Shard {shard_idx+1}/{shard_total}] {done}/{len(my_schools)} 校 "
                        f"({done/len(my_schools)*100:.0f}%) | 速度 {done/max(dt,0.1):.1f}/s | 耗時 {dt:.1f}s",
                        flush=True,
                    )
                return anns, rep

        results = await asyncio.gather(*(_one(s) for s in my_schools))
        for anns, rep in results:
            anns_out.extend(a.to_dict() for a in anns)
            reps_out.append(rep.__dict__)

    shard_file = out_dir / f"shard_{shard_idx}.json"
    shard_file.write_text(
        json.dumps({"announcements": anns_out, "reports": reps_out}, ensure_ascii=False),
        encoding="utf-8",
    )
    print(
        f"  [Shard {shard_idx+1}/{shard_total}] 完成！擷取 {len(anns_out)} 筆原始公告（耗時 {time.monotonic()-t0:.1f}s）",
        flush=True,
    )


async def run_master(workers: int = 4, conc_per_worker: int = 40, timeout_sec: float = 5.5) -> None:
    t0 = time.monotonic()
    schools = load_schools(schools_json=APP_DIR / "data" / "schools.json")
    print(
        f"啟動 {workers} 行程分片全量預爬全台灣 {len(schools)} 所公私立學校 "
        f"(每行程 {conc_per_worker} 並發, timeout={timeout_sec}s)...",
        flush=True,
    )

    # 1. 先並行啟動 4 個校網爬取子行程
    procs = [
        subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--shard-index", str(i),
                "--shard-total", str(workers),
                "--concurrency", str(conc_per_worker),
                "--timeout", str(timeout_sec),
            ]
        )
        for i in range(workers)
    ]

    # 2. 主行程同時抓取 Tier 0 官方彙整平台
    all_anns: List[Announcement] = []
    portal_statuses = []
    async with PoliteHttpEngine(max_concurrency=12, timeout_sec=7.0, respect_robots=False, max_retries=0) as engine:
        p_anns, portal_statuses = await fetch_all_portals(engine, schools)
        all_anns.extend(p_anns)
    print(f"[Tier 0] 官方入口網完成，取得 {len(p_anns)} 筆公告。", flush=True)

    # 3. 等待所有分片子行程完成
    for p in procs:
        ret = p.wait()
        if ret != 0:
            print(f"[警告] 分片行程結束碼 {ret}", flush=True)

    # 4. 合併所有分片成果
    all_reports: List[dict] = []
    shards_dir = APP_DIR / "data" / "shards"
    for i in range(workers):
        sf = shards_dir / f"shard_{i}.json"
        if not sf.exists():
            continue
        blob = json.loads(sf.read_text(encoding="utf-8"))
        for a in blob.get("announcements", []):
            all_anns.append(Announcement.from_dict(a))
        all_reports.extend(blob.get("reports", []))

    # 併入稍早臺南市 104.tn.edu.tw 擷取的待聘缺額（避免瞬斷漏掉）
    demo_csv = APP_DIR / "data" / "demo_portal_results.csv"
    if demo_csv.exists():
        try:
            with demo_csv.open("r", encoding="utf-8-sig") as fp:
                for r in csv.DictReader(fp):
                    if r.get("來源") == "TN_104_Portal":
                        all_anns.append(
                            Announcement(
                                title=r["公告標題"],
                                url=r["公告網址"],
                                school_name=r["學校名稱"],
                                school_url=r["學校官網"],
                                city=r["縣市"],
                                levels=[x for x in r["級別"].split("/") if x],
                                ownership=r["公私立"],
                                published_date=r["公告日期"].strip(),
                                source_type="portal",
                                cms_detected="TN_104_Portal",
                                recruit_types=[x for x in r["教職類別"].split("/") if x],
                            )
                        )
        except Exception:
            pass

    # 5. 全量高精度過濾、跨校轉載歸屬修正、分類與正規化去重
    idx = SchoolIndex(schools)
    q_all = SearchQuery(include_results=True, exclude_kindergarten=False)
    tagged: List[Announcement] = []
    for a in all_anns:
        if not is_teacher_recruitment_text(f"{a.title} {a.snippet}", strict_action=(a.source_type != "portal")):
            continue
        reattribute_cross_school(a, idx)
        ok, scored = classify_and_score(a, q_all)
        if ok:
            tagged.append(scored)

    final_anns = deduplicate_announcements(tagged)
    final_anns.sort(key=lambda x: (x.is_result_notice, x.is_kindergarten, x.city, x.school_name, x.title))

    elapsed_total = round(time.monotonic() - t0, 1)
    status_cnt = Counter(r.get("status", "") for r in all_reports)
    cms_cnt = Counter(r.get("cms", "") for r in all_reports if r.get("cms"))
    ssl_cnt = sum(1 for r in all_reports if r.get("ssl_fallback"))
    schools_with_hits = sum(1 for r in all_reports if r.get("announcements_found", 0) > 0)
    city_hits = Counter(a.city for a in final_anns if not a.is_result_notice)
    lvl_hits = Counter(l for a in final_anns if not a.is_result_notice for l in a.levels)

    summary = {
        "crawled_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_sec": elapsed_total,
        "total_schools_scanned": len(schools),
        "schools_reachable": status_cnt.get("OK", 0) + status_cnt.get("EMPTY", 0),
        "schools_with_announcements": schools_with_hits,
        "total_announcements": len(final_anns),
        "active_announcements": sum(1 for a in final_anns if not a.is_result_notice),
        "result_notices": sum(1 for a in final_anns if a.is_result_notice),
        "status_counts": dict(status_cnt),
        "cms_counts": dict(cms_cnt.most_common(15)),
        "ssl_fallbacks": ssl_cnt,
        "active_by_city": dict(city_hits.most_common()),
        "active_by_level": dict(lvl_hits.most_common()),
        "portals": [
            {
                "name": p.name,
                "city": p.city,
                "url": p.url,
                "status": p.status.value,
                "count": p.count,
                "note": p.note,
            }
            for p in portal_statuses
        ],
    }

    data_dir = APP_DIR / "data"
    ann_path = data_dir / "precrawled_announcements.json"
    sum_path = data_dir / "precrawled_summary.json"
    ann_path.write_text(json.dumps([a.to_dict() for a in final_anns], ensure_ascii=False), encoding="utf-8")
    sum_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n================ 全台 3,901 校多行程全量預爬完成 ================", flush=True)
    print(f"總耗時: {elapsed_total} 秒", flush=True)
    print(f"成功連通校數: {summary['schools_reachable']}/{len(schools)} 校 ({summary['schools_reachable']/len(schools)*100:.1f}%)", flush=True)
    print(f"有抓到教職公告之學校數: {schools_with_hits} 校", flush=True)
    print(f"總收錄去重公告: {len(final_anns)} 筆（招考中 {summary['active_announcements']} 筆 / 放榜錄取 {summary['result_notices']} 筆）", flush=True)
    print(f"連線狀態分佈: {dict(status_cnt)}", flush=True)
    print(f"TLS 降級自癒成功: {ssl_cnt} 校", flush=True)
    print(f"各級別有效公告數: {dict(lvl_hits)}", flush=True)
    print(f"各縣市有效公告數: {dict(city_hits.most_common(22))}", flush=True)
    print(f"已寫入: {ann_path} ({ann_path.stat().st_size / 1024:.1f} KB)", flush=True)


def main() -> None:
    p = argparse.ArgumentParser(description="全台灣 3,901 校多行程預先爬取腳本 (v4.1)")
    p.add_argument("--workers", type=int, default=2, help="並行子行程數（預設 2，避免 DNS/連線池壅塞）")
    p.add_argument("--concurrency", type=int, default=25, help="每行程並發連線數（預設 25）")
    p.add_argument("--timeout", type=float, default=6.5, help="單次請求逾時秒數")
    p.add_argument("--shard-index", type=int, default=-1)
    p.add_argument("--shard-total", type=int, default=1)
    args = p.parse_args()

    if args.shard_index >= 0:
        asyncio.run(run_shard(args.shard_index, args.shard_total, args.concurrency, args.timeout))
    else:
        asyncio.run(run_master(args.workers, args.concurrency, args.timeout))


if __name__ == "__main__":
    main()
