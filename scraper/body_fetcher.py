"""
公告詳情頁與 PDF 簡章「內文爬取」引擎（v4.3 支援詳情頁內嵌 PDF 簡章一跳下載與解析）。

針對每則教師甄選公告：
1. 若連結為 HTML 詳情頁（如 RPage /p/405-* /p/406-*、WordPress /news/* /sticky_glory/*、
   iSchool show.php?nid=*、TadNews page.php?nsn=*、臺中教育局 news-content?id=*、新竹市 detail.aspx 等）：
   - 自動抽取乾淨的主要內文文字（移除導覽列、頁首、頁尾與腳本雜訊）。
   - **自動偵測並 1-hop 下載詳情頁主內容區內的「簡章／缺額／甄選」PDF 附件**（排除頁尾個資表、空白報名表、切結書），
     以 pypdf 擷取前 3 頁純文字併入 `body_text`，確保只寫在 PDF 簡章裡的科別（如視覺藝術、美術、音樂、表藝）
     與聘期（如 116/02/01~116/07/31 → 115-2）都能 100% 精準命中！
2. 若連結直接指向 .pdf 簡章（例如全誼 NSS `data.ext` 簡章 PDF），直接以 pypdf 擷取純文字。
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import warnings
from typing import Callable, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning

logging.getLogger("pypdf").setLevel(logging.ERROR)
warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)
try:
    from bs4 import XMLParsedAsHTMLWarning

    warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
except ImportError:
    pass

from .http_engine import PoliteHttpEngine
from .models import Announcement, CrawlStatus

MAX_BODY_CHARS = 6500

# 常見公告主內容區塊選擇器（依台灣各大校網 CMS 與縣市教育局實測排序）
MAIN_CONTENT_SELECTORS = (
    ".mcont",                 # 威朋 RPage /p/405-* /p/406-* 內文區
    ".mpgdetail",             # 威朋 RPage 詳情
    "#news_content",          # 數位果子 iSchool show.php
    ".news-content",          # 臺中市教育局 / 多數現代校網
    ".news_page_content",     # XOOPS TadNews 單篇公告主文（嘉義縣市等校網）
    ".news_page_container",   # XOOPS TadNews 單篇公告容器
    "#xoops_contents",        # XOOPS 中央主內容區（徹底排除左右側邊欄）
    "#xoops_theme_center_zone",
    ".article-content",
    ".entry-content",         # WordPress（如麗山高中）
    ".post-content",
    "#tadnews_content",       # XOOPS TadNews
    ".tadnews_content",
    "#maincontent",
    "article",
    "main",
    "#main-content",
    "#content",
    ".content",
)

# 排除明顯非簡章之頁尾／附表 PDF
SKIP_PDF_RE = re.compile(
    r"(?:個人資料|保有個人|隱私權|個資|切結書|報名表|委託書|查閱性侵害|健康聲明|簡歷表|准考證|交通位置|地圖)",
    re.I,
)
PRIORITY_PDF_RE = re.compile(
    r"(?:簡章|缺額|甄選|甄試|招考|代理|代課|兼任|兼課|公告|新視窗開啟檔案|下載)",
    re.I,
)

# 常見非語意標籤的頁首／導覽／搜尋表單／側邊欄／頁尾雜訊區塊
CHROME_CSS_SELECTORS = (
    "[role='navigation']",
    "[role='banner']",
    "[role='contentinfo']",
    "#xoops_theme_left",
    "#xoops_theme_right",
    "#xoops_theme_left_zone",
    "#xoops_theme_right_zone",
    "#xoops_theme_header",
    "#xoops_theme_footer",
    ".xoops_theme_left",
    ".xoops_theme_right",
    "#left_zone",
    "#right_zone",
    ".left_zone",
    ".right_zone",
    "#sidebar",
    ".sidebar",
    ".side-menu",
    "#mobile-menu",
    ".mobile-menu",
    ".navbar",
    ".nav-menu",
    ".site-header",
    ".site-footer",
    ".breadcrumb",
    ".pagination",
    ".pager",
    ".skip-link",
    ".sr-only",
    ".visually-hidden",
    ".search-box",
    ".search-form",
    "#searchForm",
    ".post_nav",
    ".post_nav_list",
    ".prev_news",
    ".next_news",
    ".post-navigation",
    ".nav-links",
    ".nav-previous",
    ".nav-next",
    ".prev-next",
    ".related-posts",
    ".related-news",
    ".other-news",
    ".more-news",
    "#related-posts",
    ".article-nav",
    ".news-nav",
    "aside",
)

# 台灣政府／國教署入口網與 XOOPS 校網側邊欄汙染特徵
DIRTY_K12EA_MARKERS = (
    "總訪客數：",
    "自動登出倒數：",
    "提示：可按ESC鍵離開選單",
    "移至主要內容區",
    "*必填縣市",
    "※僅顯示近100筆",
    "求職者登入 求才者登入",
    "為提供更為穩定的瀏覽品質與使用體驗",
    "左邊區域內容",
    "右邊區域內容",
    "手機版選單",
    "空氣品質令人滿意",
    "本站資訊 首頁 行政公告",
    "歷任校長",
    "防災教育管理系統",
    "處室簡介 學生活動",
    "教務主任 02 教學組",
    "校務系統整合平台",
    "雲端校務系統",
    "線上差勤管理系統",
    "學生服裝儀容規定",
    "側邊欄選單 主要選單",
    "教育處公告-進階查詢",
    "行政組織架構 交通資訊 網頁郵件",
    "風樓跫音 新風樓剪影",
    "網站導覽 最新公告 今日午餐",
    "今日午餐 網站導覽",
    "主旨標題字串查詢： 承辦人字串查詢：",
)

_MULTI_NEWS_DATE_RE = re.compile(r"(?:202[3-7]|11[2-6])[-/.]\d{1,2}[-/.]\d{1,2}")
_HOMEPAGE_LIST_HINT_RE = re.compile(r"(?:重要公告|榮譽榜|最新消息|進階查詢|More\.\.\.|網站導覽|行政組織架構)")
_ROOT_INDEX_PATHS = frozenset({
    "",
    "/index.php",
    "/index.html",
    "/index.htm",
    "/index.aspx",
    "/index.asp",
    "/default.aspx",
    "/default.asp",
    "/default.htm",
    "/default.html",
    "/home",
    "/main",
})


def _norm_host_path(url: str) -> Tuple[str, str, str]:
    p = urlparse((url or "").strip())
    host = (p.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = (p.path or "").lower().rstrip("/")
    query = (p.query or "").strip()
    return host, path, query


def is_homepage_or_root_url(url: str, school_url: str = "") -> bool:
    """判斷網址是否直接指向校網首頁或無查詢參數的根目錄索引頁（不可當作單則公告詳情頁抓取）。"""
    u = (url or "").strip()
    if not u:
        return True
    uh, up, uq = _norm_host_path(u)
    if not uh:
        return True
    if school_url:
        sh, sp, sq = _norm_host_path(school_url)
        if sh and uh == sh and up == sp and uq == sq:
            return True
    if not uq and up in _ROOT_INDEX_PATHS:
        return True
    return False

_HR_DETAIL_LABELS = (
    "刊登日期",
    "職缺編號",
    "學校代碼",
    "學校名稱",
    "學校地址",
    "地區",
    "職缺類型",
    "教育級別",
    "領域",
    "科目",
    "職缺招次",
    "聘任期間",
    "甄試日期",
    "報名日期",
    "聯絡人",
    "聯絡電話",
    "Email",
    "相關連結",
    "職缺描述",
    "簡章",
    "備註",
)

_HR_BOILERPLATE_RE = re.compile(
    r"(?:移至主要內容區|總訪客數[:：]\s*\d+人?|線上人數[:：]\s*\d+人?|今天日期[:：]\s*[\d/\-]+|"
    r"自動登出倒數[:：]\s*\d+分\d+秒?|提示[:：]可按ESC鍵離開選單|求職者登入|求才者登入|"
    r"版權所有@.*$|為提供更為穩定的瀏覽品質與使用體驗.*$)",
    re.I,
)

# 校網 WordPress / CMS 單篇公告頁尾「上一篇／下一篇／相關公告」殘留（如陽明高中、南湖高中 .post_nav 區塊）
_POST_NAV_DATE_TAIL_RE = re.compile(r"\s*【202\d-\d{2}-\d{2}】.*?(?=\s*【附件】|\s*【簡章PDF內文】|$)", re.S)
_POST_NAV_LABEL_TAIL_RE = re.compile(r"\s*(?:上一[則篇]|下一[則篇]|相關(?:文章|公告|消息))\s*[：:].*?(?=\s*【附件】|\s*【簡章PDF內文】|$)", re.S)


def strip_post_nav_tail(text: str) -> str:
    """移除單篇公告尾端混入的「上一篇／下一篇（【YYYY-MM-DD】...）」其他無關校網公告，避免誤中表藝／國防／歷史等科別。"""
    if not text:
        return ""
    s = text
    if any(k in s for k in ("公告內容", "相關附件", "檔案大小", "新視窗開啟檔案", "校園公告", "點閱次數")):
        s = _POST_NAV_DATE_TAIL_RE.sub("", s)
    s = _POST_NAV_LABEL_TAIL_RE.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


def is_dirty_k12ea_body(text: str) -> bool:
    """偵測內文是否誤抓到入口網／校網首頁／側邊欄選單／進階查詢表單或多則無關公告列表。"""
    if not text:
        return False
    if any(m in text for m in DIRTY_K12EA_MARKERS):
        return True
    head = text[:1200]
    if "跳到主要內容區塊" in head and "網站導覽" in head and ("首頁 >" in head or "行政單位" in head):
        return True
    # 若單則內文開頭 1200 字內出現 4 個以上不同日期且含首頁／榮譽榜／重要公告等列表特徵，代表抓到全站公告列表而非單筆詳情
    dates = set(_MULTI_NEWS_DATE_RE.findall(head))
    if len(dates) >= 4 and _HOMEPAGE_LIST_HINT_RE.search(head):
        return True
    return False


def clean_portal_chrome_text(text: str) -> str:
    """移除殘留於回退全文中的政府網站通用頁首／頁尾、無障礙跳轉與上一篇／下一篇導覽雜訊。"""
    if not text:
        return ""
    cleaned = _HR_BOILERPLATE_RE.sub(" ", text)
    cleaned = re.sub(r"(?:^|\s):::(?:\s|$)", " ", cleaned)
    cleaned = strip_post_nav_tail(cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _is_hr_k12ea_url(url: str) -> bool:
    if not url:
        return False
    host = (urlparse(url).netloc or "").lower()
    return host == "hr.k12ea.gov.tw" or host.endswith(".hr.k12ea.gov.tw")


def _extract_hr_k12ea_subject_subtable(cell) -> str:
    """解析 hr.k12ea.gov.tw 詳情頁中『領域 (科目/職缺)』巢狀表格。"""
    sub_tbl = cell.find("table")
    if not sub_tbl:
        raw = re.sub(r"\s+", " ", cell.get_text(" ", strip=True)).strip()
        raw = re.sub(r"^領域\s+科目\(職缺\)\s+缺額類科\s+雙語教師\s+名額\s*(?:動作)?\s*", "", raw)
        return raw.strip()

    rows_out: List[str] = []
    for tr in sub_tbl.find_all("tr"):
        tds = [re.sub(r"\s+", " ", td.get_text(" ", strip=True)).strip() for td in tr.find_all("td")]
        if not tds:
            continue
        # 欄位通常為：[領域, 科目(職缺), 缺額類科, 雙語教師, 名額, 動作]
        domain = tds[0] if len(tds) > 0 else ""
        subj = tds[1] if len(tds) > 1 else ""
        cat = tds[2] if len(tds) > 2 else ""
        bilingual = tds[3] if len(tds) > 3 else ""
        quota = tds[4] if len(tds) > 4 else ""
        if not (domain or subj):
            continue
        label = f"{domain}({subj})" if (domain and subj and subj != domain) else (subj or domain)
        extras = []
        if cat:
            extras.append(cat)
        if bilingual and bilingual not in ("否", "無", "N", "n"):
            extras.append(f"雙語:{bilingual}")
        if quota and quota.isdigit():
            extras.append(f"名額{quota}")
        rows_out.append(f"{label}{'[' + '/'.join(extras) + ']' if extras else ''}")
    return "、".join(rows_out)


def _extract_hr_k12ea_detail_body(soup: BeautifulSoup, page_url: str) -> str:
    """
    專為 hr.k12ea.gov.tw（國中小代理代課平臺／教學支援人員平臺）設計的乾淨內文擷取器：
    - 僅解析單筆職缺詳情欄位（JobVacancy/Detail）或單則訊息公告（News/Detail）。
    - 自動跳過「請登入後查詢」空佔位欄位，並徹底隔絕頂部導覽列、總訪客數、自動登出倒數、
      搜尋下拉選單與列表頁其他學校資料。
    - 若頁面實為列表頁、首頁或登入頁，直接回傳空字串以免汙染既有結構化摘要。
    """
    path_l = (urlparse(page_url).path or "").lower()
    full_raw = soup.get_text(" ", strip=True)
    # 若頁面其實是職缺列表查詢頁或首頁，絕對不抽內文
    if "*必填縣市" in full_raw or "※僅顯示近100筆" in full_raw:
        return ""

    if "/jobvacancy/detail" in path_l or ("學校名稱" in full_raw and ("職缺編號" in full_raw or "聘任期間" in full_raw)):
        kv_parts: List[str] = []
        seen_keys = set()

        def _add_kv(k_raw: str, v_raw: str) -> None:
            k = re.sub(r"[\s:：]+$", "", re.sub(r"\s+", " ", k_raw).strip())
            v = re.sub(r"\s+", " ", v_raw).strip()
            if not k or not v:
                return
            if "請登入後查詢" in v or v in ("-", "--", "無"):
                return
            if not any(lbl in k for lbl in _HR_DETAIL_LABELS):
                return
            if k in seen_keys:
                return
            seen_keys.add(k)
            kv_parts.append(f"{k}：{v}")

        # 1. 解析標準詳情 <table>（含巢狀領域科目表）
        for tbl in soup.find_all("table"):
            # 跳過被外層表格包住的巢狀子表（子表交給 _extract_hr_k12ea_subject_subtable）
            if tbl.find_parent("table") is not None:
                continue
            for tr in tbl.find_all("tr", recursive=True):
                if tr.find_parent("table") != tbl:
                    continue
                cells = tr.find_all(["th", "td"], recursive=False)
                if len(cells) < 2:
                    continue
                k_txt = re.sub(r"\s+", " ", cells[0].get_text(" ", strip=True)).strip()
                if "領域" in k_txt and ("科目" in k_txt or "職缺" in k_txt or cells[1].find("table")):
                    v_txt = _extract_hr_k12ea_subject_subtable(cells[1])
                else:
                    v_txt = re.sub(r"\s+", " ", cells[1].get_text(" ", strip=True)).strip()
                _add_kv(k_txt, v_txt)

        # 2. 備援：若改版成 <dl>/<dt>/<dd> 或 Bootstrap label/div 結構
        if not kv_parts:
            for dt in soup.find_all("dt"):
                dd = dt.find_next_sibling("dd")
                if dd:
                    _add_kv(dt.get_text(" ", strip=True), dd.get_text(" ", strip=True))
        if not kv_parts:
            for lbl_el in soup.find_all(["label", "th", "strong", "span"]):
                k_txt = re.sub(r"\s+", " ", lbl_el.get_text(" ", strip=True)).strip()
                if not k_txt.endswith(("：", ":")):
                    continue
                if not any(lbl in k_txt for lbl in _HR_DETAIL_LABELS):
                    continue
                sib = lbl_el.find_next_sibling()
                if sib:
                    v_txt = _extract_hr_k12ea_subject_subtable(sib) if sib.find("table") else sib.get_text(" ", strip=True)
                    _add_kv(k_txt, v_txt)

        if kv_parts:
            return "｜".join(kv_parts)[:MAX_BODY_CHARS]
        return ""

    if "/news/detail" in path_l:
        for sel in (".news-content", ".article-content", ".detail-content", "article", "main", "#main-content", "#content"):
            node = soup.select_one(sel)
            if node:
                txt = clean_portal_chrome_text(node.get_text(" ", strip=True))
                if len(txt) >= 20 and not is_dirty_k12ea_body(txt):
                    return txt[:MAX_BODY_CHARS]
        return ""

    # 其餘 hr.k12ea.gov.tw 頁面（首頁、列表、FAQ、登入頁等）一律回傳空字串
    return ""


def extract_clean_html_body(html: str) -> str:
    """從公告詳情頁 HTML 抽取出乾淨的純文字內文與附件檔名。"""
    text, _, _ = extract_html_body_and_attachments(html, "")
    return text


def extract_html_body_and_attachments(
    html: str,
    page_url: str,
) -> Tuple[str, List[Tuple[str, str]], List[dict]]:
    """
    從公告詳情頁 HTML 抽取純文字內文，同時回傳：
      - pdf_links: 高優先級可下載 PDF 簡章連結 [(label, abs_url)]
      - attachments: 所有有效附加檔案清單 [{"name": label, "url": abs_url}]（含 PDF/DOCX/ODT 等，排除頁尾個資表）
    """
    if not html:
        return "", [], []
    soup = BeautifulSoup(html, "lxml")

    # 先移除 script/style/header/footer/nav 與表單下拉選單元件（select/option/button/input）
    # 避免把縣市／科目篩選下拉選單誤抽進公告內文，造成全科別誤判與摘錄錯亂
    for tag in soup.find_all([
        "script", "style", "noscript", "nav", "header", "footer", "aside", "iframe", "svg",
        "select", "option", "optgroup", "button", "input", "textarea",
    ]):
        tag.decompose()

    # 專屬處理 hr.k12ea.gov.tw（國教署國中小代理代課平臺）避免誤抽站台外框與列表頁
    if _is_hr_k12ea_url(page_url):
        hr_body = _extract_hr_k12ea_detail_body(soup, page_url)
        # 仍可收集該詳情頁中的有效附件連結（排除登入／導覽連結）
        hr_atts: List[dict] = []
        hr_pdfs: List[Tuple[str, str]] = []
        seen_u = set()
        if hr_body:
            for a in (soup.body or soup).find_all("a", href=True):
                href = (a.get("href") or "").strip()
                hl = href.lower()
                if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                    continue
                if any(ext in hl for ext in (".pdf", ".doc", ".docx", ".odt", "downloadfile", "attach")):
                    lbl = re.sub(r"\s+", " ", a.get_text(" ", strip=True)) or "簡章附件"
                    if SKIP_PDF_RE.search(lbl) or SKIP_PDF_RE.search(href):
                        continue
                    try:
                        abs_u = urljoin(page_url, href)
                    except ValueError:
                        continue
                    if abs_u not in seen_u and abs_u.lower().startswith(("http://", "https://")):
                        seen_u.add(abs_u)
                        hr_atts.append({"name": lbl[:120], "url": abs_u})
                        if ".pdf" in hl or ".pdf" in lbl.lower():
                            hr_pdfs.append((lbl[:120], abs_u))
        return hr_body, hr_pdfs[:2], hr_atts[:8]

    # 優先鎖定主內容節點
    main_node = None
    for sel in MAIN_CONTENT_SELECTORS:
        node = soup.select_one(sel)
        if node:
            txt = re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()
            if len(txt) >= 25:
                main_node = node
                break

    # 清除常見非語意頁首／頁尾／麵包屑／搜尋列雜訊（不誤刪主內容節點本身）
    for sel in CHROME_CSS_SELECTORS:
        for el in soup.select(sel):
            if main_node is not None and (el is main_node or main_node in el.parents or el in main_node.parents):
                continue
            if el.name in ("html", "body"):
                continue
            el.decompose()

    search_root = main_node or soup.body or soup

    # 收集附件名稱、所有附加檔案連結與高優先級 PDF 簡章連結（掃描清除頁首頁尾後的全頁，涵蓋 RPage .mptattach）
    attach_root = soup.body or soup
    attach_texts: List[str] = []
    attachments: List[dict] = []
    seen_att_urls = set()
    pdf_candidates: List[Tuple[int, str, str]] = []
    seen_pdf_urls = set()

    for a in attach_root.find_all("a", href=True):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        href_l = href.lower()
        label = re.sub(r"\s+", " ", a.get_text(" ", strip=True)) or (a.get("title") or "").strip()
        is_attach = any(
            ext in href_l
            for ext in (".pdf", ".doc", ".docx", ".odt", ".ods", ".xls", ".xlsx", ".zip", "downloadfile", "download.ashx", "get-file", "attach")
        )
        abs_u = ""
        if is_attach and page_url:
            if not (SKIP_PDF_RE.search(label) or SKIP_PDF_RE.search(href)):
                try:
                    cand_u = urljoin(page_url, href)
                    if cand_u.lower().startswith(("http://", "https://")):
                        abs_u = cand_u
                except ValueError:
                    abs_u = ""
            if label and len(label) <= 160 and label not in attach_texts and not SKIP_PDF_RE.search(label):
                attach_texts.append(label)
            if abs_u and abs_u not in seen_att_urls:
                seen_att_urls.add(abs_u)
                from urllib.parse import unquote as _unquote

                generic_lbl = label in ("", "下載", "檔案下載", "附件下載", "新視窗開啟檔案", "另開新視窗", "開啟檔案", "點此下載")
                fname_from_url = _unquote(abs_u.split("?", 1)[0].rsplit("/", 1)[-1]).strip()
                att_name = (fname_from_url if (generic_lbl and fname_from_url) else (label or fname_from_url or "附加檔案"))[:120]
                attachments.append({"name": att_name, "url": abs_u})

        is_pdf_link = (
            ".pdf" in href_l
            or ".pdf" in label.lower()
            or ("downloadfile" in href_l and "odt" not in label.lower() and "doc" not in label.lower())
            or ("download.ashx" in href_l and "pdf" in (href_l + label.lower()))
        )
        if is_pdf_link and abs_u and abs_u not in seen_pdf_urls:
            seen_pdf_urls.add(abs_u)
            score = 0
            if "簡章" in label or "簡章" in href:
                score += 10
            if PRIORITY_PDF_RE.search(label):
                score += 5
            if ".pdf" in href_l:
                score += 3
            pdf_candidates.append((score, label, abs_u))

    pdf_candidates.sort(key=lambda x: -x[0])
    pdf_links = [(lbl, u) for _, lbl, u in pdf_candidates[:2]]

    body_text = clean_portal_chrome_text(search_root.get_text(" ", strip=True))
    if is_dirty_k12ea_body(body_text):
        body_text = ""
    if attach_texts:
        attach_str = " 【附件】" + " / ".join(attach_texts[:8])
        if attach_str not in body_text:
            body_text = f"{body_text}{attach_str}".strip()

    return body_text[:MAX_BODY_CHARS], pdf_links, attachments[:8]


def extract_html_body_and_pdf_links(html: str, page_url: str) -> Tuple[str, List[Tuple[str, str]]]:
    """向下相容介面：回傳 (body_text, pdf_links)。"""
    text, pdf_links, _ = extract_html_body_and_attachments(html, page_url)
    return text, pdf_links


def extract_pdf_text(raw_bytes: bytes, max_pages: int = 4) -> str:
    """使用 pypdf 從招考簡章 PDF 擷取前 max_pages 頁純文字。"""
    try:
        from pypdf import PdfReader
    except ImportError:
        return ""
    try:
        reader = PdfReader(io.BytesIO(raw_bytes))
        chunks: List[str] = []
        for page in reader.pages[:max_pages]:
            txt = page.extract_text() or ""
            if txt.strip():
                chunks.append(txt.strip())
        combined = re.sub(r"\s+", " ", " ".join(chunks)).strip()
        return combined[:MAX_BODY_CHARS]
    except Exception:
        return ""


def _merge_attachments(existing: List[dict], incoming: List[dict]) -> List[dict]:
    seen = {str(x.get("url") or "").strip() for x in (existing or []) if isinstance(x, dict)}
    out = [x for x in (existing or []) if isinstance(x, dict) and x.get("url")]
    for item in incoming or []:
        u = str(item.get("url") or "").strip()
        if u and u not in seen:
            seen.add(u)
            out.append({"name": str(item.get("name") or "附加檔案")[:120], "url": u})
    return out[:8]


def _pick_pdf_urls_from_announcement(ann: Announcement) -> List[Tuple[str, str]]:
    """從公告既有 attachment_urls（或直連 .pdf url）選出最高優先級的簡章 PDF 清單。"""
    cands: List[Tuple[int, str, str]] = []
    seen = set()
    for att in ann.attachment_urls or []:
        if not isinstance(att, dict):
            continue
        u = str(att.get("url") or "").strip()
        n = str(att.get("name") or "").strip()
        if not u or u in seen:
            continue
        ul, nl = u.lower(), n.lower()
        is_pdf = ".pdf" in ul or ".pdf" in nl or ("downloadfile" in ul and "odt" not in nl and "doc" not in nl)
        if not is_pdf or SKIP_PDF_RE.search(n) or SKIP_PDF_RE.search(u):
            continue
        seen.add(u)
        sc = (10 if ("簡章" in n or "簡章" in u) else 0) + (5 if PRIORITY_PDF_RE.search(n) else 0) + (3 if ".pdf" in ul else 0)
        cands.append((sc, n, u))

    u_main = (ann.url or "").strip()
    if u_main and u_main.lower().split("?")[0].endswith(".pdf") and u_main not in seen:
        cands.append((8, ann.title[:80], u_main))

    cands.sort(key=lambda x: -x[0])
    return [(lbl, u) for _, lbl, u in cands[:2]]


def _is_fetchable_detail_url(ann: Announcement) -> bool:
    url = (ann.url or "").strip()
    if not url or not url.lower().startswith(("http://", "https://")):
        return False
    # 若公告網址只是共用列表頁或直接指向校網首頁／根目錄索引頁（忽略 http/https 與 www 差異），嚴禁當作單筆內文抓取
    if is_homepage_or_root_url(url, ann.school_url):
        return False
    ul = url.lower()
    if "104.tn.edu.tw/jlist.aspx" in ul:
        return False
    if "ilcmain.ilc.edu.tw/search" in ul:
        return False
    parsed = urlparse(url)
    path = (parsed.path or "").lower()
    # hr.k12ea.gov.tw 僅允許抓單筆詳情頁（/JobVacancy/Detail、/News/Detail）或 .pdf，
    # 嚴禁抓取首頁、職缺列表頁 (/JobVacancy/Index、?page=N) 或登入／導覽頁以免汙染內文與摘錄
    if _is_hr_k12ea_url(url):
        if not ("/detail" in path or path.endswith(".pdf")):
            return False
    # personnel.k12ea.gov.tw/tsn/ 列表首頁不重複當單筆內文抓
    if "personnel.k12ea.gov.tw" in (parsed.netloc or "").lower():
        if path.rstrip("/") in ("", "/tsn", "/tsn/index/jobtshow.aspx") and "id=" not in (parsed.query or "").lower():
            return False
    # 跳過大型非 PDF 二進位檔案（保留 .pdf 支援解析）
    if any(path.endswith(ext) for ext in (".doc", ".docx", ".xls", ".xlsx", ".zip", ".rar", ".jpg", ".png", ".mp4", ".odt")):
        return False
    return True


def _merge_k12ea_body(existing_text: str, detail_text: str) -> str:
    """合併 hr.k12ea.gov.tw 詳情頁欄位與列表原有欄位（例如保留列表上的甄試日期）。"""
    if not detail_text:
        return existing_text
    if not existing_text or is_dirty_k12ea_body(existing_text):
        return detail_text
    m_exam = re.search(r"甄試日期[:：][^｜\s]+", existing_text)
    if m_exam and "甄試日期" not in detail_text:
        return f"{detail_text}｜{m_exam.group(0)}"[:MAX_BODY_CHARS]
    return detail_text


async def _download_and_extract_pdfs(
    engine: PoliteHttpEngine,
    pdf_links: List[Tuple[str, str]],
    timeout_per_pdf: float = 9.0,
) -> str:
    pdf_chunks: List[str] = []
    for _lbl, pdf_url in pdf_links[:2]:
        try:
            pres = await asyncio.wait_for(
                engine.fetch(pdf_url, allow_url_healing=False, check_robots=False),
                timeout=timeout_per_pdf,
            )
            if pres.status == CrawlStatus.OK and pres.raw_bytes[:5] == b"%PDF-":
                if len(pres.raw_bytes) <= 8 * 1024 * 1024:
                    ptxt = extract_pdf_text(pres.raw_bytes, max_pages=4)
                    if ptxt:
                        pdf_chunks.append(ptxt[:3000])
        except Exception:
            continue
    return " ".join(pdf_chunks)[:MAX_BODY_CHARS]


_DETAIL_DATE_META_KEYS = (
    ("property", "article:published_time"),
    ("name", "pubdate"),
    ("name", "publishdate"),
    ("name", "DC.Date"),
    ("name", "dcterms.issued"),
    ("itemprop", "datePublished"),
)
_DETAIL_DATE_SELECTORS = (
    "time[datetime]",
    ".mdate",
    ".mdate i",
    ".post-date",
    ".entry-date",
    ".published",
    "#news_date",
    ".news_date",
    ".news-date",
    ".date",
    "time",
)


def extract_html_published_date(html: str) -> str:
    """
    從公告詳情頁 HTML 精準抽取發布／公告日期（回傳正規化 YYYY-MM-DD 或空字串）：
    優先序：1. OpenGraph/Meta published_time -> 2. <time datetime> 與 CMS 日期節點 (.mdate/.entry-date/#news_date) -> 3. 明確「公告／發布日期：」標籤。
    """
    if not html:
        return ""
    from .classifier import normalize_published_date

    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        return ""

    # 1. Meta tags
    for attr_k, attr_v in _DETAIL_DATE_META_KEYS:
        tag = soup.find("meta", attrs={attr_k: re.compile(f"^{re.escape(attr_v)}$", re.I)})
        if tag and tag.get("content"):
            iso = normalize_published_date(str(tag.get("content")))
            if iso and "2020-01-01" <= iso <= "2027-12-31":
                return iso

    # 2. Semantic <time> and common Taiwan CMS date elements (.mdate for RPage, #news_date for iSchool, .entry-date for WP)
    for sel in _DETAIL_DATE_SELECTORS:
        for el in soup.select(sel)[:6]:
            cand = (el.get("datetime") or "").strip() or el.get_text(" ", strip=True)
            if not cand or len(cand) > 60:
                continue
            iso = normalize_published_date(cand)
            if iso and "2020-01-01" <= iso <= "2027-12-31":
                return iso

    # 3. Fallback explicit posting-date text near top of HTML
    txt = re.sub(r"\s+", " ", (soup.body or soup).get_text(" ", strip=True))[:1500]
    iso = normalize_published_date("", "", txt)
    if iso and "2020-01-01" <= iso <= "2027-12-31":
        return iso
    return ""


async def fetch_single_body(
    engine: PoliteHttpEngine,
    ann: Announcement,
    timeout_cap: float = 12.0,
    follow_attached_pdfs: bool = True,
) -> Announcement:
    """
    抓取單則公告的詳情頁 HTML 內文與附加檔案清單（寫入 ann.body_text 與 ann.attachment_urls），
    同時自動從詳情頁補齊缺漏的公告發布日期（ann.published_date）；
    若 follow_attached_pdfs=True，亦同步 1-hop 解析附加簡章 PDF 寫入 ann.pdf_text。
    """
    if ann.body_fetched and (not follow_attached_pdfs or ann.pdf_fetched):
        return ann
    if not _is_fetchable_detail_url(ann):
        return ann
    try:
        pdf_links = _pick_pdf_urls_from_announcement(ann)
        if not ann.body_fetched or not ann.attachment_urls:
            res = await asyncio.wait_for(
                engine.fetch(ann.url, allow_url_healing=False, check_robots=False),
                timeout=timeout_cap,
            )
            if res.status == CrawlStatus.OK:
                ctype = (res.content_type or "").lower()
                is_pdf = (
                    "application/pdf" in ctype
                    or ann.url.lower().split("?")[0].endswith(".pdf")
                    or res.raw_bytes[:5] == b"%PDF-"
                )
                if is_pdf:
                    ptxt = extract_pdf_text(res.raw_bytes, max_pages=4)
                    ann.attachment_urls = _merge_attachments(
                        ann.attachment_urls,
                        [{"name": ann.title[:100] or "簡章.pdf", "url": res.final_url or ann.url}],
                    )
                    if ptxt:
                        ann.pdf_text = ptxt
                        ann.pdf_fetched = True
                        apply_pdf_vacancy_summary(ann)
                        if not ann.snippet:
                            ann.snippet = ptxt[:260]
                    return ann
                else:
                    final_u = res.final_url or ann.url
                    # 若原列表未抓到公告日期，優先從詳情頁 meta / <time> / .mdate 補齊
                    if not ann.published_date:
                        page_date = extract_html_published_date(res.text)
                        if page_date:
                            ann.published_date = page_date
                    text, html_pdfs, html_atts = extract_html_body_and_attachments(res.text, final_u)
                    if html_atts:
                        ann.attachment_urls = _merge_attachments(ann.attachment_urls, html_atts)
                    if html_pdfs:
                        pdf_links = html_pdfs
                    if _is_hr_k12ea_url(final_u) or ann.cms_detected == "K12EA_PTST":
                        if text and not is_dirty_k12ea_body(text):
                            merged = _merge_k12ea_body(ann.body_text or ann.snippet or "", text)
                            if merged:
                                ann.body_text = merged
                                if not ann.snippet or is_dirty_k12ea_body(ann.snippet):
                                    ann.snippet = merged[:260]
                            ann.body_fetched = True
                    elif text and not is_dirty_k12ea_body(text):
                        ann.body_text = text
                        ann.body_fetched = True
                        if not ann.snippet:
                            ann.snippet = text[:260]

        if follow_attached_pdfs and not ann.pdf_fetched:
            if not pdf_links:
                pdf_links = _pick_pdf_urls_from_announcement(ann)
            if pdf_links:
                ptxt = await _download_and_extract_pdfs(engine, pdf_links)
                if ptxt:
                    ann.pdf_text = ptxt
                    ann.pdf_fetched = True
                    apply_pdf_vacancy_summary(ann)
    except Exception:
        pass
    return ann


def apply_pdf_vacancy_summary(ann: Announcement) -> bool:
    """
    從已解析的簡章 PDF 內文精準抽出『真實教職類別』與『真實招考科別』摘要（排除法規條文與加分證明雜訊），
    寫入 ann.snippet 與 ann.body_text（標記【簡章PDF核對】），讓一般查詢、線上靜態站與 Webhook 都能直接命中！
    """
    if not ann or not (ann.pdf_text or "").strip() or ann.is_result_notice:
        return False
    from .classifier import extract_pdf_vacancy_facts

    v_types, v_subjs, summary_tag = extract_pdf_vacancy_facts(ann.pdf_text)
    if not summary_tag:
        return False

    changed = False
    if v_types:
        # 若 PDF 明確指出為代理／代課／兼課，自動修正原標題未寫類別而被誤歸的「獨招」
        if "獨招" in (ann.recruit_types or []) and "獨招" not in v_types:
            ann.recruit_types = list(v_types)
            changed = True
        else:
            for t in v_types:
                if t not in (ann.recruit_types or []):
                    ann.recruit_types.append(t)
                    changed = True

    if "【簡章PDF核對】" not in (ann.snippet or ""):
        base_snip = (ann.snippet or "").strip()
        ann.snippet = f"{summary_tag}｜{base_snip}"[:320] if base_snip else summary_tag
        changed = True
    if "【簡章PDF核對】" not in (ann.body_text or ""):
        base_body = (ann.body_text or "").strip()
        ann.body_text = f"{summary_tag}\n{base_body}"[:MAX_BODY_CHARS] if base_body else summary_tag
        changed = True
    return changed


async def enrich_announcements_with_body(
    engine: PoliteHttpEngine,
    anns: List[Announcement],
    max_body_fetches: int = 180,
    max_per_host: int = 8,
    follow_attached_pdfs: bool = True,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> int:
    """並行抓取候選招考公告的詳情頁 HTML 與（選用）內嵌 PDF 簡章內文。"""
    raw_targets = [
        a
        for a in anns
        if (not a.body_fetched or (follow_attached_pdfs and not a.pdf_fetched))
        and _is_fetchable_detail_url(a)
    ]
    if not raw_targets:
        return 0

    from collections import deque

    grouped: dict[str, List[Announcement]] = {}
    for a in raw_targets:
        host = urlparse(a.url).netloc.lower()
        grouped.setdefault(host, []).append(a)

    buckets: dict[str, deque[Announcement]] = {}
    for h, items in grouped.items():
        items.sort(key=lambda x: (1 if not x.is_result_notice else 0, x.published_date or ""), reverse=True)
        capped = items[:max_per_host] if max_per_host > 0 else items
        buckets[h] = deque(capped)

    interleaved: List[Announcement] = []
    while buckets:
        empty_hosts = []
        for h, q in buckets.items():
            if q:
                interleaved.append(q.popleft())
            if not q:
                empty_hosts.append(h)
        for h in empty_hosts:
            del buckets[h]

    targets = interleaved[:max_body_fetches] if max_body_fetches > 0 else interleaved
    done = 0
    total = len(targets)
    worker_sem = asyncio.Semaphore(max(1, min(getattr(engine, "_max_concurrency", 24), 24)))
    host_sems: dict[str, asyncio.Semaphore] = {}

    async def _one(a: Announcement) -> int:
        nonlocal done
        host = urlparse(a.url).netloc.lower()
        hsem = host_sems.setdefault(host, asyncio.Semaphore(2))
        async with hsem:
            async with worker_sem:
                await fetch_single_body(
                    engine,
                    a,
                    timeout_cap=12.0,
                    follow_attached_pdfs=follow_attached_pdfs,
                )
        done += 1
        if on_progress:
            on_progress(done, total)
        return 1 if (a.body_fetched or a.pdf_fetched) else 0

    results = await asyncio.gather(*(_one(a) for a in targets))
    return sum(results)


async def enrich_missing_subject_pdfs(
    engine: PoliteHttpEngine,
    anns: List[Announcement],
    max_pdfs: int = 25,
    max_pages: int = 2,
    on_progress: Optional[Callable[[int, int, int], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> dict:
    """
    智慧條件式 PDF 自動補齊（v5.26）：
    僅針對「標題與網頁內文未標註科別（或未明標代理／代課類別）、且為現行有效簡章、並附有 PDF 檔案」的公告，
    快速下載解析第 1 份簡章 PDF 前 2 頁，抽取出真實科別與類別寫入【簡章PDF核對】摘要。
    不拖慢整體爬取速度，卻能精準補抓像鳳新高中「只寫在簡章 PDF 內的音樂科代理缺」。
    """
    from .classifier import needs_smart_pdf_enrichment

    candidates: List[Tuple[Announcement, List[Tuple[str, str]]]] = []
    for a in anns:
        if not needs_smart_pdf_enrichment(a):
            continue
        links = _pick_pdf_urls_from_announcement(a)
        if links:
            candidates.append((a, links[:1]))

    # 優先處理最新發布的現行招考公告
    candidates.sort(key=lambda pair: pair[0].published_date or "", reverse=True)
    targets = candidates[:max_pdfs] if max_pdfs > 0 else candidates
    total = len(targets)
    if total == 0:
        return {"candidates": 0, "parsed_ok": 0, "enriched": 0}

    done = 0
    parsed_ok = 0
    enriched = 0
    worker_sem = asyncio.Semaphore(max(1, min(getattr(engine, "_max_concurrency", 10), 10)))
    host_sems: dict[str, asyncio.Semaphore] = {}

    async def _one(a: Announcement, pdf_links: List[Tuple[str, str]]) -> None:
        nonlocal done, parsed_ok, enriched
        if should_cancel and should_cancel():
            return
        host = urlparse(pdf_links[0][1]).netloc.lower()
        hsem = host_sems.setdefault(host, asyncio.Semaphore(2))
        async with hsem:
            async with worker_sem:
                if should_cancel and should_cancel():
                    return
                try:
                    pres = await asyncio.wait_for(
                        engine.fetch(pdf_links[0][1], allow_url_healing=False, check_robots=False),
                        timeout=9.0,
                    )
                    if pres.status == CrawlStatus.OK and pres.raw_bytes[:5] == b"%PDF-" and len(pres.raw_bytes) <= 8 * 1024 * 1024:
                        ptxt = extract_pdf_text(pres.raw_bytes, max_pages=max_pages)
                        if ptxt:
                            a.pdf_text = ptxt
                            a.pdf_fetched = True
                            parsed_ok += 1
                            if apply_pdf_vacancy_summary(a):
                                enriched += 1
                except Exception:
                    pass
        done += 1
        if on_progress:
            on_progress(done, total, enriched)

    await asyncio.gather(*(_one(a, links) for a, links in targets))
    return {"candidates": total, "parsed_ok": parsed_ok, "enriched": enriched}


async def enrich_announcements_with_pdfs(
    engine: PoliteHttpEngine,
    anns: List[Announcement],
    max_pdfs: int = 80,
    on_progress: Optional[Callable[[int, int, int], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> int:
    """
    針對使用者「篩選後手動啟動」的候選公告集合，專責補抓詳情頁附件清單並下載解析 PDF 簡章內文。
    已解析過 PDF（ann.pdf_fetched=True）者直接沿用快取、不重複下載。
    """
    need_fetch = [a for a in anns if not a.pdf_fetched and _is_fetchable_detail_url(a)]
    targets = need_fetch[:max_pdfs] if max_pdfs > 0 else need_fetch
    total = len(targets)
    if total == 0:
        if on_progress:
            on_progress(0, 0, sum(1 for a in anns if a.pdf_fetched))
        return 0

    done = 0
    parsed_ok = 0
    worker_sem = asyncio.Semaphore(max(1, min(getattr(engine, "_max_concurrency", 16), 16)))
    host_sems: dict[str, asyncio.Semaphore] = {}

    async def _one(a: Announcement) -> int:
        nonlocal done, parsed_ok
        if should_cancel and should_cancel():
            return 0
        host = urlparse(a.url).netloc.lower()
        hsem = host_sems.setdefault(host, asyncio.Semaphore(2))
        async with hsem:
            async with worker_sem:
                if should_cancel and should_cancel():
                    return 0
                await fetch_single_body(engine, a, timeout_cap=14.0, follow_attached_pdfs=True)
        done += 1
        if a.pdf_fetched and a.pdf_text:
            parsed_ok += 1
        if on_progress:
            on_progress(done, total, parsed_ok)
        return 1 if (a.pdf_fetched and a.pdf_text) else 0

    await asyncio.gather(*(_one(a) for a in targets))
    return parsed_ok

