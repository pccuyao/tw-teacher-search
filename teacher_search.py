#!/usr/bin/env python3
"""
全台灣公私立高中、高職、國中、國小「代理／代課／兼課（兼任）／獨招」教師甄選搜尋器。

特色：
1. 預設自動檢查並執行 pip install -r requirements.txt。
2. 內建已預先爬取完成的全台灣 3,901 校公告資料庫（--mode cached，預設秒速出結果），
   並可隨時以 --mode hybrid / portal / schools 進行最新線上即時爬取，或 --watch 定時監控。
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from bootstrap import ensure_requirements

# 啟動前自動確認相依套件（缺少時自動執行 pip install -r requirements.txt）
ensure_requirements(force="--install-deps" in sys.argv)

from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

from scraper.body_fetcher import enrich_announcements_with_body
from scraper.classifier import (
    canonical_title_key,
    classify_and_score,
    clean_announcement_title,
    normalize_level,
    normalize_recruit_type,
)
from scraper.cms_adapters import crawl_school
from scraper.http_engine import PoliteHttpEngine
from scraper.models import Announcement, CrawlStatus, SearchQuery, SiteCrawlReport
from scraper.portal_adapters import PortalStatus, SchoolIndex, fetch_all_portals, reattribute_cross_school
from scraper.school_loader import DEFAULT_LIST_TXT, filter_schools, load_schools

import os

from scraper.app_paths import get_user_data_dir, migrate_and_merge_seed_data
from scraper.dedup import strict_deduplicate_announcements

console = Console()
BUNDLED_DATA_DIR = APP_DIR / "data"
if os.environ.get("TW_DATA_DIR") and not os.environ.get("TW_TEACHER_DATA_DIR"):
    os.environ["TW_TEACHER_DATA_DIR"] = os.environ["TW_DATA_DIR"]
USER_DATA_DIR = get_user_data_dir()
MIGRATION_INFO = migrate_and_merge_seed_data(BUNDLED_DATA_DIR, USER_DATA_DIR)
PRECRAWLED_PATH = USER_DATA_DIR / "precrawled_announcements.json"
PRECRAWLED_SUMMARY_PATH = USER_DATA_DIR / "precrawled_summary.json"


def load_precrawled_announcements() -> List[Announcement]:
    src = PRECRAWLED_PATH if PRECRAWLED_PATH.exists() else (BUNDLED_DATA_DIR / "precrawled_announcements.json")
    if not src.exists():
        return []
    raw = json.loads(src.read_text(encoding="utf-8"))
    valid_fields = set(Announcement.__dataclass_fields__.keys())
    out: List[Announcement] = []
    for item in raw:
        filtered = {k: v for k, v in item.items() if k in valid_fields}
        out.append(Announcement(**filtered))
    return out


def _is_raw_file_url(url: str) -> bool:
    u = (url or "").lower().split("?")[0]
    return any(u.endswith(ext) for ext in (".pdf", ".doc", ".docx", ".odt", ".ods", ".xls", ".xlsx", ".zip"))


def _merge_att_lists(a_list: List[Dict], b_list: List[Dict]) -> List[Dict]:
    seen = set()
    out: List[Dict] = []
    for item in (a_list or []) + (b_list or []):
        if not isinstance(item, dict):
            continue
        u = str(item.get("url") or "").strip()
        if u and u not in seen:
            seen.add(u)
            out.append({"name": str(item.get("name") or "附加檔案")[:120], "url": u})
    return out[:8]


def _ann_quality_tuple(a: Announcement) -> Tuple:
    """去重時優先保留：公告網頁內文網址（非純檔案）> 已爬網頁內文 > 已爬 PDF > 有發佈日期 > 有具體詳情連結 > 分數。"""
    has_detail_url = bool(a.url and a.school_url and a.url.rstrip("/") != a.school_url.rstrip("/"))
    is_html_page = bool(a.url and not _is_raw_file_url(a.url))
    return (
        1 if is_html_page else 0,
        1 if a.body_fetched else 0,
        1 if a.pdf_fetched else 0,
        1 if a.published_date else 0,
        1 if has_detail_url else 0,
        a.relevance_score,
        len(a.title or ""),
    )


def _source_label(a: Announcement) -> str:
    if a.source_type == "portal":
        return a.cms_detected or "官方平台"
    return f"校網({a.cms_detected})" if a.cms_detected else "學校官網"


def _merge_verified_sources(a: Announcement, b: Announcement) -> List[str]:
    seen = set()
    out: List[str] = []
    for s in (a.verified_sources or [_source_label(a)]) + (b.verified_sources or [_source_label(b)]):
        s_clean = str(s or "").strip()
        if s_clean and s_clean not in seen:
            seen.add(s_clean)
            out.append(s_clean)
    return out[:6]


def _dedup_key_for_announcement(a: Announcement) -> str:
    """產生跨來源（縣市平台 vs 校網）一致的公告去重指紋，保留招次與放榜／招考區隔。"""
    import re as _re

    tkey = canonical_title_key(a.title)
    sname = (a.school_name or "").replace("台", "臺").strip()
    city = (a.city or "").replace("台", "臺").strip()
    if sname and tkey:
        # 去除縣市＋鄉鎮市區＋校名前綴（例如縣市平台寫「新北市泰山區義學國民小學115學年度…」，校網寫「本校115學年度…」）
        s_short = sname
        for pref in ("國立", "市立", "縣立", "私立", "財團法人"):
            if s_short.startswith(pref):
                s_short = s_short[len(pref):]
        # 同時支援「義學國小」與「義學國民小學」、「南港高中」與「南港高級中學」
        s_variants = [s_short]
        for short_suf, long_suf in (("國小", "國民小學"), ("國中", "國民中學"), ("高中", "高級中學"), ("高職", "高級職業學校")):
            if s_short.endswith(short_suf):
                s_variants.append(s_short[:-len(short_suf)] + long_suf)
        t_strip = tkey
        if city and t_strip.startswith(city.lower()):
            t_strip = t_strip[len(city):]
        # 去除縣市後的鄉鎮市區（如 泰山區、水上鄉、竹北市）或 縣立/市立/國立
        t_strip = _re.sub(r"^(?:[\u4e00-\u9fff]{1,4}[區鄉鎮市])?(?:國立|市立|縣立|私立)?", "", t_strip)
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
    return f"{a.url.rstrip('/')}|{a.title[:45]}"


def deduplicate_announcements(anns: List[Announcement]) -> List[Announcement]:
    """雙階段嚴謹去重：先以正規化網址鍵＋標準校名語意鍵嚴格消重，再以跨來源標題指紋補齊雙重驗證並重算信效度。"""
    from scraper.classifier import compute_confidence

    anns, _ = strict_deduplicate_announcements(anns)
    best: Dict[str, Announcement] = {}
    for a in anns:
        a.title = clean_announcement_title(a.title)
        if not a.verified_sources:
            a.verified_sources = [_source_label(a)]
        key = _dedup_key_for_announcement(a)

        if key not in best:
            best[key] = a
            continue

        cur = best[key]
        # 若另一筆是純檔案連結，先收錄進附加檔案清單，避免遺失簡章下載連結
        extra_atts: List[Dict] = []
        if _is_raw_file_url(a.url):
            extra_atts.append({"name": a.title[:100] or "附加檔案", "url": a.url})
        if _is_raw_file_url(cur.url):
            extra_atts.append({"name": cur.title[:100] or "附加檔案", "url": cur.url})
        merged_atts = _merge_att_lists(cur.attachment_urls, a.attachment_urls + extra_atts)
        merged_sources = _merge_verified_sources(cur, a)

        winner, loser = (a, cur) if _ann_quality_tuple(a) > _ann_quality_tuple(cur) else (cur, a)
        if loser.body_fetched and (not winner.body_fetched or len(loser.body_text or "") > len(winner.body_text or "") + 60):
            winner.body_text = loser.body_text
            winner.body_fetched = True
        if loser.pdf_fetched and not winner.pdf_fetched:
            winner.pdf_text = loser.pdf_text
            winner.pdf_fetched = True
        if loser.published_date and not winner.published_date:
            winner.published_date = loser.published_date
        if loser.school_url and not winner.school_url:
            winner.school_url = loser.school_url
        if loser.levels and not winner.levels:
            winner.levels = list(loser.levels)
        winner.attachment_urls = merged_atts
        winner.verified_sources = merged_sources
        winner.matched_excerpt = winner.matched_excerpt or loser.matched_excerpt
        winner.confidence_score, winner.confidence_grade = compute_confidence(winner)
        best[key] = winner

    out = list(best.values())
    out.sort(key=lambda x: (-x.relevance_score, -x.confidence_score, x.city, x.school_name, x.title))
    return out


def _resolve_list_path(list_txt: Path) -> Optional[Path]:
    for cand in (list_txt, APP_DIR / "list.txt", APP_DIR.parent / "list.txt", DEFAULT_LIST_TXT):
        if cand and cand.exists():
            return cand
    return None


async def run_search(
    query: SearchQuery,
    mode: str = "hybrid",
    list_txt: Path = DEFAULT_LIST_TXT,
    max_schools: int = 60,
    concurrency: int = 20,
    timeout_sec: float = 12.0,
    enable_js: bool = False,
    respect_robots: bool = True,
    crawl_body: bool = True,
    max_body_fetches: int = 100,
    tracker: Optional[Any] = None,
) -> Tuple[List[Announcement], List[PortalStatus], List[SiteCrawlReport]]:
    raw_anns: List[Announcement] = []
    portal_statuses: List[PortalStatus] = []
    site_reports: List[SiteCrawlReport] = []

    if mode == "cached":
        raw_anns = load_precrawled_announcements()
        if not raw_anns:
            console.print("[yellow]未找到預爬資料庫，自動改用 hybrid 線上爬取模式...[/]")
            mode = "hybrid"

    if mode != "cached":
        resolved_txt = _resolve_list_path(list_txt)
        all_schools = load_schools(
            list_txt=resolved_txt,
            schools_json=APP_DIR / "data" / "schools.json",
        )
        target_schools = filter_schools(
            all_schools,
            levels=[normalize_level(l) for l in query.levels],
            cities=query.cities,
            ownership=query.ownership,
        )

        skipped_304 = 0
        skipped_hash = 0
        skipped_err = 0

        async with PoliteHttpEngine(
            max_concurrency=concurrency,
            timeout_sec=timeout_sec,
            respect_robots=respect_robots,
        ) as engine:
            if mode in ("hybrid", "portal"):
                with console.status("[bold cyan]階段 1/3：查詢官方中央及縣市教師甄選彙整平台...[/]"):
                    p_anns, portal_statuses = await fetch_all_portals(engine, all_schools, query.cities)
                    raw_anns.extend(p_anns)

            if mode in ("hybrid", "schools"):
                crawl_list = target_schools if max_schools <= 0 else target_schools[:max_schools]
                if crawl_list:
                    with Progress(
                        SpinnerColumn(),
                        TextColumn("[progress.description]{task.description}"),
                        BarColumn(),
                        TextColumn("{task.completed}/{task.total}"),
                        TimeElapsedColumn(),
                        console=console,
                    ) as progress:
                        task_id = progress.add_task(
                            f"階段 2/3：{'增量檢查' if tracker else '爬取'}校網 ({len(crawl_list)}/{len(target_schools)} 校)...",
                            total=len(crawl_list),
                        )

                        async def _one(sch):
                            nonlocal skipped_304, skipped_hash, skipped_err
                            if tracker and tracker.should_skip_site(sch.code):
                                skipped_err += 1
                                progress.advance(task_id)
                                return [], None
                            prior = tracker.get_site_state(sch.code) if tracker else None
                            anns, rep = await crawl_school(
                                engine, sch, enable_js_fallback=enable_js, max_subpages=2, prior_state=prior
                            )
                            if tracker:
                                out_st = tracker.record_site_report(sch.code, sch.city, rep, anns)
                                if out_st == "304_skipped":
                                    skipped_304 += 1
                                elif out_st == "hash_skipped":
                                    skipped_hash += 1
                                    anns = []
                            progress.advance(task_id)
                            return anns, rep

                        results = await asyncio.gather(*(_one(s) for s in crawl_list))
                        for anns, rep in results:
                            raw_anns.extend(anns)
                            if rep is not None:
                                site_reports.append(rep)

                    if tracker:
                        console.print(
                            f"[dim]增量略過統計：HTTP 304={skipped_304} 校｜指紋未變={skipped_hash} 校｜失效冷卻={skipped_err} 校[/]"
                        )

            if crawl_body and raw_anns:
                body_targets = raw_anns
                if tracker:
                    new_l, upd_p, _ = tracker.diff_announcements(raw_anns)
                    body_targets = new_l + [a for a, _ in upd_p]
                if body_targets:
                    with console.status(f"[bold magenta]階段 3/3：深入爬取變動公告詳情頁與 PDF 簡章內文（最多 {min(len(body_targets), max_body_fetches)} 篇）...[/]"):
                        bodies_ok = await enrich_announcements_with_body(
                            engine, body_targets, max_body_fetches=max_body_fetches
                        )
                    console.print(f"[dim]已完成內文爬取：成功取得 {bodies_ok} 篇新變動公告內文[/]")

    matched: List[Announcement] = []
    for ann in raw_anns:
        ok, scored = classify_and_score(ann, query)
        if ok:
            matched.append(scored)

    matched = deduplicate_announcements(matched)
    return matched, portal_statuses, site_reports


def print_results(
    query: SearchQuery,
    matched: List[Announcement],
    portal_statuses: List[PortalStatus],
    site_reports: List[SiteCrawlReport],
    mode: str = "cached",
    show_diagnostics: bool = True,
) -> None:
    cond_parts = [
        f"模式: {'內建全台3891校預爬資料庫(秒搜)' if mode == 'cached' else mode}",
        f"級別: {','.join(query.levels) or '全部'}",
        f"類別: {','.join(query.recruit_types) or '全部'}",
        f"學期: {query.semester or '不限'}" + (" (嚴格)" if query.strict_semester else " (含同學年相容)"),
        f"科別: {','.join(query.subjects) or '不限'}",
        f"縣市: {','.join(query.cities) or '全台灣'}",
        f"公私立: {query.ownership}",
    ]
    console.print(Panel(" | ".join(cond_parts), title="[bold green]台灣教師甄選搜尋條件[/]", expand=False))

    if show_diagnostics and mode == "cached" and PRECRAWLED_SUMMARY_PATH.exists():
        s = json.loads(PRECRAWLED_SUMMARY_PATH.read_text(encoding="utf-8"))
        console.print(
            f"[dim]內建資料庫更新時間：{s.get('crawled_at')} ｜ 已預爬全台灣 {s.get('total_schools_scanned')} 校 ｜ "
            f"收錄 {s.get('total_announcements')} 筆教職公告（欲即時重爬請加上 --mode hybrid 或開啟 GUI 點擊即時更新）[/]"
        )

    if show_diagnostics and portal_statuses:
        p_tbl = Table(title="Tier 0 官方彙整平台狀態", show_lines=False)
        p_tbl.add_column("平台名稱", style="cyan")
        p_tbl.add_column("範圍")
        p_tbl.add_column("狀態")
        p_tbl.add_column("原始教職公告數", justify="right")
        p_tbl.add_column("備註", style="dim")
        for ps in portal_statuses:
            st_style = "green" if ps.status == CrawlStatus.OK else "yellow"
            p_tbl.add_row(ps.name, ps.city, f"[{st_style}]{ps.status.value}[/]", str(ps.count), ps.note)
        console.print(p_tbl)

    if show_diagnostics and site_reports:
        st_cnt = Counter(r.status.value for r in site_reports)
        cms_cnt = Counter(r.cms for r in site_reports if r.cms)
        ssl_cnt = sum(1 for r in site_reports if r.ssl_fallback)
        console.print(
            f"[bold]校網直爬統計[/]：共 {len(site_reports)} 校 | 狀態={dict(st_cnt)} | "
            f"TLS降級自癒={ssl_cnt} | CMS前5={cms_cnt.most_common(5)}"
        )

    if not matched:
        console.print("\n[bold yellow]查無完全符合目前條件的招考公告。[/]")
        console.print("[dim]提示：可嘗試放寬 --semester、科別，或改用 --mode hybrid 進行最新即時掃描。[/]")
        return

    table = Table(title=f"找到 {len(matched)} 筆符合條件之教師甄選公告", show_lines=True)
    table.add_column("#", justify="right", style="dim", width=3)
    table.add_column("縣市/級別", width=11)
    table.add_column("學校名稱", style="bold cyan", width=18)
    table.add_column("類別/學期", width=14)
    table.add_column("公告標題與連結", overflow="fold")
    table.add_column("分數", justify="right", width=5)

    for idx, a in enumerate(matched[:60], 1):
        lvl_str = "/".join(a.levels) if a.levels else "未標"
        own_tag = f"({a.ownership})" if a.ownership else ""
        type_str = "/".join(a.recruit_types) if a.recruit_types else "-"
        sem_str = ",".join(a.semesters[:2]) if a.semesters else "-"
        sem_badge = "★" if a.semester_match_mode == "exact" else ""
        subj_note = f"\n[green]命中科別：{', '.join(a.subjects_matched)}[/]" if a.subjects_matched else ""
        school_link_line = f"\n[dim]校網：{a.school_url}[/]" if a.school_url else ""
        title_block = f"{a.title}{subj_note}\n[blue underline]{a.url}[/]{school_link_line}"
        table.add_row(
            str(idx),
            f"{a.city or '-'}\n{lvl_str}{own_tag}",
            a.school_name or "(詳公告)",
            f"{type_str}\n{sem_str}{sem_badge}",
            title_block,
            f"{a.relevance_score:.0f}",
        )
    console.print(table)
    if len(matched) > 60:
        console.print(f"[dim]...僅顯示前 60 筆，完整 {len(matched)} 筆結果請搭配 --out results.csv 匯出，或使用 GUI 瀏覽。[/]")


def export_results(matched: List[Announcement], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.suffix.lower() == ".csv":
        with out_path.open("w", encoding="utf-8-sig", newline="") as fp:
            w = csv.writer(fp)
            w.writerow(["縣市", "級別", "公私立", "學校名稱", "學校官網", "教職類別", "學期", "學期匹配", "命中科別", "公告日期", "公告標題", "公告網址", "來源", "評分"])
            for a in matched:
                w.writerow([
                    a.city, "/".join(a.levels), a.ownership, a.school_name, a.school_url,
                    "/".join(a.recruit_types), ",".join(a.semesters), a.semester_match_mode,
                    ",".join(a.subjects_matched), a.published_date, a.title, a.url,
                    a.cms_detected, a.relevance_score,
                ])
    else:
        out_path.write_text(json.dumps([a.to_dict() for a in matched], ensure_ascii=False, indent=2), encoding="utf-8")
    console.print(f"[bold green]已匯出 {len(matched)} 筆結果至：{out_path}[/]")


def interactive_wizard() -> Tuple[SearchQuery, str, int]:
    console.print(Panel("[bold]歡迎使用全台灣公私立教師甄選互動搜尋精靈[/]\n（直接按 Enter 代表不限；預設秒搜內建全台 3,891 校預爬資料庫）", expand=False))
    lvls_in = input("1. 學校級別（可多選，空白分隔：國小 國中 高中 高職 特教）：").strip()
    types_in = input("2. 教職類別（可多選，空白分隔：代理 代課 兼課 獨招）：").strip()
    sem_in = input("3. 搜尋學期（例如 115-2、115-1、115）：").strip()
    subjs_in = input("4. 科別（可多選，空白分隔，例如 數學 英文 資訊 特教 電機）：").strip()
    cities_in = input("5. 縣市（可多選，空白分隔，例如 臺北市 臺中市 臺南市）：").strip()
    own_in = input("6. 公私立（全部 / 公立 / 私立，預設 全部）：").strip() or "全部"
    mode_in = input("7. 搜尋模式（cached=內建預爬秒搜[預設] / portal=官方平台即時 / hybrid=平台+校網即時）：").strip() or "cached"
    max_s = 60
    if mode_in in ("hybrid", "schools"):
        max_s_in = input("8. 單次最多直爬校網數（預設 60，輸入 0 代表掃描所有符合條件學校）：").strip()
        max_s = int(max_s_in) if max_s_in.isdigit() else 60

    q = SearchQuery(
        levels=[normalize_level(x) for x in lvls_in.split() if x],
        recruit_types=[normalize_recruit_type(x) for x in types_in.split() if x],
        semester=sem_in,
        subjects=[x for x in subjs_in.split() if x],
        cities=[x for x in cities_in.split() if x],
        ownership=own_in,
    )
    return q, mode_in, max_s


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="全台灣公私立高中職國中小「代理／代課／兼課（兼任）／獨招」教師甄選搜尋器"
    )
    p.add_argument("-i", "--interactive", action="store_true", help="啟動互動式搜尋精靈")
    p.add_argument("--install-deps", action="store_true", help="強制執行 pip install -r requirements.txt")
    p.add_argument("--level", nargs="+", default=[], help="學校級別：國小 國中 高中 高職 特教")
    p.add_argument("--type", nargs="+", default=[], dest="recruit_type", help="教職類別：代理 代課 兼課 兼任 獨招")
    p.add_argument("--semester", default="", help="學期別，例如 115-2、115-1、115")
    p.add_argument("--strict-semester", action="store_true", help="嚴格比對學期（排除僅寫學年度未標學期之公告）")
    p.add_argument("--subject", nargs="+", default=[], help="科別關鍵字，例如 數學 英文 國文 資訊 特教 電機")
    p.add_argument("--city", nargs="+", default=[], help="限定縣市，例如 臺北市 新北市 臺中市 臺南市")
    p.add_argument("--ownership", default="全部", choices=["全部", "公立", "私立"], help="公私立篩選")
    p.add_argument("--keyword", nargs="+", default=[], help="額外自訂必須包含的關鍵字")
    p.add_argument("--include-results", action="store_true", help="包含錄取名單/放榜公告（預設排除）")
    p.add_argument("--mode", default="cached", choices=["cached", "hybrid", "portal", "schools"], help="搜尋模式（預設 cached＝秒搜內建全台預爬庫）")
    p.add_argument("--list-txt", type=Path, default=DEFAULT_LIST_TXT, help="list.txt 學校清單路徑")
    p.add_argument("--max-schools", type=int, default=60, help="線上直爬上限（0=全部掃描）")
    p.add_argument("--concurrency", type=int, default=20, help="最大並行連線數（預設 20）")
    p.add_argument("--timeout", type=float, default=8.0, help="單站 HTTP 逾時秒數（預設 8）")
    p.add_argument("--js", action="store_true", help="對 NSS/Vue SPA 校網啟用 Playwright 動態渲染")
    p.add_argument("--no-robots", action="store_true", help="略過 robots.txt 檢查")
    p.add_argument("--out", type=Path, default=None, help="匯出結果檔（.json 或 .csv）")
    p.add_argument("--report", type=Path, default=None, help="匯出各校爬取診斷報告（.json）")
    p.add_argument("--incremental", action="store_true", help="啟用三層增量檢查（HTTP 304＋頁面指紋＋基準比對，只回報新變動公告）")
    p.add_argument("--webhook", default="", help="偵測到新變動公告時自動推播之 Webhook 網址（Discord/Slack/自訂）")
    p.add_argument("--watch", type=float, default=0.0, help="自動定時追蹤間隔分鐘數（>0 時會自動啟用增量檢查並定期回報新變動）")
    p.add_argument("--cloud-push", action="store_true", help="偵測到新變動時獨立自動推送最新資料至 GitHub 公開檢視網站（使用 data/cloud_sync.json 設定）")
    return p


async def main_async(args: argparse.Namespace) -> None:
    from cloud_publisher import load_cloud_config, publish_announcements_to_github
    from scraper.change_tracker import ChangeTracker, send_webhook_notification

    if args.interactive:
        query, mode, max_schools = interactive_wizard()
    else:
        query = SearchQuery(
            levels=[normalize_level(x) for x in args.level],
            recruit_types=[normalize_recruit_type(x) for x in args.recruit_type],
            semester=args.semester,
            subjects=args.subject,
            cities=args.city,
            ownership=args.ownership,
            keywords=args.keyword,
            include_results=args.include_results,
            strict_semester=args.strict_semester,
        )
        mode = "hybrid" if ((args.watch > 0 or args.incremental) and args.mode == "cached") else args.mode
        max_schools = args.max_schools

    use_tracker = bool(args.incremental or args.watch > 0)
    tracker = ChangeTracker(USER_DATA_DIR) if use_tracker else None
    if tracker is not None:
        tracker.seed_from_pool(load_precrawled_announcements())

    round_no = 0
    while True:
        round_no += 1
        matched, p_statuses, s_reports = await run_search(
            query=query,
            mode=mode,
            list_txt=args.list_txt,
            max_schools=max_schools,
            concurrency=args.concurrency,
            timeout_sec=args.timeout,
            enable_js=args.js,
            respect_robots=not args.no_robots,
            tracker=tracker,
        )

        if use_tracker and tracker is not None:
            new_l, upd_p, unchanged_cnt = tracker.diff_announcements(matched)
            delta_hits = new_l + [a for a, _ in upd_p]
            events = tracker.commit_diff(f"cli-{round_no}", new_l, upd_p, record_events=True)
            console.print(
                f"\n[bold magenta]=== 增量定時追蹤第 {round_no} 輪（{time.strftime('%Y-%m-%d %H:%M:%S')}）===[/]"
            )
            if delta_hits:
                console.print(
                    f"[bold green]🔔 偵測到 {len(new_l)} 筆新增、{len(upd_p)} 筆更新（略過 {unchanged_cnt} 筆未變動）！[/]"
                )
                print_results(query, delta_hits, [], [], mode=mode, show_diagnostics=False)
                # 合併寫回本機 precrawled_announcements.json
                merged_pool = deduplicate_announcements(load_precrawled_announcements() + delta_hits)
                PRECRAWLED_PATH.parent.mkdir(parents=True, exist_ok=True)
                PRECRAWLED_PATH.write_text(
                    json.dumps([a.to_dict() for a in merged_pool], ensure_ascii=False),
                    encoding="utf-8",
                )
                # 1. 獨立執行 Webhook 推播
                if args.webhook and events:
                    ok_wh, msg_wh = await send_webhook_notification(args.webhook, events)
                    console.print(f"[dim]Webhook 通知：{'成功' if ok_wh else '失敗'} ({msg_wh})[/]")
                # 2. 獨立執行 GitHub 公開檢視站推播（與 Webhook 完全分離）
                ccfg = load_cloud_config(USER_DATA_DIR / "cloud_sync.json")
                if (args.cloud_push or ccfg.get("auto_publish_on_watch")) and ccfg.get("repo") and ccfg.get("token"):
                    ok_cp, msg_cp, _ = await publish_announcements_to_github(
                        [a.to_dict() for a in merged_pool],
                        update_note=f"本機 CLI 監視推播（新增 {len(new_l)} 筆、更新 {len(upd_p)} 筆｜總計 {len(merged_pool)} 筆）",
                        updated_by="local-cli-watch",
                        config_path=USER_DATA_DIR / "cloud_sync.json",
                    )
                    console.print(f"[dim]☁️ GitHub 公開站推播：{'成功' if ok_cp else '失敗'} ({msg_cp})[/]")
            else:
                console.print(f"[dim]本輪無新增或更新之符合公告（{unchanged_cnt} 筆與基準相同已略過）。[/]")
        else:
            print_results(query, matched, p_statuses, s_reports, mode=mode)

        if args.out:
            export_results(matched, args.out)
        if args.report and s_reports:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(
                json.dumps([r.__dict__ for r in s_reports], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            console.print(f"[dim]已輸出爬取診斷報告：{args.report}[/]")

        if args.watch <= 0:
            break
        console.print(f"[dim]將於 {args.watch} 分鐘後自動進行下一輪增量追蹤（按 Ctrl+C 結束）...[/]")
        await asyncio.sleep(args.watch * 60)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        console.print("\n[yellow]已停止搜尋。[/]")
        sys.exit(0)


if __name__ == "__main__":
    main()
