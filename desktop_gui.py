#!/usr/bin/env python3
"""
全台灣公私立教師甄選搜尋器 — 原生獨立桌面 GUI（v5.1）

特色：
- 100% 原生桌面視窗（macOS Aqua Cocoa Tk 9.0 / 跨平台 Tkinter ttk），完全不依賴瀏覽器或本機網頁伺服器。
- 直接在背景執行緒呼叫完整 v5.1 爬蟲與高精度分類引擎（20 大官方平台＋全台 3,901 校官網＋詳情頁內文＋手動 PDF 簡章檢索）。
- 支援唯讀 .app / .dmg 環境：首次讀取內建資料庫，後續爬取更新自動安全寫入可寫資料夾（macOS 為 ~/Library/Application Support/TWTeacherSearch/data）。
"""

from __future__ import annotations

import asyncio
import csv
import datetime as _dt
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from collections import Counter
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable, Dict, List, Optional, Tuple

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from bootstrap import ensure_requirements

ensure_requirements(force="--install-deps" in sys.argv)

from scraper.body_fetcher import (
    enrich_announcements_with_body,
    enrich_announcements_with_pdfs,
    is_dirty_k12ea_body,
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
from scraper.http_engine import PoliteHttpEngine
from scraper.models import Announcement, SearchQuery
from scraper.portal_adapters import SchoolIndex, fetch_all_portals, reattribute_cross_school
from scraper.school_loader import filter_schools, load_schools
from teacher_search import (
    BUNDLED_DATA_DIR,
    PRECRAWLED_PATH,
    USER_DATA_DIR,
    deduplicate_announcements,
    load_precrawled_announcements,
)

APP_VERSION = "v5.1"
PAGE_SIZE = 60

ALL_CITIES = [
    "基隆市", "臺北市", "新北市", "桃園市", "新竹市", "新竹縣",
    "苗栗縣", "臺中市", "彰化縣", "南投縣", "雲林縣", "嘉義市",
    "嘉義縣", "臺南市", "高雄市", "屏東縣", "宜蘭縣", "花蓮縣",
    "臺東縣", "澎湖縣", "金門縣", "連江縣",
]
REGION_PRESETS = {
    "全台灣": ALL_CITIES,
    "北北基桃": ["基隆市", "臺北市", "新北市", "桃園市"],
    "竹苗": ["新竹市", "新竹縣", "苗栗縣"],
    "中彰投": ["臺中市", "彰化縣", "南投縣"],
    "雲嘉南": ["雲林縣", "嘉義市", "嘉義縣", "臺南市"],
    "高屏": ["高雄市", "屏東縣"],
    "宜花東": ["宜蘭縣", "花蓮縣", "臺東縣"],
    "離島": ["澎湖縣", "金門縣", "連江縣"],
}
ALL_LEVELS = ["國小", "國中", "高中", "高職", "特教"]
ALL_TYPES = [
    ("代理", "代理教師"),
    ("代課", "代課教師"),
    ("兼課", "兼課(兼任)"),
    ("獨招", "正式(獨招)"),
]
QUICK_SUBJECTS = [
    "表藝", "視藝", "音樂", "藝能科",
    "輔導", "童軍", "家政",
    "國文", "英文", "數學", "自然", "物理", "資訊", "體育", "特教",
]

OFFICIAL_PORTALS_LIST = [
    ("國教署國中小代理代課平臺", "全國", "https://hr.k12ea.gov.tw/ptst/JobVacancy/Index"),
    ("全國教師選聘網(新版)", "全國", "https://personnel.k12ea.gov.tw/tsn/"),
    ("國北教大師培處職缺", "全國", "https://ote.ntue.edu.tw/p/412-1008-4643.php?Lang=zh-tw"),
    ("新北市教育局電子公告區(API)", "新北市", "https://esa.ntpc.edu.tw/module/elec-bulletin/module/elec-bulletin/ap/newsp"),
    ("桃園市教師甄選公告服務網", "桃園市", "https://t-job.nlps.tyc.edu.tw/"),
    ("新竹市教育網求職求才", "新竹市", "https://www.hc.edu.tw/job/"),
    ("新竹縣教育研究發展網", "新竹縣", "https://eb1.hcc.edu.tw/edu/"),
    ("臺中市教育局學校公告", "臺中市", "https://www.tc.edu.tw/page/82583804-8b2d-4768-a890-810e9a50703a"),
    ("彰化縣甄選介聘天地", "彰化縣", "https://volunteer.chc.edu.tw/boe/"),
    ("南投縣政府教育處公告", "南投縣", "https://sso.ntct.edu.tw/"),
    ("雲林縣教育網教師甄選", "雲林縣", "https://education.ylc.edu.tw/News.aspx?n=101459&sms=54450"),
    ("嘉義縣教育資訊網人事選聘", "嘉義縣", "https://www.cyc.edu.tw/modules/tadnews/index.php?ncsn=4"),
    ("嘉義市教育資訊網", "嘉義市", "https://www.cy.edu.tw/"),
    ("臺南市代課人力系統 104", "臺南市", "https://104.tn.edu.tw/Jlist.aspx"),
    ("高雄市教育局甄選公告", "高雄市", "https://employ.kh.edu.tw/"),
    ("屏東縣教育處學校公告", "屏東縣", "https://www.ptc.edu.tw/"),
    ("宜蘭縣政府教育資訊網", "宜蘭縣", "https://www.ilc.edu.tw/"),
    ("花蓮縣教育處學校公告", "花蓮縣", "https://news.hlc.edu.tw/"),
    ("臺東縣教師甄選公告網", "臺東縣", "https://exam.ttct.edu.tw/"),
    ("連江縣馬祖教育網", "連江縣", "https://www.matsu.edu.tw/"),
]


def _resolve_list_txt() -> Optional[Path]:
    for cand in (APP_DIR / "list.txt", APP_DIR.parent / "list.txt", BUNDLED_DATA_DIR.parent / "list.txt"):
        if cand.exists():
            return cand
    return None


def _open_url_external(url: str) -> None:
    url = (url or "").strip()
    if not url or not url.lower().startswith(("http://", "https://")):
        return
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["/usr/bin/open", url])
        else:
            webbrowser.open(url)
    except Exception:
        pass


def _open_folder_external(path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
        if sys.platform == "darwin":
            subprocess.Popen(["/usr/bin/open", str(path)])
        elif sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception:
        pass


def _base_tag_pool(anns: List[Announcement], school_index: SchoolIndex) -> List[Announcement]:
    q_none = SearchQuery(include_results=True, exclude_kindergarten=False)
    tagged: List[Announcement] = []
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
        reattribute_cross_school(copy, school_index)
        _, sc = classify_and_score(copy, q_none)
        tagged.append(sc)
    dedup = deduplicate_announcements(tagged)
    dedup.sort(key=lambda x: (x.is_result_notice, x.is_kindergarten, x.city, x.school_name, x.title))
    return dedup


def _sort_anns(items: List[Announcement], sort_by: str) -> List[Announcement]:
    if sort_by == "date_desc":
        return sorted(items, key=lambda a: (0 if a.published_date else 1, "" if not a.published_date else a.published_date), reverse=False)
    if sort_by == "date_asc":
        return sorted(items, key=lambda a: (0 if a.published_date else 1, a.published_date or "9999-99-99"))
    if sort_by == "confidence":
        return sorted(items, key=lambda a: (-a.confidence_score, -(1 if a.published_date else 0), -(len(a.verified_sources or [])), -a.relevance_score))
    if sort_by == "city":
        return sorted(items, key=lambda a: (a.city or "zzz", a.school_name or "zzz", a.title or ""))
    # default: score
    return sorted(items, key=lambda a: (a.is_result_notice, -a.relevance_score, -a.confidence_score, a.city, a.school_name))


def _sort_anns_fixed(items: List[Announcement], sort_by: str) -> List[Announcement]:
    if sort_by == "date_desc":
        dated = sorted([a for a in items if a.published_date], key=lambda a: (a.published_date, a.relevance_score), reverse=True)
        undated = sorted([a for a in items if not a.published_date], key=lambda a: -a.relevance_score)
        return dated + undated
    return _sort_anns(items, sort_by)


class TeacherSearchApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(f"全台灣公私立教師甄選搜尋器 {APP_VERSION}（獨立桌面版）")
        self.root.geometry("1380x900")
        self.root.minsize(1100, 720)

        self.ui_queue: "queue.Queue[Callable[[], None]]" = queue.Queue()
        self.crawl_cancel = threading.Event()
        self.pdf_cancel = threading.Event()
        self.crawl_running = False
        self.pdf_running = False
        self.pdf_mode_active = False

        # Load schools + precrawled announcements
        self.all_schools = load_schools(
            list_txt=_resolve_list_txt(),
            schools_json=BUNDLED_DATA_DIR / "schools.json",
        )
        self.school_index = SchoolIndex(self.all_schools)
        self.raw_pool: List[Announcement] = _base_tag_pool(load_precrawled_announcements(), self.school_index)
        self.pool_view: List[Announcement] = list(self.raw_pool)
        self.filtered_items: List[Announcement] = []
        self.schools_view = list(self.all_schools)
        self.portal_statuses: List[Dict[str, Any]] = [
            {"name": n, "city": c, "url": u, "status": "待執行", "count": "-", "note": "按下「開始全面爬取」即同步抓取"}
            for n, c, u in OFFICIAL_PORTALS_LIST
        ]

        self.pool_page = 0
        self.filter_page = 0
        self.school_page = 0

        self._setup_style()
        self._build_menu()
        self._build_header_and_health()
        self._build_tabs()

        self._refresh_health_cards()
        self._update_crawl_target_count()
        self._apply_pool_view(0)
        self._run_filter(0)
        self._apply_school_view(0)
        self._refresh_portals_table()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(80, self._drain_queue)

    def _setup_style(self) -> None:
        style = ttk.Style(self.root)
        themes = style.theme_names()
        if sys.platform == "darwin" and "aqua" in themes:
            style.theme_use("aqua")
            self.font_family = "PingFang TC"
        elif "clam" in themes:
            style.theme_use("clam")
            self.font_family = "Noto Sans CJK TC" if sys.platform.startswith("linux") else "Microsoft JhengHei"
        else:
            self.font_family = "Helvetica"

        f = self.font_family
        self.root.option_add("*Font", (f, 12 if sys.platform == "darwin" else 10))
        style.configure("Title.TLabel", font=(f, 17 if sys.platform == "darwin" else 14, "bold"))
        style.configure("Sub.TLabel", font=(f, 11 if sys.platform == "darwin" else 9), foreground="#475569")
        style.configure("KPIVal.TLabel", font=(f, 16 if sys.platform == "darwin" else 13, "bold"), foreground="#0284c7")
        style.configure("KPIValOk.TLabel", font=(f, 16 if sys.platform == "darwin" else 13, "bold"), foreground="#059669")
        style.configure("KPIValArts.TLabel", font=(f, 16 if sys.platform == "darwin" else 13, "bold"), foreground="#7c3aed")
        style.configure("KPILbl.TLabel", font=(f, 10 if sys.platform == "darwin" else 8), foreground="#64748b")
        style.configure("Section.TLabelframe.Label", font=(f, 12 if sys.platform == "darwin" else 10, "bold"))
        style.configure("Treeview", rowheight=26, font=(f, 11 if sys.platform == "darwin" else 9))
        style.configure("Treeview.Heading", font=(f, 11 if sys.platform == "darwin" else 9, "bold"))

    def _build_menu(self) -> None:
        menubar = tk.Menu(self.root)
        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="匯出目前篩選結果 (CSV)...", command=lambda: self._export_data("filtered", "csv"))
        file_menu.add_command(label="匯出目前篩選結果 (JSON)...", command=lambda: self._export_data("filtered", "json"))
        file_menu.add_separator()
        file_menu.add_command(label="匯出全部公告池 (CSV)...", command=lambda: self._export_data("all", "csv"))
        file_menu.add_command(label="匯出全台 3,901 校名單 (list.txt)...", command=self._export_list_txt)
        file_menu.add_separator()
        file_menu.add_command(label="開啟本機資料儲存資料夾", command=lambda: _open_folder_external(USER_DATA_DIR))
        file_menu.add_separator()
        file_menu.add_command(label="結束程式", command=self._on_close)
        menubar.add_cascade(label="檔案", menu=file_menu)

        view_menu = tk.Menu(menubar, tearoff=0)
        view_menu.add_command(label="1. 全面爬取與公告總覽", command=lambda: self.notebook.select(0))
        view_menu.add_command(label="2. 條件篩選與 PDF 檢索", command=lambda: self.notebook.select(1))
        view_menu.add_command(label="3. 全台 3,901 校官網名單", command=lambda: self.notebook.select(2))
        view_menu.add_command(label="4. 20 大官方平台狀態", command=lambda: self.notebook.select(3))
        menubar.add_cascade(label="檢視", menu=view_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="關於本軟體", command=self._show_about)
        menubar.add_cascade(label="說明", menu=help_menu)
        self.root.config(menu=menubar)

    def _build_header_and_health(self) -> None:
        top = ttk.Frame(self.root, padding=(12, 8, 12, 4))
        top.pack(fill=tk.X)

        hdr_row = ttk.Frame(top)
        hdr_row.pack(fill=tk.X)
        left = ttk.Frame(hdr_row)
        left.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Label(left, text=f"🎓 全台灣公私立教師甄選搜尋器 {APP_VERSION}（獨立原生桌面版）", style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(
            left,
            text="完全獨立執行・免瀏覽器免安裝相依庫 ｜ 20 大官方平台＋全台 3,901 校官網 ｜ 領域括號消歧＋信效度評級＋手動 PDF 檢索",
            style="Sub.TLabel",
        ).pack(anchor=tk.W, pady=(2, 0))

        self.top_status_var = tk.StringVar(value="就緒")
        ttk.Label(hdr_row, textvariable=self.top_status_var, style="Sub.TLabel").pack(side=tk.RIGHT, padx=(8, 0))

        # 6 KPI health cards
        kpi_frame = ttk.Frame(top, padding=(0, 6, 0, 2))
        kpi_frame.pack(fill=tk.X)
        self.kpi_vars: Dict[str, tk.StringVar] = {}
        cards = [
            ("cities", "涵蓋縣市／官方平台", "KPIVal.TLabel"),
            ("schools", "已覆蓋學校（3,901 校名錄）", "KPIVal.TLabel"),
            ("grade_a", "高信度 A 級公告比例", "KPIValOk.TLabel"),
            ("dated", "真實公告日期完整率", "KPIVal.TLabel"),
            ("body", "已驗證內文／附檔", "KPIVal.TLabel"),
            ("multi", "跨來源雙重驗證", "KPIValArts.TLabel"),
        ]
        for i, (key, lbl, val_style) in enumerate(cards):
            kpi_frame.columnconfigure(i, weight=1)
            card = ttk.Frame(kpi_frame, relief="groove", padding=(8, 5))
            card.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 4, 0))
            v = tk.StringVar(value="-")
            self.kpi_vars[key] = v
            ttk.Label(card, textvariable=v, style=val_style).pack(anchor=tk.W)
            ttk.Label(card, text=lbl, style="KPILbl.TLabel").pack(anchor=tk.W)

    def _build_tabs(self) -> None:
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=(4, 10))

        self.tab_pool = ttk.Frame(self.notebook, padding=8)
        self.tab_filter = ttk.Frame(self.notebook, padding=8)
        self.tab_schools = ttk.Frame(self.notebook, padding=8)
        self.tab_portals = ttk.Frame(self.notebook, padding=8)

        self.notebook.add(self.tab_pool, text="📋 1. 全面爬取與公告總覽（未篩選）")
        self.notebook.add(self.tab_filter, text="🔍 2. 條件篩選與 PDF 內文檢索")
        self.notebook.add(self.tab_schools, text="🏫 3. 全台 3,901 校官網名單")
        self.notebook.add(self.tab_portals, text="🌐 4. 官方平台狀態與系統資訊")

        self._build_tab_pool()
        self._build_tab_filter()
        self._build_tab_schools()
        self._build_tab_portals()

    # ------------------------------------------------------------------
    # TAB 1: CRAWL + UNFILTERED POOL
    # ------------------------------------------------------------------
    def _build_tab_pool(self) -> None:
        ctrl = ttk.LabelFrame(self.tab_pool, text="步驟一：全面爬取設定（可先鎖定學校級別與地區／縣市，按下按鈕即時爬取）", padding=8, style="Section.TLabelframe")
        ctrl.pack(fill=tk.X)

        # Row 1: School Levels + Target count
        r1 = ttk.Frame(ctrl)
        r1.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(r1, text="🏫 學校級別：").pack(side=tk.LEFT)
        self.crawl_level_vars: Dict[str, tk.BooleanVar] = {}
        for lvl in ALL_LEVELS:
            v = tk.BooleanVar(value=True)
            self.crawl_level_vars[lvl] = v
            ttk.Checkbutton(r1, text=lvl, variable=v, command=self._update_crawl_target_count).pack(side=tk.LEFT, padx=(4, 2))
        ttk.Button(r1, text="全選", width=5, command=lambda: self._set_all_bools(self.crawl_level_vars, True, self._update_crawl_target_count)).pack(side=tk.LEFT, padx=(8, 2))
        ttk.Button(r1, text="清除", width=5, command=lambda: self._set_all_bools(self.crawl_level_vars, False, self._update_crawl_target_count)).pack(side=tk.LEFT, padx=2)

        self.crawl_target_var = tk.StringVar(value="")
        ttk.Label(r1, textvariable=self.crawl_target_var, foreground="#0284c7", font=(self.font_family, 11 if sys.platform == "darwin" else 9, "bold")).pack(side=tk.RIGHT)

        # Row 2: Region presets
        r2 = ttk.Frame(ctrl)
        r2.pack(fill=tk.X, pady=(2, 2))
        ttk.Label(r2, text="🗺️ 地區快捷：").pack(side=tk.LEFT)
        for preset_name, cities in REGION_PRESETS.items():
            ttk.Button(r2, text=preset_name, command=lambda cs=cities: self._select_crawl_cities(cs)).pack(side=tk.LEFT, padx=2)
        ttk.Button(r2, text="全不選", command=lambda: self._select_crawl_cities([])).pack(side=tk.LEFT, padx=2)

        # Row 3: 22 City checkboxes (2 rows x 11)
        r3 = ttk.Frame(ctrl)
        r3.pack(fill=tk.X, pady=(2, 4))
        self.crawl_city_vars: Dict[str, tk.BooleanVar] = {}
        for idx, city in enumerate(ALL_CITIES):
            v = tk.BooleanVar(value=True)
            self.crawl_city_vars[city] = v
            ttk.Checkbutton(r3, text=city, variable=v, command=self._update_crawl_target_count).grid(row=idx // 11, column=idx % 11, sticky=tk.W, padx=(0, 6), pady=1)

        # Row 4: Options + Start/Stop buttons
        r4 = ttk.Frame(ctrl)
        r4.pack(fill=tk.X, pady=(4, 2))
        ttk.Label(r4, text="爬取模式：").pack(side=tk.LEFT)
        self.crawl_scope_var = tk.StringVar(value="混合模式（20 大官方平台＋所選校網）")
        ttk.Combobox(
            r4,
            textvariable=self.crawl_scope_var,
            state="readonly",
            width=30,
            values=[
                "混合模式（20 大官方平台＋所選校網）",
                "僅 20 大官方平台（極速）",
                "僅所選學校官網",
            ],
        ).pack(side=tk.LEFT, padx=(2, 8))

        ttk.Label(r4, text="校數上限(0=全掃)：").pack(side=tk.LEFT)
        self.crawl_max_schools_var = tk.StringVar(value="120")
        ttk.Entry(r4, textvariable=self.crawl_max_schools_var, width=6).pack(side=tk.LEFT, padx=(2, 8))

        ttk.Label(r4, text="內文上限(0=不限)：").pack(side=tk.LEFT)
        self.crawl_max_bodies_var = tk.StringVar(value="150")
        ttk.Entry(r4, textvariable=self.crawl_max_bodies_var, width=6).pack(side=tk.LEFT, padx=(2, 8))

        self.crawl_body_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(r4, text="深入爬詳情內文與附檔", variable=self.crawl_body_var).pack(side=tk.LEFT, padx=4)
        self.crawl_merge_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(r4, text="與現有資料庫合併去重", variable=self.crawl_merge_var).pack(side=tk.LEFT, padx=4)

        self.btn_crawl_start = ttk.Button(r4, text="🚀 開始全面爬取", command=self._start_crawl)
        self.btn_crawl_start.pack(side=tk.RIGHT, padx=(4, 0))
        self.btn_crawl_stop = ttk.Button(r4, text="⏹ 停止", command=self._stop_crawl, state=tk.DISABLED)
        self.btn_crawl_stop.pack(side=tk.RIGHT, padx=4)

        # Progress bar
        pbar_row = ttk.Frame(ctrl)
        pbar_row.pack(fill=tk.X, pady=(4, 0))
        self.crawl_pbar = ttk.Progressbar(pbar_row, mode="determinate", maximum=100)
        self.crawl_pbar.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        self.crawl_phase_var = tk.StringVar(value="目前載入內建 4,149 筆預爬資料庫，可隨時點擊「開始全面爬取」取得最新資料。")
        ttk.Label(pbar_row, textvariable=self.crawl_phase_var, style="Sub.TLabel").pack(side=tk.RIGHT)

        # Pool toolbar
        bar = ttk.Frame(self.tab_pool, padding=(0, 6, 0, 4))
        bar.pack(fill=tk.X)
        self.pool_meta_var = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self.pool_meta_var, font=(self.font_family, 11 if sys.platform == "darwin" else 9, "bold")).pack(side=tk.LEFT)

        ttk.Button(bar, text="下一頁 ➡", command=lambda: self._apply_pool_view(self.pool_page + 1)).pack(side=tk.RIGHT, padx=2)
        self.pool_page_var = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self.pool_page_var, style="Sub.TLabel").pack(side=tk.RIGHT, padx=4)
        ttk.Button(bar, text="⬅ 上一頁", command=lambda: self._apply_pool_view(max(0, self.pool_page - 1))).pack(side=tk.RIGHT, padx=2)

        self.pool_sort_var = tk.StringVar(value="公告日期 新→舊")
        cb_psort = ttk.Combobox(bar, textvariable=self.pool_sort_var, state="readonly", width=14, values=["公告日期 新→舊", "公告日期 舊→新", "信效度優先", "縣市／校名", "預設順序"])
        cb_psort.pack(side=tk.RIGHT, padx=4)
        cb_psort.bind("<<ComboboxSelected>>", lambda _e: self._apply_pool_view(0))

        self.pool_date_var = tk.StringVar(value="全部日期")
        cb_pdate = ttk.Combobox(bar, textvariable=self.pool_date_var, state="readonly", width=10, values=["全部日期", "近 3 天", "近 7 天", "近 14 天", "近 30 天", "近 90 天", "僅限有日期"])
        cb_pdate.pack(side=tk.RIGHT, padx=4)
        cb_pdate.bind("<<ComboboxSelected>>", lambda _e: self._apply_pool_view(0))

        self.pool_kw_var = tk.StringVar(value="")
        ent_pkw = ttk.Entry(bar, textvariable=self.pool_kw_var, width=20)
        ent_pkw.pack(side=tk.RIGHT, padx=4)
        ent_pkw.bind("<Return>", lambda _e: self._apply_pool_view(0))
        ttk.Button(bar, text="快搜", width=5, command=lambda: self._apply_pool_view(0)).pack(side=tk.RIGHT, padx=2)
        ttk.Label(bar, text="快搜整組：").pack(side=tk.RIGHT)

        # Split pane: Treeview + Detail panel
        pane = ttk.PanedWindow(self.tab_pool, orient=tk.VERTICAL)
        pane.pack(fill=tk.BOTH, expand=True)

        tbl_frame = ttk.Frame(pane)
        cols = ("idx", "city", "level", "school", "date", "type", "sem", "trust", "title")
        self.pool_tree = ttk.Treeview(tbl_frame, columns=cols, show="headings", selectmode="browse")
        headers = [
            ("idx", "#", 45), ("city", "縣市", 72), ("level", "級別", 65),
            ("school", "學校名稱", 170), ("date", "公告日期", 95), ("type", "類別", 78),
            ("sem", "學期", 78), ("trust", "信效度", 92), ("title", "公告標題（雙擊開啟原文）", 520),
        ]
        for cid, txt, w in headers:
            self.pool_tree.heading(cid, text=txt)
            self.pool_tree.column(cid, width=w, minwidth=40, stretch=(cid == "title"))
        ysb = ttk.Scrollbar(tbl_frame, orient=tk.VERTICAL, command=self.pool_tree.yview)
        self.pool_tree.configure(yscrollcommand=ysb.set)
        self.pool_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ysb.pack(side=tk.RIGHT, fill=tk.Y)
        self.pool_tree.bind("<<TreeviewSelect>>", lambda _e: self._on_select_row(self.pool_tree, self.pool_page_items, self.pool_detail_widgets))
        self.pool_tree.bind("<Double-1>", lambda _e: self._on_dblclick_row(self.pool_tree, self.pool_page_items))
        pane.add(tbl_frame, weight=4)

        self.pool_page_items: List[Announcement] = []
        self.pool_detail_widgets = self._build_detail_panel(pane)
        pane.add(self.pool_detail_widgets["frame"], weight=1)

    # ------------------------------------------------------------------
    # TAB 2: FILTER + MANUAL PDF SEARCH
    # ------------------------------------------------------------------
    def _build_tab_filter(self) -> None:
        top = ttk.LabelFrame(self.tab_filter, text="條件篩選（對記憶體公告池毫秒級即時篩選，免重新爬取）", padding=8, style="Section.TLabelframe")
        top.pack(fill=tk.X)

        # Row 1: Levels + Types + Semester
        r1 = ttk.Frame(top)
        r1.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(r1, text="1.級別：").pack(side=tk.LEFT)
        self.flt_level_vars: Dict[str, tk.BooleanVar] = {}
        for lvl in ALL_LEVELS:
            v = tk.BooleanVar(value=True)
            self.flt_level_vars[lvl] = v
            ttk.Checkbutton(r1, text=lvl, variable=v, command=lambda: self._run_filter(0)).pack(side=tk.LEFT, padx=2)

        ttk.Separator(r1, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8)
        ttk.Label(r1, text="2.教職類別：").pack(side=tk.LEFT)
        self.flt_type_vars: Dict[str, tk.BooleanVar] = {}
        for val, lbl in ALL_TYPES:
            v = tk.BooleanVar(value=True)
            self.flt_type_vars[val] = v
            ttk.Checkbutton(r1, text=lbl, variable=v, command=lambda: self._run_filter(0)).pack(side=tk.LEFT, padx=2)

        ttk.Separator(r1, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8)
        ttk.Label(r1, text="3.學期：").pack(side=tk.LEFT)
        self.flt_sem_var = tk.StringVar(value="115-2")
        ent_sem = ttk.Entry(r1, textvariable=self.flt_sem_var, width=9)
        ent_sem.pack(side=tk.LEFT, padx=2)
        ent_sem.bind("<Return>", lambda _e: self._run_filter(0))
        self.flt_strict_sem = tk.BooleanVar(value=False)
        ttk.Checkbutton(r1, text="嚴格學期", variable=self.flt_strict_sem, command=lambda: self._run_filter(0)).pack(side=tk.LEFT, padx=4)

        # Row 2: Subject input + quick buttons
        r2 = ttk.Frame(top)
        r2.pack(fill=tk.X, pady=(2, 4))
        ttk.Label(r2, text="4.科別：").pack(side=tk.LEFT)
        self.flt_subj_var = tk.StringVar(value="")
        ent_subj = ttk.Entry(r2, textvariable=self.flt_subj_var, width=22)
        ent_subj.pack(side=tk.LEFT, padx=(2, 6))
        ent_subj.bind("<Return>", lambda _e: self._run_filter(0))
        for subj in QUICK_SUBJECTS:
            ttk.Button(r2, text=subj, width=4 if len(subj) <= 2 else 5, command=lambda s=subj: self._set_subject(s)).pack(side=tk.LEFT, padx=1)
        ttk.Button(r2, text="清", width=3, command=lambda: self._set_subject("")).pack(side=tk.LEFT, padx=(2, 0))

        # Row 3: City, Ownership, Keyword, Date range
        r3 = ttk.Frame(top)
        r3.pack(fill=tk.X, pady=(2, 4))
        ttk.Label(r3, text="5.縣市：").pack(side=tk.LEFT)
        self.flt_city_var = tk.StringVar(value="全台灣")
        cb_city = ttk.Combobox(r3, textvariable=self.flt_city_var, state="readonly", width=9, values=["全台灣"] + ALL_CITIES)
        cb_city.pack(side=tk.LEFT, padx=(2, 8))
        cb_city.bind("<<ComboboxSelected>>", lambda _e: self._run_filter(0))

        ttk.Label(r3, text="公私立：").pack(side=tk.LEFT)
        self.flt_own_var = tk.StringVar(value="全部")
        cb_own = ttk.Combobox(r3, textvariable=self.flt_own_var, state="readonly", width=6, values=["全部", "公立", "私立"])
        cb_own.pack(side=tk.LEFT, padx=(2, 8))
        cb_own.bind("<<ComboboxSelected>>", lambda _e: self._run_filter(0))

        ttk.Label(r3, text="關鍵字：").pack(side=tk.LEFT)
        self.flt_kw_var = tk.StringVar(value="")
        ent_kw = ttk.Entry(r3, textvariable=self.flt_kw_var, width=16)
        ent_kw.pack(side=tk.LEFT, padx=(2, 8))
        ent_kw.bind("<Return>", lambda _e: self._run_filter(0))

        ttk.Label(r3, text="📅 日期(YYYY-MM-DD)：").pack(side=tk.LEFT)
        self.flt_dfrom_var = tk.StringVar(value="")
        ttk.Entry(r3, textvariable=self.flt_dfrom_var, width=10).pack(side=tk.LEFT, padx=2)
        ttk.Label(r3, text="~").pack(side=tk.LEFT)
        self.flt_dto_var = tk.StringVar(value="")
        ttk.Entry(r3, textvariable=self.flt_dto_var, width=10).pack(side=tk.LEFT, padx=2)
        ttk.Button(r3, text="近7天", width=5, command=lambda: self._set_date_preset(7)).pack(side=tk.LEFT, padx=2)
        ttk.Button(r3, text="近30天", width=6, command=lambda: self._set_date_preset(30)).pack(side=tk.LEFT, padx=2)
        ttk.Button(r3, text="清日期", width=6, command=lambda: self._set_date_preset(0)).pack(side=tk.LEFT, padx=2)
        self.flt_only_dated = tk.BooleanVar(value=False)
        ttk.Checkbutton(r3, text="僅限有日期", variable=self.flt_only_dated, command=lambda: self._run_filter(0)).pack(side=tk.LEFT, padx=4)

        # Row 4: Confidence, Archive, Results, Kinder, Sort, Apply, Export
        r4 = ttk.Frame(top)
        r4.pack(fill=tk.X, pady=(2, 0))
        ttk.Label(r4, text="🛡️ 信效度：").pack(side=tk.LEFT)
        self.flt_conf_var = tk.StringVar(value="不限（A+B+C）")
        cb_conf = ttk.Combobox(r4, textvariable=self.flt_conf_var, state="readonly", width=16, values=["不限（A+B+C）", "中高以上（A+B 級）", "僅高信度（A 級≥80）"])
        cb_conf.pack(side=tk.LEFT, padx=(2, 8))
        cb_conf.bind("<<ComboboxSelected>>", lambda _e: self._run_filter(0))

        self.flt_exc_arch = tk.BooleanVar(value=True)
        ttk.Checkbutton(r4, text="排除過期歷史(2024前)", variable=self.flt_exc_arch, command=lambda: self._run_filter(0)).pack(side=tk.LEFT, padx=3)
        self.flt_inc_res = tk.BooleanVar(value=False)
        ttk.Checkbutton(r4, text="含放榜/錄取", variable=self.flt_inc_res, command=lambda: self._run_filter(0)).pack(side=tk.LEFT, padx=3)
        self.flt_exc_kinder = tk.BooleanVar(value=True)
        ttk.Checkbutton(r4, text="排除純附幼", variable=self.flt_exc_kinder, command=lambda: self._run_filter(0)).pack(side=tk.LEFT, padx=3)

        ttk.Label(r4, text="排序：").pack(side=tk.LEFT, padx=(8, 2))
        self.flt_sort_var = tk.StringVar(value="綜合相關度")
        cb_sort = ttk.Combobox(r4, textvariable=self.flt_sort_var, state="readonly", width=14, values=["綜合相關度", "信效度優先", "公告日期 新→舊", "公告日期 舊→新", "縣市／校名"])
        cb_sort.pack(side=tk.LEFT, padx=2)
        cb_sort.bind("<<ComboboxSelected>>", lambda _e: self._run_filter(0))

        ttk.Button(r4, text="🔍 立即篩選", command=lambda: self._run_filter(0)).pack(side=tk.RIGHT, padx=(4, 0))
        ttk.Button(r4, text="📥 匯出 CSV", command=lambda: self._export_data("filtered", "csv")).pack(side=tk.RIGHT, padx=4)

        # Manual Post-Filter PDF Search Bar
        pdf_box = ttk.LabelFrame(self.tab_filter, text="📑 篩選後手動啟動 PDF 簡章內文檢索（預設關閉以保持秒查；針對目前條件命中的公告再深挖 PDF 附件）", padding=6)
        pdf_box.pack(fill=tk.X, pady=(6, 0))
        pr = ttk.Frame(pdf_box)
        pr.pack(fill=tk.X)
        ttk.Label(pr, text="PDF 額外檢索科別／字詞（可留空沿用上方條件）：").pack(side=tk.LEFT)
        self.pdf_q_var = tk.StringVar(value="")
        ttk.Entry(pr, textvariable=self.pdf_q_var, width=22).pack(side=tk.LEFT, padx=4)
        ttk.Label(pr, text="最多補爬篇數：").pack(side=tk.LEFT, padx=(6, 2))
        self.pdf_max_var = tk.StringVar(value="60")
        ttk.Entry(pr, textvariable=self.pdf_max_var, width=5).pack(side=tk.LEFT, padx=2)

        self.btn_pdf_start = ttk.Button(pr, text="📑 手動啟動 PDF 內文檢索", command=self._start_pdf_search)
        self.btn_pdf_start.pack(side=tk.LEFT, padx=(8, 4))
        self.btn_pdf_stop = ttk.Button(pr, text="⏹ 停止", command=self._stop_pdf_search, state=tk.DISABLED)
        self.btn_pdf_stop.pack(side=tk.LEFT, padx=2)
        self.btn_pdf_clear = ttk.Button(pr, text="✖ 關閉 PDF 模式", command=self._clear_pdf_mode, state=tk.DISABLED)
        self.btn_pdf_clear.pack(side=tk.LEFT, padx=2)

        self.pdf_pbar = ttk.Progressbar(pr, mode="determinate", maximum=100, length=150)
        self.pdf_pbar.pack(side=tk.RIGHT, padx=(6, 0))
        self.pdf_status_var = tk.StringVar(value="未啟用")
        ttk.Label(pr, textvariable=self.pdf_status_var, foreground="#7c3aed").pack(side=tk.RIGHT, padx=4)

        # Result toolbar
        rbar = ttk.Frame(self.tab_filter, padding=(0, 6, 0, 4))
        rbar.pack(fill=tk.X)
        self.flt_meta_var = tk.StringVar(value="")
        ttk.Label(rbar, textvariable=self.flt_meta_var, font=(self.font_family, 11 if sys.platform == "darwin" else 9, "bold")).pack(side=tk.LEFT)
        ttk.Button(rbar, text="下一頁 ➡", command=lambda: self._render_filter_page(self.filter_page + 1)).pack(side=tk.RIGHT, padx=2)
        self.flt_page_var = tk.StringVar(value="")
        ttk.Label(rbar, textvariable=self.flt_page_var, style="Sub.TLabel").pack(side=tk.RIGHT, padx=4)
        ttk.Button(rbar, text="⬅ 上一頁", command=lambda: self._render_filter_page(max(0, self.filter_page - 1))).pack(side=tk.RIGHT, padx=2)

        # Split pane: Results Treeview + Detail panel
        pane = ttk.PanedWindow(self.tab_filter, orient=tk.VERTICAL)
        pane.pack(fill=tk.BOTH, expand=True)

        tbl_frame = ttk.Frame(pane)
        cols = ("idx", "city", "level", "school", "date", "type", "sem", "trust", "subj", "title", "flags")
        self.flt_tree = ttk.Treeview(tbl_frame, columns=cols, show="headings", selectmode="browse")
        headers = [
            ("idx", "#", 40), ("city", "縣市", 66), ("level", "級別", 56),
            ("school", "學校名稱", 150), ("date", "公告日期", 90), ("type", "類別", 70),
            ("sem", "學期", 70), ("trust", "信效度", 86), ("subj", "命中科別", 85),
            ("title", "公告標題（雙擊開啟原文）", 410), ("flags", "內文/附檔", 95),
        ]
        for cid, txt, w in headers:
            self.flt_tree.heading(cid, text=txt)
            self.flt_tree.column(cid, width=w, minwidth=36, stretch=(cid == "title"))
        ysb = ttk.Scrollbar(tbl_frame, orient=tk.VERTICAL, command=self.flt_tree.yview)
        self.flt_tree.configure(yscrollcommand=ysb.set)
        self.flt_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ysb.pack(side=tk.RIGHT, fill=tk.Y)
        self.flt_tree.bind("<<TreeviewSelect>>", lambda _e: self._on_select_row(self.flt_tree, self.flt_page_items, self.flt_detail_widgets))
        self.flt_tree.bind("<Double-1>", lambda _e: self._on_dblclick_row(self.flt_tree, self.flt_page_items))
        pane.add(tbl_frame, weight=4)

        self.flt_page_items: List[Announcement] = []
        self.flt_detail_widgets = self._build_detail_panel(pane)
        pane.add(self.flt_detail_widgets["frame"], weight=2)

    def _build_detail_panel(self, parent) -> Dict[str, Any]:
        box = ttk.LabelFrame(parent, text="📄 選取公告詳情（內文／PDF 命中摘錄、原文網址、學校官網與附加檔案）", padding=8)
        title_var = tk.StringVar(value="請點選上方任一則公告檢視完整內文摘錄、原文連結與簡章附檔。")
        ttk.Label(box, textvariable=title_var, font=(self.font_family, 12 if sys.platform == "darwin" else 10, "bold"), wraplength=1260).pack(anchor=tk.W)

        meta_var = tk.StringVar(value="")
        ttk.Label(box, textvariable=meta_var, style="Sub.TLabel").pack(anchor=tk.W, pady=(2, 4))

        excerpt_txt = tk.Text(box, height=3, wrap=tk.WORD, relief="flat", bg="#f1f5f9", fg="#0f172a", padx=6, pady=4)
        excerpt_txt.pack(fill=tk.X, pady=(0, 6))
        excerpt_txt.configure(state=tk.DISABLED)

        btn_row = ttk.Frame(box)
        btn_row.pack(fill=tk.X)
        cur_holder: Dict[str, Optional[Announcement]] = {"ann": None}

        btn_open_url = ttk.Button(btn_row, text="📄 開啟公告內文網址", state=tk.DISABLED, command=lambda: cur_holder["ann"] and _open_url_external(cur_holder["ann"].url))
        btn_open_url.pack(side=tk.LEFT, padx=(0, 6))
        btn_open_school = ttk.Button(btn_row, text="🏫 開啟學校官網", state=tk.DISABLED, command=lambda: cur_holder["ann"] and _open_url_external(cur_holder["ann"].school_url))
        btn_open_school.pack(side=tk.LEFT, padx=(0, 6))
        btn_copy_url = ttk.Button(btn_row, text="📋 複製公告網址", state=tk.DISABLED, command=lambda: self._copy_ann_url(cur_holder["ann"]))
        btn_copy_url.pack(side=tk.LEFT, padx=(0, 10))

        att_frame = ttk.Frame(btn_row)
        att_frame.pack(side=tk.LEFT, fill=tk.X, expand=True)

        return {
            "frame": box,
            "title_var": title_var,
            "meta_var": meta_var,
            "excerpt_txt": excerpt_txt,
            "btn_open_url": btn_open_url,
            "btn_open_school": btn_open_school,
            "btn_copy_url": btn_copy_url,
            "att_frame": att_frame,
            "holder": cur_holder,
        }

    # ------------------------------------------------------------------
    # TAB 3: 3,901 SCHOOLS DIRECTORY
    # ------------------------------------------------------------------
    def _build_tab_schools(self) -> None:
        bar = ttk.Frame(self.tab_schools, padding=(0, 0, 0, 6))
        bar.pack(fill=tk.X)
        ttk.Label(bar, text="縣市：").pack(side=tk.LEFT)
        self.sch_city_var = tk.StringVar(value="全部")
        cb1 = ttk.Combobox(bar, textvariable=self.sch_city_var, state="readonly", width=9, values=["全部"] + ALL_CITIES)
        cb1.pack(side=tk.LEFT, padx=4)
        cb1.bind("<<ComboboxSelected>>", lambda _e: self._apply_school_view(0))

        ttk.Label(bar, text="級別：").pack(side=tk.LEFT)
        self.sch_lvl_var = tk.StringVar(value="全部")
        cb2 = ttk.Combobox(bar, textvariable=self.sch_lvl_var, state="readonly", width=7, values=["全部"] + ALL_LEVELS)
        cb2.pack(side=tk.LEFT, padx=4)
        cb2.bind("<<ComboboxSelected>>", lambda _e: self._apply_school_view(0))

        ttk.Label(bar, text="公私立：").pack(side=tk.LEFT)
        self.sch_own_var = tk.StringVar(value="全部")
        cb3 = ttk.Combobox(bar, textvariable=self.sch_own_var, state="readonly", width=6, values=["全部", "公立", "私立"])
        cb3.pack(side=tk.LEFT, padx=4)
        cb3.bind("<<ComboboxSelected>>", lambda _e: self._apply_school_view(0))

        ttk.Label(bar, text="校名／代碼：").pack(side=tk.LEFT, padx=(6, 2))
        self.sch_q_var = tk.StringVar(value="")
        ent = ttk.Entry(bar, textvariable=self.sch_q_var, width=20)
        ent.pack(side=tk.LEFT, padx=2)
        ent.bind("<Return>", lambda _e: self._apply_school_view(0))
        ttk.Button(bar, text="搜尋", command=lambda: self._apply_school_view(0)).pack(side=tk.LEFT, padx=4)

        ttk.Button(bar, text="📥 匯出 list.txt", command=self._export_list_txt).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(bar, text="下一頁 ➡", command=lambda: self._apply_school_view(self.school_page + 1)).pack(side=tk.RIGHT, padx=2)
        self.sch_page_var = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self.sch_page_var, style="Sub.TLabel").pack(side=tk.RIGHT, padx=4)
        ttk.Button(bar, text="⬅ 上一頁", command=lambda: self._apply_school_view(max(0, self.school_page - 1))).pack(side=tk.RIGHT, padx=2)

        cols = ("code", "city", "level", "own", "name", "url")
        self.sch_tree = ttk.Treeview(self.tab_schools, columns=cols, show="headings", selectmode="browse")
        for cid, txt, w in [
            ("code", "學校代碼", 85), ("city", "縣市", 80), ("level", "級別", 80),
            ("own", "公私立", 65), ("name", "學校名稱", 260), ("url", "官方網站網址（雙擊開啟）", 520),
        ]:
            self.sch_tree.heading(cid, text=txt)
            self.sch_tree.column(cid, width=w, stretch=(cid == "url"))
        ysb = ttk.Scrollbar(self.tab_schools, orient=tk.VERTICAL, command=self.sch_tree.yview)
        self.sch_tree.configure(yscrollcommand=ysb.set)
        self.sch_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ysb.pack(side=tk.RIGHT, fill=tk.Y)
        self.sch_tree.bind("<Double-1>", self._on_dblclick_school)
        self.sch_page_items = []

    # ------------------------------------------------------------------
    # TAB 4: PORTALS & SYSTEM INFO
    # ------------------------------------------------------------------
    def _build_tab_portals(self) -> None:
        info = ttk.LabelFrame(self.tab_portals, text="本機獨立執行環境與資料路徑", padding=8, style="Section.TLabelframe")
        info.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(info, text=f"Python 執行環境：{sys.executable} (Python {sys.version.split()[0]} / Tk {tk.TkVersion})").pack(anchor=tk.W)
        ttk.Label(info, text=f"可寫資料儲存夾：{USER_DATA_DIR}").pack(anchor=tk.W, pady=(2, 4))
        b_row = ttk.Frame(info)
        b_row.pack(anchor=tk.W)
        ttk.Button(b_row, text="📂 在 Finder／檔案總管開啟資料夾", command=lambda: _open_folder_external(USER_DATA_DIR)).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(b_row, text="🔄 重新載入資料庫", command=self._reload_from_disk).pack(side=tk.LEFT)

        pbox = ttk.LabelFrame(self.tab_portals, text="支援之 20 大官方教師甄選入口網（雙擊可開啟官網）", padding=8, style="Section.TLabelframe")
        pbox.pack(fill=tk.BOTH, expand=True)
        cols = ("name", "city", "status", "count", "url", "note")
        self.portal_tree = ttk.Treeview(pbox, columns=cols, show="headings", selectmode="browse")
        for cid, txt, w in [
            ("name", "官方平台名稱", 220), ("city", "涵蓋地區", 80), ("status", "狀態", 110),
            ("count", "擷取筆數", 75), ("url", "官方網址", 360), ("note", "說明", 280),
        ]:
            self.portal_tree.heading(cid, text=txt)
            self.portal_tree.column(cid, width=w, stretch=(cid == "note"))
        ysb = ttk.Scrollbar(pbox, orient=tk.VERTICAL, command=self.portal_tree.yview)
        self.portal_tree.configure(yscrollcommand=ysb.set)
        self.portal_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ysb.pack(side=tk.RIGHT, fill=tk.Y)
        self.portal_tree.bind("<Double-1>", self._on_dblclick_portal)

    # ------------------------------------------------------------------
    # HELPERS & UI UPDATES
    # ------------------------------------------------------------------
    def _set_all_bools(self, mapping: Dict[str, tk.BooleanVar], val: bool, cb: Callable[[], None]) -> None:
        for v in mapping.values():
            v.set(val)
        cb()

    def _select_crawl_cities(self, cities: List[str]) -> None:
        cset = set(cities)
        for c, v in self.crawl_city_vars.items():
            v.set(c in cset)
        self._update_crawl_target_count()

    def _update_crawl_target_count(self) -> None:
        lvls = [k for k, v in self.crawl_level_vars.items() if v.get()]
        cities = [k for k, v in self.crawl_city_vars.items() if v.get()]
        if not lvls or not cities:
            self.crawl_target_var.set("🎯 目標校數：0 / 3,901 校（請至少勾選 1 個級別與 1 個縣市）")
            return
        matched = filter_schools(
            self.all_schools,
            levels=lvls if len(lvls) < len(ALL_LEVELS) else [],
            cities=cities if len(cities) < len(ALL_CITIES) else [],
        )
        self.crawl_target_var.set(f"🎯 目標校數：{len(matched):,} / {len(self.all_schools):,} 校（{len(cities)} 縣市・{len(lvls)} 級別）")

    def _refresh_health_cards(self) -> None:
        tot = len(self.raw_pool)
        valid_cities = {s.city for s in self.all_schools}
        cov_cities = len({a.city for a in self.raw_pool if a.city in valid_cities})
        cov_schools = len({(a.city, a.school_name) for a in self.raw_pool if a.school_name})
        grade_a = sum(1 for a in self.raw_pool if a.confidence_grade == "A")
        dated = sum(1 for a in self.raw_pool if a.published_date)
        bodies = sum(1 for a in self.raw_pool if (a.body_text or "").strip())
        atts = sum(1 for a in self.raw_pool if a.attachment_urls)
        multi = sum(1 for a in self.raw_pool if len(a.verified_sources or []) >= 2)

        self.kpi_vars["cities"].set(f"{cov_cities} / 22 縣市・20 平台")
        self.kpi_vars["schools"].set(f"{cov_schools:,} / {len(self.all_schools):,} 校")
        pct_a = round(grade_a * 100 / tot, 1) if tot else 0.0
        pct_d = round(dated * 100 / tot, 1) if tot else 0.0
        self.kpi_vars["grade_a"].set(f"{pct_a}% ({grade_a:,} 筆)")
        self.kpi_vars["dated"].set(f"{pct_d}% ({dated:,} 筆)")
        self.kpi_vars["body"].set(f"{bodies:,} 內文 / {atts:,} 附檔")
        self.kpi_vars["multi"].set(f"{multi:,} 筆雙重確認")
        self.top_status_var.set(f"資料庫：{tot:,} 筆公告 ｜ {len(self.all_schools):,} 校")

    def _trust_text(self, a: Announcement) -> str:
        g = a.confidence_grade or "B"
        sc = a.confidence_score or 0
        icon = "🛡️" if g == "A" else ("✓" if g == "B" else "⚠")
        extra = f"×{len(a.verified_sources)}" if len(a.verified_sources or []) >= 2 else ""
        return f"{icon} {g}級 {sc}分{extra}"

    def _apply_pool_view(self, page: int) -> None:
        kw = self.pool_kw_var.get().strip().lower()
        dr = self.pool_date_var.get()
        sort_lbl = self.pool_sort_var.get()
        days_map = {"近 3 天": 3, "近 7 天": 7, "近 14 天": 14, "近 30 天": 30, "近 90 天": 90}
        cutoff = ""
        if dr in days_map:
            cutoff = (_dt.date.today() - _dt.timedelta(days=days_map[dr])).isoformat()

        items = []
        for a in self.raw_pool:
            if kw and kw not in f"{a.city} {a.school_name} {a.title}".lower():
                continue
            if dr == "僅限有日期" and not a.published_date:
                continue
            if cutoff and (not a.published_date or a.published_date < cutoff):
                continue
            items.append(a)

        sort_map = {
            "公告日期 新→舊": "date_desc",
            "公告日期 舊→新": "date_asc",
            "信效度優先": "confidence",
            "縣市／校名": "city",
            "預設順序": "default",
        }
        sm = sort_map.get(sort_lbl, "default")
        if sm != "default":
            items = _sort_anns_fixed(items, sm)

        self.pool_view = items
        max_page = max(0, (len(items) - 1) // PAGE_SIZE) if items else 0
        self.pool_page = max(0, min(page, max_page))
        start = self.pool_page * PAGE_SIZE
        self.pool_page_items = items[start : start + PAGE_SIZE]

        self.pool_meta_var.set(f"整組公告名單：顯示 {len(items):,} 筆（全庫共 {len(self.raw_pool):,} 筆）")
        self.pool_page_var.set(
            f"第 {start + 1}–{start + len(self.pool_page_items)} 筆 / 共 {len(items):,} 筆" if items else "0 筆"
        )
        self.pool_tree.delete(*self.pool_tree.get_children())
        for i, a in enumerate(self.pool_page_items):
            self.pool_tree.insert(
                "",
                tk.END,
                iid=str(i),
                values=(
                    start + i + 1,
                    a.city or "-",
                    "/".join(a.levels) or "-",
                    a.school_name or "(詳公告)",
                    a.published_date or "未標日期",
                    "/".join(a.recruit_types) or "-",
                    ",".join(a.semesters[:2]) or "-",
                    self._trust_text(a),
                    a.title,
                ),
            )

    def _set_subject(self, subj: str) -> None:
        self.flt_subj_var.set(subj)
        self._run_filter(0)

    def _set_date_preset(self, days: int) -> None:
        if days <= 0:
            self.flt_dfrom_var.set("")
            self.flt_dto_var.set("")
        else:
            today = _dt.date.today()
            self.flt_dfrom_var.set((today - _dt.timedelta(days=days)).isoformat())
            self.flt_dto_var.set(today.isoformat())
        self._run_filter(0)

    def _build_search_query(self, search_pdf: bool = False, extra_pdf_query: str = "") -> SearchQuery:
        lvls = [k for k, v in self.flt_level_vars.items() if v.get()]
        types = [k for k, v in self.flt_type_vars.items() if v.get()]
        subjs = [x for x in self.flt_subj_var.get().replace("，", " ").replace(",", " ").replace("、", " ").split() if x]
        kws = [x for x in self.flt_kw_var.get().split() if x]
        if search_pdf and extra_pdf_query.strip():
            for tok in extra_pdf_query.replace("，", " ").replace(",", " ").replace("、", " ").split():
                if tok in SUBJECT_SYNONYMS and tok not in subjs:
                    subjs.append(tok)
                elif tok not in kws:
                    kws.append(tok)
        city = self.flt_city_var.get()
        conf_lbl = self.flt_conf_var.get()
        min_conf = "A" if "僅高信度" in conf_lbl else ("B" if "中高以上" in conf_lbl else "")
        return SearchQuery(
            levels=lvls if len(lvls) < len(ALL_LEVELS) else [],
            recruit_types=types if len(types) < len(ALL_TYPES) else [],
            semester=self.flt_sem_var.get().strip(),
            strict_semester=self.flt_strict_sem.get(),
            subjects=subjs,
            cities=[] if city in ("", "全台灣") else [city],
            ownership=self.flt_own_var.get(),
            keywords=kws,
            include_results=self.flt_inc_res.get(),
            exclude_kindergarten=self.flt_exc_kinder.get(),
            search_pdf=search_pdf,
            date_from=self.flt_dfrom_var.get().strip(),
            date_to=self.flt_dto_var.get().strip(),
            only_with_date=self.flt_only_dated.get(),
            min_confidence=min_conf,
            exclude_archive=self.flt_exc_arch.get(),
        )

    def _run_filter(self, page: int, use_pdf: bool = False) -> None:
        t0 = time.perf_counter()
        if not use_pdf and self.pdf_mode_active:
            self.pdf_mode_active = False
            self.btn_pdf_clear.configure(state=tk.DISABLED)
            self.pdf_status_var.set("未啟用")

        q = self._build_search_query(search_pdf=use_pdf, extra_pdf_query=self.pdf_q_var.get() if use_pdf else "")
        matched: List[Announcement] = []
        for a in self.raw_pool:
            copy = Announcement.from_dict(a.to_dict())
            ok, sc = classify_and_score(copy, q)
            if ok:
                matched.append(sc)

        sort_map = {
            "綜合相關度": "score",
            "信效度優先": "confidence",
            "公告日期 新→舊": "date_desc",
            "公告日期 舊→新": "date_asc",
            "縣市／校名": "city",
        }
        self.filtered_items = _sort_anns_fixed(matched, sort_map.get(self.flt_sort_var.get(), "score"))
        ms = (time.perf_counter() - t0) * 1000.0
        mode_lbl = "📑 PDF 內文檢索已啟用" if use_pdf else "一般條件篩選（含領域括號消歧）"
        self.flt_meta_var.set(f"{mode_lbl}：找到 {len(self.filtered_items):,} 筆符合公告（耗時 {ms:.1f} ms）")
        self._render_filter_page(page)

    def _render_filter_page(self, page: int) -> None:
        items = self.filtered_items
        max_page = max(0, (len(items) - 1) // PAGE_SIZE) if items else 0
        self.filter_page = max(0, min(page, max_page))
        start = self.filter_page * PAGE_SIZE
        self.flt_page_items = items[start : start + PAGE_SIZE]
        self.flt_page_var.set(
            f"第 {start + 1}–{start + len(self.flt_page_items)} 筆 / 共 {len(items):,} 筆" if items else "0 筆"
        )
        self.flt_tree.delete(*self.flt_tree.get_children())
        for i, a in enumerate(self.flt_page_items):
            flags = []
            if a.body_fetched and (a.body_text or "").strip():
                flags.append("📄內文")
            if a.pdf_fetched and (a.pdf_text or "").strip():
                flags.append("📑PDF")
            if a.attachment_urls:
                flags.append(f"📎{len(a.attachment_urls)}")
            sem_disp = ",".join(a.semesters[:2]) + (" ★" if a.semester_match_mode == "exact" else "")
            self.flt_tree.insert(
                "",
                tk.END,
                iid=str(i),
                values=(
                    start + i + 1,
                    a.city or "-",
                    "/".join(a.levels) or "-",
                    a.school_name or "(詳公告)",
                    a.published_date or "未標日期",
                    "/".join(a.recruit_types) or "-",
                    sem_disp or "-",
                    self._trust_text(a),
                    "、".join(a.subjects_matched) or "-",
                    a.title,
                    " ".join(flags) or "-",
                ),
            )

    def _on_select_row(self, tree: ttk.Treeview, page_items: List[Announcement], dw: Dict[str, Any]) -> None:
        sel = tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if idx < 0 or idx >= len(page_items):
            return
        a = page_items[idx]
        dw["holder"]["ann"] = a
        dw["title_var"].set(a.title)
        srcs = " / ".join(a.verified_sources or [a.cms_detected or "官方來源"])
        dw["meta_var"].set(
            f"{a.city or '未標縣市'} {'/'.join(a.levels)} ({a.ownership or '公私立未標'}) ｜ {a.school_name or '(詳公告)'} ｜ "
            f"公告日：{a.published_date or '未標'} ｜ {self._trust_text(a)} ｜ 來源：{srcs}"
            + (f" ｜ 命中科別：{'、'.join(a.subjects_matched)}" if a.subjects_matched else "")
        )
        excerpt = a.matched_excerpt or (a.body_text or "")[:360] or (a.snippet or "")[:300] or "（尚未擷取詳情內文，可直接點擊下方按鈕開啟公告原網址或執行 PDF 檢索）"
        txt: tk.Text = dw["excerpt_txt"]
        txt.configure(state=tk.NORMAL)
        txt.delete("1.0", tk.END)
        txt.insert("1.0", excerpt)
        txt.configure(state=tk.DISABLED)

        dw["btn_open_url"].configure(state=tk.NORMAL if a.url else tk.DISABLED)
        dw["btn_open_school"].configure(state=tk.NORMAL if a.school_url else tk.DISABLED)
        dw["btn_copy_url"].configure(state=tk.NORMAL if a.url else tk.DISABLED)

        att_frame: ttk.Frame = dw["att_frame"]
        for child in att_frame.winfo_children():
            child.destroy()
        for att in (a.attachment_urls or [])[:5]:
            if isinstance(att, dict) and att.get("url"):
                nm = str(att.get("name") or "附檔")[:18]
                u = str(att["url"])
                ttk.Button(att_frame, text=f"📎 {nm}", command=lambda url=u: _open_url_external(url)).pack(side=tk.LEFT, padx=2)

    def _on_dblclick_row(self, tree: ttk.Treeview, page_items: List[Announcement]) -> None:
        sel = tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(page_items):
            _open_url_external(page_items[idx].url)

    def _copy_ann_url(self, a: Optional[Announcement]) -> None:
        if not a or not a.url:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(a.url)
        self.top_status_var.set("已複製公告網址到剪貼簿")

    def _apply_school_view(self, page: int) -> None:
        city = self.sch_city_var.get()
        lvl = self.sch_lvl_var.get()
        own = self.sch_own_var.get()
        q = self.sch_q_var.get().strip().lower()
        res = []
        for s in self.all_schools:
            if city != "全部" and s.city != city:
                continue
            if lvl != "全部" and lvl not in s.levels:
                continue
            if own != "全部" and s.ownership != own:
                continue
            if q and q not in f"{s.code} {s.name} {s.city} {s.url}".lower():
                continue
            res.append(s)
        self.schools_view = res
        max_page = max(0, (len(res) - 1) // PAGE_SIZE) if res else 0
        self.school_page = max(0, min(page, max_page))
        start = self.school_page * PAGE_SIZE
        self.sch_page_items = res[start : start + PAGE_SIZE]
        self.sch_page_var.set(f"第 {start + 1}–{start + len(self.sch_page_items)} 校 / 共 {len(res):,} 校" if res else "0 校")
        self.sch_tree.delete(*self.sch_tree.get_children())
        for i, s in enumerate(self.sch_page_items):
            self.sch_tree.insert("", tk.END, iid=str(i), values=(s.code, s.city, "/".join(s.levels), s.ownership, s.name, s.url))

    def _on_dblclick_school(self, _e) -> None:
        sel = self.sch_tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self.sch_page_items):
            _open_url_external(self.sch_page_items[idx].url)

    def _refresh_portals_table(self) -> None:
        self.portal_tree.delete(*self.portal_tree.get_children())
        for i, p in enumerate(self.portal_statuses):
            self.portal_tree.insert("", tk.END, iid=str(i), values=(p["name"], p["city"], p["status"], p["count"], p["url"], p["note"]))

    def _on_dblclick_portal(self, _e) -> None:
        sel = self.portal_tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self.portal_statuses):
            _open_url_external(self.portal_statuses[idx]["url"])

    # ------------------------------------------------------------------
    # BACKGROUND CRAWL WORKER (NO BROWSER / IN-PROCESS ASYNCIO)
    # ------------------------------------------------------------------
    def _start_crawl(self) -> None:
        if self.crawl_running:
            return
        lvls = [k for k, v in self.crawl_level_vars.items() if v.get()]
        cities = [k for k, v in self.crawl_city_vars.items() if v.get()]
        scope_lbl = self.crawl_scope_var.get()
        scope = "portal" if "僅 20 大" in scope_lbl else ("schools" if "僅所選學校" in scope_lbl else "hybrid")
        if scope != "portal" and (not lvls or not cities):
            messagebox.showwarning("請選擇範圍", "請至少勾選 1 個學校級別與 1 個地區縣市。")
            return
        try:
            max_schools = max(0, int(self.crawl_max_schools_var.get().strip() or "0"))
            max_bodies = max(0, int(self.crawl_max_bodies_var.get().strip() or "150"))
        except ValueError:
            messagebox.showwarning("數字格式錯誤", "校數上限與內文上限請輸入整數（0 代表不限）。")
            return

        self.crawl_running = True
        self.crawl_cancel.clear()
        self.btn_crawl_start.configure(state=tk.DISABLED)
        self.btn_crawl_stop.configure(state=tk.NORMAL)
        self.crawl_pbar["value"] = 0
        self.crawl_phase_var.set("啟動中：準備抓取官方平台與學校官網...")

        cfg = {
            "scope": scope,
            "levels": lvls if len(lvls) < len(ALL_LEVELS) else [],
            "cities": cities if len(cities) < len(ALL_CITIES) else [],
            "max_schools": max_schools,
            "max_bodies": max_bodies,
            "crawl_body": self.crawl_body_var.get(),
            "merge": self.crawl_merge_var.get(),
        }
        threading.Thread(target=self._crawl_worker_thread, args=(cfg,), daemon=True).start()

    def _stop_crawl(self) -> None:
        self.crawl_cancel.set()
        self.crawl_phase_var.set("正在停止爬取並保存已抓到的公告...")

    def _crawl_worker_thread(self, cfg: Dict[str, Any]) -> None:
        try:
            asyncio.run(self._crawl_async(cfg))
        except Exception as exc:
            self._post(lambda: self._finish_crawl_ui(f"爬取發生錯誤：{exc}"))

    async def _crawl_async(self, cfg: Dict[str, Any]) -> None:
        collected: List[Announcement] = []
        p_status_rows: List[Dict[str, Any]] = []

        async with PoliteHttpEngine(max_concurrency=20, timeout_sec=12.0) as engine:
            # Stage 1: Official Portals
            if cfg["scope"] in ("hybrid", "portal") and not self.crawl_cancel.is_set():
                self._post(lambda: self._set_crawl_progress(8, "階段 1/3：正在同步抓取 20 大全國與縣市官方甄選平台..."))
                p_anns, p_stats = await fetch_all_portals(engine, self.school_index)
                # Filter portals by selected cities/levels if restricted
                if cfg["cities"] or cfg["levels"]:
                    cset = set(cfg["cities"])
                    lset = set(cfg["levels"])
                    filtered_p = []
                    for a in p_anns:
                        if cset and a.city and a.city not in cset:
                            continue
                        if lset and a.levels and not any(l in lset for l in a.levels):
                            continue
                        filtered_p.append(a)
                    collected.extend(filtered_p)
                else:
                    collected.extend(p_anns)
                for ps in p_stats:
                    p_status_rows.append({
                        "name": ps.name, "city": ps.region, "url": ps.url,
                        "status": ps.status.value, "count": ps.count, "note": ps.note,
                    })
                self._post(lambda rows=p_status_rows: self._update_portal_rows(rows))

            # Stage 2: School Websites
            if cfg["scope"] in ("hybrid", "schools") and not self.crawl_cancel.is_set():
                targets = filter_schools(self.all_schools, levels=cfg["levels"], cities=cfg["cities"])
                if cfg["max_schools"] > 0:
                    targets = targets[: cfg["max_schools"]]
                total_s = len(targets)
                done_s = 0
                sem = asyncio.Semaphore(16)

                async def _crawl_one(sch):
                    nonlocal done_s
                    if self.crawl_cancel.is_set():
                        return []
                    async with sem:
                        if self.crawl_cancel.is_set():
                            return []
                        try:
                            anns, _rep = await asyncio.wait_for(crawl_school(engine, sch), timeout=22.0)
                        except Exception:
                            anns = []
                        done_s += 1
                        if done_s % 5 == 0 or done_s == total_s:
                            pct = 15 + int((done_s / max(1, total_s)) * 55)
                            msg = f"階段 2/3：爬取校網進度 {done_s}/{total_s} 校（已收錄 {len(collected)} 筆）"
                            self._post(lambda p=pct, m=msg: self._set_crawl_progress(p, m))
                        return anns

                batch_res = await asyncio.gather(*(_crawl_one(s) for s in targets))
                for bl in batch_res:
                    collected.extend(bl)

            # Stage 3: Detail Page HTML Bodies
            if cfg["crawl_body"] and collected and not self.crawl_cancel.is_set():
                lim = cfg["max_bodies"] if cfg["max_bodies"] > 0 else len(collected)
                self._post(lambda: self._set_crawl_progress(75, f"階段 3/3：深入抓取詳情頁內文與附加檔案（最多 {lim} 篇）..."))
                await enrich_announcements_with_body(
                    engine,
                    collected,
                    max_body_fetches=lim,
                    max_per_host=6,
                    follow_attached_pdfs=False,
                    on_progress=lambda d, t: self._post(
                        lambda dd=d, tt=t: self._set_crawl_progress(
                            75 + int((dd / max(1, tt)) * 20),
                            f"階段 3/3：已解析詳情內文 {dd}/{tt} 篇...",
                        )
                    ),
                )

        # Merge, deduplicate, tag & persist safely to USER_DATA_DIR
        self._post(lambda: self._set_crawl_progress(96, "正在去重、驗證信效度並保存至本機資料庫..."))
        base = (self.raw_pool + collected) if cfg["merge"] else collected
        new_pool = _base_tag_pool(base, self.school_index)
        try:
            USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
            PRECRAWLED_PATH.write_text(
                json.dumps([a.to_dict() for a in new_pool], ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
            save_note = f"已保存至 {PRECRAWLED_PATH.name}"
        except Exception as exc:
            save_note = f"寫入磁碟略過：{exc}"

        status_msg = (
            f"{'已提前停止' if self.crawl_cancel.is_set() else '全面爬取完成'}！本次擷取 {len(collected):,} 筆，整合後全庫共 {len(new_pool):,} 筆（{save_note}）"
        )
        self._post(lambda np=new_pool, sm=status_msg: self._apply_new_pool(np, sm))

    def _set_crawl_progress(self, pct: int, msg: str) -> None:
        self.crawl_pbar["value"] = max(0, min(100, pct))
        self.crawl_phase_var.set(msg)

    def _update_portal_rows(self, rows: List[Dict[str, Any]]) -> None:
        if rows:
            self.portal_statuses = rows
            self._refresh_portals_table()

    def _apply_new_pool(self, new_pool: List[Announcement], status_msg: str) -> None:
        self.raw_pool = new_pool
        self._refresh_health_cards()
        self._apply_pool_view(0)
        self._run_filter(0)
        self._finish_crawl_ui(status_msg)

    def _finish_crawl_ui(self, msg: str) -> None:
        self.crawl_running = False
        self.btn_crawl_start.configure(state=tk.NORMAL)
        self.btn_crawl_stop.configure(state=tk.DISABLED)
        self.crawl_pbar["value"] = 100
        self.crawl_phase_var.set(msg)

    # ------------------------------------------------------------------
    # MANUAL POST-FILTER PDF SEARCH WORKER
    # ------------------------------------------------------------------
    def _start_pdf_search(self) -> None:
        if self.pdf_running:
            return
        try:
            max_pdfs = max(0, int(self.pdf_max_var.get().strip() or "60"))
        except ValueError:
            messagebox.showwarning("數字格式錯誤", "最多補爬篇數請輸入整數。")
            return

        # Candidate base: filter by non-subject criteria (level, type, semester, city, date, trust)
        q_base = self._build_search_query(search_pdf=False)
        q_base.subjects = []
        q_base.keywords = []
        candidates: List[Announcement] = []
        for a in self.raw_pool:
            copy = Announcement.from_dict(a.to_dict())
            ok, _ = classify_and_score(copy, q_base)
            if ok:
                candidates.append(a)  # mutate real objects in raw_pool to cache parsed PDF text!

        self.pdf_running = True
        self.pdf_cancel.clear()
        self.btn_pdf_start.configure(state=tk.DISABLED)
        self.btn_pdf_stop.configure(state=tk.NORMAL)
        self.pdf_pbar["value"] = 0
        self.pdf_status_var.set(f"掃描 {len(candidates)} 筆候選公告 PDF...")
        threading.Thread(target=self._pdf_worker_thread, args=(candidates, max_pdfs), daemon=True).start()

    def _stop_pdf_search(self) -> None:
        self.pdf_cancel.set()
        self.pdf_status_var.set("正在停止 PDF 檢索...")

    def _clear_pdf_mode(self) -> None:
        self.pdf_mode_active = False
        self.btn_pdf_clear.configure(state=tk.DISABLED)
        self.pdf_status_var.set("未啟用")
        self._run_filter(0, use_pdf=False)

    def _pdf_worker_thread(self, candidates: List[Announcement], max_pdfs: int) -> None:
        try:
            asyncio.run(self._pdf_async(candidates, max_pdfs))
        except Exception as exc:
            self._post(lambda: self._finish_pdf_ui(f"PDF 檢索錯誤：{exc}", activate=False))

    async def _pdf_async(self, candidates: List[Announcement], max_pdfs: int) -> None:
        need_fetch = [a for a in candidates if not a.pdf_fetched]
        lim = max_pdfs if max_pdfs > 0 else len(need_fetch)
        if need_fetch and lim > 0 and not self.pdf_cancel.is_set():
            async with PoliteHttpEngine(max_concurrency=12, timeout_sec=12.0) as engine:
                await enrich_announcements_with_pdfs(
                    engine,
                    need_fetch,
                    max_pdf_fetches=lim,
                    max_per_host=4,
                    on_progress=lambda d, t: self._post(
                        lambda dd=d, tt=t: self._set_pdf_progress(int((dd / max(1, tt)) * 95), f"解析 PDF {dd}/{tt} 篇...")
                    ),
                    should_stop=lambda: self.pdf_cancel.is_set(),
                )
        try:
            USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
            PRECRAWLED_PATH.write_text(
                json.dumps([a.to_dict() for a in self.raw_pool], ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
        except Exception:
            pass
        self._post(lambda: self._finish_pdf_ui("PDF 檢索完成（已納入比對）", activate=True))

    def _set_pdf_progress(self, pct: int, msg: str) -> None:
        self.pdf_pbar["value"] = max(0, min(100, pct))
        self.pdf_status_var.set(msg)

    def _finish_pdf_ui(self, msg: str, activate: bool) -> None:
        self.pdf_running = False
        self.btn_pdf_start.configure(state=tk.NORMAL)
        self.btn_pdf_stop.configure(state=tk.DISABLED)
        self.pdf_pbar["value"] = 100
        self.pdf_status_var.set(msg)
        if activate:
            self.pdf_mode_active = True
            self.btn_pdf_clear.configure(state=tk.NORMAL)
            self._refresh_health_cards()
            self._run_filter(0, use_pdf=True)

    # ------------------------------------------------------------------
    # EXPORT & SYSTEM ACTIONS
    # ------------------------------------------------------------------
    def _export_data(self, scope: str, fmt: str) -> None:
        source = self.raw_pool if scope == "all" else self.filtered_items
        if not source:
            messagebox.showinfo("無資料可匯出", "目前列表為空，沒有可匯出的公告。")
            return
        ext = f".{fmt}"
        path = filedialog.asksaveasfilename(
            title=f"匯出{('全部公告' if scope == 'all' else '篩選結果')} ({fmt.upper()})",
            defaultextension=ext,
            initialfile=f"teacher_{scope}_results{ext}",
            filetypes=[(f"{fmt.upper()} 檔案", f"*{ext}"), ("所有檔案", "*.*")],
        )
        if not path:
            return
        p = Path(path)
        if fmt == "csv":
            with p.open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow([
                    "縣市", "級別", "公私立", "學校名稱", "學校官網", "教職類別", "學期",
                    "信效度等級", "信效度分數", "命中科別", "已爬內文", "已爬PDF",
                    "內文／PDF摘錄", "公告日期", "公告標題", "公告內文網址", "附加檔案", "來源",
                ])
                for a in source:
                    atts = " | ".join(f"{x.get('name', '附件')}: {x.get('url', '')}" for x in (a.attachment_urls or []) if isinstance(x, dict) and x.get("url"))
                    w.writerow([
                        a.city, "/".join(a.levels), a.ownership, a.school_name, a.school_url,
                        "/".join(a.recruit_types), ",".join(a.semesters), a.confidence_grade,
                        a.confidence_score, ",".join(a.subjects_matched),
                        "是" if a.body_fetched else "否", "是" if a.pdf_fetched else "否",
                        a.matched_excerpt, a.published_date, a.title, a.url, atts, a.cms_detected,
                    ])
        else:
            p.write_text(json.dumps([a.to_dict() for a in source], ensure_ascii=False, indent=2), encoding="utf-8")
        messagebox.showinfo("匯出成功", f"已匯出 {len(source):,} 筆公告至：\n{p}")

    def _export_list_txt(self) -> None:
        path = filedialog.asksaveasfilename(
            title="匯出全台 3,901 校官方網站清單",
            defaultextension=".txt",
            initialfile="list.txt",
            filetypes=[("文字檔", "*.txt")],
        )
        if not path:
            return
        lp = _resolve_list_txt()
        content = (
            lp.read_text(encoding="utf-8")
            if lp and lp.exists()
            else "\n".join(f"{s.code}\t{s.name}\t{s.ownership}\t{'/'.join(s.levels)}\t{s.city}\t{s.url}" for s in self.all_schools)
        )
        Path(path).write_text(content, encoding="utf-8")
        messagebox.showinfo("匯出成功", f"已匯出全台 {len(self.all_schools):,} 校清單至：\n{path}")

    def _reload_from_disk(self) -> None:
        self.raw_pool = _base_tag_pool(load_precrawled_announcements(), self.school_index)
        self._refresh_health_cards()
        self._apply_pool_view(0)
        self._run_filter(0)
        messagebox.showinfo("重載完成", f"已重新載入 {len(self.raw_pool):,} 筆公告。")

    def _show_about(self) -> None:
        messagebox.showinfo(
            "關於全台灣教師甄選搜尋器",
            f"全台灣公私立教師甄選搜尋器 {APP_VERSION}（獨立原生桌面版）\n\n"
            f"• 內建全台 {len(self.all_schools):,} 校公私立高國中小／特教官網名單\n"
            f"• 整合 20 大全國與縣市官方教師甄選入口網\n"
            f"• 領域括號科別消歧、信效度 A/B/C 評級、篩選後手動 PDF 內文檢索\n"
            f"• 100% 獨立封裝執行，無需安裝 Python 或外部函式庫，亦不依賴網頁瀏覽器\n\n"
            f"本機資料儲存位置：\n{USER_DATA_DIR}",
        )

    def _post(self, fn: Callable[[], None]) -> None:
        self.ui_queue.put(fn)

    def _drain_queue(self) -> None:
        try:
            while True:
                fn = self.ui_queue.get_nowait()
                fn()
        except queue.Empty:
            pass
        self.root.after(80, self._drain_queue)

    def _on_close(self) -> None:
        self.crawl_cancel.set()
        self.pdf_cancel.set()
        self.root.destroy()


def main() -> None:
    self_test = "--self-test" in sys.argv
    root = tk.Tk()
    app = TeacherSearchApp(root)

    if sys.platform == "darwin":
        root.bind_all("<Command-q>", lambda _e: app._on_close())
        root.lift()
        root.attributes("-topmost", True)
        root.after(250, lambda: root.attributes("-topmost", False))

    if self_test:
        def _verify():
            try:
                assert len(app.all_schools) == 3901, f"Expected 3901 schools, got {len(app.all_schools)}"
                assert len(app.raw_pool) == 4149, f"Expected 4149 pool items, got {len(app.raw_pool)}"
                app.notebook.select(1)
                app.flt_sem_var.set("")
                app._set_subject("輔導")
                guid_cnt = len(app.filtered_items)
                app._set_subject("童軍")
                scout_cnt = len(app.filtered_items)
                app._set_subject("表藝")
                arts_cnt = len(app.filtered_items)
                app._set_subject("")
                app.flt_sem_var.set("115-2")
                app._run_filter(0)
                sem_cnt = len(app.filtered_items)
                # Verify selection detail panel works cleanly
                if app.flt_tree.get_children():
                    first_id = app.flt_tree.get_children()[0]
                    app.flt_tree.selection_set(first_id)
                    app._on_select_row(app.flt_tree, app.flt_page_items, app.flt_detail_widgets)
                print(
                    f"DESKTOP_GUI_SELF_TEST_OK: schools={len(app.all_schools)}, pool={len(app.raw_pool)}, "
                    f"輔導={guid_cnt}, 童軍={scout_cnt}, 表藝={arts_cnt}, 115-2={sem_cnt}"
                )
            finally:
                root.destroy()

        root.after(250, _verify)

    root.mainloop()


if __name__ == "__main__":
    main()
